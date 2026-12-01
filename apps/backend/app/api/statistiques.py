import logging
from datetime import date
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db
from app.schemas.statistique import DailyStatBulkCreate, DailyStatOut, StatsOverview
from app.services import statistiques as service

logger = logging.getLogger("api.stats")
router = APIRouter()


@router.get("", response_model=list[DailyStatOut])
async def list_stats(
    compte_id: UUID | None = Query(None),
    date_from: date | None = Query(None),
    date_to: date | None = Query(None),
    db: AsyncSession = Depends(get_db),
):
    if compte_id:
        rows = await service.list_stats(db, compte_id, date_from=date_from, date_to=date_to)
    else:
        # Return stats for all accounts
        from sqlalchemy import select
        from app.models.statistique import DailyStat
        q = select(DailyStat).order_by(DailyStat.date)
        if date_from:
            q = q.where(DailyStat.date >= date_from)
        if date_to:
            q = q.where(DailyStat.date <= date_to)
        result = await db.execute(q)
        rows = result.scalars().all()
    return [DailyStatOut.from_model(r) for r in rows]


@router.get("/overview")
async def get_overview(
    compte_id: UUID | None = Query(None),
    db: AsyncSession = Depends(get_db),
):
    """Get stats overview. If no compte_id, aggregate from media_stats."""
    if compte_id:
        return await service.get_overview(db, compte_id)
    # Aggregate overview from media_stats (all accounts)
    from sqlalchemy import func as sqfunc
    from app.models.statistique import MediaStat, DailyStat
    from datetime import timedelta
    today = date.today()
    thirty_days_ago = today - timedelta(days=30)

    # Latest followers from daily_stats
    fq = select(sqfunc.sum(DailyStat.followers)).where(
        DailyStat.date == select(sqfunc.max(DailyStat.date)).scalar_subquery()
    )
    fr = await db.execute(fq)
    total_followers = fr.scalar() or 0

    # Totals from media_stats last 30 days
    mq = select(
        sqfunc.sum(MediaStat.reach),
        sqfunc.sum(MediaStat.likes + MediaStat.comments + MediaStat.saves + MediaStat.shares),
    ).where(MediaStat.date >= thirty_days_ago)
    mr = await db.execute(mq)
    row = mr.one()
    total_reach = row[0] or 0
    total_eng = row[1] or 0
    avg_er = round((total_eng / total_reach * 100) if total_reach else 0, 2)

    return {
        "total_followers": total_followers,
        "avg_engagement_rate": avg_er,
        "total_reach_30d": total_reach,
        "best_day": None,
    }


@router.post("/bulk", response_model=list[DailyStatOut], status_code=201)
async def bulk_create(data: DailyStatBulkCreate, db: AsyncSession = Depends(get_db)):
    rows = await service.bulk_create_stats(db, data.stats)
    return [DailyStatOut.from_model(r) for r in rows]


@router.post("/fetch")
async def fetch_stats(db: AsyncSession = Depends(get_db)):
    """Fetch account insights from IG private API for all accounts.

    Calls the IG private API for each account with a valid session,
    parses the insights, and upserts a DailyStat for today.
    """
    logger.info("stats fetch: starting")
    result = await service.fetch_account_insights(db)
    logger.info(
        "stats fetch: done — %d fetched, %d failed, %d skipped",
        result["fetched"], result["failed"], result["skipped"],
    )
    return result


@router.post("/fetch-media")
async def fetch_media_stats(
    compte_id: UUID = Query(...),
    db: AsyncSession = Depends(get_db),
):
    """Fetch per-media insights from IG private API for a specific account.

    Gets insights for all published posts with a platform_post_id,
    and stores them in the publication's stickers.media_stats field.
    """
    logger.info("media stats fetch: starting for %s", compte_id)
    result = await service.fetch_media_insights(db, compte_id)
    logger.info("media stats fetch: done — %s", result)
    return result


@router.post("/refresh-scraper")
async def refresh_scraper():
    """Manually trigger a scraper tick (refresh views, likes, comments, saves)."""
    from app.services.stats_scheduler import _scraper_tick
    logger.info("stats scraper: manual refresh triggered")
    await _scraper_tick()
    return {"status": "ok"}


@router.post("/refresh-insights")
async def refresh_insights():
    """Manually trigger an insights tick (refresh reach, impressions, profile_visits)."""
    from app.services.stats_scheduler import _insights_tick
    logger.info("stats insights: manual refresh triggered")
    await _insights_tick()
    return {"status": "ok"}


@router.get("/media")
async def list_media_stats(
    compte_id: UUID | None = Query(None),
    media_pk: str | None = Query(None),
    date_from: date | None = Query(None),
    date_to: date | None = Query(None),
    db: AsyncSession = Depends(get_db),
):
    """Get media_stats snapshots, optionally filtered by compte/media/date."""
    from sqlalchemy import select
    from app.models.statistique import MediaStat

    q = select(MediaStat).order_by(MediaStat.date.desc())
    if compte_id:
        q = q.where(MediaStat.compte_id == compte_id)
    if media_pk:
        q = q.where(MediaStat.media_pk == media_pk)
    if date_from:
        q = q.where(MediaStat.date >= date_from)
    if date_to:
        q = q.where(MediaStat.date <= date_to)
    q = q.limit(500)

    result = await db.execute(q)
    rows = result.scalars().all()
    return [
        {
            "id": str(r.id),
            "compte_id": str(r.compte_id),
            "media_pk": r.media_pk,
            "date": r.date.isoformat(),
            "views": r.views,
            "likes": r.likes,
            "comments": r.comments,
            "saves": r.saves,
            "reshares": r.reshares,
            "reach": r.reach,
            "impressions": r.impressions,
            "profile_visits": r.profile_visits,
            "follows": r.follows,
            "shares": r.shares,
            "integrity": r.integrity,
        }
        for r in rows
    ]
