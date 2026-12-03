from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.veille import Album, Favorite, Inspiration, Snipe, VeilleSource
from app.schemas.veille import (
    AlbumCreate,
    FavoriteCreate,
    SnipeCreate,
    VeilleOverview,
    VeilleSourceCreate,
)


# --- Sources ----------------------------------------------------------------

async def list_sources(
    db: AsyncSession,
    *,
    plateforme: str | None = None,
    niche_id: int | None = None,
    active: bool | None = None,
) -> Sequence[VeilleSource]:
    q = select(VeilleSource).order_by(VeilleSource.handle)
    if plateforme:
        q = q.where(VeilleSource.plateforme == plateforme)
    if niche_id is not None:
        q = q.where(VeilleSource.niche_id == niche_id)
    if active is not None:
        q = q.where(VeilleSource.active == active)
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
) -> Sequence[Inspiration]:
    q = select(Inspiration).order_by(Inspiration.saved_at.desc())
    if source_id is not None:
        q = q.where(Inspiration.source_id == source_id)
    if status:
        q = q.where(Inspiration.status == status)
    if media_type:
        q = q.where(Inspiration.media_type == media_type)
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


async def remove_favorite(db: AsyncSession, fav: Favorite) -> None:
    await db.delete(fav)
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
) -> Sequence[Album]:
    q = select(Album).order_by(Album.name)
    if persona_id is not None:
        q = q.where(Album.persona_id == persona_id)
    result = await db.execute(q)
    return result.scalars().all()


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
    await db.delete(album)
    await db.commit()


# --- Scan (IG) --------------------------------------------------------------

async def run_scan(
    db: AsyncSession,
    seeds: list[str],
    period: int = 7,
    per_source: int = 12,
) -> dict:
    """Scan IG accounts: resolve usernames, fetch feeds, upsert sources + inspirations."""
    import asyncio
    import logging
    import time
    from datetime import datetime, timezone

    from app.services.ig_api_scraper import IGScraperClient

    logger = logging.getLogger("veille.scan")

    client = await IGScraperClient.from_db(db)
    if not client:
        return {"sources_created": 0, "sources_updated": 0, "posts_found": 0, "posts_new": 0, "errors": ["Aucun compte scraper disponible"]}

    cutoff = int(time.time()) - period * 86400
    sources_created = 0
    sources_updated = 0
    posts_found = 0
    posts_new = 0
    errors = []

    for username in seeds:
        username = username.strip().lower().replace("@", "")
        if not username:
            continue

        try:
            # 1. Resolve username → pk via search
            results = await client.search_users(username, count=1)
            user = None
            for r in results:
                if r.get("username", "").lower() == username:
                    user = r
                    break
            if not user and results:
                user = results[0]
            if not user:
                errors.append(f"@{username}: compte introuvable")
                continue

            user_pk = str(user.get("pk", user.get("id", "")))
            if not user_pk:
                errors.append(f"@{username}: pas de pk")
                continue

            # Fetch full user info (profile pic, followers, bio, etc.)
            try:
                full_info = await client.get_user_info(user_pk)
                if full_info:
                    user = {**user, **full_info}  # merge: full_info overrides search data
            except Exception as e:
                logger.warning("veille scan: get_user_info failed for @%s: %s", username, str(e)[:80])

            # 2. Upsert VeilleSource
            q = select(VeilleSource).where(
                VeilleSource.handle == username,
                VeilleSource.plateforme == "ig",
            )
            existing = (await db.execute(q)).scalar_one_or_none()

            profile_pic = user.get("hd_profile_pic_url") or user.get("profile_pic_url", "")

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
                source = existing
                sources_updated += 1
            else:
                source = VeilleSource(
                    handle=username,
                    plateforme="ig",
                    user_pk=user_pk,
                    full_name=user.get("full_name", ""),
                    profile_pic_url=profile_pic,
                    follower_count=user.get("follower_count", 0),
                    following_count=user.get("following_count", 0),
                    is_verified=user.get("is_verified", False),
                    biography=user.get("biography", ""),
                    last_checked=datetime.now(timezone.utc),
                    active=True,
                )
                db.add(source)
                sources_created += 1

            await db.flush()  # get source.id

            # 3. Fetch feed
            from app.services.ig_api import IGApiClient
            # Build an IGApiClient using the scraper's session for feed fetching
            feed_client = IGApiClient(
                authorization=client.authorization,
                mid=client.mid,
                ig_did=client.ig_did,
                ds_user_id=client.ds_user_id,
                user_agent=client.user_agent,
                www_claim=client.www_claim,
                extra_headers=client.extra_headers,
                proxy_url=client.proxy_url,
            )

            all_items = []
            seen_pks = set()

            # 3a. Regular feed
            max_id = None
            pages = max(1, per_source // 12)
            for page in range(pages):
                params = {"count": 12}
                if max_id:
                    params["max_id"] = max_id
                try:
                    raw = await feed_client._get(f"/api/v1/feed/user/{user_pk}/", params)
                except Exception as e:
                    logger.warning("veille scan: feed error @%s page %d: %s", username, page, str(e)[:80])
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

            # 3b. Reels feed (clips/user)
            try:
                reels_raw = await feed_client._post(
                    "/api/v1/clips/user/",
                    data={"target_user_id": user_pk, "page_size": per_source},
                )
                reels_items = reels_raw.get("items", [])
                for ri in reels_items:
                    media = ri.get("media", ri)
                    rpk = str(media.get("pk", ""))
                    if rpk and rpk not in seen_pks:
                        seen_pks.add(rpk)
                        all_items.append(media)
                logger.info("veille scan: @%s reels feed → %d items (%d new)", username, len(reels_items), len(reels_items) - len([ri for ri in reels_items if str((ri.get("media", ri)).get("pk", "")) in seen_pks]))
            except Exception as e:
                logger.warning("veille scan: reels feed error @%s: %s", username, str(e)[:80])

            # 4. Create Inspirations for posts within period
            # Get existing media_pks for this source to avoid duplicates
            existing_pks_q = select(Inspiration.media_pk).where(
                Inspiration.source_id == source.id
            )
            existing_pks_r = await db.execute(existing_pks_q)
            existing_pks = {str(r) for r in existing_pks_r.scalars().all() if r}

            media_type_map = {1: "photo", 2: "video", 8: "carousel"}

            for item in all_items:
                pk = str(item.get("pk", ""))
                taken_at = item.get("taken_at", 0)
                if not pk or taken_at < cutoff:
                    continue

                posts_found += 1

                # Extract audio for OFM trending (runs for all posts, new or existing)
                try:
                    _cm = item.get("clips_metadata") or {}
                    _mi = _cm.get("music_info") or {}
                    _ma = _mi.get("music_asset_info") or {}
                    _oc = _cm.get("original_sound_info") or {}
                    _audio_id = str(_ma.get("audio_cluster_id", "")) if _ma.get("audio_cluster_id") else None
                    _is_original = bool(_oc.get("original_audio_title"))

                    if _audio_id and not _is_original:
                        from app.models.posting import Sound
                        existing_sound_q = select(Sound).where(Sound.ig_id == _audio_id)
                        existing_sound_r = await db.execute(existing_sound_q)
                        existing_sound = existing_sound_r.scalar_one_or_none()

                        if existing_sound:
                            existing_sound.ofm_score = (existing_sound.ofm_score or 0) + 1
                        else:
                            sound = Sound(
                                ig_id=_audio_id,
                                title=_ma.get("title", ""),
                                artist=_ma.get("display_artist", ""),
                                cover_url=_ma.get("cover_artwork_uri") or _ma.get("cover_artwork_thumbnail_uri", ""),
                                preview_url=_ma.get("fast_start_progressive_download_url") or _ma.get("progressive_download_url", ""),
                                duration_ms=_ma.get("duration_in_ms", 0),
                                use_count=0,
                                ofm_score=1,
                                source="veille",
                            )
                            db.add(sound)
                except Exception:
                    pass  # don't fail scan for audio errors

                if pk in existing_pks:
                    # Update stats + audio on existing inspiration
                    upd_q = select(Inspiration).where(Inspiration.media_pk == pk)
                    upd_r = await db.execute(upd_q)
                    existing_insp = upd_r.scalar_one_or_none()
                    if existing_insp:
                        existing_insp.views = item.get("play_count", 0) or 0
                        existing_insp.likes = item.get("like_count", 0) or 0
                        existing_insp.comments = item.get("comment_count", 0) or 0
                        existing_insp.shares = item.get("reshare_count", 0) or 0
                        # Backfill audio if missing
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

                # Build media data
                code = item.get("code", "")
                caption_obj = item.get("caption") or {}
                caption_text = caption_obj.get("text", "") if isinstance(caption_obj, dict) else ""
                mt = media_type_map.get(item.get("media_type"), "photo")
                # Reel detection
                if item.get("play_count") is not None and mt == "video":
                    mt = "reel"

                # Thumbnail
                thumb = ""
                candidates = item.get("image_versions2", {}).get("candidates", [])
                if candidates:
                    thumb = candidates[0].get("url", "")

                # Video URL
                vid_url = None
                if item.get("video_versions"):
                    vid_url = item["video_versions"][0].get("url")

                # Carousel
                carousel = None
                if item.get("carousel_media"):
                    carousel = []
                    for c in item["carousel_media"]:
                        c_cand = c.get("image_versions2", {}).get("candidates", [])
                        if c_cand:
                            carousel.append(c_cand[0].get("url", ""))

                url = f"https://www.instagram.com/reel/{code}/" if mt in ("reel", "video") else f"https://www.instagram.com/p/{code}/"

                # Extract audio info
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

                insp = Inspiration(
                    source_id=source.id,
                    url=url,
                    media_type=mt,
                    caption=caption_text,
                    media_pk=pk,
                    shortcode=code,
                    views=item.get("play_count", 0) or 0,
                    likes=item.get("like_count", 0) or 0,
                    comments=item.get("comment_count", 0) or 0,
                    shares=item.get("reshare_count", 0) or 0,
                    engagement=item.get("like_count", 0) or 0,
                    thumbnail_url=thumb,
                    video_url=vid_url,
                    carousel_urls=carousel,
                    taken_at=taken_at,
                    audio_cluster_id=_audio_id,
                    audio_title=_audio_title or None,
                    audio_artist=_audio_artist or None,
                    is_original_audio=_is_original,
                    status="new",
                )
                db.add(insp)
                posts_new += 1

            logger.info("veille scan: @%s → %d posts found, %d new", username, posts_found, posts_new)
            await asyncio.sleep(2)  # delay between accounts

        except Exception as e:
            logger.error("veille scan: @%s error: %s", username, str(e)[:120])
            errors.append(f"@{username}: {str(e)[:80]}")

    await db.commit()
    return {
        "sources_created": sources_created,
        "sources_updated": sources_updated,
        "posts_found": posts_found,
        "posts_new": posts_new,
        "errors": errors,
    }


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
