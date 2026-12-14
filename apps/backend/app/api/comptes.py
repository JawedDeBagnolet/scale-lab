import asyncio
import logging
import uuid as _uuid
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db
from app.models.compte import Compte
from app.models.log import Event
from app.schemas.compte import CompteCreate, CompteOut, CompteUpdate
from app.services import comptes as service

logger = logging.getLogger("api.comptes")


async def _log_compte_event(
    db: AsyncSession,
    event_type: str,
    level: str,
    message: str,
    target: str | None = None,
    meta: dict | None = None,
):
    """Log a comptes event to the Logs module."""
    try:
        evt = Event(
            module="comptes",
            event_type=event_type,
            level=level,
            target=target,
            message=message,
            meta=meta or {},
        )
        db.add(evt)
        await db.commit()
    except Exception:
        logger.exception("Failed to log compte event")

router = APIRouter()


# ── Batch request models ────────────────────────────────────────────────────

class BatchLoginRequest(BaseModel):
    compte_ids: list[UUID]


class BatchLoginAllRequest(BaseModel):
    plateforme: str | None = None  # "ig", "th", or None for all


@router.get("", response_model=list[CompteOut])
async def list_comptes(
    persona_id: UUID | None = Query(None),
    plateforme: str | None = Query(None),
    db: AsyncSession = Depends(get_db),
):
    return await service.list_comptes(db, persona_id=persona_id, plateforme=plateforme)


@router.get("/sms-balance")
async def get_sms_balance():
    """Get SMS provider balances (Hero-SMS + DiddySMS)."""
    try:
        from app.services.sms_provider import get_all_balances
        providers = await get_all_balances()
        return {"providers": providers}
    except Exception as e:
        return {"providers": [], "error": str(e)[:200]}


@router.get("/sms-offers")
async def get_sms_offers(
    service: str = Query("instagram"),
    country: str = Query("fr"),
):
    """Get real SMS/email verification offers from Hero-SMS + DiddySMS."""
    try:
        from app.services.sms_provider import get_sms_offers as _get_offers
        return await _get_offers(service=service, country=country)
    except Exception as e:
        logger.error("sms-offers error: %s", str(e)[:200])
        return {"herosms": {"balance": 0, "sms": [], "email": []}, "diddysms": {"balance": 0, "sms": []}, "error": str(e)[:200]}


@router.get("/ig-without-threads")
async def list_ig_without_threads(
    is_scraper: bool = Query(False),
    db: AsyncSession = Depends(get_db),
):
    """List IG accounts that don't have a matching Threads account.
    Filtered by is_scraper to separate posting/scraping accounts.
    """
    from sqlalchemy import and_, not_, exists

    # Subquery: handles that already have a Threads account
    th_handles = select(Compte.handle).where(Compte.plateforme == "th").correlate(None)

    stmt = (
        select(Compte)
        .where(
            Compte.plateforme == "ig",
            Compte.is_scraper == is_scraper,
            ~Compte.handle.in_(th_handles),
            Compte.status.in_(["ok", "idle"]),
        )
        .order_by(Compte.created_at.desc())
    )
    result = await db.execute(stmt)
    comptes = result.scalars().all()
    return [
        {
            "id": str(c.id),
            "handle": c.handle,
            "persona_id": str(c.persona_id) if c.persona_id else None,
            "device_id": c.device_id,
            "status": c.status,
            "is_scraper": c.is_scraper,
        }
        for c in comptes
    ]


@router.get("/{compte_id}", response_model=CompteOut)
async def get_compte(compte_id: UUID, db: AsyncSession = Depends(get_db)):
    c = await service.get_compte(db, compte_id)
    if not c:
        raise HTTPException(404, "compte not found")
    return c


@router.post("", response_model=CompteOut, status_code=201)
async def create_compte(data: CompteCreate, db: AsyncSession = Depends(get_db)):
    try:
        c = await service.create_compte(db, data)
        kind = "scraper" if data.is_scraper else "posting"
        await _log_compte_event(db, f"comptes.create.{kind}", "info",
            f"Compte {kind} @{data.handle} créé ({data.plateforme})",
            target=data.handle, meta={"plateforme": data.plateforme, "is_scraper": data.is_scraper})
        return c
    except service.PersonaNotFound:
        await _log_compte_event(db, "comptes.create.error", "error",
            f"Création @{data.handle} échouée : persona introuvable",
            target=data.handle, meta={"error": "persona_not_found"})
        raise HTTPException(400, "persona not found")
    except Exception as e:
        await _log_compte_event(db, "comptes.create.error", "error",
            f"Création @{data.handle} échouée : {str(e)[:200]}",
            target=data.handle, meta={"error": str(e)[:500]})
        raise


@router.patch("/{compte_id}", response_model=CompteOut)
async def update_compte(compte_id: UUID, data: CompteUpdate, db: AsyncSession = Depends(get_db)):
    c = await service.get_compte(db, compte_id)
    if not c:
        raise HTTPException(404, "compte not found")
    try:
        return await service.update_compte(db, c, data)
    except service.PersonaNotFound:
        raise HTTPException(400, "persona not found")


@router.delete("/{compte_id}", status_code=204)
async def delete_compte(compte_id: UUID, db: AsyncSession = Depends(get_db)):
    c = await service.get_compte(db, compte_id)
    if not c:
        raise HTTPException(404, "compte not found")
    handle = c.handle
    kind = "scraper" if c.is_scraper else "posting"
    await service.delete_compte(db, c)
    await _log_compte_event(db, f"comptes.delete.{kind}", "warning",
        f"Compte {kind} @{handle} supprimé",
        target=handle, meta={"plateforme": c.plateforme})


# ── Batch login endpoints ───────────────────────────────────────────────────

@router.post("/batch-login")
async def batch_login(body: BatchLoginRequest, db: AsyncSession = Depends(get_db)):
    """Login a list of accounts by ID. Each login is dispatched as a background
    task and queued via the per-device FIFO lock. Returns immediately."""
    queued = []
    skipped = []
    for cid in body.compte_ids:
        c = await service.get_compte(db, cid)
        if not c or not c.device_id or not (c.env or {}).get("container_uuid"):
            skipped.append(str(cid))
            continue
        asyncio.create_task(
            service._dispatch_auto_login(c.id, c.plateforme),
            name=f"batch_login_{c.handle}",
        )
        queued.append(str(cid))

    logger.info("batch-login: queued %d, skipped %d", len(queued), len(skipped))
    if queued:
        await _log_compte_event(db, "comptes.batch-login", "info",
            f"{len(queued)} compte(s) en file de login",
            meta={"queued": len(queued), "skipped": len(skipped)})
    if skipped:
        await _log_compte_event(db, "comptes.batch-login.skip", "warning",
            f"{len(skipped)} compte(s) ignorés (pas de device ou container)",
            meta={"skipped_ids": skipped})
    return {"queued": len(queued), "skipped": len(skipped), "compte_ids": queued, "skipped_ids": skipped}


@router.post("/batch-login-all")
async def batch_login_all(body: BatchLoginAllRequest, db: AsyncSession = Depends(get_db)):
    """Login all eligible accounts (status=ok, device assigned, container ready).
    Optionally filter by plateforme (ig, th)."""
    stmt = select(Compte).where(
        Compte.status == "ok",
        Compte.device_id.isnot(None),
    )
    if body.plateforme:
        stmt = stmt.where(Compte.plateforme == body.plateforme)

    result = await db.execute(stmt)
    comptes = result.scalars().all()

    queued = []
    skipped = []
    for c in comptes:
        if not (c.env or {}).get("container_uuid"):
            skipped.append(str(c.id))
            continue
        asyncio.create_task(
            service._dispatch_auto_login(c.id, c.plateforme),
            name=f"batch_login_{c.handle}",
        )
        queued.append(str(c.id))

    logger.info("batch-login-all: plateforme=%s queued=%d skipped=%d", body.plateforme or "all", len(queued), len(skipped))
    return {"queued": len(queued), "skipped": len(skipped), "plateforme": body.plateforme or "all"}


# ── Scraper bulk create ────────────────────────────────────────────────────

class ScraperBulkItem(BaseModel):
    username: str
    password: str
    totp: str | None = None

class ScraperBulkRequest(BaseModel):
    accounts: list[ScraperBulkItem]
    plateforme: str = "ig"
    proxy_country: str = "FR"
    device_id: str | None = None  # "auto" or specific iPhone id

@router.post("/bulk-scraper", status_code=201)
async def bulk_create_scrapers(body: ScraperBulkRequest, db: AsyncSession = Depends(get_db)):
    """Create multiple scraper accounts and queue their logins on iPhones.

    Each account is created as a Compte with is_scraper=True, then dispatched
    for login on the selected iPhone (or auto-assigned to the first free one).
    """
    from app.schemas.compte import CompteCreate

    created = []
    errors = []
    for item in body.accounts:
        handle = item.username.lstrip("@")
        try:
            data = CompteCreate(
                handle=handle,
                plateforme=body.plateforme,
                is_scraper=True,
                device_id=body.device_id if body.device_id and body.device_id != "auto" else None,
                env={"proxy_country": body.proxy_country},
                creds_encrypted={"username": handle, "password": item.password, "two_fa": item.totp},
            )
            c = await service.create_compte(db, data, skip_auto_login=True)
            created.append({"id": str(c.id), "handle": handle, "plateforme": body.plateforme})
            await _log_compte_event(db, "comptes.create.scraper", "info",
                f"Compte scraper @{handle} créé ({body.plateforme})",
                target=handle, meta={"plateforme": body.plateforme, "proxy_country": body.proxy_country, "compte_id": str(c.id)})
        except Exception as e:
            err_msg = str(e)[:300]
            errors.append({"handle": handle, "error": err_msg})
            logger.error("bulk-scraper: failed to create @%s: %s", handle, err_msg)
            await _log_compte_event(db, "comptes.create.error", "error",
                f"Création scraper @{handle} échouée : {err_msg[:200]}",
                target=handle, meta={"error": err_msg, "plateforme": body.plateforme})

    logger.info("bulk-scraper: created %d, errors %d (%s)", len(created), len(errors), body.plateforme)
    if created:
        await _log_compte_event(db, "comptes.bulk-scraper", "info",
            f"{len(created)} comptes scraper créés en masse ({body.plateforme})",
            meta={"created": len(created), "errors": len(errors), "plateforme": body.plateforme})
        # Launch container creation + logins sequentially in background (one at a time)
        async def _sequential_logins(items):
            from app.db import AsyncSessionLocal as async_session
            for item in items:
                try:
                    async with async_session() as sess:
                        c = await service.get_compte(sess, UUID(item["id"]))
                        if c and c.device_id and not (c.env or {}).get("container_uuid"):
                            await service._ensure_container_on_assign(sess, c, c.device_id)
                            await sess.commit()
                            logger.info("bulk-scraper: container created for @%s", item["handle"])
                        if c and c.device_id and (c.env or {}).get("container_uuid"):
                            await service._dispatch_auto_login(UUID(item["id"]), item["plateforme"])
                        else:
                            logger.warning("bulk-scraper: skip login @%s — no device or container", item["handle"])
                except Exception as e:
                    logger.error("bulk-scraper sequential login failed for @%s: %s", item["handle"], e)
        asyncio.create_task(_sequential_logins(created), name="bulk_scraper_logins")
    return {"created": len(created), "errors": errors, "compte_ids": [c["id"] for c in created]}


# ── Mass account creation ────────────────────────────────────────────────

class MassCreateItem(BaseModel):
    username: str
    password: str | None = None
    device_id: str | None = None
    persona_id: str | None = None
    birthday: str | None = None
    full_name: str | None = None

class MassCreateRequest(BaseModel):
    accounts: list[MassCreateItem]
    platform: str = "ig"
    country: str = "france"
    is_scraper: bool = False            # True for scraping accounts, False for posting
    create_threads: bool = False
    warmup_after: bool = False
    delay_between: int = 30
    # SMS/email verification config
    sms_provider: str = "herosms"       # "herosms" or "diddysms"
    sms_channel: str = "sms"            # "sms" or "email"
    sms_country: str | None = None      # country code for SMS provider (e.g., "fr", "us")
    sms_operator: str | None = None     # operator code (hero) or carrier (diddy)
    sms_domain: str | None = None       # email domain when channel=email
    sms_max_price: float | None = None   # max price per number (from selected offer)

class MassCreateStatusResponse(BaseModel):
    id: str
    status: str
    total: int
    completed: int
    failed: int
    current: dict | None = None


@router.post("/mass-create", status_code=202)
async def mass_create_accounts(body: MassCreateRequest, db: AsyncSession = Depends(get_db)):
    """Start mass creation of Instagram accounts.

    Creates new IG accounts via UI automation on iPhone:
    1. Creates ScaleTweak container per account
    2. Buys SMS number for verification
    3. Runs IG signup flow on iPhone
    4. Extracts session tokens
    5. Optionally creates Threads account + warmup

    Returns immediately with a job_id to track progress.
    Rejects if another mass creation job is already running.
    """
    from app.services.mass_creation import start_mass_creation, has_running_job

    running = has_running_job()
    if running:
        raise HTTPException(
            409,
            f"Un job de création est déjà en cours (id={running['id']}, "
            f"{running['completed']}/{running['total']} terminés). "
            f"Attends qu'il finisse avant d'en lancer un autre."
        )

    accounts = [
        {
            "username": item.username.lstrip("@"),
            "password": item.password,
            "device_id": item.device_id,
            "persona_id": item.persona_id,
            "birthday": item.birthday,
            "full_name": item.full_name,
        }
        for item in body.accounts
    ]

    config = {
        "platform": body.platform,
        "country": body.country,
        "is_scraper": body.is_scraper,
        "create_threads": body.create_threads,
        "warmup_after": body.warmup_after,
        "delay_between": body.delay_between,
        "sms_provider": body.sms_provider,
        "sms_channel": body.sms_channel,
        "sms_country": body.sms_country or body.country,
        "sms_operator": body.sms_operator,
        "sms_domain": body.sms_domain,
        "sms_max_price": body.sms_max_price,
    }

    job_id = await start_mass_creation(accounts, config)

    await _log_compte_event(db, "comptes.mass-create", "info",
        f"Création en masse lancée — {len(accounts)} comptes ({body.platform})",
        meta={"job_id": job_id, "count": len(accounts), "platform": body.platform, "country": body.country})

    return {"job_id": job_id, "queued": len(accounts)}


class MassCreateThreadsRequest(BaseModel):
    compte_ids: list[str]              # IDs of existing IG accounts to create Threads for
    is_scraper: bool = False
    delay_between: int = 20


@router.post("/mass-create-threads", status_code=202)
async def mass_create_threads(body: MassCreateThreadsRequest, db: AsyncSession = Depends(get_db)):
    """Start mass creation of Threads accounts from existing IG accounts.

    Each IG account gets a Threads account via UI automation on iPhone:
    1. Opens Threads app in the account's container
    2. Logs in with IG credentials
    3. Completes Threads onboarding

    Rejects if another mass creation job is already running.
    """
    from app.services.mass_creation import start_mass_threads_creation, has_running_job

    running = has_running_job()
    if running:
        raise HTTPException(
            409,
            f"Un job de création est déjà en cours (id={running['id']}, "
            f"{running['completed']}/{running['total']} terminés). "
            f"Attends qu'il finisse avant d'en lancer un autre."
        )

    # Fetch IG accounts from DB
    stmt = select(Compte).where(Compte.id.in_([_uuid.UUID(cid) for cid in body.compte_ids]))
    result = await db.execute(stmt)
    comptes = result.scalars().all()

    if not comptes:
        raise HTTPException(400, "Aucun compte trouvé")

    accounts = []
    for c in comptes:
        creds = c.creds_encrypted or {}
        accounts.append({
            "compte_id": str(c.id),
            "username": c.handle,
            "password": creds.get("password", ""),
            "totp_secret": creds.get("two_fa"),
            "device_id": c.device_id,
            "persona_id": str(c.persona_id) if c.persona_id else None,
            "container_uuid": (c.env or {}).get("container_uuid"),
        })

    config = {
        "is_scraper": body.is_scraper,
        "delay_between": body.delay_between,
    }

    job_id = await start_mass_threads_creation(accounts, config)

    await _log_compte_event(db, "comptes.mass-create-threads", "info",
        f"Création en masse Threads lancée — {len(accounts)} comptes",
        meta={"job_id": job_id, "count": len(accounts)})

    return {"job_id": job_id, "queued": len(accounts)}


@router.get("/mass-create/status")
async def mass_create_status_all():
    """List all active/recent mass creation jobs."""
    from app.services.mass_creation import list_active_jobs
    return {"jobs": list_active_jobs()}


@router.get("/mass-create/{job_id}")
async def mass_create_status(job_id: str):
    """Get status of a mass creation job."""
    from app.services.mass_creation import get_creation_status
    job = get_creation_status(job_id)
    if not job:
        raise HTTPException(404, "job not found")
    return job


# ── Profile live (via scraper API) ─────────────────────────────────────

@router.get("/{compte_id}/profile-live")
async def get_profile_live(compte_id: UUID, db: AsyncSession = Depends(get_db)):
    """Fetch real-time profile data for a compte via the IG private API.

    Strategy:
    1. Try the account's own session (current_user endpoint) — most accurate
       for pro status, category, account_type, email, phone etc.
    2. Fallback to scraper account if no own session available.
    Both use Scrapigo proxy to avoid VPS IP blocks.
    """
    compte = await service.get_compte(db, compte_id)
    if not compte:
        raise HTTPException(404, "compte not found")

    if compte.plateforme != "ig":
        raise HTTPException(400, "profile-live only supports Instagram for now")

    from app.services.comptes import _log as emit_log
    profile = None

    # Always fetch via scraper (stats, photo, highlights)
    scraper_profile = None
    try:
        from app.services.ig_api_scraper import IGScraperClient
        client = await IGScraperClient.from_db(db)
        if client:
            await emit_log("comptes", "scrape", "info", compte.handle,
                f"Lecture profil live @{compte.handle} via scraper (stats/photo/highlights)")
            scraper_profile = await client.get_user_profile_full(compte.handle)
    except Exception as e:
        logger.warning("profile-live: scraper failed for %s: %s", compte.handle, e)

    # Own session overlay for accurate pro fields (is_business, category, account_type, email, phone)
    own_profile = None
    sd = compte.session_data or {}
    if sd.get("sessionid") or sd.get("authorization"):
        try:
            from app.services.session_extract import get_own_profile
            own_profile = await get_own_profile(compte)
            if own_profile and own_profile.get("username"):
                logger.info("profile-live: %s own session OK (is_business=%s, category=%s)",
                    compte.handle, own_profile.get("is_business"), own_profile.get("category"))
        except Exception as e:
            logger.warning("profile-live: own session failed for %s: %s", compte.handle, e)

    # Merge: scraper as base (stats, photo, highlights), own session overlay (pro fields)
    if scraper_profile:
        profile = scraper_profile
        if own_profile:
            # Override pro-related fields with own session data (more accurate)
            for key in ("is_business", "is_professional", "account_type", "category",
                        "phone_number", "email", "full_name", "biography", "external_url",
                        "gender", "custom_gender"):
                if key in own_profile and own_profile[key]:
                    profile[key] = own_profile[key]
    elif own_profile:
        profile = own_profile
    else:
        await emit_log("comptes", "scrape", "error", compte.handle,
            "Aucune source disponible pour le profil", code="NO_PROFILE_SOURCE")
        raise HTTPException(503, "Aucune source disponible pour le profil")

    hl_count = len(profile.get("highlights", []))
    await emit_log("comptes", "scrape", "success", compte.handle,
        f"Profil @{compte.handle} récupéré — {profile.get('follower_count', 0)} followers, "
        f"{profile.get('media_count', 0)} posts, {hl_count} highlights, "
        f"pro={'oui' if profile.get('is_business') else 'non'}")

    # Persist live profile data in DB
    compte.profile_data = profile
    await db.commit()

    # Merge with internal config
    config = compte.profile_config or {}
    result = {**profile}
    result["_config"] = config

    return result



# ── Profile update (diff-based, dispatches to iPhone) ──────────────────

class ProfileUpdateRequest(BaseModel):
    username: str | None = None
    full_name: str | None = None
    biography: str | None = None
    external_url: str | None = None
    is_private: bool | None = None
    is_business: bool | None = None
    # Internal-only config (not pushed to IG, stored locally)
    age_limit: str | None = None      # "18+", "21+", or null
    pro_type: str | None = None        # "creator", "business"
    pro_category: str | None = None
    gender: str | None = None              # "Femme", "Homme", "Non binaire", etc.
    photo_url: str | None = None          # R2 URL of new profile photo

@router.post("/{compte_id}/profile-update")
async def update_profile(compte_id: UUID, body: ProfileUpdateRequest, db: AsyncSession = Depends(get_db)):
    """Update profile config. Only changed fields (vs profile_data) are dispatched to iPhone.

    Internal fields (age_limit, pro_type) are stored in profile_config only.
    IG fields (bio, name, link, privacy) are diffed against last known profile_data
    and dispatched as an automation task on the assigned iPhone.
    """
    from app.services.comptes import _log as emit_log

    compte = await service.get_compte(db, compte_id)
    if not compte:
        raise HTTPException(404, "compte not found")

    changes = body.model_dump(exclude_unset=True)
    logger.info("profile-update: raw changes=%s", changes)
    live = compte.profile_data or {}
    config = compte.profile_config or {}

    # Separate internal config vs IG-pushable fields
    INTERNAL_KEYS = {"pro_type", "pro_category"}
    IG_KEYS = {"username", "full_name", "biography", "external_url", "is_private", "is_business", "age_limit", "gender", "photo_url"}

    # Update internal config
    config_changed = False
    for k in INTERNAL_KEYS:
        if k in changes:
            config[k] = changes[k]
            config_changed = True

    if config_changed:
        compte.profile_config = config

    # Diff IG fields against live data (age_limit checks config, others check live)
    ig_diff = {}
    for k in IG_KEYS:
        if k not in changes:
            continue
        ref = config.get(k) if k == "age_limit" else live.get(k)
        if changes[k] != ref:
            ig_diff[k] = changes[k]
    # Pre-persist age_limit in config so future saves don't re-dispatch
    if "age_limit" in changes:
        config["age_limit"] = changes["age_limit"]
        config_changed = True

    if ig_diff:
        await emit_log("comptes", "profile", "info", compte.handle,
            f"Modification profil demandée : {', '.join(ig_diff.keys())}")

        # Dispatch to iPhone automation (uses service version with LogCollector + session_logs)
        if compte.device_id:
            import asyncio
            asyncio.create_task(
                service._dispatch_profile_edit(compte.id, compte.plateforme, ig_diff, handle=compte.handle),
                name=f"profile_edit_{compte.handle}",
            )
            logger.info("profile-update: dispatched %s changes for @%s", list(ig_diff.keys()), compte.handle)
            await emit_log("comptes", "profile", "info", compte.handle,
                f"Ordre de configuration envoyé à l'iPhone — {', '.join(ig_diff.keys())}")
        else:
            await emit_log("comptes", "profile", "warning", compte.handle,
                "Pas d'iPhone assigné — modifications enregistrées mais non appliquées sur IG")

    await db.commit()
    return {"ok": True, "ig_changes": ig_diff, "config_changes": {k: config[k] for k in INTERNAL_KEYS if k in changes}}


    # _dispatch_profile_edit is now in app.services.comptes (single source of truth)
    # with LogCollector for session_logs capture in alert modals


# ── Enable HD upload ──────────────────────────────────────────────────────

@router.post("/{compte_id}/enable-hd")
async def enable_hd_upload(compte_id: UUID, db: AsyncSession = Depends(get_db)):
    """Active 'Importer dans la qualité optimale' dans les paramètres IG du compte.

    Dispatche la tâche ig_enable_hd sur l'iPhone assigné au compte.
    """
    from app.services.comptes import _log as emit_log

    compte = await service.get_compte(db, compte_id)
    if not compte:
        raise HTTPException(404, "compte not found")

    if not compte.device_id:
        raise HTTPException(400, "Pas d'iPhone assigné à ce compte")

    if compte.plateforme != "ig":
        raise HTTPException(400, "Option disponible uniquement pour Instagram")

    async def _run():
        from app.services.automation import run_ig_task
        from app.services.engine import LogCollector
        collector = LogCollector(upstream=logger.info)
        ok, msg = await run_ig_task(compte.id, "ig_enable_hd", log=collector)
        level = "info" if ok else "error"
        await emit_log("comptes", "config", level, compte.handle, msg)

    asyncio.create_task(_run(), name=f"enable_hd_{compte.handle}")
    logger.info("enable-hd: dispatched for @%s", compte.handle)

    return {"ok": True, "message": "Activation upload HD lancée"}
