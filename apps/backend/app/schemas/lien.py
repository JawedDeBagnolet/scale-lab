from datetime import datetime
from uuid import UUID

from pydantic import BaseModel


# --- Domain -------------------------------------------------------------------

class DomainBase(BaseModel):
    host: str
    max_active_links: int = 500
    alert_threshold: int = 450


class DomainCreate(DomainBase):
    pass


class DomainUpdate(BaseModel):
    host: str | None = None
    max_active_links: int | None = None
    alert_threshold: int | None = None
    dns_status: str | None = None
    dns_error: str | None = None


class DomainOut(DomainBase):
    id: UUID
    dns_status: str | None = None
    dns_error: str | None = None
    created_at: datetime
    updated_at: datetime
    model_config = {"from_attributes": True}


# --- TrackedLink --------------------------------------------------------------

class TrackedLinkBase(BaseModel):
    domain_id: UUID | None = None
    slug: str
    link_type: str = "direct"
    destination: str
    plateforme: str
    persona_id: UUID | None = None
    compte_id: UUID | None = None
    landing_page_id: str | None = None
    active: bool = True
    group_name: str | None = None


class TrackedLinkCreate(TrackedLinkBase):
    pass


class TrackedLinkUpdate(BaseModel):
    domain_id: UUID | None = None
    slug: str | None = None
    link_type: str | None = None
    destination: str | None = None
    plateforme: str | None = None
    persona_id: UUID | None = None
    compte_id: UUID | None = None
    landing_page_id: str | None = None
    active: bool | None = None
    group_name: str | None = None


class TrackedLinkOut(TrackedLinkBase):
    id: UUID
    created_at: datetime
    updated_at: datetime
    model_config = {"from_attributes": True}


# --- ClickEvent ---------------------------------------------------------------

class ClickEventCreate(BaseModel):
    link_id: str
    country: str | None = None
    city: str | None = None
    device: str | None = None
    browser: str | None = None
    referrer: str | None = None
    is_unique: bool = False
    is_bot: bool = False
    button_idx: int | None = None  # None = page view, 0+ = CTA button click
    landing_page_id: str | None = None


class ClickEventOut(BaseModel):
    id: int
    link_id: str
    clicked_at: datetime
    country: str | None = None
    city: str | None = None
    device: str | None = None
    browser: str | None = None
    referrer: str | None = None
    is_unique: bool = False
    is_bot: bool = False
    button_idx: int | None = None
    model_config = {"from_attributes": True}


class DayStats(BaseModel):
    day: str
    clicks: int
    unique: int
    bots: int
    cta: int


class LinkAnalytics(BaseModel):
    total: int = 0
    unique: int = 0
    bots: int = 0
    cta: int = 0
    by_day: list[DayStats] = []
    by_country: dict[str, int] = {}
    by_device: dict[str, int] = {}
    by_browser: dict[str, int] = {}
    by_referrer: dict[str, int] = {}
    by_city: dict[str, int] = {}
    by_button: dict[str, int] = {}


# --- LinkStats (legacy, used by /{link_id}/stats) ----------------------------

class LinkStats(BaseModel):
    clicks_total: int
    clicks_7d: int
    clicks_today: int
    unique_countries: int
