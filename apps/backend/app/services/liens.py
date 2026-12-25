from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import case, cast, Date, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.lien import ClickEvent, Domain, TrackedLink
from app.schemas.lien import (
    ClickEventCreate,
    DayStats,
    DomainCreate,
    LinkAnalytics,
    LinkStats,
    TrackedLinkCreate,
)


# --- Links --------------------------------------------------------------------


async def list_links(
    db: AsyncSession,
    *,
    domain_id: UUID | None = None,
    plateforme: str | None = None,
    active: bool | None = None,
) -> Sequence[TrackedLink]:
    q = select(TrackedLink).order_by(TrackedLink.created_at.desc())
    if domain_id is not None:
        q = q.where(TrackedLink.domain_id == domain_id)
    if plateforme:
        q = q.where(TrackedLink.plateforme == plateforme)
    if active is not None:
        q = q.where(TrackedLink.active == active)
    result = await db.execute(q)
    return result.scalars().all()


async def get_link(db: AsyncSession, link_id: UUID) -> TrackedLink | None:
    return await db.get(TrackedLink, link_id)


async def create_link(db: AsyncSession, data: TrackedLinkCreate) -> TrackedLink:
    link = TrackedLink(**data.model_dump())
    db.add(link)
    await db.commit()
    await db.refresh(link)
    return link


async def update_link(db: AsyncSession, link: TrackedLink, data: dict) -> TrackedLink:
    for k, v in data.items():
        setattr(link, k, v)
    await db.commit()
    await db.refresh(link)
    return link


async def delete_link(db: AsyncSession, link: TrackedLink) -> None:
    await db.delete(link)
    await db.commit()


async def get_link_stats(db: AsyncSession, link_id: UUID) -> LinkStats:
    now = datetime.now(UTC)
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    seven_days_ago = now - timedelta(days=7)

    total_q = select(func.count()).select_from(ClickEvent).where(
        ClickEvent.link_id == link_id
    )
    week_q = total_q.where(ClickEvent.clicked_at >= seven_days_ago)
    today_q = total_q.where(ClickEvent.clicked_at >= today_start)
    countries_q = (
        select(func.count(func.distinct(ClickEvent.country)))
        .select_from(ClickEvent)
        .where(ClickEvent.link_id == link_id)
    )

    total = (await db.execute(total_q)).scalar() or 0
    week = (await db.execute(week_q)).scalar() or 0
    today = (await db.execute(today_q)).scalar() or 0
    countries = (await db.execute(countries_q)).scalar() or 0

    return LinkStats(
        clicks_total=total,
        clicks_7d=week,
        clicks_today=today,
        unique_countries=countries,
    )


# --- Domains ------------------------------------------------------------------


async def get_domain(db: AsyncSession, domain_id: UUID) -> Domain | None:
    return await db.get(Domain, domain_id)


async def list_domains(db: AsyncSession) -> Sequence[Domain]:
    q = select(Domain).order_by(Domain.host)
    result = await db.execute(q)
    return result.scalars().all()


async def create_domain(db: AsyncSession, data: DomainCreate) -> Domain:
    domain = Domain(**data.model_dump())
    db.add(domain)
    await db.commit()
    await db.refresh(domain)
    return domain


async def update_domain(db: AsyncSession, domain: Domain, data: dict) -> Domain:
    for k, v in data.items():
        setattr(domain, k, v)
    await db.commit()
    await db.refresh(domain)
    return domain


async def delete_domain(db: AsyncSession, domain: Domain) -> None:
    await db.delete(domain)
    await db.commit()


# --- Clicks -------------------------------------------------------------------


async def record_click(
    db: AsyncSession, link_id: UUID, data: ClickEventCreate
) -> ClickEvent:
    click = ClickEvent(link_id=link_id, **data.model_dump(exclude={"link_id"}))
    db.add(click)
    await db.commit()
    await db.refresh(click)
    return click


async def record_click_event(db: AsyncSession, data: ClickEventCreate) -> ClickEvent:
    """Record a click event from the worker (string link_id, no FK check)."""
    click = ClickEvent(**data.model_dump())
    db.add(click)
    await db.commit()
    await db.refresh(click)
    return click


async def get_link_analytics(
    db: AsyncSession, link_id: str, days: int = 30
) -> LinkAnalytics:
    """Aggregate click analytics for a link over N days."""
    cutoff = datetime.now(UTC) - timedelta(days=days)
    base = select(ClickEvent).where(
        ClickEvent.link_id == link_id,
        ClickEvent.clicked_at >= cutoff,
    )

    # Base filters
    pv_filter = [ClickEvent.link_id == link_id, ClickEvent.clicked_at >= cutoff, ClickEvent.button_idx.is_(None)]
    all_filter = [ClickEvent.link_id == link_id, ClickEvent.clicked_at >= cutoff]

    # Totals (page views only for clicks/unique/bots, CTA = button clicks)
    totals_q = select(
        func.count().filter(ClickEvent.button_idx.is_(None)).label("total"),
        func.count().filter(ClickEvent.is_unique.is_(True), ClickEvent.button_idx.is_(None)).label("unique"),
        func.count().filter(ClickEvent.is_bot.is_(True), ClickEvent.button_idx.is_(None)).label("bots"),
        func.count().filter(ClickEvent.button_idx.isnot(None)).label("cta"),
    ).where(*all_filter)
    row = (await db.execute(totals_q)).one()

    # By day (page views for clicks/unique/bots, button clicks for cta)
    day_q = (
        select(
            cast(ClickEvent.clicked_at, Date).label("day"),
            func.count().filter(ClickEvent.button_idx.is_(None)).label("clicks"),
            func.count().filter(ClickEvent.is_unique.is_(True), ClickEvent.button_idx.is_(None)).label("unique"),
            func.count().filter(ClickEvent.is_bot.is_(True), ClickEvent.button_idx.is_(None)).label("bots"),
            func.count().filter(ClickEvent.button_idx.isnot(None)).label("cta"),
        )
        .where(*all_filter)
        .group_by(text("1"))
        .order_by(text("1"))
    )
    day_rows = (await db.execute(day_q)).all()
    by_day = [
        DayStats(day=str(r.day), clicks=r.clicks, unique=r.unique, bots=r.bots, cta=r.cta)
        for r in day_rows
    ]

    # Dimension breakdowns (page views only — CTA clicks have no geo/device data)
    async def breakdown(col):
        q = (
            select(col, func.count().label("n"))
            .where(*pv_filter, col.isnot(None))
            .group_by(col)
            .order_by(func.count().desc())
            .limit(50)
        )
        rows = (await db.execute(q)).all()
        return {r[0]: r[1] for r in rows if r[0]}

    by_country = await breakdown(ClickEvent.country)
    by_device = await breakdown(ClickEvent.device)
    by_browser = await breakdown(ClickEvent.browser)
    by_referrer = await breakdown(ClickEvent.referrer)
    by_city = await breakdown(ClickEvent.city)

    # By button
    btn_q = (
        select(ClickEvent.button_idx, func.count().label("n"))
        .where(
            ClickEvent.link_id == link_id,
            ClickEvent.clicked_at >= cutoff,
            ClickEvent.button_idx.isnot(None),
        )
        .group_by(ClickEvent.button_idx)
    )
    btn_rows = (await db.execute(btn_q)).all()
    by_button = {str(r.button_idx): r.n for r in btn_rows}

    return LinkAnalytics(
        total=row.total, unique=row.unique, bots=row.bots, cta=row.cta,
        by_day=by_day, by_country=by_country, by_device=by_device,
        by_browser=by_browser, by_referrer=by_referrer, by_city=by_city,
        by_button=by_button,
    )


async def get_all_links_stats(db: AsyncSession, days: int = 30) -> dict:
    """Return per-link totals + daily clicks for all links with activity."""
    cutoff = datetime.now(UTC) - timedelta(days=days)

    # Totals per link
    totals_q = (
        select(
            ClickEvent.link_id,
            func.count().filter(ClickEvent.button_idx.is_(None)).label("clicks"),
            func.count().filter(ClickEvent.is_unique.is_(True), ClickEvent.button_idx.is_(None)).label("unique"),
            func.count().filter(ClickEvent.is_bot.is_(True), ClickEvent.button_idx.is_(None)).label("bots"),
            func.count().filter(ClickEvent.button_idx.isnot(None)).label("cta"),
        )
        .where(ClickEvent.clicked_at >= cutoff)
        .group_by(ClickEvent.link_id)
    )
    total_rows = (await db.execute(totals_q)).all()

    # Daily per link
    daily_q = (
        select(
            ClickEvent.link_id,
            cast(ClickEvent.clicked_at, Date).label("day"),
            func.count().filter(ClickEvent.button_idx.is_(None)).label("clicks"),
            func.count().filter(ClickEvent.is_unique.is_(True), ClickEvent.button_idx.is_(None)).label("unique"),
            func.count().filter(ClickEvent.button_idx.isnot(None)).label("cta"),
        )
        .where(ClickEvent.clicked_at >= cutoff)
        .group_by(ClickEvent.link_id, text("2"))
        .order_by(ClickEvent.link_id, text("2"))
    )
    daily_rows = (await db.execute(daily_q)).all()

    # Build result dict: { link_id: { clicks, unique, bots, cta, by_day: [{day, clicks, unique, cta}] } }
    result = {}
    for r in total_rows:
        result[r.link_id] = {"clicks": r.clicks, "unique": r.unique, "bots": r.bots, "cta": r.cta, "by_day": []}
    for r in daily_rows:
        if r.link_id in result:
            result[r.link_id]["by_day"].append({"day": str(r.day), "clicks": r.clicks, "unique": r.unique, "cta": r.cta})

    return result


async def get_global_breakdowns(db: AsyncSession, days: int = 30) -> dict:
    """Return aggregated breakdowns (country, device, browser, city, referrer) across all links."""
    cutoff = datetime.now(UTC) - timedelta(days=days)
    pv_filter = [ClickEvent.clicked_at >= cutoff, ClickEvent.button_idx.is_(None)]

    async def breakdown(col):
        q = (
            select(col, func.count().label("n"))
            .where(*pv_filter, col.isnot(None))
            .group_by(col)
            .order_by(func.count().desc())
            .limit(50)
        )
        rows = (await db.execute(q)).all()
        return {r[0]: r[1] for r in rows if r[0]}

    return {
        "by_country": await breakdown(ClickEvent.country),
        "by_device": await breakdown(ClickEvent.device),
        "by_browser": await breakdown(ClickEvent.browser),
        "by_city": await breakdown(ClickEvent.city),
        "by_referrer": await breakdown(ClickEvent.referrer),
    }


async def get_lp_stats(db: AsyncSession, days: int = 30) -> dict:
    """Return per-landing-page totals (views, cta clicks) for LPs with activity."""
    cutoff = datetime.now(UTC) - timedelta(days=days)
    q = (
        select(
            ClickEvent.landing_page_id,
            func.count().filter(ClickEvent.button_idx.is_(None)).label("views"),
            func.count().filter(ClickEvent.button_idx.isnot(None)).label("cta"),
        )
        .where(
            ClickEvent.clicked_at >= cutoff,
            ClickEvent.landing_page_id.isnot(None),
            ClickEvent.landing_page_id != "",
        )
        .group_by(ClickEvent.landing_page_id)
    )
    rows = (await db.execute(q)).all()
    return {r.landing_page_id: {"views": r.views, "cta": r.cta} for r in rows}


async def list_clicks(
    db: AsyncSession, link_id: UUID, limit: int = 100
) -> Sequence[ClickEvent]:
    q = (
        select(ClickEvent)
        .where(ClickEvent.link_id == str(link_id))
        .order_by(ClickEvent.clicked_at.desc())
        .limit(limit)
    )
    result = await db.execute(q)
    return result.scalars().all()
