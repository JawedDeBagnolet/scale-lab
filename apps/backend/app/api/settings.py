import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db
from app.schemas.settings import (
    IntegrationUpdate,
    NotificationsUpdate,
    WorkspaceOut,
    WorkspaceUpdate,
)
from app.services import settings as service

router = APIRouter()

PROVIDERS = ("oc", "gms", "tg", "scrapigo")
TG_API = "https://api.telegram.org"


@router.get("/", response_model=WorkspaceOut)
async def get_settings(db: AsyncSession = Depends(get_db)):
    return await service.get_settings(db)


@router.patch("/workspace", response_model=WorkspaceOut)
async def update_workspace(data: WorkspaceUpdate, db: AsyncSession = Depends(get_db)):
    return await service.update_workspace(db, data.model_dump(exclude_unset=True))


@router.patch("/integrations/{provider}", response_model=WorkspaceOut)
async def update_integration(
    provider: str,
    data: IntegrationUpdate,
    db: AsyncSession = Depends(get_db),
):
    if provider not in PROVIDERS:
        raise HTTPException(400, f"provider must be one of {PROVIDERS}")
    return await service.update_integration(
        db, provider, data.model_dump(exclude_unset=True)
    )


@router.patch("/notifications", response_model=WorkspaceOut)
async def update_notifications(
    data: NotificationsUpdate,
    db: AsyncSession = Depends(get_db),
):
    return await service.update_notifications(db, data.model_dump(exclude_unset=True))


# ── Integration test / key endpoints ──────────────────────


class ApiKeyBody(BaseModel):
    api_key: str | None = None


@router.post("/integrations/{provider}/test")
async def test_integration(
    provider: str,
    body: ApiKeyBody = ApiKeyBody(),
    db: AsyncSession = Depends(get_db),
):
    """Test an integration key. For 'tg', calls Telegram getMe."""
    if provider not in PROVIDERS:
        raise HTTPException(400, f"provider must be one of {PROVIDERS}")

    if provider == "tg":
        s = await service.get_or_create(db)
        token = body.api_key or s.tg_bot_token
        if not token:
            return {"ok": False, "error": "no_token"}
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                resp = await client.get(f"{TG_API}/bot{token}/getMe")
                result = resp.json()
            if result.get("ok"):
                bot_info = result["result"]
                return {
                    "ok": True,
                    "bot": bot_info.get("username"),
                    "name": bot_info.get("first_name"),
                }
            return {"ok": False, "error": result.get("description", "unknown")}
        except Exception as e:
            return {"ok": False, "error": str(e)[:100]}

    elif provider == "scrapigo":
        s = await service.get_or_create(db)
        key = body.api_key or s.scrapigo_api_key
        if not key:
            return {"ok": False, "error": "no_key"}
        from app.services.scrapigo import ScrapigoClient
        client = ScrapigoClient(key)
        bal = await client.get_balance()
        if bal is not None:
            return {"ok": True, "balance": bal}
        return {"ok": False, "error": "invalid_key"}

    return {"ok": False, "error": "test not implemented for " + provider}


@router.put("/integrations/{provider}/key")
async def save_integration_key(
    provider: str,
    body: ApiKeyBody,
    db: AsyncSession = Depends(get_db),
):
    """Save a new integration key and test it."""
    if provider not in PROVIDERS:
        raise HTTPException(400, f"provider must be one of {PROVIDERS}")

    if not body.api_key:
        raise HTTPException(400, "api_key required")

    # Test first
    test_result = await test_integration(provider, body, db)
    if not test_result.get("ok"):
        return test_result

    # Save
    data = {}
    if provider == "tg":
        data["bot_token"] = body.api_key
    elif provider == "scrapigo":
        data["api_key"] = body.api_key
        data["test"] = False  # already tested
    else:
        data["api_key"] = body.api_key

    await service.update_integration(db, provider, data)
    return {**test_result, "saved": True}


@router.delete("/integrations/{provider}/key")
async def delete_integration_key(
    provider: str,
    db: AsyncSession = Depends(get_db),
):
    """Remove an integration key."""
    if provider not in PROVIDERS:
        raise HTTPException(400, f"provider must be one of {PROVIDERS}")

    data = {}
    if provider == "tg":
        data["bot_token"] = None
    else:
        data["api_key"] = None

    await service.update_integration(db, provider, data)
    return {"ok": True}


@router.get("/integrations/{provider}/status")
async def get_integration_status(
    provider: str,
    db: AsyncSession = Depends(get_db),
):
    """Get live status of an integration."""
    if provider not in PROVIDERS:
        raise HTTPException(400, f"provider must be one of {PROVIDERS}")

    s = await service.get_or_create(db)
    if provider == "tg":
        return {
            "ok": True,
            "connected": bool(s.tg_bot_token),
            "has_chat": bool(s.tg_chat_id),
        }
    elif provider == "scrapigo":
        return {
            "ok": True,
            "connected": bool(s.scrapigo_api_key),
        }
    return {"ok": True}
