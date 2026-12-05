from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db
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
