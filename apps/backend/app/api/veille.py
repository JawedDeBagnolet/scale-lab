import logging
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db
from app.models.veille import AlbumItem, Favorite, Fusion, Inspiration, SnipePool, VeilleSource

logger = logging.getLogger("veille.api")
from app.schemas.veille import (
    AlbumCreate,
    AlbumItemCreate,
    AlbumItemOut,
    AlbumOut,
    AlbumUpdate,
    FavoriteCreate,
    FavoriteOut,
    FavoriteUpdate,
    FusionCreate,
    FusionOut,
    FusionUpdate,
    InspirationOut,
    InspirationUpdate,
    ScanRequest,
    ScanResult,
    SnipeCreate,
    SnipeOut,
    SnipeUpdate,
    SnipePoolCreate,
    SnipePoolOut,
    SnipePoolUpdate,
    VeilleOverview,
    VeilleSourceCreate,
    VeilleSourceOut,
    VeilleSourceUpdate,
)
from app.services import veille as service

router = APIRouter()


# --- IG Search (autocomplete) -----------------------------------------------

@router.get("/ig-search")
async def ig_search(q: str = Query(..., min_length=2), db: AsyncSession = Depends(get_db)):
    """Search IG users for autocomplete (via private API + proxy). Pics proxied as base64 in parallel."""
    import asyncio
    import base64
    import logging
    import httpx
    from app.services.ig_api_scraper import IGScraperClient
    # Try up to 3 scraper accounts (fallback on 403/401)
    exclude_ids: list = []
    log = logging.getLogger("api.veille")
    for attempt in range(3):
        client = await IGScraperClient.from_db(db, exclude_ids=exclude_ids or None)
        if not client:
            log.warning("ig-search: no scraper available (attempt %d, excluded %s)", attempt + 1, exclude_ids)
            return []
        try:
            results = await client.search_users(q.strip(), count=6)
            items = results[:6]

            # Fetch all profile pics in parallel
            async def fetch_pic(pic_url: str) -> str:
                if not pic_url:
                    return ""
                try:
                    async with httpx.AsyncClient(timeout=3) as http:
                        resp = await http.get(pic_url)
                        if resp.status_code == 200:
                            ct = resp.headers.get("content-type", "image/jpeg")
                            return f"data:{ct};base64,{base64.b64encode(resp.content).decode()}"
                except Exception:
                    pass
                return ""

            pics = await asyncio.gather(*[fetch_pic(u.get("profile_pic_url", "")) for u in items])

            return [
                {
                    "username": u.get("username", ""),
                    "full_name": u.get("full_name", ""),
                    "pic": pics[i],
                    "followers": u.get("follower_count", 0),
                    "verified": u.get("is_verified", False),
                    "private": u.get("is_private", False),
                }
                for i, u in enumerate(items)
            ]
        except httpx.HTTPStatusError as e:
            if e.response.status_code in (401, 403) and client.account_id:
                log.warning("ig-search: scraper %s got %d, trying next…", client.account_id, e.response.status_code)
                exclude_ids.append(client.account_id)
                continue
            log.error("ig-search error for q=%s: %s", q, e)
            return []
        except Exception as e:
            log.error("ig-search error for q=%s: %s", q, e)
            return []
    return []


# --- Threads Search (autocomplete) -----------------------------------------

@router.get("/th-search")
async def th_search(q: str = Query(..., min_length=2), db: AsyncSession = Depends(get_db)):
    """Search users for Threads (uses IG scraper sessions — same API)."""
    import asyncio
    import base64
    import httpx
    from app.services.th_scraper import ThreadsScraperClient

    exclude_ids: list = []
    for attempt in range(3):
        client = await ThreadsScraperClient.from_db(db, exclude_ids=exclude_ids or None)
        if not client:
            logger.warning("th-search: no scraper available (attempt %d)", attempt + 1)
            return []
        try:
            results = await client.search_users(q.strip(), count=6)
            items = results[:6]

            async def fetch_pic(pic_url: str) -> str:
                if not pic_url:
                    return ""
                try:
                    async with httpx.AsyncClient(timeout=3) as http:
                        resp = await http.get(pic_url)
                        if resp.status_code == 200:
                            ct = resp.headers.get("content-type", "image/jpeg")
                            return f"data:{ct};base64,{base64.b64encode(resp.content).decode()}"
                except Exception:
                    pass
                return ""

            pics = await asyncio.gather(*[fetch_pic(u.get("profile_pic_url", "")) for u in items])

            return [
                {
                    "username": u.get("username", ""),
                    "full_name": u.get("full_name", ""),
                    "pic": pics[i],
                    "followers": u.get("follower_count", 0),
                    "verified": u.get("is_verified", False),
                    "private": u.get("is_private", False),
                }
                for i, u in enumerate(items)
            ]
        except httpx.HTTPStatusError as e:
            if e.response.status_code in (401, 403) and client.account_id:
                logger.warning("th-search: scraper %s got %d, trying next…",
                               client.account_id, e.response.status_code)
                exclude_ids.append(client.account_id)
                continue
            logger.error("th-search error for q=%s: %s", q, e)
            return []
        except Exception as e:
            logger.error("th-search error for q=%s: %s", q, e)
            return []
    return []


# --- Threads Scan -----------------------------------------------------------

@router.post("/scan-th")
async def scan_th(data: ScanRequest):
    """Launch a Threads veille scan in the background."""
    import asyncio

    status = service.get_scan_status_th()
    if status and status.get("phase") in ("starting", "scanning"):
        raise HTTPException(409, "Un scan Threads est déjà en cours")

    asyncio.ensure_future(service.run_scan_th_background(
        seeds=data.seeds,
        period=data.period,
        per_source=data.per_source,
        explorer_following=data.explorer_following,
        expansion=data.expansion,
        sources_per_wave=data.sources_per_wave,
    ))

    return {"status": "started", "seeds": len(data.seeds), "waves": data.expansion}


@router.get("/scan-status-th")
async def scan_status_th():
    """Poll Threads scan progress."""
    status = service.get_scan_status_th()
    if not status:
        return {"phase": "idle"}
    return status


@router.get("/th-scrapers")
async def list_th_scrapers():
    """List available Threads scrapers (from Frida-extracted token files).

    These are separate from DB comptes — they come from /root/threads_tokens/.
    The frontend uses this to show Threads scrapers in the pool modal.
    """
    from app.services.th_scraper import ThreadsScraperClient, TH_TOKENS_DIR
    import json
    from pathlib import Path

    scrapers = []
    if TH_TOKENS_DIR.exists():
        for f in TH_TOKENS_DIR.glob("*.json"):
            try:
                data = json.loads(f.read_text())
                scrapers.append({
                    "id": f"th_token_{data.get('ds_user_id', f.stem)}",
                    "handle": data.get("username", f.stem),
                    "plateforme": "th",
                    "is_scraper": True,
                    "has_session": True,
                    "status": "ok",
                    "profile_pic": None,
                    "persona_id": None,
                    "source": "token_file",
                    "ds_user_id": data.get("ds_user_id", ""),
                    "updated": data.get("updated", data.get("captured_at", "")),
                })
            except Exception:
                continue
    return scrapers


@router.post("/th-refresh-media")
async def th_refresh_media(db: AsyncSession = Depends(get_db)):
    """Re-download expired CDN profile pics and thumbnails for Threads sources/posts."""
    import asyncio
    from app.services.th_scraper import ThreadsScraperClient
    from app.models.veille import VeilleSource, Inspiration

    # Get a Threads scraper for fetching fresh user info
    client = await ThreadsScraperClient.from_db(db)
    if not client:
        return {"error": "no Threads scraper available"}

    # 1. Refresh profile pics for all Threads sources
    sources_q = select(VeilleSource).where(VeilleSource.plateforme == "th", VeilleSource.active == True)
    sources = (await db.execute(sources_q)).scalars().all()

    pp_refreshed = 0
    for src in sources:
        if src.profile_pic_url and src.profile_pic_url.startswith("/media/"):
            continue  # already local
        if not src.user_pk:
            continue
        try:
            user_info = await client.get_user_info(src.user_pk)
            if user_info and user_info.get("profile_pic_url"):
                local = await service._download_thumb(
                    user_info["profile_pic_url"], f"pp_th_{src.user_pk}.jpg"
                )
                if local:
                    src.profile_pic_url = local
                    pp_refreshed += 1
            await asyncio.sleep(0.5)
        except Exception:
            pass

    # 2. Refresh thumbnails for Threads posts with expired CDN URLs
    insps_q = (
        select(Inspiration)
        .where(
            Inspiration.source_id.in_([s.id for s in sources]),
            Inspiration.thumbnail_url.notlike("/media/%"),
            Inspiration.thumbnail_url.isnot(None),
            Inspiration.thumbnail_url != "",
        )
    )
    insps = (await db.execute(insps_q)).scalars().all()

    thumb_refreshed = 0
    for ins in insps:
        try:
            local = await service._download_thumb(
                ins.thumbnail_url, f"{ins.media_pk}.jpg"
            )
            if local:
                ins.thumbnail_url = local
                thumb_refreshed += 1
        except Exception:
            pass

    await db.commit()
    return {
        "sources": len(sources),
        "pp_refreshed": pp_refreshed,
        "thumbs_checked": len(insps),
        "thumbs_refreshed": thumb_refreshed,
    }


# --- Auto Config ------------------------------------------------------------

@router.get("/auto-config")
async def get_auto_config(db: AsyncSession = Depends(get_db)):
    """Get veille auto-scan configuration."""
    from app.models.settings import WorkspaceSettings
    ws = await db.get(WorkspaceSettings, 1)
    return ws.veille_auto if ws and ws.veille_auto else {}


@router.put("/auto-config")
async def set_auto_config(data: dict, db: AsyncSession = Depends(get_db)):
    """Save veille auto-scan configuration."""
    from app.models.settings import WorkspaceSettings
    from sqlalchemy.orm.attributes import flag_modified
    ws = await db.get(WorkspaceSettings, 1)
    if not ws:
        ws = WorkspaceSettings(id=1, veille_auto=data)
        db.add(ws)
    else:
        ws.veille_auto = data
        flag_modified(ws, "veille_auto")
    await db.commit()
    return ws.veille_auto


# --- Qualification ----------------------------------------------------------

@router.post("/qualify")
async def qualify_pending_sources(
    limit: int = Query(10, ge=1, le=50),
    db: AsyncSession = Depends(get_db),
):
    """Qualify all pending sources via LLM (up to limit)."""
    from app.services.qualify import qualify_pending
    return await qualify_pending(db, limit=limit)


@router.post("/qualify/{source_id}")
async def qualify_source(source_id: UUID, db: AsyncSession = Depends(get_db)):
    """Qualify a single source via LLM."""
    from app.services.qualify import qualify_account
    result = await qualify_account(db, source_id)
    if "error" in result:
        raise HTTPException(400, result["error"])
    return result


@router.post("/enrich-pics")
async def enrich_missing_pics(
    limit: int = 50,
    db: AsyncSession = Depends(get_db),
):
    """Migrate profile pics from expired IG CDN URLs to permanent R2 storage."""
    import asyncio as _aio
    from app.services.veille import _build_scraper_pool, _download_thumb
    from sqlalchemy import or_

    # Find sources with IG CDN URLs (not yet on R2) or NULL pics
    q = (
        select(VeilleSource)
        .where(
            VeilleSource.user_pk.isnot(None),
            VeilleSource.plateforme == "ig",
            or_(
                VeilleSource.profile_pic_url.is_(None),
                VeilleSource.profile_pic_url.like("%cdninstagram.com%"),
                VeilleSource.profile_pic_url.like("%fbcdn.net%"),
            ),
        )
        .order_by(VeilleSource.created_at.desc())
        .limit(limit)
    )
    result = await db.execute(q)
    sources = result.scalars().all()
    if not sources:
        return {"enriched": 0, "message": "all pics already on R2"}

    pool = await _build_scraper_pool(db)
    if not pool:
        raise HTTPException(503, "no scraper available")

    feed = pool[0]["feed"]
    enriched = 0
    for src in sources:
        try:
            info = await feed.get_user_info(src.user_pk)
            if info:
                pic = info.get("hd_profile_pic_url") or info.get("profile_pic_url")
                if pic:
                    perm = await _download_thumb(pic, f"pp_ig_{src.user_pk}.jpg")
                    if perm:
                        src.profile_pic_url = perm
                        enriched += 1
                if not src.biography and info.get("biography"):
                    src.biography = info["biography"]
                if not src.follower_count and info.get("follower_count"):
                    src.follower_count = info["follower_count"]
            await _aio.sleep(0.5)  # rate limit
        except Exception as e:
            logger.warning("enrich pic @%s failed: %s", src.handle, str(e)[:80])

    await db.commit()
    return {"enriched": enriched, "total": len(sources)}


# --- Discover ----------------------------------------------------------------

@router.post("/discover")
async def discover(
    batch: int = Query(default=5, ge=1, le=50),
    following: int = Query(default=20, ge=5, le=100),
):
    """Manually trigger a discovery run."""
    import asyncio
    from app.services.veille_scheduler import _run_discover

    asyncio.create_task(_run_discover("ig", period=7, batch_size=batch, following_per_source=following))
    return {"status": "started", "batch": batch, "following_per_source": following}


# --- Scan -------------------------------------------------------------------

@router.post("/scan")
async def scan(data: ScanRequest):
    """Launch a veille scan in the background. Returns immediately."""
    import asyncio

    # Check if scan already running
    status = service.get_scan_status()
    if status and status.get("phase") in ("starting", "scanning"):
        raise HTTPException(409, "Un scan est déjà en cours")

    # Launch in background
    asyncio.ensure_future(service.run_scan_background(
        seeds=data.seeds,
        period=data.period,
        per_source=data.per_source,
        explorer_following=data.explorer_following,
        expansion=data.expansion,
        sources_per_wave=data.sources_per_wave,
        comptes_per_source=data.comptes_per_source,
    ))

    return {"status": "started", "seeds": len(data.seeds), "waves": data.expansion}


@router.get("/scan-status")
async def scan_status():
    """Poll scan progress. Returns current state or null if no scan."""
    status = service.get_scan_status()
    if not status:
        return {"phase": "idle"}
    return status


# --- Overview ---------------------------------------------------------------

@router.get("/overview", response_model=VeilleOverview)
async def overview(db: AsyncSession = Depends(get_db)):
    return await service.get_overview(db)


# --- Sources ----------------------------------------------------------------

@router.get("/sources", response_model=list[VeilleSourceOut])
async def list_sources(
    plateforme: str | None = Query(None),
    niche_id: int | None = Query(None),
    active: bool | None = Query(None),
    limit: int = Query(10000, ge=1, le=10000),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
):
    return await service.list_sources(
        db, plateforme=plateforme, niche_id=niche_id, active=active,
        limit=limit, offset=offset,
    )


@router.post("/sources", response_model=VeilleSourceOut, status_code=201)
async def create_source(data: VeilleSourceCreate, db: AsyncSession = Depends(get_db)):
    return await service.create_source(db, data)


@router.patch("/sources/{source_id}", response_model=VeilleSourceOut)
async def update_source(
    source_id: UUID, data: VeilleSourceUpdate, db: AsyncSession = Depends(get_db)
):
    s = await service.get_source(db, source_id)
    if not s:
        raise HTTPException(404, "source not found")
    return await service.update_source(db, s, data.model_dump(exclude_unset=True))


@router.delete("/sources/{source_id}", status_code=204)
async def delete_source(source_id: UUID, db: AsyncSession = Depends(get_db)):
    s = await service.get_source(db, source_id)
    if not s:
        raise HTTPException(404, "source not found")
    await service.delete_source(db, s)


# --- Inspirations -----------------------------------------------------------

@router.get("/inspirations", response_model=list[InspirationOut])
async def list_inspirations(
    source_id: UUID | None = Query(None),
    status: str | None = Query(None),
    media_type: str | None = Query(None),
    limit: int = Query(10000, ge=1, le=10000),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
):
    return await service.list_inspirations(
        db, source_id=source_id, status=status, media_type=media_type,
        limit=limit, offset=offset,
    )


@router.patch("/inspirations/{insp_id}", response_model=InspirationOut)
async def update_inspiration(
    insp_id: UUID, data: InspirationUpdate, db: AsyncSession = Depends(get_db)
):
    insp = await service.get_inspiration(db, insp_id)
    if not insp:
        raise HTTPException(404, "inspiration not found")
    return await service.update_inspiration(db, insp, data.model_dump(exclude_unset=True))


# --- Favorites --------------------------------------------------------------

@router.get("/favorites", response_model=list[FavoriteOut])
async def list_favorites(
    album_id: UUID | None = Query(None),
    db: AsyncSession = Depends(get_db),
):
    return await service.list_favorites(db, album_id=album_id)


@router.post("/favorites", response_model=FavoriteOut, status_code=201)
async def add_favorite(data: FavoriteCreate, db: AsyncSession = Depends(get_db)):
    return await service.add_favorite(db, data)


@router.patch("/favorites/{fav_id}", response_model=FavoriteOut)
async def update_favorite(
    fav_id: UUID, data: FavoriteUpdate, db: AsyncSession = Depends(get_db)
):
    fav = await service.get_favorite(db, fav_id)
    if not fav:
        raise HTTPException(404, "favorite not found")
    return await service.update_favorite(db, fav, data.model_dump(exclude_unset=True))


@router.delete("/favorites/{fav_id}", status_code=204)
async def remove_favorite(fav_id: UUID, db: AsyncSession = Depends(get_db)):
    fav = await service.get_favorite(db, fav_id)
    if not fav:
        raise HTTPException(404, "favorite not found")
    await service.remove_favorite(db, fav)


# --- Fusions ----------------------------------------------------------------

@router.get("/fusions", response_model=list[FusionOut])
async def list_fusions(db: AsyncSession = Depends(get_db)):
    return await service.list_fusions(db)


@router.post("/fusions", response_model=FusionOut, status_code=201)
async def create_fusion(data: FusionCreate, db: AsyncSession = Depends(get_db)):
    return await service.create_fusion(db, data)


@router.patch("/fusions/{fusion_id}", response_model=FusionOut)
async def update_fusion(
    fusion_id: UUID, data: FusionUpdate, db: AsyncSession = Depends(get_db)
):
    fusion = await service.get_fusion(db, fusion_id)
    if not fusion:
        raise HTTPException(404, "fusion not found")
    return await service.update_fusion(
        db, fusion, data.model_dump(exclude_unset=True)
    )


@router.delete("/fusions/{fusion_id}", status_code=204)
async def delete_fusion(fusion_id: UUID, db: AsyncSession = Depends(get_db)):
    fusion = await service.get_fusion(db, fusion_id)
    if not fusion:
        raise HTTPException(404, "fusion not found")
    await service.delete_fusion(db, fusion)


# --- Snipe Pools ------------------------------------------------------------

@router.get("/pools", response_model=list[SnipePoolOut])
async def list_pools(
    plateforme: str | None = Query(None),
    db: AsyncSession = Depends(get_db),
):
    q = select(SnipePool).order_by(SnipePool.created_at.desc())
    if plateforme:
        q = q.where(SnipePool.plateforme == plateforme)
    result = await db.execute(q)
    return result.scalars().all()


@router.post("/pools", response_model=SnipePoolOut, status_code=201)
async def create_pool(data: SnipePoolCreate, db: AsyncSession = Depends(get_db)):
    pool = SnipePool(**data.model_dump())
    db.add(pool)
    await db.commit()
    await db.refresh(pool)
    return pool


@router.get("/pools/{pool_id}", response_model=SnipePoolOut)
async def get_pool(pool_id: UUID, db: AsyncSession = Depends(get_db)):
    pool = await db.get(SnipePool, pool_id)
    if not pool:
        raise HTTPException(404, "pool not found")
    return pool


@router.patch("/pools/{pool_id}", response_model=SnipePoolOut)
async def update_pool(pool_id: UUID, data: SnipePoolUpdate, db: AsyncSession = Depends(get_db)):
    pool = await db.get(SnipePool, pool_id)
    if not pool:
        raise HTTPException(404, "pool not found")
    updates = data.model_dump(exclude_unset=True)
    for k, v in updates.items():
        setattr(pool, k, v)
        if k in ("targets", "seen_pks"):
            from sqlalchemy.orm.attributes import flag_modified
            flag_modified(pool, k)
    await db.commit()
    await db.refresh(pool)
    return pool


@router.delete("/pools/{pool_id}", status_code=204)
async def delete_pool(pool_id: UUID, db: AsyncSession = Depends(get_db)):
    pool = await db.get(SnipePool, pool_id)
    if not pool:
        raise HTTPException(404, "pool not found")
    await db.delete(pool)
    await db.commit()


@router.post("/pools/{pool_id}/run")
async def run_pool_now(pool_id: UUID, db: AsyncSession = Depends(get_db)):
    """Manually trigger a snipe detection run for this pool."""
    import asyncio
    pool = await db.get(SnipePool, pool_id)
    if not pool:
        raise HTTPException(404, "pool not found")
    from app.services.snipe_detector import run_pool_detection
    asyncio.ensure_future(run_pool_detection(str(pool_id)))
    return {"status": "started", "pool": pool.name}


# --- Snipes -----------------------------------------------------------------

@router.get("/snipes", response_model=list[SnipeOut])
async def list_snipes(
    status: str | None = Query(None),
    priority: str | None = Query(None),
    persona_id: UUID | None = Query(None),
    db: AsyncSession = Depends(get_db),
):
    return await service.list_snipes(
        db, status=status, priority=priority, persona_id=persona_id
    )


@router.post("/snipes", response_model=SnipeOut, status_code=201)
async def create_snipe(data: SnipeCreate, db: AsyncSession = Depends(get_db)):
    return await service.create_snipe(db, data)


@router.patch("/snipes/{snipe_id}", response_model=SnipeOut)
async def update_snipe(
    snipe_id: UUID, data: SnipeUpdate, db: AsyncSession = Depends(get_db)
):
    snipe = await service.get_snipe(db, snipe_id)
    if not snipe:
        raise HTTPException(404, "snipe not found")
    return await service.update_snipe(db, snipe, data.model_dump(exclude_unset=True))


# --- Albums -----------------------------------------------------------------

@router.get("/albums", response_model=list[AlbumOut])
async def list_albums(
    persona_id: UUID | None = Query(None),
    db: AsyncSession = Depends(get_db),
):
    return await service.list_albums(db, persona_id=persona_id)


@router.post("/albums", status_code=201)
async def create_album(data: AlbumCreate, db: AsyncSession = Depends(get_db)):
    album = await service.create_album(db, data)
    return {
        "id": album.id, "name": album.name, "description": album.description,
        "persona_id": album.persona_id, "items": [],
        "created_at": album.created_at, "updated_at": album.updated_at,
    }


@router.patch("/albums/{album_id}")
async def update_album(
    album_id: UUID, data: AlbumUpdate, db: AsyncSession = Depends(get_db)
):
    album = await service.get_album(db, album_id)
    if not album:
        raise HTTPException(404, "album not found")
    album = await service.update_album(db, album, data.model_dump(exclude_unset=True))
    return {
        "id": album.id, "name": album.name, "description": album.description,
        "persona_id": album.persona_id, "items": [],
        "created_at": album.created_at, "updated_at": album.updated_at,
    }


@router.delete("/albums/{album_id}", status_code=204)
async def delete_album(album_id: UUID, db: AsyncSession = Depends(get_db)):
    album = await service.get_album(db, album_id)
    if not album:
        raise HTTPException(404, "album not found")
    await service.delete_album(db, album)


@router.post("/albums/{album_id}/items", response_model=AlbumItemOut, status_code=201)
async def add_album_item(
    album_id: UUID, data: AlbumItemCreate, db: AsyncSession = Depends(get_db)
):
    album = await service.get_album(db, album_id)
    if not album:
        raise HTTPException(404, "album not found")
    return await service.add_album_item(db, album_id, data.kind, data.ref)


@router.delete("/albums/{album_id}/items")
async def remove_album_item(
    album_id: UUID,
    kind: str = Query(...),
    ref: str = Query(...),
    db: AsyncSession = Depends(get_db),
):
    removed = await service.remove_album_item(db, album_id, kind, ref)
    if not removed:
        raise HTTPException(404, "item not found in album")
    return {"ok": True}


@router.post("/albums/{album_id}/mark-sent")
async def mark_album_sent(
    album_id: UUID, db: AsyncSession = Depends(get_db)
):
    album = await service.get_album(db, album_id)
    if not album:
        raise HTTPException(404, "album not found")
    count = await service.mark_album_items_sent(db, album_id)
    return {"marked": count}


@router.post("/albums/{album_id}/send")
async def send_album_briefs(
    album_id: UUID, db: AsyncSession = Depends(get_db)
):
    """Build and send briefs for all unsent items in an album via Telegram.

    For each unsent item:
    - fav: sends the inspiration's thumbnail + consignes as caption
    - fus: sends the fusion concept + source consignes

    Messages go to the persona's Telegram group/topic 'veille'.
    After sending, items are marked as sent.
    """
    album = await service.get_album(db, album_id)
    if not album:
        raise HTTPException(404, "album not found")

    # Get all unsent items
    from app.services import telegram as tg_svc

    items_q = select(AlbumItem).where(
        AlbumItem.album_id == album_id,
        AlbumItem.sent == False,  # noqa: E712
    ).order_by(AlbumItem.created_at)
    items_result = await db.execute(items_q)
    unsent_items = items_result.scalars().all()

    if not unsent_items:
        return {"ok": True, "sent": 0, "detail": "no unsent items"}

    # Get persona
    from app.models.persona import Persona  # keep local — circular import guard
    persona = await db.get(Persona, album.persona_id)
    if not persona:
        raise HTTPException(400, "album has no persona")

    tg = persona.telegram or {}
    if not tg.get("groupe") and not tg.get("chat_id"):
        raise HTTPException(400, "persona not linked to Telegram")

    # Determine chat_id and topic_id
    chat_id = tg.get("groupe") or tg["chat_id"]
    topics = tg.get("topics", {})
    topic_id = topics.get("veille") or tg.get("topic")

    results = []
    base_url = "https://api.scalelab.win"
    FIELD_LABELS = {
        "hook": "Hook", "pose": "Pose", "angle": "Angle",
        "ambiance": "Ambiance", "decor": "Décor", "cta": "CTA",
        "montage": "Montage", "format": "Format", "why": "Pourquoi ça marche",
    }
    CIRCLED = ["⓪", "①", "②", "③", "④", "⑤", "⑥", "⑦", "⑧", "⑨", "⑩"]

    for item in unsent_items:
        try:
            if item.kind == "fav":
                ins = await db.get(Inspiration, UUID(item.ref))
                if not ins:
                    results.append({"ref": item.ref, "ok": False, "error": "inspiration not found"})
                    continue

                fav_q = select(Favorite).where(Favorite.inspiration_id == UUID(item.ref))
                fav = (await db.execute(fav_q)).scalars().first()
                meta = (fav.meta if fav else None) or {}

                src = await db.get(VeilleSource, ins.source_id) if ins.source_id else None
                handle = src.handle if src else "?"

                # Collect all media URLs (thumb + carousel)
                media_urls = []
                carousel = ins.carousel_urls or []
                n_media = len(carousel) if carousel else (1 if ins.thumbnail_url else 0)

                if carousel:
                    for k, curl in enumerate(carousel):
                        media_urls.append({"url": curl, "type": "photo", "tag": k + 1})
                elif ins.thumbnail_url:
                    media_urls.append({"url": ins.thumbnail_url, "type": "photo", "tag": 1})

                # Add video if present
                if ins.video_url:
                    media_urls.append({"url": ins.video_url, "type": "video", "tag": n_media + 1 if carousel else 1})

                # Build caption with per-media consignes
                media_label = f"{n_media} média{'s' if n_media > 1 else ''}" if n_media else ""
                lines = [f"<b>@{handle}</b>" + (f" · {media_label}" if media_label else "")]
                lines.append("")

                # Per-media consignes — each line prefixed with circled number
                fields_0 = meta.get("fields", {})
                mf = meta.get("mf", {})

                for k in range(max(1, n_media)):
                    tag = CIRCLED[k + 1] if k + 1 < len(CIRCLED) else f"#{k + 1}"
                    cur_fields = fields_0 if k == 0 else mf.get(str(k), {})
                    for fk, fl in FIELD_LABELS.items():
                        v = cur_fields.get(fk, "")
                        if v and str(v).strip():
                            lines.append(f"{tag} <b>{fl}</b> · {v}")

                if ins.url:
                    # Clean URL for display
                    short_url = ins.url.replace("https://www.", "").replace("https://", "")
                    lines.append(f"\n↗ {short_url}")

                caption = "\n".join(lines)

                # Tag media with ffmpeg and send as group
                if len(media_urls) > 1:
                    from app.services.media_tag import prepare_tagged_media
                    tagged = await prepare_tagged_media(media_urls)
                    if tagged:
                        tg_media = []
                        for i, t in enumerate(tagged):
                            m = {"type": t["type"], "media": t["path"]}
                            if i == 0:
                                m["caption"] = caption[:1024]
                                m["parse_mode"] = "HTML"
                            tg_media.append(m)
                        r = await tg_svc.send_media_group(
                            db, chat_id=chat_id, media=tg_media, topic_id=topic_id,
                        )
                        # Cleanup temp files
                        import shutil, os
                        tmp_dir = os.path.dirname(tagged[0]["path"])
                        shutil.rmtree(tmp_dir, ignore_errors=True)
                        results.append({"ref": item.ref, "kind": "fav_group", **r})
                    else:
                        r = await tg_svc.send_message(
                            db, chat_id=chat_id, text=caption, topic_id=topic_id,
                        )
                        results.append({"ref": item.ref, "kind": "fav_text", **r})
                elif media_urls:
                    # Single media
                    url = media_urls[0]["url"]
                    if url.startswith("/media/"):
                        url = base_url + url
                    if media_urls[0]["type"] == "video":
                        r = await tg_svc.send_video(
                            db, chat_id=chat_id, video=url,
                            caption=caption[:1024], topic_id=topic_id,
                        )
                    else:
                        r = await tg_svc.send_photo(
                            db, chat_id=chat_id, photo=url,
                            caption=caption[:1024], topic_id=topic_id,
                        )
                    results.append({"ref": item.ref, "kind": "fav", **r})
                else:
                    r = await tg_svc.send_message(
                        db, chat_id=chat_id, text=caption, topic_id=topic_id,
                    )
                    results.append({"ref": item.ref, "kind": "fav_text", **r})

            elif item.kind == "fus":
                fusion = await db.get(Fusion, UUID(item.ref))
                if not fusion:
                    results.append({"ref": item.ref, "ok": False, "error": "fusion not found"})
                    continue

                # Collect source media
                media_urls = []
                for i, src_data in enumerate(fusion.sources or []):
                    post_id = src_data.get("post")
                    if not post_id:
                        continue
                    ins = await db.get(Inspiration, UUID(post_id))
                    if not ins:
                        continue
                    media_idx = src_data.get("media", 0)
                    carousel = ins.carousel_urls or []
                    if carousel and media_idx < len(carousel):
                        media_urls.append({"url": carousel[media_idx], "type": "photo", "tag": i + 1})
                    elif ins.thumbnail_url:
                        media_urls.append({"url": ins.thumbnail_url, "type": "photo", "tag": i + 1})

                # Build caption
                n_src = len(fusion.sources or [])
                lines = [f"<b>Fusion · {fusion.name}</b> · {n_src} sources"]

                idea = fusion.idea or {}
                if idea.get("concept"):
                    lines.append(f"\n{idea['concept']}")
                lines.append("")

                for i, src_data in enumerate(fusion.sources or []):
                    post_id = src_data.get("post")
                    if not post_id:
                        continue
                    tag = CIRCLED[i + 1] if i + 1 < len(CIRCLED) else f"#{i + 1}"
                    ins = await db.get(Inspiration, UUID(post_id))
                    # Consignes from takes
                    fav_q2 = select(Favorite).where(Favorite.inspiration_id == UUID(post_id))
                    fav2 = (await db.execute(fav_q2)).scalars().first()
                    fav_meta = (fav2.meta if fav2 else None) or {}
                    media_idx = src_data.get("media", 0)
                    cur_fields = fav_meta.get("fields", {}) if media_idx == 0 else fav_meta.get("mf", {}).get(str(media_idx), {})
                    for take in src_data.get("takes", []):
                        note = (src_data.get("notes") or {}).get(take, "")
                        val = note or cur_fields.get(take, "")
                        label = FIELD_LABELS.get(take, take)
                        if val:
                            lines.append(f"{tag} <b>{label}</b> · {val}")

                caption = "\n".join(lines)

                # Send fusion with tagged media group
                if len(media_urls) > 1:
                    from app.services.media_tag import prepare_tagged_media
                    tagged = await prepare_tagged_media(media_urls)
                    if tagged:
                        tg_media = []
                        for i, t in enumerate(tagged):
                            m = {"type": t["type"], "media": t["path"]}
                            if i == 0:
                                m["caption"] = caption[:1024]
                                m["parse_mode"] = "HTML"
                            tg_media.append(m)
                        r = await tg_svc.send_media_group(
                            db, chat_id=chat_id, media=tg_media, topic_id=topic_id,
                        )
                        import shutil, os
                        tmp_dir = os.path.dirname(tagged[0]["path"])
                        shutil.rmtree(tmp_dir, ignore_errors=True)
                        results.append({"ref": item.ref, "kind": "fus_group", **r})
                    else:
                        r = await tg_svc.send_message(
                            db, chat_id=chat_id, text=caption, topic_id=topic_id,
                        )
                        results.append({"ref": item.ref, "kind": "fus_text", **r})
                else:
                    r = await tg_svc.send_message(
                        db, chat_id=chat_id, text=caption, topic_id=topic_id,
                    )
                    results.append({"ref": item.ref, "kind": "fus_text", **r})

        except Exception as e:
            logger.error("Error sending brief for item %s: %s", item.ref, e)
            results.append({"ref": item.ref, "ok": False, "error": str(e)[:100]})

    # Mark all as sent
    sent_count = await service.mark_album_items_sent(db, album_id)

    return {
        "ok": True,
        "sent": sent_count,
        "results": results,
    }


# --- AI endpoints -----------------------------------------------------------


@router.post("/ai/describe-media")
async def ai_describe_media(
    inspiration_id: UUID = Query(...),
    media_index: int = Query(0),
    db: AsyncSession = Depends(get_db),
):
    """Describe a media using AI vision (Llama 3.2 Vision).

    Returns a text description of the image for brief consignes.
    """
    from app.services.ai_vision import describe_media

    ins = await db.get(Inspiration, inspiration_id)
    if not ins:
        raise HTTPException(404, "inspiration not found")

    # Get the right image URL
    carousel = ins.carousel_urls or []
    if carousel and media_index < len(carousel):
        image_url = carousel[media_index]
    elif ins.thumbnail_url:
        image_url = ins.thumbnail_url
    else:
        raise HTTPException(400, "no media available for this inspiration")

    # Get source for context
    src = await db.get(VeilleSource, ins.source_id) if ins.source_id else None
    context = ""
    if src and src.niche_labels:
        context = ", ".join(src.niche_labels[:3])

    description = await describe_media(image_url, context=context)
    if not description:
        raise HTTPException(502, "AI vision service unavailable")

    return {"ok": True, "description": description}


@router.post("/ai/fusion-concept")
async def ai_fusion_concept(
    fusion_id: UUID = Query(...),
    db: AsyncSession = Depends(get_db),
):
    """Generate a creative concept for a fusion using AI (Llama 3.1 8B)."""
    from app.services.ai_vision import generate_fusion_concept
    from sqlalchemy.orm.attributes import flag_modified

    fusion = await db.get(Fusion, fusion_id)
    if not fusion:
        raise HTTPException(404, "fusion not found")

    # Build source data for the AI
    sources_data = []
    for src_data in (fusion.sources or []):
        post_id = src_data.get("post")
        if not post_id:
            continue
        ins = await db.get(Inspiration, UUID(post_id))
        if not ins:
            continue
        src_acc = await db.get(VeilleSource, ins.source_id) if ins and ins.source_id else None

        # Get favorite meta for consignes
        fav_q = select(Favorite).where(Favorite.inspiration_id == UUID(post_id))
        fav = (await db.execute(fav_q)).scalars().first()
        fav_meta = (fav.meta if fav else None) or {}
        media_idx = src_data.get("media", 0)
        cur_fields = fav_meta.get("fields", {}) if media_idx == 0 else fav_meta.get("mf", {}).get(str(media_idx), {})

        # Get the right description for this specific media
        descs = fav_meta.get("descs", [])
        desc = descs[media_idx] if media_idx < len(descs) else fav_meta.get("desc", "")

        sources_data.append({
            "handle": src_acc.handle if src_acc else "?",
            "media_index": media_idx,
            "fields": cur_fields,
            "description": desc,
            "takes": src_data.get("takes", []),
            "notes": src_data.get("notes", {}),
        })

    concept = await generate_fusion_concept(sources_data, fusion_name=fusion.name)
    if not concept:
        raise HTTPException(502, "AI service unavailable")

    # Save concept to fusion
    fusion.idea = concept
    flag_modified(fusion, "idea")
    await db.commit()

    return {"ok": True, "idea": concept}
