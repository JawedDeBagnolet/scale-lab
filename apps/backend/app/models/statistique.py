import uuid
from datetime import UTC, datetime

from sqlalchemy import Date, DateTime, Float, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class DailyStat(Base):
    __tablename__ = "daily_stats"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    compte_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    date: Mapped[datetime] = mapped_column(Date, index=True)
    followers: Mapped[int] = mapped_column(Integer, default=0)
    gained: Mapped[int] = mapped_column(Integer, default=0)
    lost: Mapped[int] = mapped_column(Integer, default=0)
    reach: Mapped[int] = mapped_column(Integer, default=0)
    impressions: Mapped[int] = mapped_column(Integer, default=0)
    engagements: Mapped[int] = mapped_column(Integer, default=0)
    profile_visits: Mapped[int] = mapped_column(Integer, default=0)
    bio_clicks: Mapped[int] = mapped_column(Integer, default=0)
    story_views: Mapped[int] = mapped_column(Integer, default=0)
    posts_published: Mapped[int] = mapped_column(Integer, default=0)
    stories_published: Mapped[int] = mapped_column(Integer, default=0)
    availability: Mapped[float] = mapped_column(Float, default=1.0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))


class MediaStat(Base):
    """Per-post insight snapshot — one row per post per day.

    Scraper columns (views, likes, comments, saves, reshares) are refreshed
    every 15 min via scraper accounts.
    Insight columns (reach, impressions, profile_visits, follows, shares) are
    refreshed 1x/day via the post's own account session (ads/graphql).
    """
    __tablename__ = "media_stats"
    __table_args__ = (
        UniqueConstraint("compte_id", "media_pk", "date", name="uq_media_stats_compte_media_date"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    compte_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("comptes.id", ondelete="CASCADE"), index=True
    )
    media_pk: Mapped[str] = mapped_column(String(30), index=True)
    date: Mapped[datetime] = mapped_column(Date)

    # Scraper data (refreshed every 15 min)
    views: Mapped[int] = mapped_column(Integer, default=0)
    likes: Mapped[int] = mapped_column(Integer, default=0)
    comments: Mapped[int] = mapped_column(Integer, default=0)
    saves: Mapped[int] = mapped_column(Integer, default=0)
    reshares: Mapped[int] = mapped_column(Integer, default=0)

    # Own-account insights (refreshed 1x/day)
    reach: Mapped[int] = mapped_column(Integer, default=0)
    impressions: Mapped[int] = mapped_column(Integer, default=0)
    profile_visits: Mapped[int] = mapped_column(Integer, default=0)
    follows: Mapped[int] = mapped_column(Integer, default=0)
    shares: Mapped[int] = mapped_column(Integer, default=0)

    # Content integrity (from feed scraper)
    integrity: Mapped[str | None] = mapped_column(String(30))  # pending, approved, removed, restricted

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))
