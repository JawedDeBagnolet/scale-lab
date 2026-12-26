from datetime import date, datetime
from uuid import UUID

from pydantic import BaseModel


# --- VeilleSource -----------------------------------------------------------

class VeilleSourceBase(BaseModel):
    handle: str
    plateforme: str
    niche_id: int | None = None
    active: bool = True


class VeilleSourceCreate(VeilleSourceBase):
    pass


class VeilleSourceUpdate(BaseModel):
    handle: str | None = None
    plateforme: str | None = None
    niche_id: int | None = None
    active: bool | None = None


class VeilleSourceOut(VeilleSourceBase):
    id: UUID
    user_pk: str | None = None
    full_name: str | None = None
    profile_pic_url: str | None = None
    follower_count: int | None = None
    following_count: int | None = None
    is_verified: bool | None = None
    biography: str | None = None
    market: str | None = None
    qualification_status: str | None = None
    is_model: bool | None = None
    niche_labels: list[str] | None = None
    reject_reason: str | None = None
    last_checked: datetime | None = None
    created_at: datetime
    updated_at: datetime
    model_config = {"from_attributes": True}


# --- Inspiration ------------------------------------------------------------

class InspirationBase(BaseModel):
    source_id: UUID
    url: str
    media_type: str
    caption: str | None = None
    media_pk: str | None = None
    shortcode: str | None = None
    views: int = 0
    likes: int = 0
    comments: int = 0
    shares: int = 0
    engagement: int = 0
    audio_cluster_id: str | None = None
    audio_title: str | None = None
    audio_artist: str | None = None
    is_original_audio: bool | None = None
    thumbnail_url: str | None = None
    video_url: str | None = None
    carousel_urls: list[str] | None = None
    taken_at: int | None = None
    status: str = "new"


class InspirationUpdate(BaseModel):
    status: str | None = None
    caption: str | None = None
    engagement: int | None = None
    views: int | None = None
    likes: int | None = None
    comments: int | None = None
    shares: int | None = None


class InspirationOut(InspirationBase):
    id: UUID
    saved_at: datetime
    created_at: datetime
    model_config = {"from_attributes": True}


# --- Favorite ---------------------------------------------------------------

class FavoriteBase(BaseModel):
    inspiration_id: UUID
    album_id: UUID | None = None
    notes: str | None = None
    meta: dict | None = None


class FavoriteCreate(FavoriteBase):
    pass


class FavoriteUpdate(BaseModel):
    album_id: UUID | None = None
    notes: str | None = None
    meta: dict | None = None


class FavoriteOut(FavoriteBase):
    id: UUID
    created_at: datetime
    model_config = {"from_attributes": True}


# --- Fusion -----------------------------------------------------------------

class FusionBase(BaseModel):
    name: str
    sources: list[dict] = []
    idea: dict | None = None
    status: str = "draft"


class FusionCreate(FusionBase):
    pass


class FusionUpdate(BaseModel):
    name: str | None = None
    sources: list[dict] | None = None
    idea: dict | None = None
    status: str | None = None


class FusionOut(FusionBase):
    id: UUID
    created_at: datetime
    updated_at: datetime
    model_config = {"from_attributes": True}


# --- SnipePool --------------------------------------------------------------

class SnipePoolCreate(BaseModel):
    name: str
    plateforme: str = "th"
    status: str = "active"
    targets: list[str] = []
    likes_threshold: float = 2.0
    replies_ratio_min: float = 0.15
    check_delay_hours: int = 6
    sample_size: int = 20


class SnipePoolUpdate(BaseModel):
    name: str | None = None
    status: str | None = None
    targets: list[str] | None = None
    likes_threshold: float | None = None
    replies_ratio_min: float | None = None
    check_delay_hours: int | None = None
    sample_size: int | None = None


class SnipePoolOut(BaseModel):
    id: UUID
    name: str
    plateforme: str
    status: str
    targets: list[str]
    likes_threshold: float
    replies_ratio_min: float
    check_delay_hours: int
    sample_size: int
    last_checked: datetime | None = None
    last_hits: int = 0
    total_hits: int = 0
    created_at: datetime
    updated_at: datetime
    model_config = {"from_attributes": True}


# --- Snipe ------------------------------------------------------------------

class SnipeBase(BaseModel):
    inspiration_id: UUID
    pool_id: UUID | None = None
    target_persona_id: UUID | None = None
    score: float | None = None
    avg_likes: int | None = None
    replies_ratio: float | None = None
    priority: str = "medium"
    status: str = "pending"
    due_date: date | None = None


class SnipeCreate(SnipeBase):
    pass


class SnipeUpdate(BaseModel):
    target_persona_id: UUID | None = None
    priority: str | None = None
    status: str | None = None
    due_date: date | None = None


class SnipeOut(SnipeBase):
    id: UUID
    created_at: datetime
    updated_at: datetime
    model_config = {"from_attributes": True}


# --- Album ------------------------------------------------------------------

class AlbumBase(BaseModel):
    name: str
    description: str | None = None
    persona_id: UUID | None = None


class AlbumCreate(AlbumBase):
    pass


class AlbumUpdate(BaseModel):
    name: str | None = None
    description: str | None = None
    persona_id: UUID | None = None


class AlbumItemOut(BaseModel):
    id: UUID
    album_id: UUID
    kind: str
    ref: str
    sent: bool
    created_at: datetime
    model_config = {"from_attributes": True}


class AlbumItemCreate(BaseModel):
    kind: str  # 'fav' or 'fus'
    ref: str   # inspiration_id or fusion_id as string


class AlbumOut(AlbumBase):
    id: UUID
    items: list[AlbumItemOut] = []
    created_at: datetime
    updated_at: datetime
    model_config = {"from_attributes": True}


# --- Scan -------------------------------------------------------------------

class ScanRequest(BaseModel):
    seeds: list[str]  # IG usernames
    period: int = 7  # days — only fetch posts from the last N days
    per_source: int = 12  # max posts per source
    explorer_following: int = 0  # number of new accounts to discover from following lists (wave 0)
    expansion: int = 0  # number of waves after wave 0
    sources_per_wave: int = 20  # accounts to scan per wave (from discovered pool)
    comptes_per_source: int = 10  # new following to pick per source in waves 1+


class ScanResult(BaseModel):
    sources_created: int
    sources_updated: int
    posts_found: int
    posts_new: int
    waves_completed: int = 0
    errors: list[str] = []


# --- Overview ---------------------------------------------------------------

class VeilleOverview(BaseModel):
    total_sources: int
    new_inspirations: int
    pending_snipes: int
    total_albums: int
