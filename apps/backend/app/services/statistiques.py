import logging
from collections.abc import Sequence
from datetime import date, timedelta
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.statistique import DailyStat
from app.schemas.statistique import DailyStatCreate, StatsOverview

logger = logging.getLogger("stats")


async def list_stats(
    db: AsyncSession,
    compte_id: UUID,
    date_from: date | None = None,
    date_to: date | None = None,
) -> Sequence[DailyStat]:
    q = select(DailyStat).where(DailyStat.compte_id == compte_id).order_by(DailyStat.date)
    if date_from:
        q = q.where(DailyStat.date >= date_from)
    if date_to:
        q = q.where(DailyStat.date <= date_to)
    result = await db.execute(q)
    return result.scalars().all()


async def get_overview(db: AsyncSession, compte_id: UUID) -> StatsOverview:
    today = date.today()
    thirty_days_ago = today - timedelta(days=30)

    # Latest followers count (most recent stat)
    latest_q = (
        select(DailyStat.followers)
        .where(DailyStat.compte_id == compte_id)
        .order_by(DailyStat.date.desc())
        .limit(1)
    )
    latest_result = await db.execute(latest_q)
    total_followers = latest_result.scalar() or 0

    # Average engagement rate over last 30 days
    avg_q = (
        select(
            func.avg(
                func.case(
                    (DailyStat.followers > 0, DailyStat.engagements * 100.0 / DailyStat.followers),
                    else_=0.0,
                )
            )
        )
        .where(DailyStat.compte_id == compte_id)
        .where(DailyStat.date >= thirty_days_ago)
    )
    avg_result = await db.execute(avg_q)
    avg_engagement_rate = round(float(avg_result.scalar() or 0), 2)

    # Total reach last 30 days
    reach_q = (
        select(func.coalesce(func.sum(DailyStat.reach), 0))
        .where(DailyStat.compte_id == compte_id)
        .where(DailyStat.date >= thirty_days_ago)
    )
    reach_result = await db.execute(reach_q)
    total_reach_30d = int(reach_result.scalar() or 0)

    # Best day (highest engagements in last 30 days)
    best_q = (
        select(DailyStat.date)
        .where(DailyStat.compte_id == compte_id)
        .where(DailyStat.date >= thirty_days_ago)
        .order_by(DailyStat.engagements.desc())
        .limit(1)
    )
    best_result = await db.execute(best_q)
    best_day = best_result.scalar()

    return StatsOverview(
        total_followers=total_followers,
        avg_engagement_rate=avg_engagement_rate,
        total_reach_30d=total_reach_30d,
        best_day=best_day,
    )


async def create_stat(db: AsyncSession, data: DailyStatCreate) -> DailyStat:
    stat = DailyStat(**data.model_dump())
    db.add(stat)
    await db.commit()
    await db.refresh(stat)
    return stat


async def bulk_create_stats(db: AsyncSession, stats_list: list[DailyStatCreate]) -> list[DailyStat]:
    objs = [DailyStat(**s.model_dump()) for s in stats_list]
    db.add_all(objs)
    await db.commit()
    for o in objs:
        await db.refresh(o)
    return objs


async def delete_stats(
    db: AsyncSession,
    compte_id: UUID,
    date_from: date | None = None,
    date_to: date | None = None,
) -> int:
    """Delete stats for a compte in a date range (for reimport). Returns count deleted."""
    q = delete(DailyStat).where(DailyStat.compte_id == compte_id)
    if date_from:
        q = q.where(DailyStat.date >= date_from)
    if date_to:
        q = q.where(DailyStat.date <= date_to)
    result = await db.execute(q)
    await db.commit()
    return result.rowcount


# ---------------------------------------------------------------------------
#  IG Insights fetch & parse
# ---------------------------------------------------------------------------

def _parse_account_insights(raw: dict) -> dict:
    """Parse IG private API account_organic_insights response into flat dict.

    The response format varies but typically contains:
    - instant_metrics: [{metric_name, value}] — current follower count etc.
    - summary: [{metric_name, total_value, ...}] — period totals
    - aymt_instagram_account_insights_graph: graph data
    """
    out = {}

    # Log raw keys for debugging
    logger.info("insights raw keys: %s", list(raw.keys())[:20])

    # instant_metrics — current snapshot values
    for m in raw.get("instant_metrics", []):
        name = m.get("metric_name", "")
        val = m.get("value", 0)
        if name == "follower_count":
            out["followers"] = val
        elif name == "follower_count_delta":
            out["gained"] = max(0, val)
            out["lost"] = max(0, -val) if val < 0 else 0

    # summary — aggregated period values
    for s in raw.get("summary", []):
        name = s.get("metric_name", "")
        val = s.get("total_value", s.get("value", 0))
        if name == "reach":
            out["reach"] = val
        elif name == "impressions":
            out["impressions"] = val
        elif name == "accounts_engaged":
            out["engagements"] = val
        elif name == "profile_views":
            out["profile_visits"] = val
        elif name == "website_clicks" or name == "bio_link_clicks":
            out["bio_clicks"] = val
        elif name == "total_interactions":
            if "engagements" not in out:
                out["engagements"] = val

    # aymt graph data — sometimes contains breakdown
    graph = raw.get("aymt_instagram_account_insights_graph", {})
    if isinstance(graph, dict):
        nodes = graph.get("nodes", [])
        for node in nodes:
            name = node.get("name", "")
            val = node.get("value", 0)
            if name == "follower_count" and "followers" not in out:
                out["followers"] = val

    # data_points — daily breakdown (some API versions)
    for key in ("data_points", "data"):
        if key in raw and isinstance(raw[key], list):
            for dp in raw[key]:
                name = dp.get("name", dp.get("metric_name", ""))
                val = dp.get("value", dp.get("total_value", 0))
                if name == "follower_count" and "followers" not in out:
                    out["followers"] = val
                elif name == "reach" and "reach" not in out:
                    out["reach"] = val
                elif name == "impressions" and "impressions" not in out:
                    out["impressions"] = val

    return out


def _parse_media_insights(raw: dict) -> dict:
    """Parse IG private API media_organic_insights response into flat dict."""
    out = {}

    logger.info("media insights raw keys: %s", list(raw.keys())[:20])

    # inline_insights_node (common format)
    inline = raw.get("inline_insights_node", {})
    if isinstance(inline, dict):
        metrics = inline.get("metrics", {})
        if isinstance(metrics, dict):
            # Impression data
            imp = metrics.get("impression_count", metrics.get("impressions", {}))
            if isinstance(imp, dict):
                out["impressions"] = imp.get("value", imp.get("count", 0))
            elif isinstance(imp, (int, float)):
                out["impressions"] = int(imp)

            reach = metrics.get("reach_count", metrics.get("reach", {}))
            if isinstance(reach, dict):
                out["reach"] = reach.get("value", reach.get("count", 0))
            elif isinstance(reach, (int, float)):
                out["reach"] = int(reach)

            # Engagement breakdown
            owner = metrics.get("owner_account_actions_count", {})
            if isinstance(owner, dict):
                out["profile_actions"] = owner.get("value", 0)

            share = metrics.get("share_count", {})
            if isinstance(share, dict):
                out["shares"] = share.get("value", share.get("count", 0))
            elif isinstance(share, (int, float)):
                out["shares"] = int(share)

            save = metrics.get("save_count", {})
            if isinstance(save, dict):
                out["saves"] = save.get("value", save.get("count", 0))
            elif isinstance(save, (int, float)):
                out["saves"] = int(save)

        # Top-level counts
        out.setdefault("impressions", inline.get("metrics", {}).get("impression_count", 0) if isinstance(inline.get("metrics"), dict) else 0)

    # Flat format (some API versions)
    for m in raw.get("organic_metrics", raw.get("metrics", [])):
        if isinstance(m, dict):
            name = m.get("metric_name", m.get("name", ""))
            val = m.get("total_value", m.get("value", 0))
            if name in ("impressions", "impression_count"):
                out["impressions"] = val
            elif name in ("reach", "reach_count"):
                out["reach"] = val
            elif name in ("engagement", "total_interactions"):
                out["engagement"] = val
            elif name in ("saves", "save_count"):
                out["saves"] = val
            elif name in ("shares", "share_count"):
                out["shares"] = val

    # Like/comment counts often in top-level
    out["likes"] = raw.get("like_count", raw.get("likes", 0))
    out["comments"] = raw.get("comment_count", raw.get("comments", 0))
    out["views"] = raw.get("play_count", raw.get("video_view_count", raw.get("views", 0)))

    return out


async def upsert_daily_stat(db: AsyncSession, compte_id: UUID, stat_date: date, data: dict) -> DailyStat:
    """Create or update a DailyStat for a given compte and date."""
    q = select(DailyStat).where(
        DailyStat.compte_id == compte_id,
        DailyStat.date == stat_date,
    )
    result = await db.execute(q)
    stat = result.scalar_one_or_none()

    if stat:
        # Update existing
        for key in ("followers", "gained", "lost", "reach", "impressions",
                     "engagements", "profile_visits", "bio_clicks", "story_views",
                     "posts_published", "stories_published"):
            if key in data and data[key]:
                setattr(stat, key, data[key])
    else:
        # Create new
        stat = DailyStat(
            compte_id=compte_id,
            date=stat_date,
            followers=data.get("followers", 0),
            gained=data.get("gained", 0),
            lost=data.get("lost", 0),
            reach=data.get("reach", 0),
            impressions=data.get("impressions", 0),
            engagements=data.get("engagements", 0),
            profile_visits=data.get("profile_visits", 0),
            bio_clicks=data.get("bio_clicks", 0),
            story_views=data.get("story_views", 0),
            posts_published=data.get("posts_published", 0),
            stories_published=data.get("stories_published", 0),
        )
        db.add(stat)

    return stat


async def fetch_account_insights(db: AsyncSession) -> dict:
    """Fetch insights from IG API for all accounts with valid sessions.

    Returns: {fetched: int, failed: int, skipped: int, errors: [str]}
    """
    from app.models.compte import Compte
    from app.services.ig_api import IGApiClient

    today = date.today()
    result = {"fetched": 0, "failed": 0, "skipped": 0, "errors": [], "accounts": []}

    # Get all IG accounts
    q = select(Compte).where(
        Compte.plateforme == "ig",
        Compte.status.in_(["ok", "active"]),
    )
    rows = await db.execute(q)
    comptes = rows.scalars().all()

    for compte in comptes:
        # Try to get a client from session_data (where ScaleTweak stores extracted sessions)
        try:
            sd = compte.session_data or {}
            if not sd.get("authorization") and not sd.get("sessionid"):
                logger.info("stats fetch: no session for @%s", compte.handle)
                result["skipped"] += 1
                continue

            client = IGApiClient._from_session(sd)
            ds_user_id = sd.get("ds_user_id", "")
            if not ds_user_id:
                logger.info("stats fetch: no ds_user_id for @%s", compte.handle)
                result["skipped"] += 1
                continue

            # Fetch insights
            raw = await client.get_account_insights(ds_user_id)
            if not raw:
                logger.info("stats fetch: no insights for @%s (personal account?)", compte.handle)
                result["skipped"] += 1
                continue

            # Also get user info for follower count (more reliable)
            user_info = await client.get_user_info(ds_user_id)
            user_data = (user_info or {}).get("user", {})

            # Parse insights
            parsed = _parse_account_insights(raw)

            # Overlay user_info follower count (more reliable than insights)
            if user_data.get("follower_count"):
                parsed["followers"] = user_data["follower_count"]
            if user_data.get("media_count"):
                parsed.setdefault("posts_published", 0)

            # Count today's publications from DB
            from app.models.posting import Publication
            pub_q = select(func.count()).where(
                Publication.compte_id == compte.id,
                Publication.status == "published",
                Publication.scheduled_at >= today.isoformat(),
            )
            pub_result = await db.execute(pub_q)
            parsed["posts_published"] = pub_result.scalar() or 0

            # Upsert
            stat = await upsert_daily_stat(db, compte.id, today, parsed)
            await db.commit()

            logger.info(
                "stats fetch: @%s → followers=%d reach=%d impr=%d eng=%d",
                compte.handle,
                parsed.get("followers", 0),
                parsed.get("reach", 0),
                parsed.get("impressions", 0),
                parsed.get("engagements", 0),
            )
            result["fetched"] += 1
            result["accounts"].append({
                "handle": compte.handle,
                "followers": parsed.get("followers", 0),
                "reach": parsed.get("reach", 0),
                "impressions": parsed.get("impressions", 0),
            })

        except Exception as e:
            logger.warning("stats fetch: @%s error: %s", compte.handle, str(e)[:120])
            result["failed"] += 1
            result["errors"].append(f"@{compte.handle}: {str(e)[:100]}")

    return result


async def fetch_media_insights(db: AsyncSession, compte_id: UUID) -> dict:
    """Fetch insights for all published posts of a compte.

    Returns: {fetched: int, failed: int, skipped: int}
    """
    from app.models.compte import Compte
    from app.models.posting import Publication
    from app.services.ig_api import IGApiClient

    result = {"fetched": 0, "failed": 0, "skipped": 0}

    compte = await db.get(Compte, compte_id)
    if not compte:
        return {**result, "error": "compte not found"}

    sd = compte.session_data or {}
    if not sd.get("authorization") and not sd.get("sessionid"):
        return {**result, "error": "no valid session"}
    client = IGApiClient._from_session(sd)

    # Get all published posts with platform_post_id
    q = select(Publication).where(
        Publication.compte_id == compte_id,
        Publication.status == "published",
        Publication.platform_post_id.isnot(None),
    ).order_by(Publication.scheduled_at.desc()).limit(50)

    rows = await db.execute(q)
    pubs = rows.scalars().all()

    for pub in pubs:
        try:
            raw = await client.get_media_insights(pub.platform_post_id)
            if not raw:
                result["skipped"] += 1
                continue

            parsed = _parse_media_insights(raw)

            # Also get media info for like/comment/view counts
            try:
                media_info = await client._get(f"/api/v1/media/{pub.platform_post_id}/info/")
                items = media_info.get("items", [])
                if items:
                    item = items[0]
                    parsed["likes"] = item.get("like_count", parsed.get("likes", 0))
                    parsed["comments"] = item.get("comment_count", parsed.get("comments", 0))
                    parsed["views"] = item.get("play_count", item.get("video_view_count", parsed.get("views", 0)))
                    parsed["shares"] = item.get("reshare_count", parsed.get("shares", 0))
            except Exception:
                pass

            # Store in publication stickers as media_stats
            if not pub.stickers:
                pub.stickers = {}
            pub.stickers["media_stats"] = parsed
            pub.stickers["media_stats_at"] = date.today().isoformat()
            from sqlalchemy.orm.attributes import flag_modified
            flag_modified(pub, "stickers")

            result["fetched"] += 1
            logger.info(
                "media stats: @%s pub %s → impr=%d reach=%d likes=%d views=%d",
                compte.handle, str(pub.id)[:8],
                parsed.get("impressions", 0), parsed.get("reach", 0),
                parsed.get("likes", 0), parsed.get("views", 0),
            )

        except Exception as e:
            logger.warning("media stats: pub %s error: %s", pub.id, str(e)[:100])
            result["failed"] += 1

    await db.commit()
    return result
