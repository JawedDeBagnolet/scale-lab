"""SMS provider service for account verification numbers.

Supports 5sim.net API for getting temporary phone numbers and
receiving SMS verification codes (Instagram, Threads, etc.).

Usage:
    from app.services.sms_provider import SMSProvider

    async with SMSProvider() as sms:
        order = await sms.buy_number("instagram", country="france")
        # ... trigger SMS from the app ...
        code = await sms.wait_for_code(order["id"], timeout=120)
        await sms.finish(order["id"])

Environment variables:
    SMS_PROVIDER      Provider name: "5sim" (default) or "smsactivate"
    SMS_API_KEY       API key for the provider
    SMS_DEFAULT_COUNTRY  Default country (default: "france")
"""

import asyncio
import logging
import os
import re
import time
from typing import Any

import httpx

logger = logging.getLogger("services.sms")

# ── Provider config ──────────────────────────────────────────────────────────

_5SIM_BASE = "https://5sim.net/v1"
_SMSACT_BASE = "https://api.sms-activate.org/stubs/handler_api.php"

# Service names per provider
_5SIM_SERVICES = {
    "instagram": "instagram",
    "threads": "instagram",   # same number works
    "facebook": "facebook",
    "twitter": "twitter",
    "google": "google",
}

_SMSACT_SERVICES = {
    "instagram": "ig",
    "threads": "ig",
    "facebook": "fb",
    "twitter": "tw",
    "google": "go",
}

# Country mapping for 5sim
_5SIM_COUNTRIES = {
    "france": "france",
    "fr": "france",
    "us": "usa",
    "usa": "usa",
    "uk": "england",
    "england": "england",
    "germany": "germany",
    "de": "germany",
    "spain": "spain",
    "es": "spain",
    "italy": "italy",
    "it": "italy",
    "brazil": "brazil",
    "br": "brazil",
    "india": "india",
    "in": "india",
    "indonesia": "indonesia",
    "id": "indonesia",
    "russia": "russia",
    "ru": "russia",
    "philippines": "philippines",
    "ph": "philippines",
    "vietnam": "vietnam",
    "vn": "vietnam",
    "any": "any",
}

# Country mapping for sms-activate (country IDs)
_SMSACT_COUNTRIES = {
    "france": 16,
    "fr": 16,
    "us": 187,
    "usa": 187,
    "uk": 16,
    "england": 16,
    "russia": 0,
    "ru": 0,
    "india": 22,
    "in": 22,
    "indonesia": 6,
    "id": 6,
    "philippines": 4,
    "ph": 4,
    "vietnam": 10,
    "vn": 10,
    "any": 0,
}


def _load_config() -> dict:
    """Load SMS provider config from environment / .env file."""
    provider = os.environ.get("SMS_PROVIDER", "").strip().lower()
    api_key = os.environ.get("SMS_API_KEY", "").strip()
    default_country = os.environ.get("SMS_DEFAULT_COUNTRY", "france").strip().lower()

    # Fallback: parse .env file directly (Pydantic settings has extra=ignore)
    if not api_key:
        try:
            env_path = os.path.join(
                os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
                ".env",
            )
            for line in open(env_path):
                line = line.strip()
                if line.startswith("SMS_API_KEY="):
                    api_key = line.split("=", 1)[1].strip()
                elif line.startswith("SMS_PROVIDER="):
                    provider = line.split("=", 1)[1].strip().lower()
                elif line.startswith("SMS_DEFAULT_COUNTRY="):
                    default_country = line.split("=", 1)[1].strip().lower()
        except Exception:
            pass

    if not provider:
        provider = "5sim"

    return {
        "provider": provider,
        "api_key": api_key,
        "default_country": default_country,
    }


# ── SMSProvider class ────────────────────────────────────────────────────────

class SMSProvider:
    """Async context manager for SMS verification numbers."""

    def __init__(self, provider: str | None = None, api_key: str | None = None):
        cfg = _load_config()
        self.provider = provider or cfg["provider"]
        self.api_key = api_key or cfg["api_key"]
        self.default_country = cfg["default_country"]
        self._client: httpx.AsyncClient | None = None
        self._active_orders: list[str] = []

    async def __aenter__(self) -> "SMSProvider":
        self._client = httpx.AsyncClient(timeout=30, verify=False)
        return self

    async def __aexit__(self, *args):
        # Cancel any unredeemed orders
        for order_id in self._active_orders:
            try:
                await self.cancel(order_id)
            except Exception:
                pass
        if self._client:
            await self._client.aclose()

    # ── Balance ──────────────────────────────────────────────────────────

    async def get_balance(self) -> float:
        """Get current balance from the provider."""
        if self.provider == "5sim":
            return await self._5sim_balance()
        elif self.provider == "smsactivate":
            return await self._smsact_balance()
        raise ValueError(f"Provider inconnu: {self.provider}")

    # ── Buy number ───────────────────────────────────────────────────────

    async def buy_number(
        self,
        service: str = "instagram",
        country: str | None = None,
        operator: str = "any",
    ) -> dict[str, Any]:
        """Buy a temporary phone number.

        Returns:
            {
                "id": str,           # Order ID
                "phone": str,        # Phone number (with country code)
                "country": str,      # Country used
                "service": str,      # Service name
                "expires_at": float, # Timestamp when number expires
            }
        """
        country = (country or self.default_country).lower()

        if self.provider == "5sim":
            return await self._5sim_buy(service, country, operator)
        elif self.provider == "smsactivate":
            return await self._smsact_buy(service, country)
        raise ValueError(f"Provider inconnu: {self.provider}")

    # ── Wait for code ────────────────────────────────────────────────────

    async def wait_for_code(
        self,
        order_id: str,
        timeout: float = 120,
        poll_interval: float = 5,
    ) -> str | None:
        """Wait for SMS verification code.

        Args:
            order_id: Order ID from buy_number
            timeout: Max seconds to wait
            poll_interval: Seconds between polls

        Returns:
            The verification code (digits only) or None if timed out
        """
        deadline = time.time() + timeout
        last_status = ""

        while time.time() < deadline:
            result = await self._check_sms(order_id)
            status = result.get("status", "")

            if status != last_status:
                logger.info("[sms] order %s status: %s", order_id[:12], status)
                last_status = status

            if result.get("code"):
                code = result["code"]
                logger.info("[sms] code reçu pour %s: %s", order_id[:12], code)
                return code

            if status in ("CANCELED", "TIMEOUT", "BANNED"):
                logger.warning("[sms] order %s terminé: %s", order_id[:12], status)
                return None

            await asyncio.sleep(poll_interval)

        logger.warning("[sms] timeout %ds pour order %s", timeout, order_id[:12])
        return None

    # ── Finish / Cancel ──────────────────────────────────────────────────

    async def finish(self, order_id: str) -> bool:
        """Mark order as finished (number used successfully)."""
        try:
            if order_id in self._active_orders:
                self._active_orders.remove(order_id)
            if self.provider == "5sim":
                return await self._5sim_finish(order_id)
            elif self.provider == "smsactivate":
                return await self._smsact_finish(order_id)
        except Exception as e:
            logger.warning("[sms] finish error: %s", str(e)[:100])
        return False

    async def cancel(self, order_id: str) -> bool:
        """Cancel order (number not needed anymore)."""
        try:
            if order_id in self._active_orders:
                self._active_orders.remove(order_id)
            if self.provider == "5sim":
                return await self._5sim_cancel(order_id)
            elif self.provider == "smsactivate":
                return await self._smsact_cancel(order_id)
        except Exception as e:
            logger.warning("[sms] cancel error: %s", str(e)[:100])
        return False

    # ── Request number again (if first SMS didn't arrive) ────────────────

    async def request_new_sms(self, order_id: str) -> bool:
        """Request another SMS for the same number."""
        try:
            if self.provider == "5sim":
                return await self._5sim_resend(order_id)
            elif self.provider == "smsactivate":
                return await self._smsact_resend(order_id)
        except Exception as e:
            logger.warning("[sms] resend error: %s", str(e)[:100])
        return False

    # ══════════════════════════════════════════════════════════════════════
    #  5SIM.NET IMPLEMENTATION
    # ══════════════════════════════════════════════════════════════════════

    def _5sim_headers(self) -> dict:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Accept": "application/json",
        }

    async def _5sim_balance(self) -> float:
        resp = await self._client.get(
            f"{_5SIM_BASE}/user/profile",
            headers=self._5sim_headers(),
        )
        resp.raise_for_status()
        data = resp.json()
        return float(data.get("balance", 0))

    async def _5sim_buy(self, service: str, country: str, operator: str) -> dict:
        svc = _5SIM_SERVICES.get(service, service)
        ctry = _5SIM_COUNTRIES.get(country, country)

        resp = await self._client.get(
            f"{_5SIM_BASE}/user/buy/activation/{ctry}/{operator}/{svc}",
            headers=self._5sim_headers(),
        )
        resp.raise_for_status()
        data = resp.json()

        order_id = str(data["id"])
        self._active_orders.append(order_id)

        return {
            "id": order_id,
            "phone": data.get("phone", ""),
            "country": ctry,
            "service": svc,
            "expires_at": time.time() + 600,  # 5sim default: 10 min
            "raw": data,
        }

    async def _check_sms(self, order_id: str) -> dict:
        if self.provider == "5sim":
            return await self._5sim_check(order_id)
        elif self.provider == "smsactivate":
            return await self._smsact_check(order_id)
        return {}

    async def _5sim_check(self, order_id: str) -> dict:
        resp = await self._client.get(
            f"{_5SIM_BASE}/user/check/{order_id}",
            headers=self._5sim_headers(),
        )
        resp.raise_for_status()
        data = resp.json()

        status = data.get("status", "PENDING")
        sms_list = data.get("sms", [])

        code = None
        if sms_list:
            # Extract digits from the last SMS
            last_sms = sms_list[-1]
            text = last_sms.get("text", "")
            # Instagram codes are 6 digits
            m = re.search(r"(\d{5,8})", text)
            if m:
                code = m.group(1)

        return {
            "status": status.upper(),
            "code": code,
            "sms": sms_list,
        }

    async def _5sim_finish(self, order_id: str) -> bool:
        resp = await self._client.get(
            f"{_5SIM_BASE}/user/finish/{order_id}",
            headers=self._5sim_headers(),
        )
        return resp.status_code == 200

    async def _5sim_cancel(self, order_id: str) -> bool:
        resp = await self._client.get(
            f"{_5SIM_BASE}/user/cancel/{order_id}",
            headers=self._5sim_headers(),
        )
        return resp.status_code == 200

    async def _5sim_resend(self, order_id: str) -> bool:
        # 5sim doesn't have a resend — you cancel and re-buy
        return False

    # ══════════════════════════════════════════════════════════════════════
    #  SMS-ACTIVATE IMPLEMENTATION
    # ══════════════════════════════════════════════════════════════════════

    async def _smsact_balance(self) -> float:
        resp = await self._client.get(
            _SMSACT_BASE,
            params={"api_key": self.api_key, "action": "getBalance"},
        )
        resp.raise_for_status()
        text = resp.text
        # Response: "ACCESS_BALANCE:123.45"
        if ":" in text:
            return float(text.split(":")[1])
        return 0

    async def _smsact_buy(self, service: str, country: str) -> dict:
        svc = _SMSACT_SERVICES.get(service, service)
        ctry_id = _SMSACT_COUNTRIES.get(country, 0)

        resp = await self._client.get(
            _SMSACT_BASE,
            params={
                "api_key": self.api_key,
                "action": "getNumber",
                "service": svc,
                "country": ctry_id,
            },
        )
        resp.raise_for_status()
        text = resp.text

        # Response: "ACCESS_NUMBER:12345:33612345678"
        if not text.startswith("ACCESS_NUMBER"):
            raise RuntimeError(f"sms-activate error: {text}")

        parts = text.split(":")
        order_id = parts[1]
        phone = parts[2]

        self._active_orders.append(order_id)

        return {
            "id": order_id,
            "phone": phone,
            "country": country,
            "service": svc,
            "expires_at": time.time() + 1200,  # 20 min default
        }

    async def _smsact_check(self, order_id: str) -> dict:
        resp = await self._client.get(
            _SMSACT_BASE,
            params={
                "api_key": self.api_key,
                "action": "getStatus",
                "id": order_id,
            },
        )
        resp.raise_for_status()
        text = resp.text

        # Responses: STATUS_WAIT_CODE, STATUS_WAIT_RETRY:code, STATUS_OK:code, STATUS_CANCEL
        if "STATUS_OK" in text:
            code = text.split(":")[1] if ":" in text else None
            return {"status": "RECEIVED", "code": code}
        elif "STATUS_WAIT_RETRY" in text:
            code = text.split(":")[1] if ":" in text else None
            return {"status": "RECEIVED", "code": code}
        elif "STATUS_WAIT_CODE" in text:
            return {"status": "PENDING", "code": None}
        elif "STATUS_CANCEL" in text:
            return {"status": "CANCELED", "code": None}

        return {"status": text, "code": None}

    async def _smsact_finish(self, order_id: str) -> bool:
        resp = await self._client.get(
            _SMSACT_BASE,
            params={
                "api_key": self.api_key,
                "action": "setStatus",
                "id": order_id,
                "status": 6,  # mark completed
            },
        )
        return "ACCESS" in resp.text

    async def _smsact_cancel(self, order_id: str) -> bool:
        resp = await self._client.get(
            _SMSACT_BASE,
            params={
                "api_key": self.api_key,
                "action": "setStatus",
                "id": order_id,
                "status": 8,  # cancel
            },
        )
        return "ACCESS" in resp.text

    async def _smsact_resend(self, order_id: str) -> bool:
        resp = await self._client.get(
            _SMSACT_BASE,
            params={
                "api_key": self.api_key,
                "action": "setStatus",
                "id": order_id,
                "status": 3,  # request new code
            },
        )
        return "ACCESS" in resp.text


# ── Convenience function ─────────────────────────────────────────────────────

async def get_verification_code(
    service: str = "instagram",
    country: str | None = None,
    timeout: float = 120,
) -> tuple[str | None, str | None, str | None]:
    """Get a phone number and wait for verification code.

    Returns (phone, code, order_id) or (None, None, None) on failure.
    Caller must call finish(order_id) after successful use.
    """
    async with SMSProvider() as sms:
        try:
            balance = await sms.get_balance()
            logger.info("[sms] balance: %.2f", balance)
            if balance < 0.5:
                logger.error("[sms] balance trop faible: %.2f", balance)
                return None, None, None

            order = await sms.buy_number(service, country=country)
            phone = order["phone"]
            order_id = order["id"]
            logger.info("[sms] numéro acheté: %s (order %s)", phone, order_id[:12])

            return phone, None, order_id  # Code will be fetched separately

        except Exception as e:
            logger.error("[sms] erreur: %s", str(e)[:200])
            return None, None, None
