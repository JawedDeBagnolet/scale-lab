import logging
from datetime import date
from uuid import UUID

from fastapi import APIRouter, Depends, Query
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


@router.get("/overview", response_model=StatsOverview)
async def get_overview(
    compte_id: UUID = Query(...),
    db: AsyncSession = Depends(get_db),
):
    return await service.get_overview(db, compte_id)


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
