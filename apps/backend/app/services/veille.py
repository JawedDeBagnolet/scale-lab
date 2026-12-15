import os
from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from sqlalchemy.orm.attributes import flag_modified

from app.models.veille import Album, AlbumItem, Favorite, Fusion, Inspiration, Snipe, VeilleSource
from app.schemas.veille import (
    AlbumCreate,
    FavoriteCreate,
    FusionCreate,
    SnipeCreate,
    VeilleOverview,
    VeilleSourceCreate,
)

# Media storage directory
_MEDIA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "media", "thumbs")
os.makedirs(_MEDIA_DIR, exist_ok=True)


# --- Sources ----------------------------------------------------------------

async def list_sources(
    db: AsyncSession,
    *,
    plateforme: str | None = None,
    niche_id: int | None = None,
    active: bool | None = None,
    limit: int = 150,
    offset: int = 0,
) -> Sequence[VeilleSource]:
    q = select(VeilleSource).order_by(VeilleSource.handle)
    if plateforme:
        q = q.where(VeilleSource.plateforme == plateforme)
    if niche_id is not None:
        q = q.where(VeilleSource.niche_id == niche_id)
    if active is not None:
        q = q.where(VeilleSource.active == active)
    q = q.limit(limit).offset(offset)
    result = await db.execute(q)
    return result.scalars().all()


async def get_source(db: AsyncSession, source_id: UUID) -> VeilleSource | None:
    return await db.get(VeilleSource, source_id)


async def create_source(db: AsyncSession, data: VeilleSourceCreate) -> VeilleSource:
    obj = VeilleSource(**data.model_dump())
    db.add(obj)
    await db.commit()
    await db.refresh(obj)
    return obj


async def update_source(db: AsyncSession, source: VeilleSource, data: dict) -> VeilleSource:
    for k, v in data.items():
        setattr(source, k, v)
    await db.commit()
    await db.refresh(source)
    return source


async def delete_source(db: AsyncSession, source: VeilleSource) -> None:
    await db.delete(source)
    await db.commit()


# --- Inspirations -----------------------------------------------------------

async def list_inspirations(
    db: AsyncSession,
    *,
    source_id: UUID | None = None,
    status: str | None = None,
    media_type: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> Sequence[Inspiration]:
    q = select(Inspiration).order_by(Inspiration.saved_at.desc())
    if source_id is not None:
        q = q.where(Inspiration.source_id == source_id)
    if status:
        q = q.where(Inspiration.status == status)
    if media_type:
        q = q.where(Inspiration.media_type == media_type)
    q = q.limit(limit).offset(offset)
    result = await db.execute(q)
    return result.scalars().all()


async def get_inspiration(db: AsyncSession, insp_id: UUID) -> Inspiration | None:
    return await db.get(Inspiration, insp_id)


async def update_inspiration(db: AsyncSession, insp: Inspiration, data: dict) -> Inspiration:
    for k, v in data.items():
        setattr(insp, k, v)
    await db.commit()
    await db.refresh(insp)
    return insp


# --- Favorites --------------------------------------------------------------

async def list_favorites(
    db: AsyncSession,
    *,
    album_id: UUID | None = None,
) -> Sequence[Favorite]:
    q = select(Favorite).order_by(Favorite.created_at.desc())
    if album_id is not None:
        q = q.where(Favorite.album_id == album_id)
    result = await db.execute(q)
    return result.scalars().all()


async def get_favorite(db: AsyncSession, fav_id: UUID) -> Favorite | None:
    return await db.get(Favorite, fav_id)


async def add_favorite(db: AsyncSession, data: FavoriteCreate) -> Favorite:
    obj = Favorite(**data.model_dump())
    db.add(obj)
    await db.commit()
    await db.refresh(obj)
    return obj


async def update_favorite(db: AsyncSession, fav: Favorite, data: dict) -> Favorite:
    for k, v in data.items():
        if k == "meta" and v is not None:
            # Merge meta dict instead of replacing
            cur = fav.meta or {}
            cur.update(v)
            fav.meta = cur
            flag_modified(fav, "meta")
        else:
            setattr(fav, k, v)
    await db.commit()
    await db.refresh(fav)
    return fav


async def remove_favorite(db: AsyncSession, fav: Favorite) -> None:
    await db.delete(fav)
    await db.commit()


# --- Fusions ----------------------------------------------------------------

async def list_fusions(db: AsyncSession) -> Sequence[Fusion]:
    result = await db.execute(
        select(Fusion).order_by(Fusion.created_at.desc())
    )
    return result.scalars().all()


async def get_fusion(db: AsyncSession, fusion_id: UUID) -> Fusion | None:
    return await db.get(Fusion, fusion_id)


async def create_fusion(db: AsyncSession, data: FusionCreate) -> Fusion:
    obj = Fusion(**data.model_dump())
    db.add(obj)
    await db.commit()
    await db.refresh(obj)
    return obj


async def update_fusion(db: AsyncSession, fusion: Fusion, data: dict) -> Fusion:
    for k, v in data.items():
        setattr(fusion, k, v)
        if k in ("sources", "idea"):
            flag_modified(fusion, k)
    await db.commit()
    await db.refresh(fusion)
    return fusion


async def delete_fusion(db: AsyncSession, fusion: Fusion) -> None:
    await db.delete(fusion)
    await db.commit()


# --- Snipes -----------------------------------------------------------------

async def list_snipes(
    db: AsyncSession,
    *,
    status: str | None = None,
    priority: str | None = None,
    persona_id: UUID | None = None,
) -> Sequence[Snipe]:
    q = select(Snipe).order_by(Snipe.created_at.desc())
    if status:
        q = q.where(Snipe.status == status)
    if priority:
        q = q.where(Snipe.priority == priority)
    if persona_id is not None:
        q = q.where(Snipe.target_persona_id == persona_id)
    result = await db.execute(q)
    return result.scalars().all()


async def get_snipe(db: AsyncSession, snipe_id: UUID) -> Snipe | None:
    return await db.get(Snipe, snipe_id)


async def create_snipe(db: AsyncSession, data: SnipeCreate) -> Snipe:
    obj = Snipe(**data.model_dump())
    db.add(obj)
    await db.commit()
    await db.refresh(obj)
    return obj


async def update_snipe(db: AsyncSession, snipe: Snipe, data: dict) -> Snipe:
    for k, v in data.items():
        setattr(snipe, k, v)
    await db.commit()
    await db.refresh(snipe)
    return snipe


# --- Albums -----------------------------------------------------------------

async def list_albums(
    db: AsyncSession,
    *,
    persona_id: UUID | None = None,
) -> list[dict]:
    q = select(Album).order_by(Album.name)
    if persona_id is not None:
        q = q.where(Album.persona_id == persona_id)
    result = await db.execute(q)
    albums = result.scalars().all()
    # Fetch all items in one query
    album_ids = [a.id for a in albums]
    if album_ids:
        items_q = select(AlbumItem).where(
            AlbumItem.album_id.in_(album_ids)
        ).order_by(AlbumItem.created_at)
        items_result = await db.execute(items_q)
        all_items = items_result.scalars().all()
    else:
        all_items = []
    items_by_album: dict[UUID, list] = {}
    for item in all_items:
        items_by_album.setdefault(item.album_id, []).append(item)
    # Build response with items
    out = []
    for a in albums:
        d = {
            "id": a.id,
            "name": a.name,
            "description": a.description,
            "persona_id": a.persona_id,
            "items": items_by_album.get(a.id, []),
            "created_at": a.created_at,
            "updated_at": a.updated_at,
        }
        out.append(d)
    return out


async def get_album(db: AsyncSession, album_id: UUID) -> Album | None:
    return await db.get(Album, album_id)


async def create_album(db: AsyncSession, data: AlbumCreate) -> Album:
    obj = Album(**data.model_dump())
    db.add(obj)
    await db.commit()
    await db.refresh(obj)
    return obj


async def update_album(db: AsyncSession, album: Album, data: dict) -> Album:
    for k, v in data.items():
        setattr(album, k, v)
    await db.commit()
    await db.refresh(album)
    return album


async def delete_album(db: AsyncSession, album: Album) -> None:
    # Delete items first
    await db.execute(
        select(AlbumItem).where(AlbumItem.album_id == album.id)
    )
    from sqlalchemy import delete as sql_delete
    await db.execute(
        sql_delete(AlbumItem).where(AlbumItem.album_id == album.id)
    )
    await db.delete(album)
    await db.commit()


# --- Album Items ------------------------------------------------------------

async def add_album_item(
    db: AsyncSession, album_id: UUID, kind: str, ref: str
) -> AlbumItem:
    # Check if already exists
    existing = await db.execute(
        select(AlbumItem).where(
            AlbumItem.album_id == album_id,
            AlbumItem.kind == kind,
            AlbumItem.ref == ref,
        )
    )
    item = existing.scalars().first()
    if item:
        return item  # Already in album
    obj = AlbumItem(album_id=album_id, kind=kind, ref=ref)
    db.add(obj)
    await db.commit()
    await db.refresh(obj)
    return obj


async def remove_album_item(
    db: AsyncSession, album_id: UUID, kind: str, ref: str
) -> bool:
    result = await db.execute(
        select(AlbumItem).where(
            AlbumItem.album_id == album_id,
            AlbumItem.kind == kind,
            AlbumItem.ref == ref,
        )
    )
    item = result.scalars().first()
    if not item:
        return False
    await db.delete(item)
    await db.commit()
    return True


async def mark_album_items_sent(
    db: AsyncSession, album_id: UUID
) -> int:
    result = await db.execute(
        select(AlbumItem).where(
            AlbumItem.album_id == album_id,
            AlbumItem.sent == False,  # noqa: E712
        )
    )
    items = result.scalars().all()
    for item in items:
        item.sent = True
    await db.commit()
    return len(items)


# --- Scan (IG) --------------------------------------------------------------

import asyncio
import logging
import time
from datetime import datetime, timezone

_scan_logger = logging.getLogger("veille.scan")


def _fmt_dur(seconds: int) -> str:
    """Format duration in seconds to a readable string (e.g. '2 min 30 s')."""
    if seconds < 60:
        return f"{seconds} s"
    m, s = divmod(seconds, 60)
    if m < 60:
        return f"{m} min" if s == 0 else f"{m} min {s} s"
    h, m = divmod(m, 60)
    return f"{h} h {m} min"


async def _build_feed_client(client):
    """Build an IGApiClient from the scraper client's session."""
    from app.services.ig_api import IGApiClient
    return IGApiClient(
        authorization=client.authorization,
        mid=client.mid,
        ig_did=client.ig_did,
        ds_user_id=client.ds_user_id,
        user_agent=client.user_agent,
        www_claim=client.www_claim,
        extra_headers=client.extra_headers,
        proxy_url=client.proxy_url,
    )


async def _resolve_user(client, username: str) -> dict | None:
    """Resolve username → user dict with pk, or None."""
    results = await client.search_users(username, count=1)
    user = None
    for r in results:
        if r.get("username", "").lower() == username:
            user = r
            break
    if not user and results:
        user = results[0]
    if not user:
        return None
    user_pk = str(user.get("pk", user.get("id", "")))
    if not user_pk:
        return None
    try:
        full_info = await client.get_user_info(user_pk)
        if full_info:
            user = {**user, **full_info}
    except Exception as e:
        _scan_logger.warning("get_user_info failed for @%s: %s", username, str(e)[:80])
    user["_pk"] = user_pk
    return user


async def _upsert_source(db, username: str, user: dict, stats: dict) -> VeilleSource:
    """Upsert a VeilleSource, return the source object. Updates stats counters."""
    q = select(VeilleSource).where(VeilleSource.handle == username, VeilleSource.plateforme == "ig")
    existing = (await db.execute(q)).scalar_one_or_none()
    profile_pic = user.get("hd_profile_pic_url") or user.get("profile_pic_url", "")
    user_pk = user["_pk"]

    if existing:
        existing.user_pk = user_pk
        existing.full_name = user.get("full_name", "")
        existing.profile_pic_url = profile_pic
        existing.follower_count = user.get("follower_count", 0)
        existing.following_count = user.get("following_count", 0)
        existing.is_verified = user.get("is_verified", False)
        existing.biography = user.get("biography", "")
        existing.last_checked = datetime.now(timezone.utc)
        existing.active = True
        stats["sources_updated"] += 1
        return existing
    else:
        source = VeilleSource(
            handle=username, plateforme="ig", user_pk=user_pk,
            full_name=user.get("full_name", ""),
            profile_pic_url=profile_pic,
            follower_count=user.get("follower_count", 0),
            following_count=user.get("following_count", 0),
            is_verified=user.get("is_verified", False),
            biography=user.get("biography", ""),
            last_checked=datetime.now(timezone.utc), active=True,
        )
        db.add(source)
        stats["sources_created"] += 1
        return source


async def _fetch_feed_items(feed_client, user_pk: str, per_source: int) -> list[dict]:
    """Fetch regular feed + reels feed, deduped by pk."""
    all_items = []
    seen_pks = set()

    # Regular feed
    max_id = None
    pages = max(1, per_source // 12)
    for page in range(pages):
        params = {"count": 12}
        if max_id:
            params["max_id"] = max_id
        try:
            raw = await feed_client._get(f"/api/v1/feed/user/{user_pk}/", params)
        except Exception as e:
            _scan_logger.warning("feed error pk=%s page %d: %s", user_pk, page, str(e)[:80])
            break
        items = raw.get("items", [])
        for item in items:
            ipk = str(item.get("pk", ""))
            if ipk and ipk not in seen_pks:
                seen_pks.add(ipk)
                all_items.append(item)
        if not raw.get("more_available") or not items:
            break
        max_id = raw.get("next_max_id")
        await asyncio.sleep(1)

    # Reels feed
    try:
        reels_raw = await feed_client._post(
            "/api/v1/clips/user/",
            data={"target_user_id": user_pk, "page_size": per_source},
        )
        for ri in reels_raw.get("items", []):
            media = ri.get("media", ri)
            rpk = str(media.get("pk", ""))
            if rpk and rpk not in seen_pks:
                seen_pks.add(rpk)
                all_items.append(media)
    except Exception as e:
        _scan_logger.warning("reels feed error pk=%s: %s", user_pk, str(e)[:80])

    return all_items


async def _download_thumb(url: str, filename: str) -> str | None:
    """Download an image from IG/Threads CDN and upload to R2 for permanent storage.

    Falls back to local disk if R2 upload fails.
    Returns the permanent URL (R2 or local).
    """
    if not url:
        return None

    # Check if already on R2 (permanent URL)
    if "/media/shared/" in url or "/media/p/" in url:
        return url

    # Check local fallback
    path = os.path.join(_MEDIA_DIR, filename)
    if os.path.exists(path):
        # Already downloaded locally — try to migrate to R2
        try:
            with open(path, "rb") as f:
                data = f.read()
            r2_url = await _upload_to_r2(data, filename)
            if r2_url:
                return r2_url
        except Exception:
            pass
        return f"/media/thumbs/{filename}"

    try:
        import httpx
        async with httpx.AsyncClient(timeout=8, follow_redirects=True) as client:
            resp = await client.get(url)
            if resp.status_code == 200 and len(resp.content) > 500:
                # Try R2 first (permanent)
                r2_url = await _upload_to_r2(resp.content, filename)
                if r2_url:
                    return r2_url

                # Fallback: save locally
                with open(path, "wb") as f:
                    f.write(resp.content)
                return f"/media/thumbs/{filename}"
    except Exception:
        pass
    return None


async def _upload_to_r2(data: bytes, filename: str) -> str | None:
    """Upload image bytes to R2 via the gateway. Returns permanent URL or None."""
    try:
        import httpx
        from app.config import settings

        gateway_url = os.environ.get("GATEWAY_URL", "https://api.scalelab.win")
        api_secret = settings.api_secret

        async with httpx.AsyncClient(timeout=15, verify=False) as client:
            resp = await client.post(
                f"{gateway_url}/api/upload/media",
                headers={"Authorization": f"Bearer {api_secret}"},
                files={"file": (filename, data, "image/jpeg")},
            )
            if resp.status_code in (200, 201):
                result = resp.json()
                return result.get("url")
            _scan_logger.warning("R2 upload failed for %s: HTTP %d", filename, resp.status_code)
    except Exception as e:
        _scan_logger.warning("R2 upload error for %s: %s", filename, str(e)[:80])
    return None


async def _download_video(url: str, filename: str) -> str | None:
    """Download a video from IG CDN and save to media/videos/. Returns local path or None."""
    if not url:
        return None
    vid_dir = os.path.join(os.path.dirname(_MEDIA_DIR), "videos")
    os.makedirs(vid_dir, exist_ok=True)
    path = os.path.join(vid_dir, filename)
    if os.path.exists(path):
        return f"/media/videos/{filename}"
    try:
        import httpx
        async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:
            resp = await client.get(url)
            if resp.status_code == 200 and len(resp.content) > 1000:
                with open(path, "wb") as f:
                    f.write(resp.content)
                return f"/media/videos/{filename}"
    except Exception:
        pass
    return None


async def _save_media(pk: str, thumb_url: str, carousel_urls: list[str] | None, video_url: str | None = None) -> tuple[str, list[str] | None, str | None]:
    """Download thumbnail + carousel images + video, return local paths."""
    import asyncio
    local_thumb = await _download_thumb(thumb_url, f"{pk}.jpg") or thumb_url
    local_carousel = None
    if carousel_urls:
        tasks = [_download_thumb(u, f"{pk}_{i}.jpg") for i, u in enumerate(carousel_urls)]
        results = await asyncio.gather(*tasks)
        local_carousel = [r or carousel_urls[i] for i, r in enumerate(results)]
    local_video = None
    if video_url:
        local_video = await _download_video(video_url, f"{pk}.mp4")
    return local_thumb, local_carousel, local_video


async def _process_items(db, source, all_items: list[dict], cutoff: int, stats: dict):
    """Process feed items: upsert inspirations + extract audio."""
    from app.models.posting import Sound
    media_type_map = {1: "photo", 2: "video", 8: "carousel"}

    existing_pks_q = select(Inspiration.media_pk).where(Inspiration.source_id == source.id)
    existing_pks_r = await db.execute(existing_pks_q)
    existing_pks = {str(r) for r in existing_pks_r.scalars().all() if r}

    for item in all_items:
        pk = str(item.get("pk", ""))
        taken_at = item.get("taken_at", 0)
        if not pk or taken_at < cutoff:
            continue
        stats["posts_found"] += 1

        # Extract audio for OFM
        try:
            _cm = item.get("clips_metadata") or {}
            _mi = _cm.get("music_info") or {}
            _ma = _mi.get("music_asset_info") or {}
            _oc = _cm.get("original_sound_info") or {}
            _audio_id = str(_ma.get("audio_cluster_id", "")) if _ma.get("audio_cluster_id") else None
            _is_original = bool(_oc.get("original_audio_title"))
            if _audio_id and not _is_original:
                eq = select(Sound).where(Sound.ig_id == _audio_id)
                er = await db.execute(eq)
                es = er.scalar_one_or_none()
                if es:
                    es.ofm_score = (es.ofm_score or 0) + 1
                else:
                    db.add(Sound(
                        ig_id=_audio_id, title=_ma.get("title", ""),
                        artist=_ma.get("display_artist", ""),
                        cover_url=_ma.get("cover_artwork_uri") or _ma.get("cover_artwork_thumbnail_uri", ""),
                        preview_url=_ma.get("fast_start_progressive_download_url") or _ma.get("progressive_download_url", ""),
                        duration_ms=_ma.get("duration_in_ms", 0),
                        use_count=0, ofm_score=1, source="veille",
                    ))
        except Exception:
            pass

        if pk in existing_pks:
            upd_q = select(Inspiration).where(Inspiration.media_pk == pk)
            upd_r = await db.execute(upd_q)
            existing_insp = upd_r.scalar_one_or_none()
            if existing_insp:
                existing_insp.views = item.get("play_count", 0) or 0
                existing_insp.likes = item.get("like_count", 0) or 0
                existing_insp.comments = item.get("comment_count", 0) or 0
                existing_insp.shares = item.get("reshare_count", 0) or 0
                if not existing_insp.audio_title:
                    _ecm = item.get("clips_metadata") or {}
                    _emi = _ecm.get("music_info") or {}
                    _ema = _emi.get("music_asset_info") or {}
                    _eoc = _ecm.get("original_sound_info") or {}
                    _e_is_orig = bool(_eoc.get("original_audio_title"))
                    _e_aid = str(_ema.get("audio_cluster_id", "")) if _ema.get("audio_cluster_id") else None
                    _e_title = _ema.get("title", "") if not _e_is_orig else (_eoc.get("original_audio_title") or "Son original")
                    _e_artist = _ema.get("display_artist", "") if not _e_is_orig else ""
                    if _e_is_orig:
                        _e_aid = None
                    existing_insp.audio_cluster_id = _e_aid
                    existing_insp.audio_title = _e_title or None
                    existing_insp.audio_artist = _e_artist or None
                    existing_insp.is_original_audio = _e_is_orig
            continue

        code = item.get("code", "")
        caption_obj = item.get("caption") or {}
        caption_text = caption_obj.get("text", "") if isinstance(caption_obj, dict) else ""
        mt = media_type_map.get(item.get("media_type"), "photo")
        if item.get("play_count") is not None and mt == "video":
            mt = "reel"
        thumb = ""
        candidates = item.get("image_versions2", {}).get("candidates", [])
        if candidates:
            thumb = candidates[0].get("url", "")
        vid_url = None
        if item.get("video_versions"):
            vid_url = item["video_versions"][0].get("url")
        carousel = None
        if item.get("carousel_media"):
            carousel = [c.get("image_versions2", {}).get("candidates", [{}])[0].get("url", "") for c in item["carousel_media"] if c.get("image_versions2", {}).get("candidates")]
        url = f"https://www.instagram.com/reel/{code}/" if mt in ("reel", "video") else f"https://www.instagram.com/p/{code}/"
        _cm = item.get("clips_metadata") or {}
        _mi = _cm.get("music_info") or {}
        _ma = _mi.get("music_asset_info") or {}
        _oc = _cm.get("original_sound_info") or {}
        _audio_id = str(_ma.get("audio_cluster_id", "")) if _ma.get("audio_cluster_id") else None
        _is_original = bool(_oc.get("original_audio_title"))
        _audio_title = _ma.get("title", "") if not _is_original else (_oc.get("original_audio_title") or "Son original")
        _audio_artist = _ma.get("display_artist", "") if not _is_original else ""
        if _is_original:
            _audio_id = None
        # Download and store media locally (no more expired CDN URLs)
        local_thumb, local_carousel, local_video = await _save_media(pk, thumb, carousel, vid_url)

        db.add(Inspiration(
            source_id=source.id, url=url, media_type=mt, caption=caption_text,
            media_pk=pk, shortcode=code,
            views=item.get("play_count", 0) or 0, likes=item.get("like_count", 0) or 0,
            comments=item.get("comment_count", 0) or 0, shares=item.get("reshare_count", 0) or 0,
            engagement=item.get("like_count", 0) or 0,
            thumbnail_url=local_thumb, video_url=local_video or vid_url, carousel_urls=local_carousel, taken_at=taken_at,
            audio_cluster_id=_audio_id, audio_title=_audio_title or None,
            audio_artist=_audio_artist or None, is_original_audio=_is_original, status="new",
        ))
        stats["posts_new"] += 1


async def _fetch_new_following(feed_client, user_pk: str, count: int, known_handles: set) -> list[dict]:
    """Fetch following list, return up to `count` NEW users (not in known_handles)."""
    new_users = []
    max_id = None
    while len(new_users) < count:
        try:
            result = await feed_client.get_following(user_pk, count=50, max_id=max_id)
        except Exception as e:
            _scan_logger.warning("get_following failed pk=%s: %s", user_pk, str(e)[:80])
            break
        users = result.get("users", [])
        if not users:
            break
        for u in users:
            uname = u.get("username", "").lower()
            if uname and uname not in known_handles and not u.get("is_private", False):
                new_users.append(u)
                known_handles.add(uname)
                if len(new_users) >= count:
                    break
        if not result.get("has_more"):
            break
        max_id = result.get("next_max_id")
        await asyncio.sleep(1)
    return new_users


async def _build_scraper_pool(db):
    """Load all available scraper clients into a round-robin pool."""
    from sqlalchemy import select as sa_select
    from app.models.compte import Compte
    from app.services.ig_api_scraper import IGScraperClient

    stmt = (
        sa_select(Compte)
        .where(
            Compte.is_scraper.is_(True),
            Compte.plateforme == "ig",
            Compte.status == "ok",
            Compte.session_data.isnot(None),
        )
        .order_by(Compte.updated_at.asc().nullsfirst())
    )
    result = await db.execute(stmt)
    comptes = result.scalars().all()

    clients = []
    for compte in comptes:
        client = IGScraperClient.from_compte(compte)
        if not client:
            continue
        # Attach proxy
        from app.services.scrapigo import get_scrapigo_client
        scrapigo = await get_scrapigo_client()
        if scrapigo:
            env = compte.env or {}
            country = env.get("proxy_country", "FR")
            proxy = await scrapigo.get_proxy_for_account(
                account_id=str(compte.id), country=country,
            )
            if proxy:
                client.proxy_url = proxy.url
        feed = await _build_feed_client(client)
        clients.append({"scraper": client, "feed": feed, "handle": compte.handle})

    return clients


class _ScraperPool:
    """Round-robin pool of scraper clients."""

    def __init__(self, pool: list[dict]):
        self._pool = pool
        self._idx = 0

    def __len__(self):
        return len(self._pool)

    def next(self):
        """Get next scraper+feed client pair (round-robin)."""
        if not self._pool:
            return None, None
        entry = self._pool[self._idx % len(self._pool)]
        self._idx += 1
        return entry["scraper"], entry["feed"]

    @property
    def handles(self):
        return [e["handle"] for e in self._pool]


# ── Active scan state (in-memory, one scan at a time) ─────────────────────
_active_scan: dict | None = None  # holds real-time progress for polling


def get_scan_status() -> dict | None:
    """Return current scan progress for the status endpoint."""
    return _active_scan


async def run_scan_background(
    seeds: list[str],
    period: int = 7,
    per_source: int = 12,
    explorer_following: int = 0,
    expansion: int = 0,
    sources_per_wave: int = 20,
    comptes_per_source: int = 10,
) -> None:
    """Background task: runs the full scan with its own DB session, commits progressively."""
    global _active_scan
    from app.db import AsyncSessionLocal

    _active_scan = {
        "phase": "starting",
        "wave": 0,
        "total_waves": expansion + 1,  # wave 0 + expansion waves
        "current_source": "",
        "sources_scanned": 0,
        "sources_total": len(seeds) + expansion * sources_per_wave,
        "sources_created": 0,
        "sources_updated": 0,
        "posts_found": 0,
        "posts_new": 0,
        "qualified": 0,
        "errors": [],
        "_start": time.time(),
    }

    try:
        async with AsyncSessionLocal() as db:
            await _run_scan_inner(db, seeds, period, per_source, explorer_following,
                                  expansion, sources_per_wave, comptes_per_source)
    except Exception as e:
        _scan_logger.error("scan background fatal: %s", str(e)[:200])
        if _active_scan:
            _active_scan["phase"] = "error"
            _active_scan["errors"].append(str(e)[:120])


async def _run_scan_inner(
    db: AsyncSession,
    seeds: list[str],
    period: int = 7,
    per_source: int = 12,
    explorer_following: int = 0,
    expansion: int = 0,
    sources_per_wave: int = 20,
    comptes_per_source: int = 10,
) -> None:
    """Core scan logic with progressive commits and live status updates."""
    global _active_scan

    pool_entries = await _build_scraper_pool(db)
    if not pool_entries:
        _active_scan["phase"] = "error"
        _active_scan["errors"].append("Aucun compte scraper disponible")
        return

    pool = _ScraperPool(pool_entries)
    _scan_logger.info("scan pool: %d scrapers available (%s)", len(pool), ", ".join(pool.handles))

    cutoff = int(time.time()) - period * 86400
    stats = _active_scan  # direct reference — mutations are visible to polling
    stats["phase"] = "scanning"

    # Build set of all known handles (to filter "new" following)
    known_q = select(VeilleSource.handle).where(VeilleSource.plateforme == "ig")
    known_r = await db.execute(known_q)
    known_handles = {h for h in known_r.scalars().all() if h}

    for s in seeds:
        known_handles.add(s.strip().lower().replace("@", ""))

    # --- Wave 0: scan seeds ---
    next_wave_pool = []
    stats["wave"] = 0

    for raw_username in seeds:
        username = raw_username.strip().lower().replace("@", "")
        if not username:
            continue
        stats["current_source"] = username
        try:
            scraper, feed = pool.next()
            user = await _resolve_user(scraper, username)
            if not user:
                stats["errors"].append(f"@{username}: compte introuvable")
                continue
            user_pk = user["_pk"]
            source = await _upsert_source(db, username, user, stats)

            items = await _fetch_feed_items(feed, user_pk, per_source)
            await _process_items(db, source, items, cutoff, stats)
            stats["sources_scanned"] += 1
            _scan_logger.info("wave 0: @%s → %d items", username, len(items))

            # Commit after each source so results appear progressively
            await db.commit()

            # Qualify this source
            await _qualify_source_inline(db, source.id)

            # Fetch following for discovery
            if explorer_following > 0:
                new_following = await _fetch_new_following(feed, user_pk, explorer_following, known_handles)
                for fu in new_following:
                    fu_name = fu.get("username", "").lower()
                    fu_pk = str(fu.get("pk", ""))
                    fq = select(VeilleSource).where(VeilleSource.handle == fu_name, VeilleSource.plateforme == "ig")
                    fe = (await db.execute(fq)).scalar_one_or_none()
                    if not fe:
                        db.add(VeilleSource(
                            handle=fu_name, plateforme="ig", user_pk=fu_pk,
                            full_name=fu.get("full_name", ""),
                            profile_pic_url=fu.get("profile_pic_url", ""),
                            is_verified=fu.get("is_verified", False),
                            last_checked=datetime.now(timezone.utc), active=True,
                        ))
                        stats["sources_created"] += 1
                    next_wave_pool.append({"username": fu_name, "user_pk": fu_pk})
                await db.commit()
                _scan_logger.info("wave 0: @%s → %d new following discovered", username, len(new_following))

            await asyncio.sleep(2)
        except Exception as e:
            _scan_logger.error("wave 0: @%s error: %s", username, str(e)[:120])
            stats["errors"].append(f"@{username}: {str(e)[:80]}")
            try:
                await db.rollback()
            except Exception:
                pass

    # Update total for progress calculation
    total_to_scan = len(seeds)
    for wave in range(1, expansion + 1):
        total_to_scan += min(len(next_wave_pool), sources_per_wave)
    stats["sources_total"] = total_to_scan

    # --- Waves 1 to N (expansion) ---
    waves_completed = 0
    for wave in range(1, expansion + 1):
        if not next_wave_pool:
            _scan_logger.info("wave %d: no candidates, stopping", wave)
            break

        stats["wave"] = wave
        wave_seeds = next_wave_pool[:sources_per_wave]
        remaining = next_wave_pool[sources_per_wave:]
        next_wave_pool = []

        _scan_logger.info("wave %d: scanning %d accounts (%d remaining for later)", wave, len(wave_seeds), len(remaining))

        for ws in wave_seeds:
            username = ws["username"]
            stats["current_source"] = username
            try:
                scraper, feed = pool.next()
                user = await _resolve_user(scraper, username)
                if not user:
                    stats["errors"].append(f"wave {wave} @{username}: introuvable")
                    continue
                user_pk = user["_pk"]
                source = await _upsert_source(db, username, user, stats)

                items = await _fetch_feed_items(feed, user_pk, per_source)
                await _process_items(db, source, items, cutoff, stats)
                stats["sources_scanned"] += 1
                _scan_logger.info("wave %d: @%s → %d items (scraper: %s)", wave, username, len(items), scraper.ds_user_id[:8] if scraper.ds_user_id else '?')

                # Commit after each source
                await db.commit()

                # Qualify this source
                await _qualify_source_inline(db, source.id)

                # Fetch following for next wave
                if wave < expansion and comptes_per_source > 0:
                    new_following = await _fetch_new_following(feed, user_pk, comptes_per_source, known_handles)
                    for fu in new_following:
                        fu_name = fu.get("username", "").lower()
                        fu_pk = str(fu.get("pk", ""))
                        fq = select(VeilleSource).where(VeilleSource.handle == fu_name, VeilleSource.plateforme == "ig")
                        fe = (await db.execute(fq)).scalar_one_or_none()
                        if not fe:
                            db.add(VeilleSource(
                                handle=fu_name, plateforme="ig", user_pk=fu_pk,
                                full_name=fu.get("full_name", ""),
                                profile_pic_url=fu.get("profile_pic_url", ""),
                                is_verified=fu.get("is_verified", False),
                                last_checked=datetime.now(timezone.utc), active=True,
                            ))
                            stats["sources_created"] += 1
                        next_wave_pool.append({"username": fu_name, "user_pk": fu_pk})
                    await db.commit()

                await asyncio.sleep(2)
            except Exception as e:
                _scan_logger.error("wave %d: @%s error: %s", wave, username, str(e)[:120])
                stats["errors"].append(f"wave {wave} @{username}: {str(e)[:80]}")
                try:
                    await db.rollback()
                except Exception:
                    pass

        waves_completed = wave

    stats["phase"] = "done"
    stats["current_source"] = ""
    _scan_logger.info(
        "✓ scan terminé — %d waves, %d sources créées, %d posts trouvés (%d nouveaux), %d qualifiés%s",
        waves_completed, stats["sources_created"],
        stats["posts_found"], stats["posts_new"], stats["qualified"],
        f", {len(stats['errors'])} erreurs" if stats["errors"] else "",
    )

    # Persist scan history in logs (so it shows in Historique even if frontend wasn't watching)
    try:
        from app.models.log import Event
        async with AsyncSessionLocal() as log_db:
            log_db.add(Event(
                module="veille",
                event_type="veille.scan",
                level="info",
                message=f"Scan: {len(seeds)} seeds, {stats['posts_found']} posts, {stats['qualified']} qualifiés",
                meta={
                    "kind": "manual",
                    "seeds": seeds,
                    "waves": waves_completed,
                    "analysed": stats["sources_scanned"],
                    "qualified": stats["qualified"],
                    "posts": stats["posts_found"],
                    "posts_new": stats["posts_new"],
                    "sources_created": stats["sources_created"],
                    "plat": "ig",
                    "dur": _fmt_dur(round(time.time() - stats.get("_start", time.time()))),
                },
            ))
            await log_db.commit()
    except Exception as e:
        _scan_logger.warning("failed to persist scan history: %s", str(e)[:80])


async def _qualify_source_inline(db: AsyncSession, source_id):
    """Qualify a source inline during scan (non-blocking on failure)."""
    global _active_scan
    try:
        from app.services.qualify import qualify_account
        result = await qualify_account(db, source_id)
        if result.get("is_model"):
            if _active_scan:
                _active_scan["qualified"] += 1
    except Exception as e:
        _scan_logger.warning("inline qualify failed for %s: %s", source_id, str(e)[:80])


# Legacy sync wrapper (kept for backward compat if needed)
async def run_scan(
    db: AsyncSession,
    seeds: list[str],
    period: int = 7,
    per_source: int = 12,
    explorer_following: int = 0,
    expansion: int = 0,
    sources_per_wave: int = 20,
    comptes_per_source: int = 10,
) -> dict:
    """Synchronous scan (blocks until done). Use run_scan_background for progressive results."""
    await _run_scan_inner(db, seeds, period, per_source, explorer_following,
                          expansion, sources_per_wave, comptes_per_source)
    s = _active_scan or {}
    return {
        "sources_created": s.get("sources_created", 0),
        "sources_updated": 0,
        "posts_found": s.get("posts_found", 0),
        "posts_new": s.get("posts_new", 0),
        "waves_completed": s.get("wave", 0),
        "errors": s.get("errors", []),
    }


# --- Scan (Threads) ---------------------------------------------------------

_active_scan_th: dict | None = None


def get_scan_status_th() -> dict | None:
    """Return current Threads scan progress for the status endpoint."""
    return _active_scan_th


async def _build_th_scraper_pool(db):
    """Load all available Threads scraper clients.

    Priority:
    1. Token files from /root/threads_tokens/ (Frida-extracted, real Threads bearers)
    2. Comptes with plateforme == "th" and valid session_data

    IMPORTANT: Threads bearer ≠ IG bearer. We MUST use dedicated Threads tokens,
    NOT IG scraper sessions.
    """
    from app.services.th_scraper import ThreadsScraperClient

    clients = []

    # 1. Token files (primary source — Frida-extracted Threads bearers)
    token_clients = ThreadsScraperClient.from_all_tokens()
    for tc in token_clients:
        # Attach proxy if Scrapigo is configured
        from app.services.scrapigo import get_scrapigo_client
        scrapigo = await get_scrapigo_client()
        if scrapigo:
            proxy = await scrapigo.get_proxy_for_account(
                account_id=tc.ds_user_id, country="FR",
            )
            if proxy:
                tc.proxy_url = proxy.url
        clients.append({"scraper": tc, "handle": f"token:{tc.ds_user_id}"})

    # 2. DB comptes with plateforme == "th" (future: mass-created Threads accounts)
    from sqlalchemy import select as sa_select
    from app.models.compte import Compte

    stmt = (
        sa_select(Compte)
        .where(
            Compte.is_scraper.is_(True),
            Compte.plateforme == "th",
            Compte.status == "ok",
            Compte.session_data.isnot(None),
        )
        .order_by(Compte.updated_at.asc().nullsfirst())
    )
    result = await db.execute(stmt)
    comptes = result.scalars().all()

    # Avoid duplicates (same ds_user_id from token file and DB)
    token_pks = {tc.ds_user_id for tc in token_clients}
    for compte in comptes:
        sd = compte.session_data or {}
        if sd.get("ds_user_id") in token_pks:
            continue  # already loaded from token file
        client = ThreadsScraperClient.from_compte(compte)
        if not client:
            continue
        from app.services.scrapigo import get_scrapigo_client
        scrapigo = await get_scrapigo_client()
        if scrapigo:
            env = compte.env or {}
            country = env.get("proxy_country", "FR")
            proxy = await scrapigo.get_proxy_for_account(
                account_id=str(compte.id), country=country,
            )
            if proxy:
                client.proxy_url = proxy.url
        clients.append({"scraper": client, "handle": compte.handle})

    return clients


class _ThScraperPool:
    """Round-robin pool of Threads scraper clients."""

    def __init__(self, pool: list[dict]):
        self._pool = pool
        self._idx = 0

    def __len__(self):
        return len(self._pool)

    def next(self):
        if not self._pool:
            return None
        entry = self._pool[self._idx % len(self._pool)]
        self._idx += 1
        return entry["scraper"]

    @property
    def handles(self):
        return [e["handle"] for e in self._pool]


async def _resolve_user_th(client, username: str) -> dict | None:
    """Resolve username → user dict with pk (for Threads)."""
    results = await client.search_users(username, count=1)
    user = None
    for r in results:
        if r.get("username", "").lower() == username:
            user = r
            break
    if not user and results:
        user = results[0]
    if not user:
        return None
    user_pk = str(user.get("pk", ""))
    if not user_pk:
        return None
    try:
        full_info = await client.get_user_info(user_pk)
        if full_info:
            user = {**user, **full_info}
    except Exception as e:
        _scan_logger.warning("th get_user_info failed for @%s: %s", username, str(e)[:80])
    user["_pk"] = user_pk
    return user


async def _upsert_source_th(db, username: str, user: dict, stats: dict) -> VeilleSource:
    """Upsert a VeilleSource for Threads."""
    q = select(VeilleSource).where(
        VeilleSource.handle == username, VeilleSource.plateforme == "th"
    )
    existing = (await db.execute(q)).scalar_one_or_none()
    profile_pic = user.get("profile_pic_url", "")
    user_pk = user["_pk"]

    if existing:
        existing.user_pk = user_pk
        existing.full_name = user.get("full_name", "")
        existing.profile_pic_url = profile_pic
        existing.follower_count = user.get("follower_count", 0)
        existing.following_count = user.get("following_count", 0)
        existing.is_verified = user.get("is_verified", False)
        existing.biography = user.get("biography", "")
        existing.last_checked = datetime.now(timezone.utc)
        existing.active = True
        stats["sources_updated"] += 1
        return existing
    else:
        source = VeilleSource(
            handle=username, plateforme="th", user_pk=user_pk,
            full_name=user.get("full_name", ""),
            profile_pic_url=profile_pic,
            follower_count=user.get("follower_count", 0),
            following_count=user.get("following_count", 0),
            is_verified=user.get("is_verified", False),
            biography=user.get("biography", ""),
            last_checked=datetime.now(timezone.utc), active=True,
        )
        db.add(source)
        stats["sources_created"] += 1
        return source


async def _process_items_th(db, source, posts: list[dict], cutoff: int, stats: dict):
    """Process Threads posts: upsert inspirations.

    Threads posts are primarily text-based with optional media.
    Key differences from IG:
    - media_type can be "text" (no media at all)
    - engagement = likes + replies + reposts + quotes
    - no audio metadata
    """
    existing_pks_q = select(Inspiration.media_pk).where(Inspiration.source_id == source.id)
    existing_pks_r = await db.execute(existing_pks_q)
    existing_pks = {str(r) for r in existing_pks_r.scalars().all() if r}

    for post in posts:
        pk = str(post.get("pk", ""))
        taken_at = post.get("taken_at", 0)
        if not pk or taken_at < cutoff:
            continue
        stats["posts_found"] += 1

        # Thread-specific metadata
        tpai = post.get("text_post_app_info", {}) or {}

        # Skip replies in veille (we want original posts only)
        if tpai.get("is_reply"):
            continue

        # Skip pinned posts (inflated stats, not organic performance)
        if post.get("is_pinned") or tpai.get("is_pinned") or post.get("should_show_pinned_badge"):
            continue

        if pk in existing_pks:
            # Update stats for existing post
            upd_q = select(Inspiration).where(Inspiration.media_pk == pk)
            upd_r = await db.execute(upd_q)
            existing_insp = upd_r.scalar_one_or_none()
            if existing_insp:
                existing_insp.likes = post.get("like_count", 0) or 0
                existing_insp.comments = tpai.get("direct_reply_count", 0)
                existing_insp.shares = tpai.get("repost_count", 0)
                # Store quotes in views field (repurposed for Threads)
                existing_insp.views = tpai.get("quote_count", 0)
            continue

        # Extract content
        caption_obj = post.get("caption") or {}
        text = caption_obj.get("text", "") if isinstance(caption_obj, dict) else ""
        code = post.get("code", "")

        # Media (optional on Threads)
        media_type = post.get("media_type", 0)
        thumb = ""
        candidates = post.get("image_versions2", {}).get("candidates", [])
        if candidates:
            thumb = candidates[0].get("url", "")

        vid_url = None
        if post.get("video_versions"):
            vid_url = post["video_versions"][0].get("url")

        carousel = None
        if post.get("carousel_media"):
            carousel = [
                c.get("image_versions2", {}).get("candidates", [{}])[0].get("url", "")
                for c in post["carousel_media"]
                if c.get("image_versions2", {}).get("candidates")
            ]

        # Determine media type
        if media_type == 8:
            mt = "carousel"
        elif media_type == 2 or vid_url:
            mt = "video"
        elif media_type == 1 and thumb:
            mt = "photo"
        else:
            mt = "text"

        url = f"https://www.threads.net/t/{code}" if code else ""

        # Download media locally (if any)
        local_thumb, local_carousel, local_video = thumb, carousel, vid_url
        if thumb or carousel:
            local_thumb, local_carousel, local_video = await _save_media(
                pk, thumb, carousel, vid_url
            )

        # Engagement for Threads: likes + replies + reposts + quotes
        engagement = (
            (post.get("like_count", 0) or 0)
            + tpai.get("direct_reply_count", 0)
            + tpai.get("repost_count", 0)
            + tpai.get("quote_count", 0)
        )

        db.add(Inspiration(
            source_id=source.id, url=url, media_type=mt, caption=text,
            media_pk=pk, shortcode=code,
            views=tpai.get("quote_count", 0),  # quotes stored in views
            likes=post.get("like_count", 0) or 0,
            comments=tpai.get("direct_reply_count", 0),
            shares=tpai.get("repost_count", 0),
            engagement=engagement,
            thumbnail_url=local_thumb, video_url=local_video,
            carousel_urls=local_carousel, taken_at=taken_at,
            status="new",
        ))
        stats["posts_new"] += 1


async def run_scan_th_background(
    seeds: list[str],
    period: int = 7,
    per_source: int = 20,
    explorer_following: int = 0,
    expansion: int = 0,
    sources_per_wave: int = 20,
) -> None:
    """Background Threads scan with progressive commits."""
    global _active_scan_th
    from app.db import AsyncSessionLocal

    _active_scan_th = {
        "phase": "starting",
        "wave": 0,
        "total_waves": expansion + 1,
        "current_source": "",
        "sources_scanned": 0,
        "sources_total": len(seeds) + expansion * sources_per_wave,
        "sources_created": 0,
        "sources_updated": 0,
        "posts_found": 0,
        "posts_new": 0,
        "qualified": 0,
        "errors": [],
        "_start": time.time(),
    }

    try:
        async with AsyncSessionLocal() as db:
            await _run_scan_th_inner(
                db, seeds, period, per_source,
                explorer_following, expansion, sources_per_wave,
            )
    except Exception as e:
        _scan_logger.error("th scan background fatal: %s", str(e)[:200])
        if _active_scan_th:
            _active_scan_th["phase"] = "error"
            _active_scan_th["errors"].append(str(e)[:120])


async def _run_scan_th_inner(
    db,
    seeds: list[str],
    period: int = 7,
    per_source: int = 20,
    explorer_following: int = 0,
    expansion: int = 0,
    sources_per_wave: int = 20,
) -> None:
    """Core Threads scan logic."""
    global _active_scan_th

    pool_entries = await _build_th_scraper_pool(db)
    if not pool_entries:
        _active_scan_th["phase"] = "error"
        _active_scan_th["errors"].append("Aucun compte scraper IG disponible (requis pour Threads)")
        return

    pool = _ThScraperPool(pool_entries)
    _scan_logger.info("th scan pool: %d scrapers available (%s)", len(pool), ", ".join(pool.handles))

    cutoff = int(time.time()) - period * 86400
    stats = _active_scan_th
    stats["phase"] = "scanning"

    # Build set of known Threads handles
    known_q = select(VeilleSource.handle).where(VeilleSource.plateforme == "th")
    known_r = await db.execute(known_q)
    known_handles = {h for h in known_r.scalars().all() if h}

    for s in seeds:
        known_handles.add(s.strip().lower().replace("@", ""))

    # --- Wave 0: scan seeds ---
    next_wave_pool = []
    stats["wave"] = 0

    for raw_username in seeds:
        username = raw_username.strip().lower().replace("@", "")
        if not username:
            continue
        stats["current_source"] = username
        try:
            scraper = pool.next()
            user = await _resolve_user_th(scraper, username)
            if not user:
                stats["errors"].append(f"@{username}: compte introuvable")
                continue
            user_pk = user["_pk"]
            source = await _upsert_source_th(db, username, user, stats)

            # Download profile pic locally (CDN URLs expire)
            if user.get("profile_pic_url"):
                local_pic = await _download_thumb(
                    user["profile_pic_url"], f"pp_th_{user_pk}.jpg"
                )
                if local_pic:
                    source.profile_pic_url = local_pic

            # Fetch Threads posts
            posts = await scraper.get_user_threads_all(user_pk, max_posts=per_source)
            await _process_items_th(db, source, posts, cutoff, stats)
            stats["sources_scanned"] += 1
            _scan_logger.info("th wave 0: @%s → %d posts", username, len(posts))

            await db.commit()

            # Qualify this source (is_model, niche_labels)
            await _qualify_source_inline(db, source.id)

            # Fetch following for discovery
            if explorer_following > 0:
                new_following = await _fetch_new_following_th(
                    scraper, user_pk, explorer_following, known_handles
                )
                for fu in new_following:
                    fu_name = fu.get("username", "").lower()
                    fu_pk = str(fu.get("pk", ""))
                    fq = select(VeilleSource).where(
                        VeilleSource.handle == fu_name, VeilleSource.plateforme == "th"
                    )
                    fe = (await db.execute(fq)).scalar_one_or_none()
                    if not fe:
                        db.add(VeilleSource(
                            handle=fu_name, plateforme="th", user_pk=fu_pk,
                            full_name=fu.get("full_name", ""),
                            profile_pic_url=fu.get("profile_pic_url", ""),
                            is_verified=fu.get("is_verified", False),
                            last_checked=datetime.now(timezone.utc), active=True,
                        ))
                        stats["sources_created"] += 1
                    next_wave_pool.append({"username": fu_name, "user_pk": fu_pk})
                await db.commit()

            await asyncio.sleep(2)
        except Exception as e:
            _scan_logger.error("th wave 0: @%s error: %s", username, str(e)[:120])
            stats["errors"].append(f"@{username}: {str(e)[:80]}")
            try:
                await db.rollback()
            except Exception:
                pass

    # --- Expansion waves ---
    total_to_scan = len(seeds)
    for wave in range(1, expansion + 1):
        total_to_scan += min(len(next_wave_pool), sources_per_wave)
    stats["sources_total"] = total_to_scan

    waves_completed = 0
    for wave in range(1, expansion + 1):
        if not next_wave_pool:
            break
        stats["wave"] = wave
        wave_seeds = next_wave_pool[:sources_per_wave]
        next_wave_pool = next_wave_pool[sources_per_wave:]

        for ws in wave_seeds:
            username = ws["username"]
            stats["current_source"] = username
            try:
                scraper = pool.next()
                user = await _resolve_user_th(scraper, username)
                if not user:
                    continue
                user_pk = user["_pk"]
                source = await _upsert_source_th(db, username, user, stats)

                # Download profile pic locally
                if user.get("profile_pic_url"):
                    local_pic = await _download_thumb(
                        user["profile_pic_url"], f"pp_th_{user_pk}.jpg"
                    )
                    if local_pic:
                        source.profile_pic_url = local_pic

                posts = await scraper.get_user_threads_all(user_pk, max_posts=per_source)
                await _process_items_th(db, source, posts, cutoff, stats)
                stats["sources_scanned"] += 1

                await db.commit()

                # Qualify this source
                await _qualify_source_inline(db, source.id)

                await asyncio.sleep(2)
            except Exception as e:
                _scan_logger.error("th wave %d: @%s error: %s", wave, username, str(e)[:120])
                stats["errors"].append(f"wave {wave} @{username}: {str(e)[:80]}")
                try:
                    await db.rollback()
                except Exception:
                    pass

        waves_completed = wave

    stats["phase"] = "done"
    stats["current_source"] = ""
    _scan_logger.info(
        "✓ th scan terminé — %d waves, %d sources créées, %d posts trouvés (%d nouveaux)",
        waves_completed, stats["sources_created"], stats["posts_found"], stats["posts_new"],
    )

    # Persist scan history
    try:
        from app.models.log import Event
        from app.db import AsyncSessionLocal
        async with AsyncSessionLocal() as log_db:
            log_db.add(Event(
                module="veille",
                event_type="veille.scan",
                level="info",
                message=f"Threads scan: {len(seeds)} seeds, {stats['posts_found']} posts, {stats['qualified']} qualifiés",
                meta={
                    "kind": "manual",
                    "seeds": seeds,
                    "waves": waves_completed,
                    "analysed": stats["sources_scanned"],
                    "qualified": stats["qualified"],
                    "posts": stats["posts_found"],
                    "posts_new": stats["posts_new"],
                    "sources_created": stats["sources_created"],
                    "plat": "th",
                    "dur": _fmt_dur(round(time.time() - stats.get("_start", time.time()))),
                },
            ))
            await log_db.commit()
    except Exception as e:
        _scan_logger.warning("failed to persist th scan history: %s", str(e)[:80])


async def _fetch_new_following_th(client, user_pk: str, count: int, known_handles: set) -> list[dict]:
    """Fetch following list via Threads scraper, return NEW users."""
    new_users = []
    max_id = None
    while len(new_users) < count:
        try:
            result = await client.get_following(user_pk, count=50, max_id=max_id)
        except Exception as e:
            _scan_logger.warning("th get_following failed pk=%s: %s", user_pk, str(e)[:80])
            break
        users = result.get("users", [])
        if not users:
            break
        for u in users:
            uname = u.get("username", "").lower()
            if uname and uname not in known_handles and not u.get("is_private", False):
                new_users.append(u)
                known_handles.add(uname)
                if len(new_users) >= count:
                    break
        if not result.get("has_more"):
            break
        max_id = result.get("next_max_id")
        await asyncio.sleep(1)
    return new_users


# --- Overview ---------------------------------------------------------------

async def get_overview(db: AsyncSession) -> VeilleOverview:
    total_sources = (await db.execute(select(func.count(VeilleSource.id)))).scalar() or 0
    new_inspirations = (
        await db.execute(
            select(func.count(Inspiration.id)).where(Inspiration.status == "new")
        )
    ).scalar() or 0
    pending_snipes = (
        await db.execute(
            select(func.count(Snipe.id)).where(Snipe.status == "pending")
        )
    ).scalar() or 0
    total_albums = (await db.execute(select(func.count(Album.id)))).scalar() or 0

    return VeilleOverview(
        total_sources=total_sources,
        new_inspirations=new_inspirations,
        pending_snipes=pending_snipes,
        total_albums=total_albums,
    )
