"""Account qualification via Cloudflare Workers AI — adapted from production worker.js prompts."""
import base64
import json
import logging
import re

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings as _cfg
from app.models.veille import Inspiration, VeilleSource

logger = logging.getLogger("veille.qualify")

CF_ACCOUNT = _cfg.cf_account
CF_TOKEN = _cfg.cf_token
CF_MODEL_TEXT = "@cf/meta/llama-3.1-8b-instruct"
CF_MODEL_VISION = "@cf/meta/llama-3.2-11b-vision-instruct"
CF_URL_TEXT = f"https://api.cloudflare.com/client/v4/accounts/{CF_ACCOUNT}/ai/run/{CF_MODEL_TEXT}"
CF_URL_VISION = f"https://api.cloudflare.com/client/v4/accounts/{CF_ACCOUNT}/ai/run/{CF_MODEL_VISION}"

_IG_NICHES = "GFE, Cosplay / Gameuse, MILF, Girl Next Door, Fitness, Foot Fetish, Femdom / Domina, Couple, Latina / Ebony / Asian, Alt / Gothic, ASMR / Vocal, Infirmiere / Prof, Etudiante, BBW, Curvy, Petite, Lifestyle, Trans, BabyFace, Tomboy, Gay, BBL, Big Tits"

_NICHE_DEFS = (
    "Definitions des niches (choisis UNIQUEMENT dans cette liste):\n"
    "- GFE: copine accessible, selfies intimes du quotidien, ton personnel et complice\n"
    "- Cosplay / Gameuse: deguisements, references anime/jeux video, esthetique manga\n"
    "- MILF: femme mature 35+, apparence de femme experimentee\n"
    "- Girl Next Door: look naturel, peu de maquillage, contenu simple et relatable\n"
    "- Fitness: photos salle de sport, corps athletique, contenu workout/motivation\n"
    "- Foot Fetish: contenu axe sur les pieds\n"
    "- Femdom / Domina: persona dominante, esthetique cuir/latex, references BDSM\n"
    "- Couple: contenu a deux, dynamique de couple visible\n"
    "- Latina / Ebony / Asian: esthetique exotique, ethnie mise en avant\n"
    "- Alt / Gothic: tatouages, piercings, maquillage sombre, style alternatif/punk\n"
    "- ASMR / Vocal: contenu audio, chuchotements, notes vocales\n"
    "- Infirmiere / Prof: themes roleplay (infirmiere, prof, secretaire)\n"
    "- Etudiante: esthetique jeune, ambiance campus/universitaire\n"
    "- BBW: femme en surpoids prononce, corps tres genereux (pas juste ronde, vraiment grosse)\n"
    "- Curvy: formes mises en avant, voluptueuse sans etre plus-size\n"
    "- Petite: petite et mince, corps fin\n"
    "- Lifestyle: luxe, voyages, vie glamour, contenu aspirationnel\n"
    "- Trans: modele transgenre\n"
    "- BabyFace: visage tres juvenil, esthetique innocente\n"
    "- Tomboy: style masculin-feminin, sporty, peu feminine classique\n"
    "- Gay: modele homme ciblant un public masculin\n"
    "- BBL: corps retouche chirurgicalement (fesses), esthetique instabaddie\n"
    "- Big Tits: poitrine genereuse mise en avant dans le contenu\n"
)

# Mapping from LLM label → niche ID (matches NICHE_DEF in the front)
NICHE_TO_ID = {
    "gfe": "gfe", "girlfriend": "gfe", "copine": "gfe",
    "cosplay / gameuse": "cosplay", "cosplay": "cosplay", "gameuse": "cosplay", "anime": "cosplay",
    "milf": "milf", "mature": "milf", "cougar": "milf",
    "girl next door": "gnd", "gnd": "gnd", "naturelle": "gnd",
    "fitness": "fitness", "fit": "fitness", "sport": "fitness", "gym": "fitness",
    "foot fetish": "foot", "foot": "foot", "feet": "foot", "pieds": "foot",
    "femdom / domina": "femdom", "femdom": "femdom", "domina": "femdom", "dominatrix": "femdom", "bdsm": "femdom",
    "couple": "couple",
    "latina / ebony / asian": "latina", "latina": "latina", "ebony": "latina", "asian": "latina",
    "alt / gothic": "alt", "alt": "alt", "goth": "alt", "gothic": "alt", "emo": "alt", "punk": "alt", "tattoo": "alt",
    "asmr / vocal": "asmr", "asmr": "asmr", "vocal": "asmr",
    "infirmiere / prof": "nurse", "infirmiere": "nurse", "nurse": "nurse", "prof": "nurse",
    "etudiante": "student", "student": "student",
    "bbw": "bbw", "thick": "bbw",
    "curvy": "curvy",
    "petite": "petite",
    "lifestyle": "lifestyle", "luxe": "lifestyle", "glam": "lifestyle",
    "trans": "trans",
    "babyface": "babyface", "baby face": "babyface",
    "tomboy": "tomboy",
    "gay": "gay",
    "bbl": "bbl",
    "big tits": "bigtits", "bigtits": "bigtits",
}


def _map_niches(raw_niches: list) -> list[str]:
    """Map LLM niche labels to niche IDs."""
    ids = []
    for n in raw_niches:
        nid = NICHE_TO_ID.get((n or "").lower().strip())
        if nid and nid not in ids:
            ids.append(nid)
    return ids


async def _download_image_b64(url: str) -> str | None:
    """Download an image and return as base64 data URI. Returns None on failure."""
    try:
        async with httpx.AsyncClient(timeout=10, follow_redirects=True) as client:
            resp = await client.get(url)
            if resp.status_code == 200 and len(resp.content) > 1000:
                b64 = base64.b64encode(resp.content).decode()
                ct = resp.headers.get("content-type", "image/jpeg")
                return f"data:{ct};base64,{b64}"
    except Exception:
        pass
    return None


def _extract_image_url(item: dict) -> str | None:
    """Extract the first image URL from a feed item (1 per post, prefer carousel first image)."""
    # Carousel: take first image
    if item.get("carousel_media"):
        for c in item["carousel_media"]:
            cands = c.get("image_versions2", {}).get("candidates", [])
            if cands:
                return cands[0].get("url")
    # Single image
    cands = item.get("image_versions2", {}).get("candidates", [])
    if cands:
        return cands[0].get("url")
    return None


def _build_prompt(handle: str, full_name: str, bio: str, followers: int, captions: list[str], has_images: bool = False) -> str:
    """Build the qualification prompt."""
    prompt = (
        "Tu analyses un compte Instagram. "
        "Determine:\n"
        "1. Le sexe de la personne (homme/femme/autre/indetermine)\n"
        "2. Si c'est un compte personnel tenu par une personne (pas un brand, media, meme page, photographe, agence, boutique)\n"
        "3. L'esthetique/style parmi les niches ci-dessous\n"
        "4. Le marche (langue de la bio et legendes)\n\n"
    )
    prompt += _NICHE_DEFS + "\n"
    prompt += (
        "Regle simple: si le compte est tenu par une femme et que le contenu est centre sur son image/apparence → c'est une creatrice. "
        "Peu importe s'il y a du contenu suggestif ou non: cosplay, fitness, lifestyle, art, mode, selfies = creatrice.\n"
        "Seuls les comptes qui ne sont PAS tenus par une personne (marques, medias, memes, agences, photographes) sont rejetes.\n\n"
        "IMPORTANT: reponds UNIQUEMENT avec un objet JSON brut. "
        "Pas de texte avant ou apres, pas de markdown, pas de ```json. Juste le JSON.\n"
        "Champs: \"sexe\" (homme|femme|autre|indetermine), "
        "\"est_personnel\" (true si c'est un compte personnel d'une personne, false si brand/media/agence), "
        "\"niches\" (tableau de niches qui collent, [] si aucune), "
        "\"marche\" (FR|US|ES|autre), "
        "\"confiance\" (0.0 a 1.0), "
        "\"note\" (une phrase courte justifiant).\n"
        "Exemple: {\"sexe\":\"femme\",\"est_personnel\":true,\"niches\":[\"Alt / Gothic\",\"Petite\"],\"marche\":\"FR\",\"confiance\":0.85,\"note\":\"Tatouages, piercings, style sombre, contenu centre sur son apparence\"}\n\n"
    )
    if has_images:
        prompt += "Une description visuelle de ses photos est fournie plus bas. Utilise-la pour determiner les niches.\n\n"
    prompt += f"Username: @{handle}\n"
    prompt += f"Nom complet: {full_name or '(inconnu)'}\n"
    prompt += f"Bio: {bio or '(vide)'}\n"
    prompt += f"Followers: {followers}\n"
    if captions:
        prompt += "\nDernieres legendes de ses posts:\n"
        for i, cap in enumerate(captions[:5], 1):
            prompt += f"{i}. {cap[:200]}\n"
    else:
        prompt += "\n(aucune legende disponible)\n"
    return prompt


async def qualify_account(db: AsyncSession, source_id) -> dict:
    """Qualify a single VeilleSource via LLM."""
    source = await db.get(VeilleSource, source_id)
    if not source:
        return {"error": "source not found"}

    handle = source.handle or ""
    full_name = source.full_name or ""
    bio = source.biography or ""
    followers = source.follower_count or 0

    # Get captions
    q = (
        select(Inspiration.caption)
        .where(Inspiration.source_id == source_id, Inspiration.caption.isnot(None))
        .order_by(Inspiration.saved_at.desc())
        .limit(5)
    )
    result = await db.execute(q)
    captions = [r for r in result.scalars().all() if r and r.strip()]

    # Fetch profile + recent posts if missing data (bio/followers/pic)
    _img_urls = []
    _pic = source.profile_pic_url or ""
    _pic_is_cdn = "cdninstagram.com" in _pic or "fbcdn.net" in _pic
    needs_enrich = (not bio and followers == 0) or not _pic or _pic_is_cdn
    if needs_enrich and source.user_pk and source.plateforme in ("ig", "th"):
        try:
            if source.plateforme == "th":
                from app.services.veille import _build_th_scraper_pool, _download_thumb
                th_pool = await _build_th_scraper_pool(db)
                if th_pool:
                    scraper = th_pool[0]["scraper"]

                    # 1. Fetch profile info
                    info = await scraper.get_user_info(source.user_pk)
                    if info:
                        if not bio:
                            bio = info.get("biography", "") or info.get("text", "") or ""
                            source.biography = bio
                        if not full_name or full_name == handle:
                            full_name = info.get("full_name", "") or full_name
                            source.full_name = full_name
                        if followers == 0:
                            followers = info.get("follower_count", 0) or 0
                            source.follower_count = followers
                            source.following_count = info.get("following_count", 0)
                        pic = info.get("hd_profile_pic_url") or info.get("profile_pic_url")
                        if pic:
                            perm_pic = await _download_thumb(pic, f"pp_th_{source.user_pk}.jpg")
                            source.profile_pic_url = perm_pic or pic
                        await db.commit()
                        logger.info("enriched @%s (th): bio=%d chars, followers=%d, pic=%s", handle, len(bio), followers, bool(pic))

                    # 2. Fetch recent threads for captions + images
                    if not captions:
                        try:
                            import asyncio as _aio
                            await _aio.sleep(1)
                            posts = await scraper.get_user_threads_all(source.user_pk, max_posts=3)
                            for post in posts[:5]:
                                # Threads post caption
                                cap_text = post.get("caption", {})
                                if isinstance(cap_text, dict):
                                    cap_text = cap_text.get("text", "")
                                if not cap_text:
                                    cap_text = post.get("text_post_app_info", {}).get("share_info", {}).get("quoted_text", "")
                                if cap_text and cap_text.strip():
                                    captions.append(cap_text.strip())
                                # Collect images
                                if len(_img_urls) < 3:
                                    img = _extract_image_url(post)
                                    if img:
                                        _img_urls.append(img)
                            if captions:
                                logger.info("fetched %d captions + %d images for @%s (th)", len(captions), len(_img_urls), handle)
                        except Exception as ce:
                            logger.warning("threads fetch @%s failed: %s", handle, str(ce)[:80])
            else:
                from app.services.veille import _build_scraper_pool, _fetch_feed_items, _download_thumb
                pool = await _build_scraper_pool(db)
                if pool:
                    feed = pool[0]["feed"]

                    # 1. Fetch profile info (bio, followers, pic)
                    info = await feed.get_user_info(source.user_pk)
                    if info:
                        if not bio:
                            bio = info.get("biography", "") or ""
                            source.biography = bio
                        if not full_name or full_name == handle:
                            full_name = info.get("full_name", "") or full_name
                            source.full_name = full_name
                        if followers == 0:
                            followers = info.get("follower_count", 0) or 0
                            source.follower_count = followers
                            source.following_count = info.get("following_count", 0)
                        pic = info.get("hd_profile_pic_url") or info.get("profile_pic_url")
                        if pic:
                            perm_pic = await _download_thumb(pic, f"pp_ig_{source.user_pk}.jpg")
                            source.profile_pic_url = perm_pic or pic
                        await db.commit()
                        logger.info("enriched @%s: bio=%d chars, followers=%d, pic=%s", handle, len(bio), followers, bool(pic))

                    # 2. Fetch 3 recent posts for captions + 1 image each
                    if not captions:
                        try:
                            import asyncio as _aio
                            await _aio.sleep(1)
                            items = await _fetch_feed_items(feed, source.user_pk, per_source=3)
                            for item in items[:5]:
                                cap = (item.get("caption") or {})
                                cap_text = cap.get("text", "") if isinstance(cap, dict) else str(cap)
                                if cap_text and cap_text.strip():
                                    captions.append(cap_text.strip())
                                if len(_img_urls) < 3:
                                    img = _extract_image_url(item)
                                    if img:
                                        _img_urls.append(img)
                            if captions:
                                logger.info("fetched %d captions + %d images for @%s", len(captions), len(_img_urls), handle)
                        except Exception as ce:
                            logger.warning("captions fetch @%s failed: %s", handle, str(ce)[:80])
                            _img_urls = []
        except Exception as e:
            logger.warning("profile fetch @%s failed: %s", handle, str(e)[:80])

    # Collect image URLs from existing inspirations if no fresh fetch
    if not _img_urls:
        _img_urls = []
        try:
            iq = (
                select(Inspiration.thumbnail_url)
                .where(Inspiration.source_id == source_id, Inspiration.thumbnail_url.isnot(None))
                .order_by(Inspiration.saved_at.desc())
                .limit(3)
            )
            iresult = await db.execute(iq)
            _img_urls = [u for u in iresult.scalars().all() if u and u.strip()]
        except Exception:
            pass

    # Skip accounts with no data (not yet scanned — keep pending)
    if not bio and not captions and followers == 0:
        logger.info("skipping @%s: no bio, no captions, 0 followers — not yet scanned", handle)
        return {"handle": handle, "status": "pending", "skipped": True, "reason": "not yet scanned"}

    # ── Step 1: Vision analysis (if images available) ──
    vision_desc = ""
    image_b64s = []
    for img_url in _img_urls[:3]:
        b64 = await _download_image_b64(img_url)
        if b64:
            image_b64s.append(b64)

    if image_b64s:
        logger.info("step 1: vision analysis for @%s with %d images", handle, len(image_b64s))
        vision_prompt = (
            "Decris brievement ces photos Instagram en 2-3 phrases. "
            "Concentre-toi sur: l'apparence physique (corpulence, age apparent, style), "
            "le type de contenu (selfie, photo posee, lifestyle, sport, cosplay...), "
            "les elements visuels notables (tatouages, piercings, maquillage, tenue, decor). "
            "Reponds en francais, description factuelle uniquement."
        )
        content = [{"type": "text", "text": vision_prompt}]
        for b64 in image_b64s:
            content.append({"type": "image_url", "image_url": {"url": b64}})
        try:
            async with httpx.AsyncClient(timeout=45) as client:
                resp = await client.post(
                    CF_URL_VISION,
                    headers={"Authorization": f"Bearer {CF_TOKEN}"},
                    json={"messages": [{"role": "user", "content": content}], "max_tokens": 200, "temperature": 0.1},
                )
                resp.raise_for_status()
                vdata = resp.json()
                vision_desc = (vdata.get("result", {}).get("response", "") or "").strip()
                if vision_desc:
                    logger.info("vision desc @%s: %s", handle, vision_desc[:120])
        except Exception as e:
            logger.warning("vision call failed for @%s: %s", handle, str(e)[:80])

    # ── Step 2: Text model for structured JSON qualification ──
    prompt = _build_prompt(handle, full_name, bio, followers, captions, has_images=bool(vision_desc))
    if vision_desc:
        prompt += f"\nDescription visuelle de ses photos (generee par IA):\n{vision_desc}\n"

    try:
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post(
                CF_URL_TEXT,
                headers={"Authorization": f"Bearer {CF_TOKEN}"},
                json={
                    "messages": [{"role": "user", "content": prompt}],
                    "max_tokens": 300,
                    "temperature": 0.1,
                },
            )
            resp.raise_for_status()
            data = resp.json()
    except Exception as e:
        logger.error("CF AI call failed for @%s: %s", handle, str(e)[:120])
        return {"error": f"AI call failed: {str(e)[:80]}"}

    # Parse response — handle dict or string
    parsed = {}
    try:
        result_data = data.get("result", {})
        ai_resp = result_data.get("response", "")
        if isinstance(ai_resp, dict) and ("sexe" in ai_resp or "niches" in ai_resp):
            parsed = ai_resp
        else:
            text = str(ai_resp)
            clean = re.sub(r"```json\s*", "", text)
            clean = re.sub(r"```\s*", "", clean).strip()
            m = re.search(r"\{[\s\S]*\}", clean)
            if m:
                parsed = json.loads(m.group(0))
            else:
                parsed = json.loads(clean)
    except (json.JSONDecodeError, TypeError, KeyError) as e:
        # Fallback: try to extract fields from markdown/text response
        text_raw = str(ai_resp).lower()
        _sex_m = re.search(r"sexe[^:]*:\s*\**\s*(homme|femme|autre|indetermine)", text_raw)
        if _sex_m:
            _niches_found = []
            for n in _IG_NICHES.split(", "):
                if n.lower() in text_raw:
                    _niches_found.append(n)
            _mkt_m = re.search(r"march[eé][^:]*:\s*\**\s*(fr|us|autre)", text_raw)
            parsed = {
                "sexe": _sex_m.group(1),
                "niches": _niches_found,
                "marche": _mkt_m.group(1).upper() if _mkt_m else "FR",
                "confiance": 0.5,
                "note": "parsed from text fallback",
            }
            logger.info("fallback parse for @%s: sexe=%s, niches=%s", handle, parsed["sexe"], _niches_found)
        else:
            logger.warning("Parse failed for @%s: %s — raw: %s", handle, e, str(ai_resp)[:200])
            return {"error": f"Parse failed: {str(ai_resp)[:100]}"}

    sexe = (parsed.get("sexe") or "").lower().strip()
    raw_niches = parsed.get("niches") or []
    market = parsed.get("marche") or parsed.get("market") or ""
    confidence = parsed.get("confiance") or parsed.get("confidence") or 0
    note = parsed.get("note") or ""

    # Map niches to IDs
    niche_ids = _map_niches(raw_niches)

    # Determine if model: femme + compte personnel = model
    est_personnel = parsed.get("est_personnel", True)  # default true for backward compat
    is_model = sexe == "femme" and est_personnel is True

    # Update source
    source.is_model = is_model
    source.niche_labels = niche_ids if is_model else []
    source.market = market.upper() if market and market.upper() in ("FR", "US", "ES") else (market or None)
    source.qualification_status = "qualified" if is_model else "rejected"
    source.reject_reason = note if not is_model else None

    # Auto-hide non-model accounts
    if not is_model:
        source.active = False

    await db.commit()

    # Auto-add as target if setting is on
    if is_model:
        try:
            from app.models.settings import WorkspaceSettings
            ws = await db.get(WorkspaceSettings, 1)
            cfg = (ws.veille_auto if ws and ws.veille_auto else {})
            if cfg.get("targets_auto_add"):
                from app.models.target import Target
                from sqlalchemy import select as sel
                exists = await db.execute(
                    sel(Target).where(Target.handle == handle, Target.plateforme == source.plateforme).limit(1)
                )
                if not exists.scalar_one_or_none():
                    t = Target(
                        handle=handle,
                        plateforme=source.plateforme,
                        market=source.market or (market.upper() if market else "FR"),
                        source="veille",
                        status="ok",
                    )
                    db.add(t)
                    await db.commit()
                    logger.info("auto-added target @%s (%s)", handle, source.plateforme)
        except Exception as e:
            logger.warning("auto-add target @%s failed: %s", handle, str(e)[:100])

    logger.info(
        "qualified @%s: sexe=%s, is_model=%s, niches=%s, note=%s",
        handle, sexe, is_model, niche_ids, note[:60],
    )

    return {
        "handle": handle,
        "sexe": sexe,
        "is_model": is_model,
        "niches": niche_ids,
        "market": market,
        "confidence": confidence,
        "note": note,
        "status": source.qualification_status,
    }


async def qualify_pending(db: AsyncSession, limit: int = 10) -> list[dict]:
    """Qualify all pending sources (up to limit)."""
    q = (
        select(VeilleSource)
        .where(
            (VeilleSource.qualification_status == "pending")
            | (VeilleSource.qualification_status.is_(None))
        )
        .order_by(VeilleSource.created_at.asc())
        .limit(limit)
    )
    result = await db.execute(q)
    sources = result.scalars().all()

    results = []
    for source in sources:
        r = await qualify_account(db, source.id)
        results.append(r)

    return results
