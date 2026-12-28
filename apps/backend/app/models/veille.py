import uuid
from datetime import UTC, datetime

from sqlalchemy import BigInteger, Boolean, Date, DateTime, Float, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class VeilleSource(Base):
    __tablename__ = "veille_sources"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    handle: Mapped[str] = mapped_column(String(100))
    plateforme: Mapped[str] = mapped_column(String(10))  # ig, th, x
    niche_id: Mapped[int | None] = mapped_column(Integer)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    user_pk: Mapped[str | None] = mapped_column(String(30))
    full_name: Mapped[str | None] = mapped_column(String(200))
    profile_pic_url: Mapped[str | None] = mapped_column(Text)
    follower_count: Mapped[int | None] = mapped_column(Integer)
    following_count: Mapped[int | None] = mapped_column(Integer)
    is_verified: Mapped[bool | None] = mapped_column(Boolean)
    biography: Mapped[str | None] = mapped_column(Text)
    # Qualification LLM
    market: Mapped[str | None] = mapped_column(String(10))  # FR, US, ES, autre
    qualification_status: Mapped[str | None] = mapped_column(String(20), default="pending")  # pending, qualified, rejected
    is_model: Mapped[bool | None] = mapped_column(Boolean)  # True = model account, False = brand/media/other
    niche_labels: Mapped[list | None] = mapped_column(JSONB)  # ["GFE", "Fitness", ...]
    reject_reason: Mapped[str | None] = mapped_column(String(200))  # why rejected (brand, media, etc.)
    # Following exploration tracking (for discovery scan)
    following_cursor: Mapped[str | None] = mapped_column(String(200))  # IG pagination max_id
    following_exhausted: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")  # True = all following read
    last_checked: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )


class Inspiration(Base):
    __tablename__ = "inspirations"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    source_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    url: Mapped[str] = mapped_column(Text)  # IG post URL
    media_type: Mapped[str] = mapped_column(String(20))  # photo, video, reel, carousel
    caption: Mapped[str | None] = mapped_column(Text)
    # IG identifiers
    media_pk: Mapped[str | None] = mapped_column(String(30), unique=True)
    shortcode: Mapped[str | None] = mapped_column(String(30))
    # Stats
    views: Mapped[int] = mapped_column(Integer, default=0)
    likes: Mapped[int] = mapped_column(Integer, default=0)
    comments: Mapped[int] = mapped_column(Integer, default=0)
    shares: Mapped[int] = mapped_column(Integer, default=0)
    engagement: Mapped[int] = mapped_column(Integer, default=0)  # kept for compat
    # Audio
    audio_cluster_id: Mapped[str | None] = mapped_column(String(30))
    audio_title: Mapped[str | None] = mapped_column(String(500))
    audio_artist: Mapped[str | None] = mapped_column(String(500))
    is_original_audio: Mapped[bool | None] = mapped_column(Boolean)
    # Media
    thumbnail_url: Mapped[str | None] = mapped_column(Text)
    video_url: Mapped[str | None] = mapped_column(Text)
    carousel_urls: Mapped[list | None] = mapped_column(JSONB)
    # Timing
    taken_at: Mapped[int | None] = mapped_column(BigInteger)  # unix timestamp
    saved_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )
    status: Mapped[str] = mapped_column(
        String(20), default="new"
    )  # new, reviewed, used, dismissed
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )


class Favorite(Base):
    __tablename__ = "favorites"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    inspiration_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    album_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    notes: Mapped[str | None] = mapped_column(Text)
    # Stores fields, descs, mf (per-media fields) for the brief editor
    meta: Mapped[dict | None] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )


class Fusion(Base):
    __tablename__ = "fusions"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    name: Mapped[str] = mapped_column(String(200))
    # [{post: uuid, media: int, takes: [str], notes: {}}]
    sources: Mapped[list] = mapped_column(JSONB, default=list)
    # Generated idea object
    idea: Mapped[dict | None] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(20), default="draft")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )


class SnipePool(Base):
    """A pool of target accounts monitored for high-performing posts.

    Detection rules:
    - likes_threshold: multiplier vs account average (e.g. 2.0 = 2x avg)
    - replies_ratio_min: min replies/likes ratio (e.g. 0.15 = 15%)
    - check_delay_hours: how often to scrape targets (e.g. 6)
    - sample_size: number of recent posts to compute average (e.g. 20)

    Matching posts are added to the Snipe table (validation queue).
    """
    __tablename__ = "snipe_pools"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    name: Mapped[str] = mapped_column(String(200))
    plateforme: Mapped[str] = mapped_column(String(10))  # th, x
    status: Mapped[str] = mapped_column(String(20), default="active")  # active, paused
    # Target accounts — list of usernames
    targets: Mapped[list] = mapped_column(JSONB, default=list)
    # Detection rules
    likes_threshold: Mapped[float] = mapped_column(Float, default=2.0)
    replies_ratio_min: Mapped[float] = mapped_column(Float, default=0.15)
    check_delay_hours: Mapped[int] = mapped_column(Integer, default=6)
    sample_size: Mapped[int] = mapped_column(Integer, default=20)
    # Dedup: set of media_pk already processed (avoids re-detecting same post)
    seen_pks: Mapped[list] = mapped_column(JSONB, default=list)
    # Tracking
    last_checked: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_hits: Mapped[int] = mapped_column(Integer, default=0)  # hits on last run
    total_hits: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )


class Snipe(Base):
    """A detected post that matched a pool's rules — waiting for validation."""
    __tablename__ = "snipes"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    pool_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), index=True)
    inspiration_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    target_persona_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    # Detection context
    score: Mapped[float | None] = mapped_column(Float)  # likes / avg_likes
    avg_likes: Mapped[int | None] = mapped_column(Integer)  # account avg at detection time
    replies_ratio: Mapped[float | None] = mapped_column(Float)  # replies / likes at detection
    priority: Mapped[str] = mapped_column(
        String(10), default="medium"
    )  # low, medium, high
    status: Mapped[str] = mapped_column(
        String(20), default="pending"
    )  # pending, approved, dismissed
    due_date: Mapped[datetime | None] = mapped_column(Date)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )


class Album(Base):
    __tablename__ = "albums"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    name: Mapped[str] = mapped_column(String(100))
    description: Mapped[str | None] = mapped_column(Text)
    persona_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )


class AlbumItem(Base):
    __tablename__ = "album_items"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    album_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), index=True
    )
    kind: Mapped[str] = mapped_column(String(10))  # 'fav' or 'fus'
    ref: Mapped[str] = mapped_column(String(200))  # inspiration_id or fusion_id
    sent: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )
