"""Mass account creation orchestrator.

Manages batch creation of Instagram accounts with:
- Queue management (one account at a time per device)
- SMS number acquisition before each creation
- Container creation on ScaleTweak
- UI automation for signup
- Session extraction after creation
- Progress tracking and status updates
- Telegram notifications

Usage:
    from app.services.mass_creation import start_mass_creation, get_creation_status

    job_id = await start_mass_creation(accounts=[
        {"username": "lea.newfit", "password": "Pass123!", "device_id": "..."},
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

from app.db import AsyncSessionLocal
from app.models.compte import Compte
from app.crypto import encrypt_creds

logger = logging.getLogger("services.mass_creation")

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


# ── Main orchestrator ────────────────────────────────────────────────────────

async def start_mass_creation(
    accounts: list[dict],
    config: dict | None = None,
) -> str:
    """Start a mass creation job in the background.

    Args:
        accounts: List of account specs:
            - username: str (required)
            - password: str (required, or auto-generated)
            - device_id: str (iPhone UUID, required)
            - persona_id: str (optional)
            - birthday: str "YYYY-MM-DD" (optional, random if not set)
            - full_name: str (optional)
        config:
            - platform: "ig" (default)
            - country: str (for SMS, default "france")
            - create_threads: bool (also create Threads account after IG)
            - warmup_after: bool (run warmup after creation)
            - delay_between: int (seconds between creations, default 30)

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
        "current": None,
        "started_at": datetime.now(UTC).isoformat(),
        "config": config,
    }
    _active_jobs[job_id] = job

    # Fire and forget
    asyncio.create_task(_run_mass_creation(job_id, accounts, config))

    logger.info("[mass] job %s démarré — %d comptes", job_id, len(accounts))
    return job_id


async def _run_mass_creation(
    job_id: str,
    accounts: list[dict],
    config: dict,
):
    """Background task that processes the creation queue."""
    job = _active_jobs[job_id]
    platform = config.get("platform", "ig")
    country = config.get("country", "france")
    create_threads = config.get("create_threads", False)
    warmup_after = config.get("warmup_after", False)
    delay_between = config.get("delay_between", 30)
    # SMS/email verification params from frontend
    sms_provider_name = config.get("sms_provider", "herosms")
    sms_channel = config.get("sms_channel", "sms")
    sms_country = config.get("sms_country", country)
    sms_operator = config.get("sms_operator")
    sms_domain = config.get("sms_domain")

    for i, account_spec in enumerate(accounts):
        username = account_spec["username"]
        password = account_spec.get("password") or _generate_password()
        device_id = account_spec.get("device_id")
        persona_id = account_spec.get("persona_id")
        birthday = account_spec.get("birthday")
        full_name = account_spec.get("full_name")

        job["current"] = {
            "index": i,
            "username": username,
            "step": "starting",
        }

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
                create_threads=create_threads,
                warmup_after=warmup_after,
                sms_provider_name=sms_provider_name,
                sms_channel=sms_channel,
                sms_country=sms_country,
                sms_operator=sms_operator,
                sms_domain=sms_domain,
                log=log,
                job=job,
            )

            job["results"].append({
                "username": result.get("username", username),
                "success": result.get("success", False),
                "error": result.get("error"),
                "compte_id": result.get("compte_id"),
                "duration_s": result.get("duration_s", 0),
                "log": log_lines[-5:],  # Keep last 5 lines
            })

            if result.get("success"):
                job["completed"] += 1
            else:
                job["failed"] += 1

        except Exception as e:
            logger.exception("[mass] erreur pour @%s", username)
            job["results"].append({
                "username": username,
                "success": False,
                "error": str(e)[:200],
                "log": log_lines[-5:],
            })
            job["failed"] += 1

        # Delay between creations (avoid rate limits)
        if i < len(accounts) - 1:
            jitter = random.randint(-10, 10)
            wait = max(10, delay_between + jitter)
            job["current"]["step"] = f"attente {wait}s"
            await asyncio.sleep(wait)

    job["status"] = "completed"
    job["current"] = None
    job["ended_at"] = datetime.now(UTC).isoformat()

    # Send summary notification
    await _send_creation_summary(job)

    logger.info(
        "[mass] job %s terminé — %d/%d réussis, %d échecs",
        job_id, job["completed"], job["total"], job["failed"],
    )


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
    create_threads: bool,
    warmup_after: bool,
    sms_provider_name: str = "herosms",
    sms_channel: str = "sms",
    sms_country: str = "france",
    sms_operator: str | None = None,
    sms_domain: str | None = None,
    log=print,
    job: dict = None,
) -> dict:
    """Create a single IG account: container → SMS → signup → DB → extract."""

    result = {
        "success": False,
        "username": username,
        "error": None,
        "compte_id": None,
        "duration_s": 0,
    }
    start = time.time()

    # ── Step 1: Create Compte in DB ──
    job["current"]["step"] = "création DB"
    log(f"[1/6] Création entrée DB @{username}")

    async with AsyncSessionLocal() as db:
        compte = Compte(
            handle=username,
            plateforme=platform,
            persona_id=_uuid.UUID(persona_id) if persona_id else None,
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

    # ── Step 2: Create container on iPhone ──
    job["current"]["step"] = "container ScaleTweak"
    log(f"[2/6] Création container sur iPhone")

    if device_id:
        from app.services.dispatch import scalectl_create_container

        async with AsyncSessionLocal() as db:
            from app.models.iphone import IPhone
            iphone = await db.get(IPhone, _uuid.UUID(device_id))
            if not iphone:
                result["error"] = "iPhone introuvable"
                await _update_compte_status(compte_id, "error")
                return result

            ssh_port = iphone.ssh_port or 2223
            bundle = "com.burbn.instagram"
            container_name = f"{username}_ig"

            # Map country name to 2-letter code for ScaleTweak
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

            # Store container UUID in compte
            async with AsyncSessionLocal() as db:
                c = await db.get(Compte, compte_id)
                if c:
                    c.env = c.env or {}
                    c.env["container_uuid"] = container_uuid
                    from sqlalchemy.orm.attributes import flag_modified
                    flag_modified(c, "env")
                    await db.commit()

    # ── Step 3: Buy verification number/email ──
    channel_label = "e-mail" if sms_channel == "email" else "SMS"
    provider_label = "DiddySMS" if sms_provider_name == "diddysms" else "Hero-SMS"
    job["current"]["step"] = f"achat {channel_label} ({provider_label})"
    log(f"[3/6] Achat {channel_label} via {provider_label} ({sms_country})")

    phone = None
    email_verif = None
    sms_order_id = None
    sms_provider_instance = None

    try:
        from app.services.sms_provider import SMSProvider

        sms_provider_instance = SMSProvider(sms_provider_name)
        await sms_provider_instance.__aenter__()

        # Map platform to service name
        svc_map = {"ig": "instagram", "th": "instagram", "x": "twitter"}
        service = svc_map.get(platform, "instagram")

        if sms_channel == "email":
            # TODO: email verification flow (Hero-SMS email API)
            # For now, we need an email address — email buying is separate
            log(f"   ⚠️ email verification not yet implemented")
            result["error"] = "email_verification_not_implemented"
            await _update_compte_status(compte_id, "error")
            return result
        else:
            order = await sms_provider_instance.buy_number(
                service, country=sms_country,
            )
            phone = order["phone"]
            sms_order_id = order["id"]
            log(f"   numéro: {phone[:6]}****")

    except Exception as e:
        log(f"   ⚠️ {channel_label} erreur: {str(e)[:100]}")
        result["error"] = f"{channel_label}: {str(e)[:100]}"
        await _update_compte_status(compte_id, "error")
        return result

    # ── Step 4: Run IG signup via ig_runner ──
    job["current"]["step"] = "inscription IG"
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
                "sms_order_id": sms_order_id,
                "birthday": birthday,
                "full_name": full_name,
            },
            log=log,
        )

        if ok:
            log(f"   ✅ inscription réussie")
            await _update_compte_status(compte_id, "ok")
            result["success"] = True

            # Finish SMS order
            if sms_provider_instance and sms_order_id:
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

    finally:
        # Cleanup SMS
        if sms_provider_instance:
            if sms_order_id:
                await sms_provider_instance.cancel(sms_order_id)
            await sms_provider_instance.__aexit__(None, None, None)

    # ── Step 5: Create Threads account (optional) ──
    if create_threads and result["success"]:
        job["current"]["step"] = "création Threads"
        log(f"[5/6] Création compte Threads")

        try:
            from app.services.automation.ig_runner import run_ig_task as _run
            # Actually use th_runner for Threads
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
        job["current"]["step"] = "warmup"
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
    """Send Telegram notification with creation summary."""
    try:
        import os
        import httpx

        # Read bot token from env
        bot_token = os.environ.get("SNIPE_BOT_TOKEN", "")
        chat_id = os.environ.get("SNIPE_CHAT_ID", "")

        if not bot_token:
            env_path = os.path.join(
                os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
                ".env",
            )
            for line in open(env_path):
                line = line.strip()
                if line.startswith("SNIPE_BOT_TOKEN="):
                    bot_token = line.split("=", 1)[1]
                elif line.startswith("SNIPE_CHAT_ID="):
                    chat_id = line.split("=", 1)[1]

        if not bot_token or not chat_id:
            return

        total = job["total"]
        ok = job["completed"]
        fail = job["failed"]

        lines = [
            f"🏭 <b>Création en masse terminée</b>",
            f"",
            f"✅ {ok}/{total} comptes créés",
        ]
        if fail:
            lines.append(f"❌ {fail} échecs")

        # List created accounts
        created = [r for r in job.get("results", []) if r.get("success")]
        if created:
            lines.append("")
            lines.append("<b>Comptes créés :</b>")
            for r in created[:10]:
                lines.append(f"  • @{r['username']}")

        # List failures
        failed = [r for r in job.get("results", []) if not r.get("success")]
        if failed:
            lines.append("")
            lines.append("<b>Échecs :</b>")
            for r in failed[:5]:
                lines.append(f"  • @{r['username']}: {r.get('error', '?')[:40]}")

        text = "\n".join(lines)

        async with httpx.AsyncClient(timeout=15, verify=False) as client:
            await client.post(
                f"https://api.telegram.org/bot{bot_token}/sendMessage",
                json={
                    "chat_id": chat_id,
                    "text": text,
                    "parse_mode": "HTML",
                },
            )

    except Exception as e:
        logger.warning("[mass] telegram notification failed: %s", str(e)[:100])
