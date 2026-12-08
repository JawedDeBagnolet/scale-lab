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
    "fr": 16, "france": 16,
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
    "instagram": "instagram",
    "threads": "instagram",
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

    async def buy_number(self, service: str = "instagram", country: str | None = None) -> dict[str, Any]:
        country = (country or self.default_country).lower()
        if self.provider == "herosms":
            return await self._hero_buy(service, country)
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

    async def _hero_buy(self, service: str, country: str) -> dict:
        svc = _HERO_SERVICES.get(service, service)
        cid = _HERO_COUNTRIES.get(country, 0)
        r = await self._client.get(_HERO_BASE, params={
            "api_key": self.api_key, "action": "getNumber",
            "service": svc, "country": cid,
        })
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
