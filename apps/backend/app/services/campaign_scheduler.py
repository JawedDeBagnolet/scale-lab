"""Campaign scheduler — background loop that dispatches posts for active campaigns.

Two publication modes:

1. **fixe** — posts at exact times (e.g., 09:00, 14:00, 20:00).
   Each slot: accounts are shuffled randomly, posted with `delay` minutes
   between each. Account order changes every day.

2. **aleatoire** — random times within a window (e.g., 10:00–14:00).
   Each account gets a random time inside the window, computed once per
   day before the window opens. Different every day.

Planning config (JSONB):
    schedule_mode: "fixe" | "aleatoire"
    slots: ["09:00", "14:00"]           — fixed time slots (fixe mode)
    window_from: int                     — minutes from midnight (aleatoire mode)
    window_to: int                       — minutes from midnight (aleatoire mode)
    days: [bool] * 7                     — active days (Mon=0..Sun=6)
    delay: int                           — minutes between accounts in fixe mode
    no_duplicate_media: bool             — never post same media on same account (default true)

Tracking (on Campagne model):
    published_media: {account_id: [media_id, ...]}  — tracks published media per account
    daily_schedule: [{account_id, time_iso, slot_idx}]  — today's planned posts
    daily_schedule_date: "YYYY-MM-DD"               — date of current schedule
"""

import asyncio
import logging
import random
from datetime import datetime, UTC, timedelta, date
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.db import AsyncSessionLocal
from app.models.posting import Campagne, Collection, Publication, Media

logger = logging.getLogger("campaign_scheduler")

TICK_INTERVAL = 60  # seconds

JOURS_FR = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]
JOURS_EN = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def interpolate_caption(text: str, persona, now: datetime | None = None) -> str:
    """Replace {prenom}, {nom}, {ville}, {jour}, {moment}, {salutation}, {age} in caption."""
    if not text or "{" not in text:
        return text

    if now is None:
        now = datetime.now(LOCAL_TZ)
    else:
        now = now.astimezone(LOCAL_TZ)

    h = now.hour
    weekday = now.weekday()  # Mon=0..Sun=6
    is_us = persona and persona.market == "US"

    variables = {
        "prenom": persona.first_name if persona else "",
        "nom": persona.last_name if persona else "",
        "ville": persona.city if persona else "",
        "age": str(persona.age) if persona and persona.age else "",
        "jour": (JOURS_EN[weekday] if is_us else JOURS_FR[weekday]),
        "moment": (
            ("this morning" if h < 12 else "this afternoon" if h < 18 else "tonight")
            if is_us
            else ("ce matin" if h < 12 else "cet après-midi" if h < 18 else "ce soir")
        ),
        "salutation": "Hey" if is_us else "Coucou",
    }

    result = text
    for key, val in variables.items():
        result = result.replace("{" + key + "}", val or "")

    return result


# ── Content picker ───────────────────────────────────────────────────────────

def pick_content(
    collection: Collection,
    campaign: Campagne,
    account_id: str,
    already_posted: list[str] | None = None,
) -> tuple[list[str], str, str | None, str]:
    """Pick random media + caption + audio + first_comment, avoiding duplicates per account.

    Args:
        already_posted: media IDs already posted by this account (from Media.posted_by).
                        Falls back to campaign.published_media if not provided.

    Returns:
        (media_ids, caption_text, audio_id, first_comment)
    """
    planning = campaign.planning or {}
    no_dup = planning.get("no_duplicate_media", True)

    items = collection.items or []
    is_assembled = (collection.collection_type == "assembled") and len(items) > 0

    # Get already-published media for this account
    published = already_posted if already_posted is not None else (campaign.published_media or {}).get(account_id, [])

    if is_assembled:
        # Assembled collection: each item has its own media[], caption, sound
        # Filter items whose media has NOT been fully posted by this account
        if no_dup and published:
            available_items = [it for it in items if not all(m in published for m in (it.get("media") or []))]
            if not available_items:
                return [], "", None, ""
        else:
            available_items = items

        if not available_items:
            return [], "", None, ""

        # Pick a random item
        item = random.choice(available_items)
        selected_media = item.get("media") or []
        caption_text = item.get("caption") or ""
        audio_id = item.get("sound") or None
        first_comment = item.get("firstComment") or ""
        return selected_media, caption_text, audio_id, first_comment

    # Standard collection: media_ids + captions lists
    media_ids = collection.media_ids or []
    captions = collection.captions or []
    audio = collection.audio or []

    # Filter out already-published media if no_duplicate_media is on
    # NEVER reset — IG restricts duplicate content on the same account
    available_media = media_ids
    if no_dup and published:
        available_media = [m for m in media_ids if m not in published]
        if not available_media:
            # All media exhausted for this account — return empty (caller must skip)
            return [], "", None, ""

    # Random media selection
    post_type = campaign.post_type or collection.post_type or "post"
    if available_media:
        if post_type in ("carousel", "car"):
            n = min(len(available_media), random.randint(3, 10))
            selected_media = random.sample(available_media, n)
        else:
            selected_media = [random.choice(available_media)]
    else:
        selected_media = []

    # Random caption
    if captions:
        cap = random.choice(captions)
        caption_text = cap.get("text", cap) if isinstance(cap, dict) else str(cap)
    else:
        caption_text = ""

    # Random audio
    audio_id = random.choice(audio) if audio else None

    return selected_media, caption_text, audio_id, ""


def track_published_media(campaign: Campagne, account_id: str, media_ids: list[str]):
    """Record which media were published on which account (legacy, still updates campaign)."""
    tracking = campaign.published_media or {}
    if account_id not in tracking:
        tracking[account_id] = []
    tracking[account_id].extend(media_ids)
    tracking[account_id] = list(set(tracking[account_id]))
    campaign.published_media = tracking
    flag_modified(campaign, "published_media")


async def track_media_posted(db, media_ids: list[str], account_id: str):
    """Increment post_count and add account to posted_by on each Media."""
    for mid in media_ids:
        try:
            media = await db.get(Media, UUID(mid) if isinstance(mid, str) else mid)
            if not media:
                continue
            media.post_count = (media.post_count or 0) + 1
            posted_by = media.posted_by or []
            acc_str = str(account_id)
            if acc_str not in posted_by:
                posted_by.append(acc_str)
                media.posted_by = posted_by
                flag_modified(media, "posted_by")
        except Exception as e:
            logger.warning("track_media_posted %s: %s", mid, e)


async def get_posted_media_for_account(db, media_ids: list[str], account_id: str) -> list[str]:
    """Return media IDs from the list that have already been posted by this account."""
    already = []
    acc_str = str(account_id)
    for mid in media_ids:
        try:
            media = await db.get(Media, UUID(mid) if isinstance(mid, str) else mid)
            if media and media.posted_by and acc_str in (media.posted_by or []):
                already.append(str(media.id))
        except Exception:
            pass
    return already


# ── Timezone helper ──────────────────────────────────────────────────────────

LOCAL_TZ = ZoneInfo("Europe/Paris")


def _local_to_utc(today: date, hour: int, minute: int, second: int = 0) -> datetime:
    """Create a datetime in Europe/Paris and convert to UTC."""
    local_dt = datetime(today.year, today.month, today.day,
                        hour, minute, second, tzinfo=LOCAL_TZ)
    return local_dt.astimezone(UTC)


def _local_today() -> date:
    """Get today's date in Europe/Paris timezone."""
    return datetime.now(LOCAL_TZ).date()


def _local_weekday() -> int:
    """Get current weekday in Europe/Paris (Mon=0..Sun=6)."""
    return datetime.now(LOCAL_TZ).weekday()


# ── Daily schedule generation ────────────────────────────────────────────────

def _generate_fixe_schedule(campaign: Campagne, today: date) -> list[dict]:
    """Generate today's schedule for fixe mode.

    Slots are in local time (Europe/Paris), converted to UTC for scheduling.
    For each slot, shuffle accounts randomly and assign times with delay.
    """
    planning = campaign.planning or {}
    slots = planning.get("slots", ["09:00"])
    delay = planning.get("delay", 2)  # minutes between accounts
    accounts = campaign.accounts or []

    if not accounts:
        return []

    schedule = []
    for slot_idx, slot_str in enumerate(slots):
        parts = slot_str.split(":")
        hour = int(parts[0])
        minute = int(parts[1]) if len(parts) > 1 else 0

        # Shuffle accounts for this slot
        shuffled = accounts[:]
        random.shuffle(shuffled)

        for i, acc_id in enumerate(shuffled):
            post_minute = minute + i * delay
            post_hour = hour + post_minute // 60
            post_minute = post_minute % 60

            if post_hour >= 24:
                continue  # skip if past midnight

            # Convert local time to UTC
            post_time = _local_to_utc(today, post_hour, post_minute)

            schedule.append({
                "account_id": acc_id,
                "time": post_time.isoformat(),
                "slot_idx": slot_idx,
                "posted": False,
            })

    return schedule


def _generate_aleatoire_schedule(campaign: Campagne, today: date) -> list[dict]:
    """Generate today's schedule for aleatoire mode.

    Window times are in local time (Europe/Paris), converted to UTC.
    Each account gets one random time within the window, all different.
    """
    planning = campaign.planning or {}
    window_from = planning.get("window_from", planning.get("fromM", 480))  # default 08:00
    window_to = planning.get("window_to", planning.get("toM", 1320))      # default 22:00
    accounts = campaign.accounts or []

    if not accounts or window_from >= window_to:
        return []

    schedule = []
    window_minutes = window_to - window_from

    # Generate unique random times for each account
    used_minutes = set()
    for acc_id in accounts:
        # Try to find a unique minute
        for _ in range(100):
            rand_min = random.randint(0, window_minutes - 1)
            total_min = window_from + rand_min
            if total_min not in used_minutes:
                used_minutes.add(total_min)
                break

        post_hour = total_min // 60
        post_minute = total_min % 60

        if post_hour >= 24:
            continue

        # Convert local time to UTC (random seconds for natural feel)
        post_time = _local_to_utc(today, post_hour, post_minute, random.randint(0, 59))

        schedule.append({
            "account_id": acc_id,
            "time": post_time.isoformat(),
            "slot_idx": 0,
            "posted": False,
        })

    return schedule


def ensure_daily_schedule(campaign: Campagne, today: date) -> list[dict]:
    """Ensure a schedule exists for today. Generate one if needed."""
    today_str = today.isoformat()

    # Check if schedule already generated for today
    if (campaign.daily_schedule_date == today_str
            and campaign.daily_schedule):
        return campaign.daily_schedule

    # Generate new schedule
    planning = campaign.planning or {}
    mode = planning.get("schedule_mode", "aleatoire")

    if mode == "fixe":
        schedule = _generate_fixe_schedule(campaign, today)
    else:
        schedule = _generate_aleatoire_schedule(campaign, today)

    campaign.daily_schedule = schedule
    campaign.daily_schedule_date = today_str

    logger.info(
        "campaign %s: generated %s schedule for %s — %d posts planned",
        campaign.name, mode, today_str, len(schedule),
    )

    return schedule


# ── Main scheduler loop ──────────────────────────────────────────────────────

async def _tick():
    """One scheduler tick — check all active campaigns."""
    async with AsyncSessionLocal() as db:
        result = await db.execute(
            select(Campagne).where(Campagne.status == "active")
        )
        campaigns = result.scalars().all()

        if not campaigns:
            return

        now = datetime.now(UTC)
        today = _local_today()  # use local date for schedule matching

        for camp in campaigns:
            try:
                planning = camp.planning or {}

                # Check active days (using local weekday)
                days = planning.get("days")
                if days and isinstance(days, list) and len(days) >= 7:
                    if not days[_local_weekday()]:
                        continue

                # Load collection
                if not camp.collection_id:
                    continue

                coll = await db.get(Collection, camp.collection_id)
                if not coll:
                    logger.warning("campaign %s: collection %s not found",
                                   camp.id, camp.collection_id)
                    continue

                # Load persona for caption interpolation
                persona = None
                if camp.persona_id:
                    from app.models.persona import Persona
                    persona = await db.get(Persona, camp.persona_id)

                # Ensure today's schedule exists
                schedule = ensure_daily_schedule(camp, today)

                # Find posts that are due (time <= now and not yet posted)
                due_posts = []
                for entry in schedule:
                    if entry.get("posted"):
                        continue
                    entry_time = datetime.fromisoformat(entry["time"])
                    if entry_time <= now:
                        due_posts.append(entry)

                if not due_posts:
                    # Save schedule if it was just generated
                    if camp.daily_schedule_date == today.isoformat():
                        await db.commit()
                    continue

                exhausted_accounts = []

                for entry in due_posts:
                    account_id = entry["account_id"]

                    # Build anti-doublon list from Media records (global across campaigns)
                    already_posted = await get_posted_media_for_account(db, coll.media_ids or [], account_id)

                    # Pick content (random, no duplicates)
                    media_ids, caption, audio_id, first_comment = pick_content(coll, camp, account_id, already_posted)

                    # Interpolate caption variables
                    if caption:
                        caption = interpolate_caption(caption, persona, now)

                    if not media_ids and not caption:
                        # Account exhausted — skip and create incident
                        exhausted_accounts.append(account_id)
                        entry["posted"] = True  # mark as handled
                        flag_modified(camp, "daily_schedule")
                        logger.warning("campaign %s: account %s has no fresh media left — skipped", camp.name, account_id)
                        await _create_media_exhausted_incident(db, camp, account_id)
                        continue

                    # Resolve media URLs
                    media_urls = []
                    for mid in media_ids:
                        try:
                            media = await db.get(Media, UUID(mid) if isinstance(mid, str) else mid)
                            if media and media.url:
                                media_urls.append(media.url)
                        except Exception:
                            pass

                    if not media_urls and media_ids:
                        logger.warning("campaign %s: no valid media URLs", camp.id)
                        continue

                    # Determine post type
                    post_type = camp.post_type or coll.post_type or "post"
                    if post_type in ("car", "carousel") and len(media_urls) > 1:
                        post_type = "carousel"
                    elif post_type in ("car", "carousel") and len(media_urls) == 1:
                        post_type = "post"

                    # Create publication
                    pub = Publication(
                        compte_id=UUID(account_id),
                        campagne_id=camp.id,
                        caption=caption,
                        post_type=post_type,
                        media_urls=media_urls,
                        scheduled_at=now,
                        status="planned",
                    )
                    db.add(pub)

                    # Track published media (on campaign + on each Media record)
                    track_published_media(camp, account_id, media_ids)
                    await track_media_posted(db, media_ids, account_id)

                    # Mark entry as posted
                    entry["posted"] = True
                    flag_modified(camp, "daily_schedule")

                    # Update campaign tracking
                    camp.last_posted_at = now
                    camp.post_count = (camp.post_count or 0) + 1

                    await db.commit()
                    await db.refresh(pub)

                    logger.info(
                        "campaign %s: created pub %s for @%s (%s, %d media)",
                        camp.name, pub.id, account_id, post_type, len(media_urls),
                    )

                    # Dispatch publication
                    from app.models.compte import Compte
                    compte = await db.get(Compte, UUID(account_id))
                    if not compte:
                        logger.error("campaign %s: compte %s not found", camp.id, account_id)
                        continue

                    action_map = {
                        "post": "ig_post", "story": "ig_story_post",
                        "reel": "ig_reel_post", "carousel": "ig_post",
                    }
                    action = action_map.get(post_type, "ig_post")

                    # Resolve sound to title for IG search
                    audio_query = None
                    if audio_id:
                        from app.models.posting import Sound
                        from sqlalchemy import select as sa_select
                        sound = None
                        try:
                            sound = await db.get(Sound, UUID(audio_id))
                        except (ValueError, AttributeError):
                            pass
                        if not sound:
                            try:
                                stmt = sa_select(Sound).where(Sound.ig_id == str(audio_id)).limit(1)
                                result = await db.execute(stmt)
                                sound = result.scalar_one_or_none()
                            except Exception:
                                pass
                        audio_query = sound.title if sound else audio_id

                    values = {
                        "media_urls": media_urls if action == "ig_post" else None,
                        "media_url": media_urls[0] if action != "ig_post" else None,
                        "caption": caption,
                        "first_comment": first_comment or None,
                        "audio_query": audio_query,
                        "market": "FR",
                        "phone_id": str(compte.id),
                        "username": compte.handle,
                    }
                    # Feed session post-publication
                    feed_cfg = planning.get("feed")
                    if feed_cfg and isinstance(feed_cfg, dict):
                        values["feed_session"] = True
                        values["feed_duration_min"] = feed_cfg.get("min", 4)
                        values["feed_duration_max"] = feed_cfg.get("max", 6)
                        values["feed_preset_id"] = feed_cfg.get("beh")
                    values = {k: v for k, v in values.items() if v is not None}

                    pub.status = "publishing"
                    await db.commit()

                    from app.api.posting import _run_publication
                    asyncio.create_task(
                        _run_publication(pub.id, compte.id, compte.plateforme, action, values, compte.handle),
                        name=f"camp_{camp.name}_{pub.id}",
                    )

                # Save updated schedule
                await db.commit()

                # Check if ALL accounts in the campaign are exhausted → pause
                if exhausted_accounts:
                    all_accounts = camp.accounts or []
                    all_exhausted = True
                    for acc_id in all_accounts:
                        acc_posted = await get_posted_media_for_account(db, coll.media_ids or [], acc_id)
                        available = [m for m in (coll.media_ids or []) if m not in acc_posted]
                        if available:
                            all_exhausted = False
                            break
                    if all_exhausted:
                        camp.status = "paused"
                        await db.commit()
                        logger.warning("campaign %s: ALL accounts exhausted — auto-paused", camp.name)
                        await _create_campaign_paused_incident(db, camp)

            except Exception as e:
                logger.error("campaign %s tick error: %s", camp.id, e, exc_info=True)


async def _create_media_exhausted_incident(db, campaign: Campagne, account_id: str):
    """Create a critical incident when an account runs out of fresh media."""
    from app.models.log import Incident
    from app.models.compte import Compte

    compte = await db.get(Compte, UUID(account_id) if isinstance(account_id, str) else account_id)
    username = compte.handle if compte else account_id[:8]

    key = f"posting|media_exhausted|{campaign.id}|{account_id}"
    existing = await db.execute(select(Incident).where(Incident.key == key))
    inc = existing.scalar_one_or_none()

    if inc:
        inc.event_count += 1
        inc.last_seen = datetime.now(UTC)
        inc.status = "open"
        flag_modified(inc, "meta")
    else:
        inc = Incident(
            key=key,
            module="posting",
            event_type="media_exhausted",
            level="critical",
            target=str(campaign.id),
            title=f"@{username} n'a plus de média disponible dans « {campaign.name} »",
            status="open",
            meta={
                "campaign_id": str(campaign.id),
                "campaign_name": campaign.name,
                "account_id": str(account_id),
                "username": username,
                "action": "Ajoutez de nouveaux médias dans la collection ou retirez le compte de la campagne.",
            },
        )
        db.add(inc)

    await db.commit()


async def _create_campaign_paused_incident(db, campaign: Campagne):
    """Create a critical incident when a campaign auto-pauses due to all accounts exhausted."""
    from app.models.log import Incident

    key = f"posting|campaign_auto_paused|{campaign.id}"
    existing = await db.execute(select(Incident).where(Incident.key == key))
    inc = existing.scalar_one_or_none()

    if inc:
        inc.event_count += 1
        inc.last_seen = datetime.now(UTC)
        inc.status = "open"
    else:
        inc = Incident(
            key=key,
            module="posting",
            event_type="campaign_auto_paused",
            level="critical",
            target=str(campaign.id),
            title=f"Campagne « {campaign.name} » en pause — tous les comptes ont épuisé leurs médias",
            status="open",
            meta={
                "campaign_id": str(campaign.id),
                "campaign_name": campaign.name,
                "action": "Ajoutez de nouveaux médias dans la collection pour relancer la campagne.",
            },
        )
        db.add(inc)

    await db.commit()


async def _scheduler_loop():
    """Background loop — ticks every TICK_INTERVAL seconds."""
    logger.info("campaign scheduler started (interval=%ds)", TICK_INTERVAL)
    while True:
        try:
            await _tick()
        except Exception as e:
            logger.error("campaign scheduler tick error: %s", e, exc_info=True)
        await asyncio.sleep(TICK_INTERVAL)


def start_campaign_scheduler():
    """Start the campaign scheduler as a background task."""
    asyncio.ensure_future(_scheduler_loop())
    logger.info("campaign scheduler background task created")
