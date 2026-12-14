"""Mass account creation orchestrator.

Manages batch creation of Instagram accounts with:
- Per-device FIFO queue (same as batch-login — one task at a time per iPhone)
- Auto-distribution across available iPhones (round-robin, least loaded)
- Parallel execution across multiple iPhones
- SMS number acquisition before each creation
- Container creation on ScaleTweak
- UI automation for signup
- Session extraction after creation
- Progress tracking and status updates
- Telegram notifications

Architecture (mirrors batch-login):
    25 orders on 3 iPhones → 3 running in parallel, others waiting in FIFO queue.
    Each creation is an independent asyncio.Task that acquires the per-device lock
    via DeviceSession. Proxy IP is rotated between sessions automatically.

Usage:
    from app.services.mass_creation import start_mass_creation, get_creation_status

    job_id = await start_mass_creation(accounts=[
        {"username": "lea.newfit", "password": "Pass123!"},
        ...
    ], config={"country": "france", "platform": "ig"})

    status = get_creation_status(job_id)
"""

import asyncio
import logging
import random
import string
import time
import uuid as _uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, func
from sqlalchemy.sql.expression import cast
from sqlalchemy import String

from app.db import AsyncSessionLocal
from app.models.compte import Compte
from app.models.iphone import IPhone
from app.crypto import encrypt_creds

logger = logging.getLogger("services.mass_creation")

# ── Per-device creation locks ────────────────────────────────────────────────
# Separate from DeviceSession's _device_lock — no deadlock possible since
# they are independent lock objects in different dicts.
# Serializes steps 2-3-4 (container + SMS/email + IG signup) per device.
# This prevents the next account from switching containers while the
# current account's script is still running on the iPhone.

_creation_locks: dict[str, asyncio.Lock] = {}
_creation_locks_guard = asyncio.Lock()


async def _get_creation_lock(device_id: str) -> asyncio.Lock:
    """Get or create a per-device creation lock (separate from DeviceSession)."""
    async with _creation_locks_guard:
        if device_id not in _creation_locks:
            _creation_locks[device_id] = asyncio.Lock()
        return _creation_locks[device_id]


# ── Active jobs ──────────────────────────────────────────────────────────────

_active_jobs: dict[str, dict] = {}


def get_creation_status(job_id: str) -> dict | None:
    """Get status of a mass creation job."""
    return _active_jobs.get(job_id)


def list_active_jobs() -> list[dict]:
    """List all active/recent mass creation jobs."""
    return [
        {
            "id": k,
            "status": v["status"],
            "total": v["total"],
            "completed": v["completed"],
            "failed": v["failed"],
            "current": v.get("current"),
            "started_at": v.get("started_at"),
        }
        for k, v in _active_jobs.items()
    ]


def has_running_job() -> dict | None:
    """Check if any mass creation job is currently running.

    Returns the running job dict if found, None otherwise.
    Used to prevent launching multiple concurrent mass creation jobs
    that would fight over devices and interleave operations.
    """
    for job in _active_jobs.values():
        if job.get("status") == "running":
            return {
                "id": job["id"],
                "total": job["total"],
                "completed": job["completed"],
                "failed": job["failed"],
                "started_at": job.get("started_at"),
            }
    return None


# ── Device selection ─────────────────────────────────────────────────────────

async def _pick_eligible_iphones(
    environment: str = "iphone",
    max_fill_pct: float = 0.80,
) -> list[dict]:
    """Return iPhones eligible for account creation, sorted by load (least first).

    Filters:
        - status = 'online'
        - connection_type = 'tunnel' (required for ScaleTweak SSH)
        - Below the fill threshold (comptes assigned < max_capacity * max_fill_pct)

    Returns list of dicts: {id, name, ssh_port, mcp_port, compte_count, max_capacity}
    """
    async with AsyncSessionLocal() as db:
        stmt = (
            select(
                IPhone.id,
                IPhone.name,
                IPhone.ssh_port,
                IPhone.mcp_port,
                IPhone.max_comptes,
                func.count(Compte.id).label("compte_count"),
            )
            .outerjoin(Compte, Compte.device_id == cast(IPhone.id, String))
            .where(IPhone.status == "online")
            .where(IPhone.connection_type == "tunnel")
            .group_by(IPhone.id)
            .order_by(func.count(Compte.id).asc())  # least loaded first
        )
        result = await db.execute(stmt)
        rows = result.all()

    eligible = []
    for row in rows:
        max_cap = row.max_comptes or 30
        if row.compte_count < max_cap * max_fill_pct:
            eligible.append({
                "id": str(row.id),
                "name": row.name,
                "ssh_port": row.ssh_port or 2223,
                "mcp_port": row.mcp_port or 18090,
                "compte_count": row.compte_count,
                "max_capacity": max_cap,
            })

    return eligible


def _distribute_accounts(
    accounts: list[dict],
    iphones: list[dict],
) -> list[dict]:
    """Assign device_id to accounts that don't have one using round-robin.

    Accounts that already have a device_id keep it. Others are distributed
    across available iPhones, least loaded first (round-robin).

    Returns the same account list with device_id populated.
    """
    if not iphones:
        return accounts

    # Only distribute accounts without a device_id
    need_assign = [a for a in accounts if not a.get("device_id")]
    if not need_assign:
        return accounts

    # Round-robin across available iPhones
    for i, account in enumerate(need_assign):
        iphone = iphones[i % len(iphones)]
        account["device_id"] = iphone["id"]
        logger.info(
            "[mass] auto-assign @%s → %s (%d comptes)",
            account["username"], iphone["name"], iphone["compte_count"] + (i // len(iphones)),
        )

    return accounts


# ── Main orchestrator ────────────────────────────────────────────────────────

async def start_mass_creation(
    accounts: list[dict],
    config: dict | None = None,
) -> str:
    """Start a mass creation job in the background.

    Each account creation is dispatched as an independent asyncio.Task.
    Tasks are serialized per-device via the FIFO lock in DeviceSession.
    Multiple iPhones run in parallel.

    Args:
        accounts: List of account specs:
            - username: str (required)
            - password: str (required, or auto-generated)
            - device_id: str (iPhone UUID, optional — auto-distributed if missing)
            - persona_id: str (optional)
            - birthday: str "YYYY-MM-DD" (optional, random if not set)
            - full_name: str (optional)
        config:
            - platform: "ig" (default)
            - country: str (for SMS, default "france")
            - create_threads: bool (also create Threads account after IG)
            - warmup_after: bool (run warmup after creation)
            - delay_between: int (seconds between creations on same device, default 30)

    Returns:
        Job ID for tracking progress
    """
    config = config or {}
    job_id = str(_uuid.uuid4())[:12]

    job = {
        "id": job_id,
        "status": "running",
        "total": len(accounts),
        "completed": 0,
        "failed": 0,
        "results": [],
        "current_tasks": {},  # device_id → current username
        "started_at": datetime.now(UTC).isoformat(),
        "config": config,
    }
    _active_jobs[job_id] = job

    # Fire the dispatcher (assigns devices, launches tasks)
    asyncio.create_task(
        _dispatch_mass_creation(job_id, accounts, config),
        name=f"mass_create_{job_id}",
    )

    logger.info("[mass] job %s démarré — %d comptes", job_id, len(accounts))
    return job_id


async def _dispatch_mass_creation(
    job_id: str,
    accounts: list[dict],
    config: dict,
):
    """Dispatcher: assign devices and launch independent creation tasks.

    1. Fetch eligible iPhones
    2. Distribute accounts without device_id across iPhones (round-robin)
    3. Launch one asyncio.Task per account
    4. Wait for all tasks to complete
    5. Send summary notification
    """
    job = _active_jobs[job_id]

    try:
        # ── Step 1: Auto-distribute across iPhones ──
        iphones = await _pick_eligible_iphones()
        if not iphones:
            logger.error("[mass] aucun iPhone éligible pour la création")
            job["status"] = "error"
            job["error"] = "Aucun iPhone disponible (en ligne, tunnel, sous le seuil de remplissage)"
            job["ended_at"] = datetime.now(UTC).isoformat()
            await _send_creation_summary(job)
            return

        # Populate device_ids for accounts that don't have one
        accounts = _distribute_accounts(accounts, iphones)

        # Group accounts by device for logging
        by_device: dict[str, list[str]] = {}
        for a in accounts:
            did = a.get("device_id", "?")
            by_device.setdefault(did, []).append(a["username"])
        for did, usernames in by_device.items():
            iph_name = next((i["name"] for i in iphones if i["id"] == did), did[:8])
            logger.info("[mass] %s : %d ordres (%s)", iph_name, len(usernames), ", ".join(usernames[:5]))

        # ── Step 2: Prepare passwords ──
        platform = config.get("platform", "ig")
        country = config.get("country", "france")
        delay_between = config.get("delay_between", 30)

        for a in accounts:
            if not a.get("password"):
                a["password"] = _generate_password()

        # ── Step 3: Launch one task per account ──
        # Tasks acquire the per-device FIFO lock via DeviceSession internally.
        # Same iPhone → sequential. Different iPhones → parallel.
        tasks = []
        for i, account_spec in enumerate(accounts):
            task = asyncio.create_task(
                _create_account_task(
                    job_id=job_id,
                    index=i,
                    account_spec=account_spec,
                    config=config,
                ),
                name=f"mass_create_{job_id}_{account_spec['username']}",
            )
            tasks.append(task)

            # Small stagger to avoid thundering herd on SMS provider
            # (100ms between task launches — they'll still queue on the device lock)
            if i < len(accounts) - 1:
                await asyncio.sleep(0.1)

        # ── Step 4: Wait for all tasks ──
        await asyncio.gather(*tasks, return_exceptions=True)

        # ── Step 5: Finalize ──
        job["status"] = "completed"
        job["current_tasks"] = {}
        job["ended_at"] = datetime.now(UTC).isoformat()

        await _send_creation_summary(job)

        logger.info(
            "[mass] job %s terminé — %d/%d réussis, %d échecs",
            job_id, job["completed"], job["total"], job["failed"],
        )

    except Exception as e:
        # Safety net: ensure job NEVER stays stuck in "running" status
        logger.exception("[mass] dispatcher crash for job %s", job_id)
        job["status"] = "error"
        job["error"] = f"Dispatcher crash: {str(e)[:200]}"
        job["ended_at"] = datetime.now(UTC).isoformat()


async def _create_account_task(
    *,
    job_id: str,
    index: int,
    account_spec: dict,
    config: dict,
):
    """Independent task for creating one account.

    Acquires the per-device FIFO lock implicitly via the container creation
    and ig_runner's DeviceSession. Waits its turn if the device is busy.
    """
    job = _active_jobs.get(job_id)
    if not job:
        return

    username = account_spec["username"]
    password = account_spec["password"]
    device_id = account_spec.get("device_id")
    persona_id = account_spec.get("persona_id")
    birthday = account_spec.get("birthday")
    full_name = account_spec.get("full_name")

    platform = config.get("platform", "ig")
    country = config.get("country", "france")
    is_scraper = config.get("is_scraper", False)
    create_threads = config.get("create_threads", False)
    warmup_after = config.get("warmup_after", False)
    delay_between = config.get("delay_between", 30)
    sms_provider_name = config.get("sms_provider", "herosms")
    sms_channel = config.get("sms_channel", "sms")
    sms_country = config.get("sms_country", country)
    sms_operator = config.get("sms_operator")
    sms_domain = config.get("sms_domain")
    sms_max_price = config.get("sms_max_price")

    log_lines = []

    def log(msg):
        log_lines.append(msg)
        logger.info("[mass:%s] %s", username, msg)

    try:
        result = await _create_single_account(
            username=username,
            password=password,
            device_id=device_id,
            persona_id=persona_id,
            birthday=birthday,
            full_name=full_name,
            platform=platform,
            country=country,
            is_scraper=is_scraper,
            create_threads=create_threads,
            warmup_after=warmup_after,
            sms_provider_name=sms_provider_name,
            sms_channel=sms_channel,
            sms_country=sms_country,
            sms_operator=sms_operator,
            sms_domain=sms_domain,
            sms_max_price=sms_max_price,
            delay_between=delay_between,
            log=log,
            job=job,
        )

        job["results"].append({
            "username": result.get("username", username),
            "success": result.get("success", False),
            "error": result.get("error"),
            "compte_id": result.get("compte_id"),
            "device_id": device_id,
            "duration_s": result.get("duration_s", 0),
            "log": log_lines[-5:],
        })

        if result.get("success"):
            job["completed"] += 1
        else:
            job["failed"] += 1

        # Persist session logs in journal for the Logs module modal
        try:
            from app.services.logs import emit_event
            is_ok = result.get("success", False)
            duration = result.get("duration_s", 0)
            err_msg = result.get("error", "")
            uname = result.get("username", username)
            await emit_event(
                module="comptes",
                event_type="mass-create-ok" if is_ok else "mass-create-fail",
                level="success" if is_ok else "error",
                target=uname if is_ok else "mass-create",
                message=f"Création @{uname} — {'✅' if is_ok else '❌ ' + str(err_msg)[:80]} ({duration}s)",
                code="MASS_CREATE_OK" if is_ok else "MASS_CREATE_FAIL",
                cause=str(err_msg)[:60] if not is_ok else None,
                meta={"session_logs": log_lines, "job_id": job.get("id"), "device_id": device_id, "username": uname},
            )
        except Exception:
            logger.warning("[mass] failed to emit log event for @%s", username)

    except Exception as e:
        logger.exception("[mass] erreur pour @%s", username)
        job["results"].append({
            "username": username,
            "success": False,
            "error": str(e)[:200],
            "device_id": device_id,
            "log": log_lines[-5:],
        })
        job["failed"] += 1

        # Persist session logs in journal even on exception
        try:
            from app.services.logs import emit_event
            await emit_event(
                module="comptes",
                event_type="mass-create-fail",
                level="error",
                target="mass-create",
                message=f"Création @{username} — ❌ {str(e)[:80]}",
                code="MASS_CREATE_EXCEPTION",
                cause=str(e)[:60],
                meta={"session_logs": log_lines, "job_id": job.get("id") if job else None, "device_id": device_id, "username": username},
            )
        except Exception:
            logger.warning("[mass] failed to emit log event for @%s", username)


async def _create_single_account(
    *,
    username: str,
    password: str,
    device_id: str | None,
    persona_id: str | None,
    birthday: str | None,
    full_name: str | None,
    platform: str,
    country: str,
    is_scraper: bool = False,
    create_threads: bool = False,
    warmup_after: bool = False,
    sms_provider_name: str = "herosms",
    sms_channel: str = "sms",
    sms_country: str = "france",
    sms_operator: str | None = None,
    sms_domain: str | None = None,
    sms_max_price: float | None = None,
    delay_between: int = 30,
    log=print,
    job: dict = None,
) -> dict:
    """Create a single IG account: DB → container → SMS → signup → extract.

    Container creation + IG signup go through DeviceSession which acquires
    the per-device FIFO lock. This means orders to the same iPhone are
    automatically serialized, while orders to different iPhones run in parallel.
    """

    result = {
        "success": False,
        "username": username,
        "error": None,
        "compte_id": None,
        "duration_s": 0,
    }
    start = time.time()

    # Track current task per device
    if job and device_id:
        job.setdefault("current_tasks", {})[device_id] = username

    # ── Step 1: Create Compte in DB + resolve persona name ──
    log(f"[1/6] Création entrée DB @{username}")

    async with AsyncSessionLocal() as db:
        # Resolve full_name from persona if not provided
        if not full_name and persona_id:
            from app.models.persona import Persona
            persona = await db.get(Persona, _uuid.UUID(persona_id))
            if persona:
                full_name = persona.first_name or ""
                if persona.last_name:
                    full_name += f" {persona.last_name}"
                full_name = full_name.strip() or None

        compte = Compte(
            handle=username,
            plateforme=platform,
            persona_id=_uuid.UUID(persona_id) if persona_id else None,
            is_scraper=is_scraper,
            workflow="Onboarding",
            status="creating",
            device_id=device_id,
            creds_encrypted=encrypt_creds({
                "password": password,
            }),
        )
        db.add(compte)
        await db.commit()
        await db.refresh(compte)
        compte_id = compte.id
        result["compte_id"] = str(compte_id)

    # ── Steps 2-3-4 under creation lock (separate from DeviceSession lock) ──
    # Serializes the ENTIRE flow (container + SMS + IG signup) per device.
    # _creation_locks and DeviceSession._device_lock are SEPARATE dicts,
    # so ig_runner → DeviceSession can acquire _device_lock without deadlock.
    # This prevents the next account from switching containers while the
    # current account's IG script is still running.
    creation_lock = await _get_creation_lock(device_id) if device_id else None

    phone = None
    email_verif = None
    sms_order_id = None
    sms_provider_instance = None
    container_uuid = None

    try:
        if creation_lock:
            if creation_lock.locked():
                pos = sum(1 for t in asyncio.all_tasks() if t.get_name().startswith(f"mass_create_") and not t.done()) - 1
                log(f"   [queue] file d'attente position #{max(pos, 1)} pour ce device")
            await creation_lock.acquire()

        # ── Step 2: Create container on iPhone ──
        log(f"[2/6] Création container sur iPhone")

        if not device_id:
            result["error"] = "Pas d'iPhone assigné"
            await _update_compte_status(compte_id, "error")
            return result

        from app.services.dispatch import scalectl_create_container

        async with AsyncSessionLocal() as db:
            iphone = await db.get(IPhone, _uuid.UUID(device_id))
            if not iphone:
                result["error"] = "iPhone introuvable"
                await _update_compte_status(compte_id, "error")
                return result

            ssh_port = iphone.ssh_port or 2223
            bundle = "com.burbn.instagram"
            container_name = f"{username}_ig"

            ctry_code = {"france": "FR", "usa": "US", "england": "UK",
                         "germany": "DE", "spain": "ES", "italy": "IT",
                         "brazil": "BR"}.get(country.lower(), country.upper()[:2])
            container_uuid = await scalectl_create_container(
                ssh_port, bundle, container_name, country=ctry_code,
            )

            if not container_uuid:
                result["error"] = "Création container échouée"
                await _update_compte_status(compte_id, "error")
                return result

            log(f"   container: {container_uuid[:8]}")

            async with AsyncSessionLocal() as db2:
                c = await db2.get(Compte, compte_id)
                if c:
                    c.env = c.env or {}
                    c.env["container_uuid"] = container_uuid
                    from sqlalchemy.orm.attributes import flag_modified
                    flag_modified(c, "env")
                    await db2.commit()

        # ── Step 3: Buy verification number/email ──
        channel_label = "e-mail" if sms_channel == "email" else "SMS"
        provider_label = "DiddySMS" if sms_provider_name == "diddysms" else "Hero-SMS"
        log(f"[3/6] Achat {channel_label} via {provider_label} ({sms_country})")

        max_buy_attempts = 3
        buy_delay = 5  # seconds between retries

        try:
            from app.services.sms_provider import SMSProvider

            sms_provider_instance = SMSProvider(sms_provider_name)
            await sms_provider_instance.__aenter__()

            svc_map = {"ig": "instagram", "th": "instagram", "x": "twitter"}
            service = svc_map.get(platform, "instagram")

            last_buy_error = None
            for attempt in range(1, max_buy_attempts + 1):
                try:
                    if sms_channel == "email":
                        order = await sms_provider_instance.buy_email(
                            service, domain=sms_domain,
                        )
                        email_verif = order["email"]
                        sms_order_id = order["id"]
                        log(f"   email: {email_verif}")
                    else:
                        order = await sms_provider_instance.buy_number(
                            service, country=sms_country, max_price=sms_max_price,
                        )
                        phone = order["phone"]
                        sms_order_id = order["id"]
                        log(f"   numéro: {phone[:6]}****")
                    last_buy_error = None
                    break  # success
                except Exception as buy_err:
                    last_buy_error = buy_err
                    if attempt < max_buy_attempts:
                        log(f"   ⚠️ Tentative {attempt}/{max_buy_attempts} échouée: {str(buy_err)[:80]} — retry dans {buy_delay}s")
                        await asyncio.sleep(buy_delay)
                    else:
                        log(f"   ❌ Tentative {attempt}/{max_buy_attempts} échouée: {str(buy_err)[:80]} — abandon")

            if last_buy_error:
                raise last_buy_error

        except Exception as e:
            log(f"   ⚠️ {channel_label} erreur: {str(e)[:100]}")
            result["error"] = f"{channel_label}: {str(e)[:100]}"
            await _update_compte_status(compte_id, "error")
            return result

        # ── Step 4: Run IG signup via ig_runner ──
        # ig_runner → DeviceSession → _device_lock (SEPARATE from _creation_locks)
        # No deadlock: creation_lock and _device_lock are independent lock objects.
        log(f"[4/6] Lancement inscription IG @{username}")

        try:
            from app.services.automation.ig_runner import run_ig_task

            ok, msg = await run_ig_task(
                compte_id,
                "ig_create",
                values={
                    "username": username,
                    "password": password,
                    "phone": phone,
                    "email": email_verif,
                    "sms_order_id": sms_order_id,
                    "birthday": birthday,
                    "full_name": full_name,
                    "channel": sms_channel,
                    "sms_country": sms_country,
                    "sms_max_price": sms_max_price,
                },
                log=log,
            )

            if ok:
                log(f"   ✅ inscription réussie")
                await _update_compte_status(compte_id, "ok")
                result["success"] = True

                # Finish order (SMS or email)
                if sms_provider_instance and sms_order_id:
                    if sms_channel == "email":
                        await sms_provider_instance.finish_email(sms_order_id)
                    else:
                        await sms_provider_instance.finish(sms_order_id)
                    sms_order_id = None  # Don't cancel in finally

            else:
                log(f"   ❌ inscription échouée: {msg}")
                result["error"] = msg
                await _update_compte_status(compte_id, "error")

        except Exception as e:
            log(f"   ❌ erreur inscription: {str(e)[:150]}")
            result["error"] = str(e)[:150]
            await _update_compte_status(compte_id, "error")

        # Cleanup SMS/email order
        if sms_provider_instance:
            if sms_order_id:
                try:
                    if sms_channel == "email":
                        await sms_provider_instance.cancel_email(sms_order_id)
                    else:
                        await sms_provider_instance.cancel(sms_order_id)
                except Exception:
                    pass
            await sms_provider_instance.__aexit__(None, None, None)
            sms_provider_instance = None

        # ── Delay between sessions on same device (anti rate-limit) ──
        # Still under creation_lock — next account waits for delay too.
        if delay_between > 0:
            jitter = random.randint(-5, 5)
            wait = max(10, delay_between + jitter)
            log(f"   ⏳ pause {wait}s avant prochaine création sur ce device")
            await asyncio.sleep(wait)

    finally:
        # Release creation lock AFTER step 4 + delay — next account can start
        if creation_lock:
            try:
                creation_lock.release()
            except RuntimeError:
                pass
        # Safety cleanup if sms_provider still open (early return paths)
        if sms_provider_instance:
            if sms_order_id:
                try:
                    if sms_channel == "email":
                        await sms_provider_instance.cancel_email(sms_order_id)
                    else:
                        await sms_provider_instance.cancel(sms_order_id)
                except Exception:
                    pass
            try:
                await sms_provider_instance.__aexit__(None, None, None)
            except Exception:
                pass

    # ── Step 5: Create Threads account (optional) ──
    if create_threads and result["success"]:
        log(f"[5/6] Création compte Threads")

        try:
            from app.services.automation.th_runner import run_th_task

            ok_th, msg_th = await run_th_task(
                compte_id,
                "th_create",
                values={
                    "username": username,
                    "password": password,
                },
                log=log,
            )
            if ok_th:
                log("   ✅ compte Threads créé")
            else:
                log(f"   ⚠️ Threads échoué: {msg_th}")

        except Exception as e:
            log(f"   ⚠️ Threads erreur: {str(e)[:100]}")

    # ── Step 6: Warmup (optional) ──
    if warmup_after and result["success"]:
        log(f"[6/6] Session warmup")

        try:
            from app.services.automation.ig_runner import run_ig_task

            ok_w, msg_w = await run_ig_task(
                compte_id,
                "ig_warmup",
                values={"duration": 90},
                log=log,
            )
            if ok_w:
                log("   ✅ warmup terminé")

        except Exception as e:
            log(f"   ⚠️ warmup erreur: {str(e)[:100]}")

    # Clear current task tracking
    if job and device_id:
        job.get("current_tasks", {}).pop(device_id, None)

    result["duration_s"] = round(time.time() - start)
    return result


# ── Helpers ──────────────────────────────────────────────────────────────────

async def _update_compte_status(compte_id, status: str):
    """Update compte status in DB."""
    try:
        async with AsyncSessionLocal() as db:
            c = await db.get(Compte, compte_id)
            if c:
                c.status = status
                await db.commit()
    except Exception:
        pass


async def start_mass_threads_creation(
    accounts: list[dict],
    config: dict | None = None,
) -> str:
    """Start a mass Threads creation job.

    Each account already exists as an IG account. We just run th_create
    to onboard them into Threads.

    Args:
        accounts: List of dicts with:
            - compte_id: str (existing IG account ID)
            - username: str
            - password: str
            - totp_secret: str | None
            - device_id: str | None
            - persona_id: str | None
        config:
            - is_scraper: bool
            - delay_between: int
    """
    config = config or {}
    job_id = str(_uuid.uuid4())[:12]
    is_scraper = config.get("is_scraper", False)
    delay_between = config.get("delay_between", 20)

    job = {
        "id": job_id,
        "status": "running",
        "total": len(accounts),
        "completed": 0,
        "failed": 0,
        "results": [],
        "current_tasks": {},
        "started_at": datetime.now(UTC).isoformat(),
        "config": config,
    }
    _active_jobs[job_id] = job

    async def _run_threads_creation():
        try:
            for acc in accounts:
                username = acc["username"]
                compte_id = acc["compte_id"]
                device_id = acc.get("device_id")

                job["current_tasks"][device_id or "unknown"] = username
                log_lines = []

                def log(msg):
                    log_lines.append(msg)
                    logger.info("[mass-th:%s] %s", username, msg)

                try:
                    # Get creation lock for this device (serialize)
                    creation_lock = None
                    if device_id:
                        creation_lock = await _get_creation_lock(device_id)

                    try:
                        if creation_lock:
                            await creation_lock.acquire()

                        log(f"[1/2] Création compte Threads @{username}")

                        from app.services.automation.th_runner import run_th_task

                        ok, msg = await run_th_task(
                            compte_id,
                            "th_create",
                            values={
                                "username": username,
                                "password": acc.get("password", ""),
                                "totp_secret": acc.get("totp_secret"),
                            },
                            log=log,
                        )

                        if ok:
                            log(f"   ✅ Threads @{username} créé")

                            # Create Threads compte in DB — copy container_uuid from IG account
                            from app.db import AsyncSessionLocal
                            container_uuid = acc.get("container_uuid")
                            async with AsyncSessionLocal() as db:
                                th_compte = Compte(
                                    handle=username,
                                    plateforme="th",
                                    persona_id=_uuid.UUID(acc["persona_id"]) if acc.get("persona_id") else None,
                                    device_id=device_id,
                                    workflow="Onboarding",
                                    status="ok",
                                    is_scraper=is_scraper,
                                    env={"container_uuid": container_uuid} if container_uuid else {},
                                )
                                db.add(th_compte)
                                await db.commit()
                                log(f"   ✅ compte Threads enregistré en DB (container={container_uuid[:8] if container_uuid else '?'})")

                            job["completed"] += 1
                            job["results"].append({"username": username, "success": True})
                        else:
                            log(f"   ❌ Threads échoué: {msg}")
                            job["failed"] += 1
                            job["results"].append({"username": username, "success": False, "error": msg})

                        # Persist session logs in journal
                        try:
                            from app.services.logs import emit_event
                            await emit_event(
                                module="comptes",
                                event_type="mass-create-ok" if ok else "mass-create-fail",
                                level="success" if ok else "error",
                                target=username if ok else "mass-create-threads",
                                message=f"Création Threads @{username} — {'✅' if ok else '❌ ' + str(msg)[:80]}",
                                code="MASS_TH_OK" if ok else "MASS_TH_FAIL",
                                cause=str(msg)[:60] if not ok else None,
                                meta={"session_logs": log_lines, "job_id": job_id, "device_id": device_id, "username": username},
                            )
                        except Exception:
                            pass

                        # Delay between creations
                        if delay_between > 0:
                            jitter = random.randint(-3, 3)
                            wait = max(5, delay_between + jitter)
                            log(f"   ⏳ pause {wait}s")
                            await asyncio.sleep(wait)

                    finally:
                        if creation_lock:
                            creation_lock.release()

                except Exception as e:
                    logger.exception("[mass-th] erreur pour @%s", username)
                    job["failed"] += 1
                    job["results"].append({"username": username, "success": False, "error": str(e)[:200]})

                job["current_tasks"].pop(device_id or "unknown", None)

            job["status"] = "completed"
            job["ended_at"] = datetime.now(UTC).isoformat()
            logger.info("[mass-th] job %s terminé — %d/%d réussis", job_id, job["completed"], job["total"])

        except Exception as e:
            # Safety net: ensure job NEVER stays stuck in "running" status
            logger.exception("[mass-th] dispatcher crash for job %s", job_id)
            job["status"] = "error"
            job["error"] = f"Dispatcher crash: {str(e)[:200]}"
            job["ended_at"] = datetime.now(UTC).isoformat()

    asyncio.create_task(_run_threads_creation(), name=f"mass_threads_{job_id}")
    logger.info("[mass-th] job %s démarré — %d comptes", job_id, len(accounts))
    return job_id


def _generate_password(length: int = 12) -> str:
    """Generate a random password."""
    chars = string.ascii_letters + string.digits + "!@#$%"
    # Ensure at least one of each type
    pw = [
        random.choice(string.ascii_uppercase),
        random.choice(string.ascii_lowercase),
        random.choice(string.digits),
        random.choice("!@#$%"),
    ]
    pw.extend(random.choices(chars, k=length - 4))
    random.shuffle(pw)
    return "".join(pw)


async def _send_creation_summary(job: dict):
    """Log creation summary. No Telegram — snipe bot is for snipes only."""
    total = job.get("total", 0)
    ok = job.get("completed", 0)
    fail = job.get("failed", 0)
    logger.info("[mass] résumé: %d/%d réussis, %d échecs", ok, total, fail)
