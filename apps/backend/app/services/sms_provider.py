"""SMS provider service for account verification numbers.

Supports:
- Hero-SMS (sms-activate compatible API at hero-sms.com)
- DiddySMS (REST API at api.diddysms.com — US numbers only)

Usage:
    from app.services.sms_provider import SMSProvider

    async with SMSProvider("herosms") as sms:
        order = await sms.buy_number("instagram", country="fr")
        # ... trigger SMS from the app ...
        code = await sms.wait_for_code(order["id"], timeout=120)
        await sms.finish(order["id"])

Environment variables (.env):
    HEROSMS_API_KEY       API key for Hero-SMS
    DIDDYSMS_API_KEY      API key for DiddySMS
    SMS_DEFAULT_COUNTRY   Default country code (default: "fr")
"""

import asyncio
import logging
import os
import re
import time
from typing import Any

import httpx

logger = logging.getLogger("services.sms")

# ── Hero-SMS config (sms-activate compatible) ────────────────────────────────

_HERO_BASE = "https://hero-sms.com/stubs/handler_api.php"

# Hero-SMS service codes (sms-activate format)
_HERO_SERVICES = {
    "instagram": "ig",
    "threads": "ig",
    "facebook": "fb",
    "twitter": "tw",
    "google": "go",
    "telegram": "tg",
    "whatsapp": "wa",
}

# Hero-SMS country IDs (sms-activate format)
_HERO_COUNTRIES = {
    "fr": 78, "france": 78,
    "us": 187, "usa": 187,
    "uk": 16, "england": 16,
    "de": 43, "germany": 43,
    "es": 56, "spain": 56,
    "it": 86, "italy": 86,
    "br": 73, "brazil": 73,
    "in": 22, "india": 22,
    "id": 6, "indonesia": 6,
    "ru": 0, "russia": 0,
    "ph": 4, "philippines": 4,
    "vn": 10, "vietnam": 10,
    "any": 0,
}

# ── DiddySMS config ──────────────────────────────────────────────────────────

_DIDDY_BASE = "https://api.diddysms.com/v1"

_DIDDY_SERVICES = {
    "instagram": "instagram/threads",
    "threads": "instagram/threads",
    "facebook": "facebook",
    "twitter": "twitter",
    "google": "google",
    "telegram": "telegram",
    "whatsapp": "whatsapp",
}


def _load_keys() -> dict:
    """Load API keys from environment / .env file."""
    hero_key = os.environ.get("HEROSMS_API_KEY", "").strip()
    diddy_key = os.environ.get("DIDDYSMS_API_KEY", "").strip()
    default_country = os.environ.get("SMS_DEFAULT_COUNTRY", "fr").strip().lower()

    if not hero_key or not diddy_key:
        try:
            env_path = os.path.join(
                os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
                ".env",
            )
            for line in open(env_path):
                line = line.strip()
                if line.startswith("HEROSMS_API_KEY="):
                    hero_key = hero_key or line.split("=", 1)[1].strip()
                elif line.startswith("DIDDYSMS_API_KEY="):
                    diddy_key = diddy_key or line.split("=", 1)[1].strip()
                elif line.startswith("SMS_DEFAULT_COUNTRY="):
                    default_country = line.split("=", 1)[1].strip().lower()
        except Exception:
            pass

    return {
        "herosms": hero_key,
        "diddysms": diddy_key,
        "default_country": default_country,
    }


class SMSProvider:
    """Async context manager for SMS verification numbers."""

    def __init__(self, provider: str = "herosms"):
        keys = _load_keys()
        self.provider = provider.lower().replace("-", "").replace("_", "")
        self.default_country = keys["default_country"]
        self._client: httpx.AsyncClient | None = None
        self._active_orders: list[str] = []

        if self.provider in ("herosms", "hero"):
            self.provider = "herosms"
            self.api_key = keys["herosms"]
        elif self.provider in ("diddysms", "diddy"):
            self.provider = "diddysms"
            self.api_key = keys["diddysms"]
        else:
            raise ValueError(f"Provider inconnu: {provider} (herosms ou diddysms)")

    async def __aenter__(self) -> "SMSProvider":
        self._client = httpx.AsyncClient(timeout=30, verify=False)
        return self

    async def __aexit__(self, *args):
        for oid in list(self._active_orders):
            try:
                await self.cancel(oid)
            except Exception:
                pass
        if self._client:
            await self._client.aclose()

    async def get_balance(self) -> float:
        if self.provider == "herosms":
            return await self._hero_balance()
        return await self._diddy_balance()

    async def buy_number(self, service: str = "instagram", country: str | None = None, max_price: float | None = None) -> dict[str, Any]:
        country = (country or self.default_country).lower()
        if self.provider == "herosms":
            return await self._hero_buy(service, country, max_price=max_price)
        return await self._diddy_buy(service)

    async def wait_for_code(self, order_id: str, timeout: float = 120, poll_interval: float = 4) -> str | None:
        deadline = time.time() + timeout
        last_st = ""
        while time.time() < deadline:
            r = await self._check_sms(order_id)
            st = r.get("status", "")
            if st != last_st:
                logger.info("[sms] order %s: %s", str(order_id)[:12], st)
                last_st = st
            if r.get("code"):
                logger.info("[sms] code reçu: %s", r["code"])
                return r["code"]
            if st in ("CANCELED", "CANCELLED", "EXPIRED", "BANNED"):
                return None
            await asyncio.sleep(poll_interval)
        logger.warning("[sms] timeout %ds order %s", timeout, str(order_id)[:12])
        return None

    async def finish(self, order_id: str) -> bool:
        try:
            if order_id in self._active_orders:
                self._active_orders.remove(order_id)
            if self.provider == "herosms":
                return await self._hero_set_status(order_id, 6)
            return await self._diddy_complete(order_id)
        except Exception as e:
            logger.warning("[sms] finish: %s", str(e)[:100])
        return False

    async def cancel(self, order_id: str) -> bool:
        try:
            if order_id in self._active_orders:
                self._active_orders.remove(order_id)
            if self.provider == "herosms":
                return await self._hero_set_status(order_id, 8)
            return await self._diddy_cancel(order_id)
        except Exception as e:
            logger.warning("[sms] cancel: %s", str(e)[:100])
        return False

    async def request_new_sms(self, order_id: str) -> bool:
        if self.provider == "herosms":
            return await self._hero_set_status(order_id, 3)
        return False

    # ── Email verification ──────────────────────────────────────────────

    async def buy_email(self, service: str = "instagram", domain: str | None = None) -> dict[str, Any]:
        """Buy an email address for account verification (Hero-SMS v1 only).

        Args:
            service: Service name (instagram, twitter, etc.)
            domain: Email domain to use (e.g. "icloud.com"). If None, auto-select.

        Returns:
            {"id": str, "email": str, "domain": str, "service": str}
        """
        if self.provider != "herosms":
            raise RuntimeError("Email verification only available via Hero-SMS")

        site_map = {
            "instagram": "instagram.com",
            "facebook": "facebook.com",
            "twitter": "x.com",
            "google": "google.com",
            "telegram": "telegram.org",
        }
        site = site_map.get(service, f"{service}.com")

        # If no domain specified, pick the one with most stock from offers
        if not domain:
            offers_r = await self._client.get(
                "https://hero-sms.com/api/v1/emails/offers",
                params={"site": site},
                headers={"Authorization": f"ApiKey {self.api_key}"},
            )
            if offers_r.status_code == 200:
                edata = offers_r.json().get("data", [])
                best = None
                best_stock = 0
                for item in edata:
                    for off in (item.get("offers", []) if isinstance(item, dict) else []):
                        stock = int(off.get("count", 0))
                        cost = float(off.get("cost", 0))
                        if stock > best_stock and cost > 0:
                            best_stock = stock
                            best = item.get("domain", "")
                if best:
                    domain = best
            if not domain:
                raise RuntimeError("Aucun domaine email disponible")

        # Buy the email — POST /api/v1/emails (OpenAPI spec)
        r = await self._client.post(
            "https://hero-sms.com/api/v1/emails",
            json={"site": site, "domain": domain},
            headers={"Authorization": f"ApiKey {self.api_key}"},
        )
        r.raise_for_status()
        rjson = r.json()
        data = rjson.get("data", rjson)

        if rjson.get("error") or rjson.get("title"):
            raise RuntimeError(f"Hero-SMS email: {rjson.get('title', rjson.get('error', 'unknown'))}: {rjson.get('details', '')}")

        order_id = str(data.get("id", ""))
        email = data.get("email", "")
        self._active_orders.append(order_id)

        logger.info("[email] acheté: %s (domain=%s, order=%s)", email, domain, order_id)
        return {
            "id": order_id,
            "email": email,
            "domain": domain,
            "service": service,
            "is_email": True,
        }

    async def wait_for_email_code(self, order_id: str, timeout: float = 180, poll_interval: float = 5) -> str | None:
        """Poll for email verification code — GET /api/v1/emails/{emailId}.

        Response schema (EmailActivation):
            {data: {id, site, email, status: "WAIT"|"CANCEL"|"SUCCESS", value, cost, currency, date, message}}
            - status WAIT → still waiting
            - status SUCCESS → code in "value" field, full email in "message"
            - status CANCEL → cancelled or refunded
        """
        deadline = time.time() + timeout
        last_st = ""
        while time.time() < deadline:
            r = await self._client.get(
                f"https://hero-sms.com/api/v1/emails/{order_id}",
                headers={"Authorization": f"ApiKey {self.api_key}"},
            )
            if r.status_code == 200:
                rjson = r.json()
                data = rjson.get("data", rjson)
                st = data.get("status", "")
                if st != last_st:
                    logger.info("[email] order %s: %s", order_id[:12], st)
                    last_st = st
                if st == "SUCCESS":
                    # "value" = extracted code by Hero-SMS, "message" = full email body
                    # Always prefer "value" — "message" contains the full email text
                    # which may include numbers from the email address itself
                    value = data.get("value")
                    if value and str(value).strip():
                        code_str = str(value).strip()
                        nums = re.findall(r'\d{4,8}', code_str)
                        if nums:
                            logger.info("[email] code reçu (value): %s", nums[0])
                            return nums[0]
                        if code_str.isdigit():
                            logger.info("[email] code reçu (value): %s", code_str)
                            return code_str

                    # Fallback: extract from full email body, but skip numbers
                    # that look like part of an email address (digits before @)
                    message = data.get("message")
                    if message and str(message).strip():
                        msg_str = str(message).strip()
                        # Remove email addresses to avoid extracting numbers from them
                        msg_clean = re.sub(r'[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+', '', msg_str)
                        nums = re.findall(r'\d{4,8}', msg_clean)
                        if nums:
                            logger.info("[email] code reçu (message): %s", nums[0])
                            return nums[0]
                        # Return raw value if no numeric code found
                        logger.info("[email] valeur reçue (non-numérique): %s", msg_str[:80])
                        return msg_str
                if st == "CANCEL":
                    return None
            elif r.status_code == 409:
                # RACE_CONDITION — retry
                pass
            await asyncio.sleep(poll_interval)
        logger.warning("[email] timeout %ds order %s", timeout, order_id[:12])
        return None

    async def cancel_email(self, order_id: str) -> bool:
        """Cancel an email order — DELETE /api/v1/emails/{emailId}."""
        try:
            r = await self._client.delete(
                f"https://hero-sms.com/api/v1/emails/{order_id}",
                headers={"Authorization": f"ApiKey {self.api_key}"},
            )
            return r.status_code == 204
        except Exception as e:
            logger.warning("[email] cancel: %s", str(e)[:100])
        return False

    async def finish_email(self, order_id: str) -> bool:
        """Email orders auto-finish when status=SUCCESS. No explicit finish needed."""
        # Per the API spec, there's no /finish endpoint for emails.
        # Status transitions: WAIT → SUCCESS (message received) → auto-finished
        # or WAIT → CANCEL (cancelled/refunded)
        return True

    async def _check_sms(self, order_id: str) -> dict:
        if self.provider == "herosms":
            return await self._hero_check(order_id)
        return await self._diddy_check(order_id)

    # ── Hero-SMS ─────────────────────────────────────────────────────────

    async def _hero_balance(self) -> float:
        r = await self._client.get(_HERO_BASE, params={"api_key": self.api_key, "action": "getBalance"})
        r.raise_for_status()
        t = r.text
        if "ACCESS_BALANCE" in t and ":" in t:
            return float(t.split(":")[1])
        return 0

    async def _hero_buy(self, service: str, country: str, max_price: float | None = None) -> dict:
        svc = _HERO_SERVICES.get(service, service)
        cid = _HERO_COUNTRIES.get(country, 0)
        params = {
            "api_key": self.api_key, "action": "getNumber",
            "service": svc, "country": cid,
        }
        # Set maxPrice to avoid NO_NUMBERS when default price < cheapest tier
        params["maxPrice"] = max_price or 5.0
        # fixedPrice ensures we get a number at exactly the selected tier price,
        # not a cheaper one below maxPrice
        if max_price:
            params["fixedPrice"] = "true"
        r = await self._client.get(_HERO_BASE, params=params)
        r.raise_for_status()
        t = r.text
        if not t.startswith("ACCESS_NUMBER"):
            raise RuntimeError(f"Hero-SMS: {t}")
        parts = t.split(":")
        aid = parts[1]
        phone = parts[2]
        self._active_orders.append(aid)
        return {"id": aid, "phone": phone, "country": country, "service": svc, "expires_at": time.time() + 1200}

    async def _hero_check(self, aid: str) -> dict:
        r = await self._client.get(_HERO_BASE, params={
            "api_key": self.api_key, "action": "getStatus", "id": aid,
        })
        r.raise_for_status()
        t = r.text
        if "STATUS_OK" in t:
            return {"status": "RECEIVED", "code": t.split(":")[1] if ":" in t else None}
        if "STATUS_WAIT_RETRY" in t:
            return {"status": "RECEIVED", "code": t.split(":")[1] if ":" in t else None}
        if "STATUS_WAIT_CODE" in t or "STATUS_WAIT_RESEND" in t:
            return {"status": "PENDING", "code": None}
        if "STATUS_CANCEL" in t:
            return {"status": "CANCELED", "code": None}
        return {"status": t, "code": None}

    async def _hero_set_status(self, aid: str, status: int) -> bool:
        r = await self._client.get(_HERO_BASE, params={
            "api_key": self.api_key, "action": "setStatus", "id": aid, "status": status,
        })
        return "ACCESS" in r.text

    # ── DiddySMS ─────────────────────────────────────────────────────────

    def _dh(self) -> dict:
        return {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}

    async def _diddy_balance(self) -> float:
        r = await self._client.get(f"{_DIDDY_BASE}/balance", headers=self._dh())
        r.raise_for_status()
        return float(r.json().get("balance", 0))

    async def _diddy_buy(self, service: str) -> dict:
        svc = _DIDDY_SERVICES.get(service, service)
        r = await self._client.post(f"{_DIDDY_BASE}/orders", headers=self._dh(), json={"service": svc})
        r.raise_for_status()
        order = r.json().get("order", r.json())
        oid = str(order["id"])
        phone = order.get("phone_number", "")
        if phone and not phone.startswith("+"):
            phone = "+1" + phone
        self._active_orders.append(oid)
        try:
            from datetime import datetime
            exp = datetime.fromisoformat(order.get("expires_at", "").replace("Z", "+00:00")).timestamp()
        except Exception:
            exp = time.time() + 600
        return {"id": oid, "phone": phone, "country": "us", "service": svc, "expires_at": exp}

    async def _diddy_check(self, oid: str) -> dict:
        r = await self._client.get(f"{_DIDDY_BASE}/orders/{oid}", headers=self._dh())
        r.raise_for_status()
        order = r.json().get("order", r.json())
        st = order.get("status", "active")
        code = order.get("sms_code")
        m = {"active": "PENDING", "completed": "RECEIVED", "cancelled": "CANCELED", "expired": "EXPIRED"}
        return {"status": m.get(st, st.upper()), "code": code}

    async def _diddy_complete(self, oid: str) -> bool:
        r = await self._client.post(f"{_DIDDY_BASE}/orders/{oid}/complete", headers=self._dh())
        return r.status_code == 200

    async def _diddy_cancel(self, oid: str) -> bool:
        r = await self._client.post(f"{_DIDDY_BASE}/orders/{oid}/cancel", headers=self._dh())
        if r.status_code == 400:
            try:
                reason = r.json().get("detail", {}).get("error", {}).get("reason", "")
                if reason == "code_arrived":
                    return True
            except Exception:
                pass
        return r.status_code == 200


# ── Multi-provider balance ───────────────────────────────────────────────────

async def get_all_balances() -> list[dict]:
    keys = _load_keys()
    results = []
    for prov, name in [("herosms", "Hero-SMS"), ("diddysms", "DiddySMS")]:
        if keys[prov]:
            try:
                async with SMSProvider(prov) as sms:
                    bal = await sms.get_balance()
                    results.append({"provider": prov, "name": name, "balance": bal, "currency": "USD"})
            except Exception as e:
                results.append({"provider": prov, "name": name, "balance": 0, "error": str(e)[:100]})
    return results


# ── Offers: real prices & stock from providers ───────────────────────────────

async def get_sms_offers(service: str = "instagram", country: str = "fr") -> dict:
    """Fetch real SMS offers from Hero-SMS (getPrices) and DiddySMS (services API).

    Returns:
        {
            "herosms": {"balance": float, "sms": [...], "email": [...]},
            "diddysms": {"balance": float, "sms": [...]},
        }
    """
    keys = _load_keys()
    result = {}

    # ── Hero-SMS: sms-activate compatible API ──
    if keys["herosms"]:
        try:
            async with httpx.AsyncClient(timeout=20, verify=False) as client:
                hero_key = keys["herosms"]

                # Balance
                bal_r = await client.get(_HERO_BASE, params={
                    "api_key": hero_key, "action": "getBalance",
                })
                hero_bal = 0.0
                if "ACCESS_BALANCE" in bal_r.text:
                    hero_bal = float(bal_r.text.split(":")[1])

                # SMS prices via v1 API — GET /activations/offers/sms
                # Returns detailed price tiers per service/country
                svc_code = _HERO_SERVICES.get(service, service)
                ctry_id = _HERO_COUNTRIES.get(country.lower(), 0)

                sms_offers = []
                try:
                    offers_r = await client.get(
                        "https://hero-sms.com/api/v1/activations/offers/sms",
                        params={
                            "services": svc_code,
                            "countries": str(ctry_id),
                        },
                        headers={"Authorization": f"ApiKey {hero_key}"},
                    )
                    if offers_r.status_code == 200:
                        odata = offers_r.json()
                        svc_data = odata.get("data", {}).get(svc_code, {})
                        ctry_data = svc_data.get(str(ctry_id), {})
                        if ctry_data:
                            prices_info = ctry_data.get("prices", {})
                            counts_info = ctry_data.get("counts", {})
                            price_map = ctry_data.get("map", {})
                            operators = ctry_data.get("operators", {})

                            # Build offers from price map — values are CUMULATIVE
                            # (count at price X = total numbers available at X or below)
                            # Convert to per-tier stock and skip tiny tiers
                            if price_map:
                                sorted_tiers = sorted(price_map.items(), key=lambda x: float(x[0]))
                                prev_cum = 0
                                for price_str, cum_stock in sorted_tiers:
                                    tier_stock = int(cum_stock) - prev_cum
                                    prev_cum = int(cum_stock)
                                    if tier_stock < 1:
                                        continue
                                    sms_offers.append({
                                        "operator": "Tous opérateurs",
                                        "operator_code": "any",
                                        "price": float(price_str),
                                        "stock": tier_stock,
                                        "country": country.upper()[:2],
                                    })

                            # Per-operator offers (same cumulative logic)
                            for op_code, op_data in operators.items():
                                op_map = op_data.get("map", {})
                                if op_map:
                                    sorted_op = sorted(op_map.items(), key=lambda x: float(x[0]))
                                    prev_cum = 0
                                    for price_str, cum_stock in sorted_op:
                                        tier_stock = int(cum_stock) - prev_cum
                                        prev_cum = int(cum_stock)
                                        if tier_stock < 1:
                                            continue
                                        sms_offers.append({
                                            "operator": op_code,
                                            "operator_code": op_code,
                                            "price": float(price_str),
                                            "stock": tier_stock,
                                            "country": country.upper()[:2],
                                        })

                            # Fallback: if no price_map but we have aggregated data
                            if not sms_offers and prices_info.get("default"):
                                sms_offers.append({
                                    "operator": "Tous opérateurs",
                                    "operator_code": "any",
                                    "price": float(prices_info.get("default", 0)),
                                    "stock": int(counts_info.get("total", 0)),
                                    "country": country.upper()[:2],
                                })
                except Exception as e:
                    logger.warning("[sms] hero v1 offers error: %s", str(e)[:100])
                    # Fallback to old getPrices if v1 fails
                    try:
                        prices_r = await client.get(_HERO_BASE, params={
                            "api_key": hero_key, "action": "getPrices",
                            "service": svc_code, "country": ctry_id,
                        })
                        if prices_r.status_code == 200:
                            pdata = prices_r.json()
                            ctry_d = pdata.get(str(ctry_id), {})
                            svc_d = ctry_d.get(svc_code, {})
                            if svc_d:
                                sms_offers.append({
                                    "operator": "Tous opérateurs",
                                    "operator_code": "any",
                                    "price": float(svc_d.get("cost", 0)),
                                    "stock": int(svc_d.get("count", 0)),
                                    "country": country.upper()[:2],
                                })
                    except Exception:
                        pass

                # Email offers via v1 API (Authorization: ApiKey)
                email_offers = []
                try:
                    site_map = {
                        "instagram": "instagram.com",
                        "facebook": "facebook.com",
                        "twitter": "x.com",
                        "google": "google.com",
                        "telegram": "telegram.org",
                    }
                    site = site_map.get(service, f"{service}.com")
                    email_r = await client.get(
                        "https://hero-sms.com/api/v1/emails/offers",
                        params={"site": site},
                        headers={"Authorization": f"ApiKey {hero_key}"},
                    )
                    if email_r.status_code == 200:
                        edata = email_r.json().get("data", [])
                        for item in edata:
                            if isinstance(item, dict):
                                domain = item.get("domain", "")
                                for off in item.get("offers", []):
                                    cost = float(off.get("cost", 0))
                                    count = int(off.get("count", 0))
                                    if cost > 0 and count > 0:
                                        email_offers.append({
                                            "domain": domain,
                                            "price": cost,
                                            "stock": count,
                                        })
                        # Sort by stock descending (all domains, frontend filters)
                        email_offers.sort(key=lambda x: x["stock"], reverse=True)
                except Exception as e:
                    logger.warning("[sms] hero email error: %s", str(e)[:100])

                result["herosms"] = {
                    "balance": hero_bal,
                    "sms": sms_offers,
                    "email": email_offers,
                }
        except Exception as e:
            logger.error("[sms] hero fetch failed: %s", str(e)[:150])
            result["herosms"] = {"balance": 0, "sms": [], "email": [], "error": str(e)[:100]}

    # ── DiddySMS: REST API ──
    if keys["diddysms"]:
        try:
            async with httpx.AsyncClient(timeout=20, verify=False) as client:
                diddy_key = keys["diddysms"]
                headers = {"Authorization": f"Bearer {diddy_key}"}

                # Balance
                bal_r = await client.get(f"{_DIDDY_BASE}/balance", headers=headers)
                diddy_bal = float(bal_r.json().get("balance", 0)) if bal_r.status_code == 200 else 0

                # Service info via search (slash in name breaks direct URL)
                search_term = service.split("/")[0]  # "instagram" from "instagram/threads"
                sms_offers = []
                try:
                    svc_r = await client.get(
                        f"{_DIDDY_BASE}/services",
                        params={"search": search_term},
                        headers=headers,
                    )
                    if svc_r.status_code == 200:
                        services = svc_r.json().get("services", [])
                        # Find the matching service
                        svc_name = _DIDDY_SERVICES.get(service, service)
                        svc = next((s for s in services if s.get("name") == svc_name), None)
                        if not svc and services:
                            svc = services[0]  # fallback to first match
                        if svc:
                            sms_offers.append({
                                "operator": "Any carrier",
                                "operator_code": "any",
                                "price": float(svc.get("price", 0)),
                                "stock": int(svc.get("stock", 0)),
                                "country": "US",
                            })
                            if svc.get("carrier_price"):
                                sms_offers.append({
                                    "operator": "AT&T",
                                    "operator_code": "att",
                                    "price": float(svc.get("carrier_price", 0)),
                                    "stock": int(svc.get("stock", 0)),
                                    "country": "US",
                                })
                                sms_offers.append({
                                    "operator": "T-Mobile",
                                    "operator_code": "tmobile",
                                    "price": float(svc.get("carrier_price", 0)),
                                    "stock": int(svc.get("stock", 0)),
                                    "country": "US",
                                })
                except Exception as e:
                    logger.warning("[sms] diddy service error: %s", str(e)[:100])

                result["diddysms"] = {
                    "balance": diddy_bal,
                    "sms": sms_offers,
                }
        except Exception as e:
            logger.error("[sms] diddy fetch failed: %s", str(e)[:150])
            result["diddysms"] = {"balance": 0, "sms": [], "error": str(e)[:100]}

    return result
