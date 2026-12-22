"""Stats scheduler — two background loops:

1. Scraper loop (every 15 min): uses scraper accounts to fetch public stats
   (views, likes, comments, saves, reshares, followers) for all posting accounts.
2. Insights loop (every 24h): uses each account's own session to fetch
   private insights (reach, impressions, profile_visits, follows) via ads/graphql.

Both upsert into the media_stats table (one row per post per day).
"""

import asyncio
import logging
from datetime import date, datetime, timezone

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.db import AsyncSessionLocal
from app.models.compte import Compte
from app.models.statistique import MediaStat, DailyStat
from app.services.ig_api import IGApiClient

logger = logging.getLogger("stats_scheduler")

SCRAPER_INTERVAL = 15 * 60  # 15 minutes
INSIGHTS_INTERVAL = 24 * 60 * 60  # 24 hours
INSIGHTS_INITIAL_DELAY = 60  # 1 min after startup


async def _attach_proxy(client: IGApiClient, account_id: str, country: str = "FR"):
    """Attach Scrapigo proxy to an IGApiClient instance."""
    try:
        from app.services.scrapigo import get_scrapigo_client
        scrapigo = await get_scrapigo_client()
        if scrapigo:
            proxy = await scrapigo.get_proxy_for_account(
                account_id=account_id,
                country=country,
            )
            if proxy:
                client.proxy_url = proxy.url
                return True
        logger.warning("stats scheduler: Scrapigo non configuré, requêtes sans proxy")
    except Exception as e:
        logger.warning("stats scheduler: proxy error: %s", str(e)[:80])
    return False


# ---------------------------------------------------------------------------
#  Helpers
# ---------------------------------------------------------------------------

async def _upsert_media_stat(db, compte_id, media_pk: str, today: date, **kwargs):
    """Upsert a media_stats row: update only the provided columns."""
    stmt = pg_insert(MediaStat).values(
        compte_id=compte_id,
        media_pk=str(media_pk),
        date=today,
        **kwargs,
    )
    # On conflict, update only the columns we're passing
    update_cols = {k: v for k, v in kwargs.items() if v is not None}
    if update_cols:
        stmt = stmt.on_conflict_do_update(
            constraint="media_stats_compte_id_media_pk_date_key",
            set_=update_cols,
        )
    else:
        stmt = stmt.on_conflict_do_nothing()
    await db.execute(stmt)


async def _upsert_daily_stat(db, compte_id, today: date, **kwargs):
    """Upsert a daily_stats row for account-level metrics."""
    from app.services.statistiques import upsert_daily_stat
    await upsert_daily_stat(db, compte_id, today, kwargs)


# ---------------------------------------------------------------------------
#  Scraper loop — every 15 min
# ---------------------------------------------------------------------------

async def _scraper_tick():
    """One scraper tick: pick a scraper account, fetch feed stats for all posting accounts."""
    today = date.today()

    async with AsyncSessionLocal() as db:
        # Get all scraper accounts with valid sessions
        q_scrapers = select(Compte).where(
            Compte.is_scraper == True,
            Compte.plateforme == "ig",
            Compte.status.in_(["ok", "active"]),
        )
        rows = await db.execute(q_scrapers)
        scrapers = rows.scalars().all()

        if not scrapers:
            logger.warning("stats scraper: no scraper accounts available")
            return

        # Get all posting (non-scraper) IG accounts
        q_posting = select(Compte).where(
            Compte.is_scraper == False,
            Compte.plateforme == "ig",
            Compte.status.in_(["ok", "active"]),
        )
        rows = await db.execute(q_posting)
        posting_accounts = rows.scalars().all()

        if not posting_accounts:
            logger.info("stats scraper: no posting accounts to monitor")
            return

        # Round-robin: assign posting accounts to scrapers (with Scrapigo proxy)
        scraper_clients = []
        for s in scrapers:
            sd = s.session_data or {}
            if sd.get("authorization") or sd.get("sessionid"):
                client = IGApiClient._from_session(sd)
                env = s.env or {}
                await _attach_proxy(client, str(s.id), env.get("proxy_country", "FR"))
                scraper_clients.append((s, client))

        if not scraper_clients:
            logger.warning("stats scraper: no scraper with valid session")
            return

        total_updated = 0
        total_followers_updated = 0

        for i, compte in enumerate(posting_accounts):
            scraper, client = scraper_clients[i % len(scraper_clients)]
            ds_user_id = ""

            # Find ds_user_id from compte's session_data or profile_data
            sd = compte.session_data or {}
            ds_user_id = sd.get("ds_user_id", "")
            if not ds_user_id:
                pd = compte.profile_data or {}
                ds_user_id = str(pd.get("pk", ""))
            if not ds_user_id:
                logger.info("stats scraper: no ds_user_id for @%s, skipping", compte.handle)
                continue

            try:
                # ── Fetch user info (followers) ──
                try:
                    user_info = await client.get_user_info(ds_user_id)
                    if user_info:
                        await _upsert_daily_stat(
                            db, compte.id, today,
                            followers=user_info.get("follower_count", 0),
                        )
                        total_followers_updated += 1
                except Exception as e:
                    logger.warning("stats scraper: user_info error @%s: %s", compte.handle, str(e)[:80])

                # ── Fetch feed (views, likes, comments, saves, reshares) ──
                try:
                    all_items = []
                    max_id = None
                    # Paginate up to 3 pages (36 posts)
                    for page in range(3):
                        params = {"count": 12}
                        if max_id:
                            params["max_id"] = max_id
                        feed = await client._get(f"/api/v1/feed/user/{ds_user_id}/", params)
                        items = feed.get("items", [])
                        all_items.extend(items)
                        if not feed.get("more_available") or not items:
                            break
                        max_id = feed.get("next_max_id")
                        await asyncio.sleep(1)  # small delay between pages

                    for item in all_items:
                        pk = str(item.get("pk", ""))
                        if not pk:
                            continue
                        integrity = item.get("integrity_review_decision", "")
                        await _upsert_media_stat(
                            db, compte.id, pk, today,
                            views=item.get("play_count", 0) or 0,
                            likes=item.get("like_count", 0) or 0,
                            comments=item.get("comment_count", 0) or 0,
                            saves=item.get("save_count", 0) or 0,
                            reshares=item.get("reshare_count", 0) or 0,
                            integrity=integrity or None,
                        )
                        # Alert on content removal/restriction
                        if integrity in ("removed", "restricted", "violation"):
                            logger.warning(
                                "⚠️ INTEGRITY ALERT: @%s post %s → %s",
                                compte.handle, pk, integrity,
                            )
                        total_updated += 1

                    # ── Match feed posts → publications without platform_post_id ──
                    try:
                        from app.models.posting import Publication
                        # Get published pubs without platform_post_id for this account
                        unlinked_q = select(Publication).where(
                            Publication.compte_id == compte.id,
                            Publication.status == "published",
                            Publication.platform_post_id.is_(None),
                        ).order_by(Publication.scheduled_at.desc()).limit(50)
                        unlinked_r = await db.execute(unlinked_q)
                        unlinked = unlinked_r.scalars().all()

                        if unlinked:
                            matched = 0
                            # Already-linked pks to avoid double-matching
                            linked_q = select(Publication.platform_post_id).where(
                                Publication.compte_id == compte.id,
                                Publication.platform_post_id.isnot(None),
                            )
                            linked_r = await db.execute(linked_q)
                            linked_pks = {str(r) for r in linked_r.scalars().all()}

                            for item in all_items:
                                ig_pk = str(item.get("pk", ""))
                                ig_taken = item.get("taken_at", 0)
                                if not ig_pk or ig_pk in linked_pks:
                                    continue
                                # Find closest unlinked pub by time (within 30 min)
                                for pub in unlinked:
                                    if pub.platform_post_id:
                                        continue
                                    pub_ts = pub.scheduled_at.timestamp() if pub.scheduled_at else 0
                                    if abs(ig_taken - pub_ts) < 1800:  # 30 min window
                                        pub.platform_post_id = ig_pk
                                        linked_pks.add(ig_pk)
                                        matched += 1
                                        break
                            if matched:
                                await db.flush()  # ensure platform_post_id changes hit DB
                                logger.info("stats scraper: matched %d publications → IG posts for @%s", matched, compte.handle)
                    except Exception as e:
                        logger.warning("stats scraper: match error @%s: %s", compte.handle, str(e)[:80])

                except Exception as e:
                    logger.warning("stats scraper: feed error @%s: %s", compte.handle, str(e)[:80])

                # Small delay between accounts to spread load
                await asyncio.sleep(2)

            except Exception as e:
                logger.warning("stats scraper: @%s error: %s", compte.handle, str(e)[:100])

        await db.commit()
        logger.info(
            "stats scraper: done — %d media updated, %d followers updated, %d accounts",
            total_updated, total_followers_updated, len(posting_accounts),
        )


async def _scraper_loop():
    """Background loop running scraper tick every 15 minutes."""
    logger.info("stats scraper started (interval=%ds)", SCRAPER_INTERVAL)
    await asyncio.sleep(30)  # initial delay to let app start
    while True:
        try:
            await _scraper_tick()
        except Exception as e:
            logger.error("stats scraper tick error: %s", e, exc_info=True)
        await asyncio.sleep(SCRAPER_INTERVAL)


# ---------------------------------------------------------------------------
#  Insights loop — 1x/day
# ---------------------------------------------------------------------------

async def _insights_tick():
    """One insights tick: for each posting account, fetch private insights via ads/graphql."""
    today = date.today()

    async with AsyncSessionLocal() as db:
        # Get all posting IG accounts with valid sessions
        q = select(Compte).where(
            Compte.plateforme == "ig",
            Compte.status.in_(["ok", "active"]),
            Compte.is_scraper == False,
        )
        rows = await db.execute(q)
        comptes = rows.scalars().all()

        total_account = 0
        total_media = 0

        for compte in comptes:
            sd = compte.session_data or {}
            if not sd.get("authorization") and not sd.get("sessionid"):
                continue

            ds_user_id = sd.get("ds_user_id", "")
            if not ds_user_id:
                continue

            client = IGApiClient._from_session(sd)
            env = compte.env or {}
            await _attach_proxy(client, str(compte.id), env.get("proxy_country", "FR"))

            try:
                # ── Account-level insights ──
                account_data = await client.get_account_insights(ds_user_id)
                if account_data:
                    ai = account_data.get("account_insights_unit", {})
                    # IG returns rolling 7-day totals — divide by 7 for daily estimate
                    raw_pv = ai.get("profile_visits_metric_count", 0) or 0
                    raw_reach = ai.get("reach_metric_count", 0) or 0
                    raw_impr = ai.get("impressions_metric_count", 0) or 0
                    await _upsert_daily_stat(
                        db, compte.id, today,
                        profile_visits=round(raw_pv / 7),
                        reach=round(raw_reach / 7),
                        impressions=round(raw_impr / 7),
                    )
                    total_account += 1

                # ── Post grid insights (reach, impressions, profile_visits per post) ──
                posts = await client.get_post_grid_insights(ds_user_id)
                for post in posts:
                    pk = post.get("instagram_media_id")
                    if not pk:
                        continue

                    metrics = post.get("inline_insights_node", {}).get("metrics", {})
                    reach = metrics.get("reach_count", 0) or 0

                    impr = metrics.get("impressions", {})
                    impressions_val = impr.get("organic", {}).get("value", 0) if isinstance(impr, dict) else 0

                    follows_data = metrics.get("attributed_follows", {})
                    follows_val = follows_data.get("organic", {}).get("value", 0) if isinstance(follows_data, dict) else 0

                    pv = metrics.get("attributed_profile_visits", {})
                    pv_val = pv.get("organic", {}).get("value", 0) if isinstance(pv, dict) else 0

                    sc = metrics.get("share_count", {})
                    shares_val = sc.get("tray", {}).get("value", 0) if isinstance(sc, dict) else 0

                    await _upsert_media_stat(
                        db, compte.id, str(pk), today,
                        reach=reach,
                        impressions=impressions_val,
                        profile_visits=pv_val,
                        follows=follows_val,
                        shares=shares_val,
                    )
                    total_media += 1

                await asyncio.sleep(3)  # delay between accounts

            except Exception as e:
                logger.warning("stats insights: @%s error: %s", compte.handle, str(e)[:100])

        await db.commit()
        logger.info(
            "stats insights: done — %d accounts, %d media updated",
            total_account, total_media,
        )


async def _insights_loop():
    """Background loop running insights tick once per day."""
    logger.info("stats insights started (interval=%ds)", INSIGHTS_INTERVAL)
    # Run once shortly after startup, then every 24h
    await asyncio.sleep(INSIGHTS_INITIAL_DELAY)
    while True:
        try:
            await _insights_tick()
        except Exception as e:
            logger.error("stats insights tick error: %s", e, exc_info=True)
        await asyncio.sleep(INSIGHTS_INTERVAL)


# ---------------------------------------------------------------------------
#  Public API
# ---------------------------------------------------------------------------

CLEANUP_INTERVAL = 24 * 60 * 60  # 24 hours
MEDIA_RETENTION_DAYS = 30


async def _cleanup_old_media():
    """Delete media files for non-favorited inspirations older than MEDIA_RETENTION_DAYS."""
    import os
    from datetime import datetime, timedelta, timezone
    from app.models.veille import Inspiration, Favorite

    async with AsyncSessionLocal() as db:
        cutoff = datetime.now(timezone.utc) - timedelta(days=MEDIA_RETENTION_DAYS)

        # Get all favorited inspiration IDs
        fav_q = select(Favorite.inspiration_id)
        fav_r = await db.execute(fav_q)
        fav_ids = {r for r in fav_r.scalars().all() if r}

        # Get old non-favorited inspirations with local media
        old_q = (
            select(Inspiration)
            .where(
                Inspiration.saved_at < cutoff,
                Inspiration.id.notin_(fav_ids) if fav_ids else True,
            )
        )
        result = await db.execute(old_q)
        old_insps = result.scalars().all()

        deleted_files = 0
        media_base = os.path.join(os.path.dirname(os.path.dirname(__file__)), "media")

        for insp in old_insps:
            # Delete local thumbnail
            if insp.thumbnail_url and insp.thumbnail_url.startswith("/media/"):
                path = os.path.join(media_base, insp.thumbnail_url.replace("/media/", ""))
                if os.path.exists(path):
                    os.remove(path)
                    deleted_files += 1
                insp.thumbnail_url = None

            # Delete local carousel images
            if insp.carousel_urls:
                for curl in insp.carousel_urls:
                    if curl and curl.startswith("/media/"):
                        path = os.path.join(media_base, curl.replace("/media/", ""))
                        if os.path.exists(path):
                            os.remove(path)
                            deleted_files += 1
                insp.carousel_urls = None

            # Delete local video
            if insp.video_url and insp.video_url.startswith("/media/"):
                path = os.path.join(media_base, insp.video_url.replace("/media/", ""))
                if os.path.exists(path):
                    os.remove(path)
                    deleted_files += 1
                insp.video_url = None

        if deleted_files:
            await db.commit()
            logger.info("media cleanup: deleted %d files from %d old inspirations (kept %d favorited)",
                        deleted_files, len(old_insps), len(fav_ids))


async def _cleanup_loop():
    """Run media cleanup once a day."""
    await asyncio.sleep(300)  # 5 min after startup
    while True:
        try:
            await _cleanup_old_media()
        except Exception as e:
            logger.error("media cleanup error: %s", str(e)[:120])
        await asyncio.sleep(CLEANUP_INTERVAL)


def start_stats_scheduler():
    """Start both stats background loops + media cleanup."""
    asyncio.ensure_future(_scraper_loop())
    asyncio.ensure_future(_insights_loop())
    asyncio.ensure_future(_cleanup_loop())
    logger.info("stats scheduler started (scraper=%ds, insights=%ds, cleanup=%dd)",
                SCRAPER_INTERVAL, INSIGHTS_INTERVAL, MEDIA_RETENTION_DAYS)
