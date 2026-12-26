"""Veille auto-scan scheduler — runs daily, checks config and triggers scans."""
import asyncio
import logging
from datetime import datetime, timezone

from sqlalchemy import select

from app.db import AsyncSessionLocal
from app.models.settings import WorkspaceSettings
from app.models.veille import VeilleSource

logger = logging.getLogger("veille.scheduler")


async def _get_auto_config() -> dict:
    """Read veille_auto config from workspace settings."""
    async with AsyncSessionLocal() as db:
        ws = await db.get(WorkspaceSettings, 1)
        return (ws.veille_auto if ws and ws.veille_auto else {})


async def _get_qualified_handles(plat: str) -> list[str]:
    """Get handles of all qualified model accounts for a platform."""
    async with AsyncSessionLocal() as db:
        q = (
            select(VeilleSource.handle)
            .where(
                VeilleSource.plateforme == plat,
                VeilleSource.qualification_status == "qualified",
                VeilleSource.is_model == True,
                VeilleSource.active == True,
            )
        )
        result = await db.execute(q)
        return [h for h in result.scalars().all() if h]


async def _run_refresh(plat: str, period: int):
    """Refresh scan: re-scan all qualified accounts for new publications."""
    handles = await _get_qualified_handles(plat)
    if not handles:
        logger.info("auto refresh %s: no qualified accounts, skipping", plat)
        return

    logger.info("auto refresh %s: scanning %d qualified accounts (period=%dd)", plat, len(handles), period)

    if plat == "th":
        from app.services.veille import run_scan_th_background, get_scan_status_th
        await run_scan_th_background(
            seeds=handles, period=period, per_source=20,
            explorer_following=0, expansion=0,
        )
        result = get_scan_status_th() or {}
    else:
        from app.services.veille import run_scan_background, get_scan_status
        await run_scan_background(
            seeds=handles, period=period, per_source=12,
            explorer_following=0, expansion=0,
        )
        result = get_scan_status() or {}

    logger.info(
        "auto refresh %s done: %d posts found, %d new, %d errors",
        plat, result.get("posts_found", 0), result.get("posts_new", 0), len(result.get("errors", [])),
    )

    # Log the event
    async with AsyncSessionLocal() as db:
        from app.models.log import Event
        try:
            db.add(Event(
                module="veille",
                event_type="veille.scan",
                level="info",
                message=f"Auto refresh {plat}: {result.get('posts_found', 0)} posts, {result.get('posts_new', 0)} new",
                meta={
                    "kind": "refresh",
                    "plat": plat,
                    "seeds": [],
                    "waves": 0,
                    "analysed": len(handles),
                    "qualified": result.get("sources_updated", 0),
                    "posts": result.get("posts_found", 0),
                    "dur": "-",
                },
            ))
            await db.commit()
        except Exception as e:
            logger.warning("veille scheduler: failed to log refresh event: %s", str(e)[:100])


async def _run_discover(plat: str, period: int):
    """Discovery scan: explore following of qualified accounts to find new models."""
    handles = await _get_qualified_handles(plat)
    if not handles:
        logger.info("auto discover %s: no qualified accounts, skipping", plat)
        return

    # Use a subset as seeds (max 10 to avoid overloading proxy)
    seeds = handles[:10]
    logger.info("auto discover %s: exploring following of %d accounts (period=%dd)", plat, len(seeds), period)

    if plat == "th":
        from app.services.veille import run_scan_th_background, get_scan_status_th
        await run_scan_th_background(
            seeds=seeds,
            period=period,
            per_source=20,
            explorer_following=20,
            expansion=1,
            sources_per_wave=10,
        )
        result = get_scan_status_th() or {}
    else:
        from app.services.veille import run_scan_background, get_scan_status
        await run_scan_background(
            seeds=seeds, period=period, per_source=12,
            explorer_following=20, expansion=1,
            sources_per_wave=10, comptes_per_source=5,
        )
        result = get_scan_status() or {}

    logger.info(
        "auto discover %s done: %d sources created, %d posts new, %d waves",
        plat, result.get("sources_created", 0), result.get("posts_new", 0), result.get("wave", 0),
    )

    # Qualify newly discovered accounts
    from app.services.qualify import qualify_pending

    async with AsyncSessionLocal() as db:
        qualified = await qualify_pending(db, limit=20)
        logger.info("auto discover %s: qualified %d pending accounts", plat, len(qualified))

    # Log the event
    async with AsyncSessionLocal() as db:
        from app.models.log import Event
        try:
            db.add(Event(
                module="veille",
                event_type="veille.scan",
                level="info",
                message=f"Auto discover {plat}: {result.get('sources_created', 0)} new sources, {result.get('posts_new', 0)} new posts",
                meta={
                    "kind": "discover",
                    "plat": plat,
                    "seeds": seeds,
                    "waves": result.get("waves_completed", 0),
                    "analysed": len(seeds),
                    "qualified": result.get("sources_created", 0),
                    "posts": result.get("posts_found", 0),
                    "dur": "-",
                },
            ))
            await db.commit()
        except Exception as e:
            logger.warning("veille scheduler: failed to log discover event: %s", str(e)[:100])


async def _run_qualify(plat: str, period: int, batch_size: int = 25):
    """Qualify pending sources and scan newly qualified models for their posts."""
    from app.services.qualify import qualify_pending

    # 1. Qualify pending accounts for this platform
    async with AsyncSessionLocal() as db:
        q = (
            select(VeilleSource)
            .where(
                VeilleSource.plateforme == plat,
                VeilleSource.active == True,
                (VeilleSource.qualification_status == "pending")
                | (VeilleSource.qualification_status.is_(None)),
            )
            .order_by(VeilleSource.created_at.asc())
            .limit(batch_size)
        )
        result = await db.execute(q)
        pending = result.scalars().all()

    if not pending:
        logger.info("auto qualify %s: no pending accounts, skipping", plat)
        return

    logger.info("auto qualify %s: qualifying %d pending accounts", plat, len(pending))

    # Qualify with 1s pause between each (LLM calls, not IG API — but be nice)
    qualified_handles = []
    async with AsyncSessionLocal() as db:
        from app.services.qualify import qualify_account
        for i, source in enumerate(pending):
            try:
                r = await qualify_account(db, source.id)
                if r.get("is_model"):
                    qualified_handles.append(source.handle)
            except Exception as e:
                logger.warning("auto qualify %s: @%s failed: %s", plat, source.handle, str(e)[:80])
            if i < len(pending) - 1:
                await asyncio.sleep(1)

    logger.info("auto qualify %s: %d qualified as models out of %d", plat, len(qualified_handles), len(pending))

    # 2. Scan newly qualified models to fetch their posts
    # The scan itself uses the scraper pool (round-robin across all scrapers)
    # so the load is distributed — but we keep per_source low to avoid rate limits
    if qualified_handles:
        logger.info("auto qualify %s: scanning %d new models for posts", plat, len(qualified_handles))
        if plat == "th":
            from app.services.veille import run_scan_th_background
            await run_scan_th_background(
                seeds=qualified_handles,
                period=period,
                per_source=15,
                explorer_following=0,
                expansion=0,
            )
        else:
            from app.services.veille import run_scan_background
            await run_scan_background(
                seeds=qualified_handles, period=period, per_source=12,
                explorer_following=0, expansion=0,
            )

    # Log
    async with AsyncSessionLocal() as db:
        try:
            from app.models.log import Event
            db.add(Event(
                module="veille",
                event_type="veille.scan",
                level="info",
                message=f"Auto qualify {plat}: {len(pending)} checked, {len(qualified_handles)} models scanned",
                meta={
                    "kind": "qualify",
                    "plat": plat,
                    "checked": len(pending),
                    "qualified": len(qualified_handles),
                    "handles": qualified_handles[:10],
                },
            ))
            await db.commit()
        except Exception:
            pass


async def _run_targets_health_check():
    """Remove targets inactive for longer than the configured threshold."""
    config = await _get_auto_config()
    if not config.get("targets_auto_remove"):
        return

    threshold = config.get("targets_threshold", 30)
    now = datetime.now(timezone.utc)

    async with AsyncSessionLocal() as db:
        from app.models.target import Target

        # Get all targets
        q = select(Target).where(Target.status == "ok")
        result = await db.execute(q)
        targets = result.scalars().all()

        # Get all veille sources indexed by handle+plat
        q2 = select(VeilleSource).where(VeilleSource.active == True)
        result2 = await db.execute(q2)
        sources = result2.scalars().all()
        src_map = {}
        for s in sources:
            src_map[f"{s.handle}|{s.plateforme}"] = s

        removed = []
        for t in targets:
            vs = src_map.get(f"{t.handle}|{t.plateforme}")
            if not vs:
                continue  # Not tracked by veille — skip (unknown)
            last_seen = vs.last_checked
            if not last_seen:
                continue
            days_since = (now - last_seen).days
            if days_since > threshold:
                removed.append(t.handle)
                await db.delete(t)

        if removed:
            await db.commit()
            logger.info(
                "targets health check: removed %d inactive (>%dd): %s",
                len(removed), threshold, ", ".join(removed[:10]),
            )

            # Log event
            try:
                from app.models.log import Event
                db.add(Event(
                    module="targets",
                    event_type="targets.health_check",
                    level="info",
                    message=f"Auto-removed {len(removed)} inactive targets (>{threshold}d)",
                    meta={"removed": removed[:20], "threshold": threshold},
                ))
                await db.commit()
            except Exception:
                pass
        else:
            logger.info("targets health check: all targets active (threshold=%dd)", threshold)


async def check_and_run():
    """Check today's day of week against config and run appropriate scans."""
    now = datetime.now(timezone.utc)
    # 0=Monday, 6=Sunday (Python weekday)
    today = now.weekday()

    config = await _get_auto_config()
    if not config:
        return

    for plat in ("ig", "th", "x"):
        plat_cfg = config.get(plat)
        if not plat_cfg or not plat_cfg.get("on"):
            continue

        period = plat_cfg.get("period", 7)
        refresh_days = plat_cfg.get("refresh", [])
        discover_days = plat_cfg.get("discover", [])
        qualify_days = plat_cfg.get("qualify", [])

        if today in refresh_days:
            logger.info("auto: today is refresh day for %s (day %d)", plat, today)
            try:
                await _run_refresh(plat, period)
            except Exception as e:
                logger.error("auto refresh %s failed: %s", plat, str(e)[:200])

        if today in discover_days:
            logger.info("auto: today is discover day for %s (day %d)", plat, today)
            try:
                await _run_discover(plat, period)
            except Exception as e:
                logger.error("auto discover %s failed: %s", plat, str(e)[:200])

        if today in qualify_days:
            qualify_batch = plat_cfg.get("qualify_batch", 25)
            logger.info("auto: today is qualify day for %s (day %d, batch=%d)", plat, today, qualify_batch)
            try:
                await _run_qualify(plat, period, batch_size=qualify_batch)
            except Exception as e:
                logger.error("auto qualify %s failed: %s", plat, str(e)[:200])

    # After all scans, run targets health check
    try:
        await _run_targets_health_check()
    except Exception as e:
        logger.error("targets health check failed: %s", str(e)[:200])


async def scheduler_loop():
    """Background task: check once per day at 4am UTC.

    On startup, if it's past 4am and no scan ran today, run immediately.
    Then sleep until tomorrow 4am.
    """
    logger.info("veille scheduler started")

    # Check if we missed today's run (e.g. after a restart past 4am)
    try:
        now = datetime.now(timezone.utc)
        if now.hour >= 4:
            # Check if any scan ran today
            async with AsyncSessionLocal() as db:
                from app.models.log import Event
                today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
                q = select(Event).where(
                    Event.module == "veille",
                    Event.event_type == "veille.scan",
                    Event.timestamp >= today_start,
                    Event.meta["kind"].astext.in_(["refresh", "discover", "qualify"]),
                ).limit(1)
                result = await db.execute(q)
                ran_today = result.scalar_one_or_none()

            if not ran_today:
                logger.info("veille scheduler: missed today's run, executing now")
                await check_and_run()
            else:
                logger.info("veille scheduler: today's run already done, skipping")
    except Exception as e:
        logger.error("veille scheduler startup check: %s", str(e)[:200])

    while True:
        now = datetime.now(timezone.utc)
        # Next run at 4:00 UTC
        target_hour = 4
        if now.hour >= target_hour:
            # Already past 4am today, schedule for tomorrow
            wait_hours = 24 - now.hour + target_hour
        else:
            wait_hours = target_hour - now.hour
        wait_seconds = wait_hours * 3600 - now.minute * 60 - now.second

        logger.info("veille scheduler: next check in %.1f hours", wait_seconds / 3600)
        await asyncio.sleep(wait_seconds)

        try:
            await check_and_run()
        except Exception as e:
            logger.error("veille scheduler error: %s", str(e)[:200])
