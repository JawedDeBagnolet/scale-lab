"""Snipe detector — scans pool targets and detects high-performing posts.

For each active pool:
1. Iterate over target accounts
2. Fetch their recent posts (sample_size)
3. Compute average likes
4. Check each post against detection rules:
   - likes >= avg_likes × likes_threshold
   - replies / likes >= replies_ratio_min
5. For matching posts not already seen:
   - Create Inspiration (if not exists)
   - Create Snipe entry (validation queue)
   - Mark media_pk as seen in pool.seen_pks
   - Send Telegram alert (if configured)
"""

import asyncio
import logging
import time
from datetime import UTC, datetime, timezone
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified

from app.db import AsyncSessionLocal
from app.models.veille import Inspiration, Snipe, SnipePool, VeilleSource

logger = logging.getLogger("snipe.detector")


async def run_pool_detection(pool_id: str) -> dict:
    """Run detection for a single pool. Called by scheduler or manual trigger."""
    async with AsyncSessionLocal() as db:
        pool = await db.get(SnipePool, UUID(pool_id))
        if not pool:
            logger.warning("snipe: pool %s not found", pool_id)
            return {"error": "pool not found"}

        if pool.status != "active":
            logger.info("snipe: pool %s is %s, skipping", pool.name, pool.status)
            return {"skipped": True, "reason": pool.status}

        logger.info("snipe: running detection for pool '%s' (%s, %d targets)",
                     pool.name, pool.plateforme, len(pool.targets))

        # Get scraper client
        if pool.plateforme == "th":
            from app.services.th_scraper import ThreadsScraperClient
            client = await ThreadsScraperClient.from_db(db)
        else:
            # For X platform (future)
            logger.warning("snipe: platform %s not supported yet", pool.plateforme)
            return {"error": f"platform {pool.plateforme} not supported"}

        if not client:
            logger.error("snipe: no scraper available for %s", pool.plateforme)
            return {"error": "no scraper available"}

        seen_set = set(pool.seen_pks or [])
        hits = 0
        errors = []

        for username in pool.targets:
            username = username.strip().lower().replace("@", "")
            if not username:
                continue

            try:
                hits += await _check_target(
                    db, client, pool, username, seen_set
                )
                await asyncio.sleep(2)  # Rate limit between targets
            except Exception as e:
                logger.error("snipe: error checking @%s in pool '%s': %s",
                             username, pool.name, str(e)[:120])
                errors.append(f"@{username}: {str(e)[:80]}")

        # Update pool tracking
        pool.seen_pks = list(seen_set)
        flag_modified(pool, "seen_pks")
        pool.last_checked = datetime.now(UTC)
        pool.last_hits = hits
        pool.total_hits = (pool.total_hits or 0) + hits
        await db.commit()

        logger.info("snipe: pool '%s' done — %d hits, %d errors",
                     pool.name, hits, len(errors))

        return {
            "pool": pool.name,
            "targets_checked": len(pool.targets),
            "hits": hits,
            "errors": errors,
        }


async def _check_target(
    db, client, pool: SnipePool, username: str, seen_set: set[str]
) -> int:
    """Check one target account for matching posts. Returns number of hits."""
    # Resolve user
    results = await client.search_users(username, count=1)
    user = None
    for r in results:
        if r.get("username", "").lower() == username:
            user = r
            break
    if not user and results:
        user = results[0]
    if not user:
        logger.warning("snipe: @%s not found", username)
        return 0

    user_pk = str(user.get("pk", ""))
    if not user_pk:
        return 0

    # Fetch recent posts
    if pool.plateforme == "th":
        posts = await client.get_user_threads_all(user_pk, max_posts=pool.sample_size)
    else:
        return 0

    if not posts:
        logger.info("snipe: @%s — no posts", username)
        return 0

    # Compute average likes from sample (exclude pinned posts from avg)
    likes_values = [
        p.get("like_count", 0) or 0 for p in posts
        if not p.get("is_pinned") and not (p.get("text_post_app_info") or {}).get("is_pinned")
        and not p.get("should_show_pinned_badge")
    ]
    if not likes_values:
        likes_values = [p.get("like_count", 0) or 0 for p in posts]  # fallback if all pinned
    avg_likes = max(1, sum(likes_values) // len(likes_values))

    logger.info("snipe: @%s — %d posts, avg likes=%d", username, len(posts), avg_likes)

    # Check each post against rules
    hits = 0
    for post in posts:
        pk = str(post.get("pk", ""))
        if not pk or pk in seen_set:
            continue

        post_likes = post.get("like_count", 0) or 0
        tpai = post.get("text_post_app_info", {}) or {}
        replies = tpai.get("direct_reply_count", 0)

        # Skip replies (we want original posts only)
        if tpai.get("is_reply"):
            continue

        # Skip pinned posts (inflated stats, not organic performance)
        if post.get("is_pinned") or tpai.get("is_pinned") or post.get("should_show_pinned_badge"):
            continue

        # Rule 1: likes >= avg × threshold
        if post_likes < avg_likes * pool.likes_threshold:
            continue

        # Rule 2: replies/likes ratio
        ratio = replies / max(1, post_likes)
        if ratio < pool.replies_ratio_min:
            continue

        # Match! Create inspiration + snipe
        score = round(post_likes / max(1, avg_likes), 1)
        logger.info("snipe: HIT @%s pk=%s — ×%.1f avg, %.0f%% replies",
                     username, pk, score, ratio * 100)

        # Ensure source exists
        source = await _ensure_source(db, username, user, pool.plateforme)

        # Create or get inspiration
        inspiration = await _ensure_inspiration(db, source, post, pool.plateforme)

        # Check if snipe already exists for this inspiration (avoid duplicates)
        existing_snipe = (await db.execute(
            select(Snipe).where(
                Snipe.inspiration_id == inspiration.id,
                Snipe.pool_id == pool.id,
            ).limit(1)
        )).scalar_one_or_none()
        if existing_snipe:
            seen_set.add(pk)
            continue

        # Create snipe entry (validation queue)
        snipe = Snipe(
            pool_id=pool.id,
            inspiration_id=inspiration.id,
            score=score,
            avg_likes=avg_likes,
            replies_ratio=round(ratio, 3),
            priority="high" if score >= 5.0 else "medium" if score >= 3.0 else "low",
            status="pending",
        )
        db.add(snipe)

        # Mark as seen
        seen_set.add(pk)
        hits += 1

        # Send Telegram alert
        try:
            await _send_snipe_alert(pool, username, post, score, ratio, inspiration)
        except Exception as e:
            logger.warning("snipe: telegram alert failed: %s", str(e)[:80])

    if hits:
        await db.commit()

    return hits


async def _ensure_source(db, username: str, user: dict, plateforme: str) -> VeilleSource:
    """Get or create VeilleSource for this target."""
    q = select(VeilleSource).where(
        VeilleSource.handle == username,
        VeilleSource.plateforme == plateforme,
    )
    existing = (await db.execute(q)).scalar_one_or_none()
    if existing:
        return existing

    # Download pic to R2 for permanent storage
    pic_url = user.get("hd_profile_pic_url") or user.get("profile_pic_url", "")
    user_pk = str(user.get("pk", ""))
    if pic_url and user_pk:
        try:
            from app.services.veille import _download_thumb
            perm_pic = await _download_thumb(pic_url, f"pp_{plateforme}_{user_pk}.jpg")
            if perm_pic:
                pic_url = perm_pic
        except Exception:
            pass

    source = VeilleSource(
        handle=username,
        plateforme=plateforme,
        user_pk=user_pk,
        full_name=user.get("full_name", ""),
        profile_pic_url=pic_url,
        follower_count=user.get("follower_count", 0),
        is_verified=user.get("is_verified", False),
        last_checked=datetime.now(UTC),
        active=True,
    )
    db.add(source)
    await db.flush()
    return source


async def _ensure_inspiration(db, source: VeilleSource, post: dict, plateforme: str) -> Inspiration:
    """Get or create Inspiration for this post."""
    pk = str(post.get("pk", ""))
    q = select(Inspiration).where(Inspiration.media_pk == pk).limit(1)
    existing = (await db.execute(q)).scalar_one_or_none()
    if existing:
        # Update stats
        existing.likes = post.get("like_count", 0) or 0
        tpai = post.get("text_post_app_info", {}) or {}
        existing.comments = tpai.get("direct_reply_count", 0)
        existing.shares = tpai.get("repost_count", 0)
        return existing

    # Build new inspiration
    code = post.get("code", "")
    caption_obj = post.get("caption") or {}
    text = caption_obj.get("text", "") if isinstance(caption_obj, dict) else ""
    tpai = post.get("text_post_app_info", {}) or {}

    media_type = post.get("media_type", 0)
    thumb = ""
    candidates = post.get("image_versions2", {}).get("candidates", [])
    if candidates:
        thumb = candidates[0].get("url", "")

    vid_url = None
    if post.get("video_versions"):
        vid_url = post["video_versions"][0].get("url")

    carousel = None
    if post.get("carousel_media"):
        carousel = [
            c.get("image_versions2", {}).get("candidates", [{}])[0].get("url", "")
            for c in post["carousel_media"]
            if c.get("image_versions2", {}).get("candidates")
        ]

    if media_type == 8:
        mt = "carousel"
    elif media_type == 2 or vid_url:
        mt = "video"
    elif media_type == 1 and thumb:
        mt = "photo"
    else:
        mt = "text"

    if plateforme == "th":
        url = f"https://www.threads.net/t/{code}" if code else ""
    else:
        url = ""

    # Download media locally
    from app.services.veille import _save_media
    local_thumb, local_carousel, local_video = thumb, carousel, vid_url
    if thumb or carousel:
        local_thumb, local_carousel, local_video = await _save_media(
            pk, thumb, carousel, vid_url
        )

    engagement = (
        (post.get("like_count", 0) or 0)
        + tpai.get("direct_reply_count", 0)
        + tpai.get("repost_count", 0)
        + tpai.get("quote_count", 0)
    )

    insp = Inspiration(
        source_id=source.id, url=url, media_type=mt, caption=text,
        media_pk=pk, shortcode=code,
        views=tpai.get("quote_count", 0),
        likes=post.get("like_count", 0) or 0,
        comments=tpai.get("direct_reply_count", 0),
        shares=tpai.get("repost_count", 0),
        engagement=engagement,
        thumbnail_url=local_thumb, video_url=local_video,
        carousel_urls=local_carousel,
        taken_at=post.get("taken_at", 0),
        status="new",
    )
    db.add(insp)
    await db.flush()
    return insp


async def _send_snipe_alert(pool, username: str, post: dict, score: float, ratio: float, inspiration):
    """Send Telegram alert for a detected snipe."""
    from app.services.telegram import TG_API
    import httpx

    # Snipe bot (ElSnipeBot) is separate from the briefs bot (ScaleCrewBot)
    # Read SNIPE_BOT_TOKEN from .env (Pydantic ignores extras, systemd doesn't load .env)
    import os
    bot_token = os.environ.get("SNIPE_BOT_TOKEN", "")
    alert_chat_id = os.environ.get("SNIPE_CHAT_ID", "")
    if not bot_token:
        try:
            env_path = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), ".env")
            for line in open(env_path):
                line = line.strip()
                if line.startswith("SNIPE_BOT_TOKEN="):
                    bot_token = line.split("=", 1)[1]
                elif line.startswith("SNIPE_CHAT_ID="):
                    alert_chat_id = line.split("=", 1)[1]
        except Exception:
            pass
    if not bot_token or not alert_chat_id:
        logger.info("snipe: telegram alert skipped (no SNIPE_BOT_TOKEN or SNIPE_CHAT_ID)")
        return

    tpai = post.get("text_post_app_info", {}) or {}
    caption_obj = post.get("caption") or {}
    text = (caption_obj.get("text", "") if isinstance(caption_obj, dict) else "")[:200]
    likes = post.get("like_count", 0) or 0
    replies = tpai.get("direct_reply_count", 0)
    code = post.get("code", "")
    url = f"https://www.threads.net/t/{code}" if code else ""

    msg = (
        f"🎯 <b>Snipe détecté</b> — {pool.name}\n\n"
        f"@{username} · ×{score:.1f} vs moy.\n"
        f"❤️ {likes:,} likes · 💬 {replies:,} replies ({ratio*100:.0f}%)\n\n"
        f"{text}\n\n"
        f"🔗 {url}"
    )

    try:
        async with httpx.AsyncClient(timeout=10) as http:
            await http.post(
                f"{TG_API}/bot{bot_token}/sendMessage",
                json={
                    "chat_id": alert_chat_id,
                    "text": msg,
                    "parse_mode": "HTML",
                    "disable_web_page_preview": False,
                },
            )
    except Exception as e:
        logger.warning("snipe telegram: %s", str(e)[:80])


# ── Scheduler ───────────────────────────────────────────────────────────────

async def check_pools_due():
    """Check all active pools and run detection for those past their check_delay."""
    async with AsyncSessionLocal() as db:
        q = select(SnipePool).where(SnipePool.status == "active")
        result = await db.execute(q)
        pools = result.scalars().all()

    now = datetime.now(UTC)
    for pool in pools:
        # Skip if checked recently
        if pool.last_checked:
            hours_since = (now - pool.last_checked).total_seconds() / 3600
            if hours_since < pool.check_delay_hours:
                continue

        logger.info("snipe scheduler: pool '%s' is due (delay=%dh)", pool.name, pool.check_delay_hours)
        try:
            await run_pool_detection(str(pool.id))
        except Exception as e:
            logger.error("snipe scheduler: pool '%s' error: %s", pool.name, str(e)[:200])

        await asyncio.sleep(5)  # Space out pool runs


async def snipe_scheduler_loop():
    """Background loop: check pools every 30 minutes."""
    logger.info("snipe scheduler started")
    while True:
        try:
            await check_pools_due()
        except Exception as e:
            logger.error("snipe scheduler error: %s", str(e)[:200])

        await asyncio.sleep(30 * 60)  # Check every 30 min
