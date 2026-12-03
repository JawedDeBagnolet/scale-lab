"""Account qualification via Cloudflare Workers AI (Llama 3.1 8B)."""
import json
import logging

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings as _cfg
from app.models.veille import Inspiration, VeilleSource

logger = logging.getLogger("veille.qualify")

CF_ACCOUNT = _cfg.cf_account
CF_TOKEN = _cfg.cf_token
CF_MODEL = "@cf/meta/llama-3.1-8b-instruct"
CF_URL = f"https://api.cloudflare.com/client/v4/accounts/{CF_ACCOUNT}/ai/run/{CF_MODEL}"

NICHE_LIST = [
    "GFE", "Cosplay", "MILF", "Girl Next Door", "Fitness", "Foot Fetish",
    "Femdom", "Couple", "Latina", "Ebony", "Asian", "Alt / Gothic",
    "ASMR", "Infirmière / Prof", "Étudiante", "BBW", "Curvy", "Petite",
    "Lifestyle", "Trans", "BabyFace", "Tomboy", "Gay", "BBL", "Big Tits",
]

SYSTEM_PROMPT = """Tu es un classificateur de comptes Instagram pour une plateforme de gestion de modèles (créatrices de contenu adulte / influenceuses).

Ton rôle : analyser un compte IG et déterminer :
1. Si c'est un compte de MODÈLE (créatrice de contenu, influenceuse, mannequin, modèle OnlyFans/MYM) → is_model = true
2. Ou si c'est autre chose (marque, média, politicien, sportif, artiste musical, page meme, commerce) → is_model = false

Si is_model = true, tu dois aussi identifier les niches parmi cette liste :
""" + ", ".join(NICHE_LIST) + """

Réponds UNIQUEMENT en JSON valide, sans explication :
{"is_model": true/false, "niches": ["Niche1", "Niche2"], "reason": "courte explication"}

Si is_model = false, niches doit être vide et reason explique pourquoi (ex: "compte de marque de vêtements").
Choisis 1 à 3 niches maximum, les plus pertinentes."""


async def qualify_account(
    db: AsyncSession,
    source_id,
) -> dict:
    """Qualify a single VeilleSource via LLM."""
    source = await db.get(VeilleSource, source_id)
    if not source:
        return {"error": "source not found"}

    # Gather context: bio + recent captions
    bio = source.biography or ""
    handle = source.handle or ""
    full_name = source.full_name or ""

    # Get a few captions from this source's inspirations
    q = (
        select(Inspiration.caption)
        .where(Inspiration.source_id == source_id, Inspiration.caption.isnot(None))
        .order_by(Inspiration.saved_at.desc())
        .limit(5)
    )
    result = await db.execute(q)
    captions = [r for r in result.scalars().all() if r and r.strip()]

    # Build user message
    user_msg = f"""Compte Instagram : @{handle}
Nom : {full_name}
Bio : {bio or '(vide)'}
Followers : {source.follower_count or 0}

Dernières captions :
"""
    for i, cap in enumerate(captions[:5], 1):
        user_msg += f"{i}. {cap[:200]}\n"

    if not captions:
        user_msg += "(aucune caption disponible)\n"

    # Call Cloudflare Workers AI
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post(
                CF_URL,
                headers={"Authorization": f"Bearer {CF_TOKEN}"},
                json={
                    "messages": [
                        {"role": "system", "content": SYSTEM_PROMPT},
                        {"role": "user", "content": user_msg},
                    ],
                    "max_tokens": 200,
                    "temperature": 0.1,
                },
            )
            resp.raise_for_status()
            data = resp.json()
    except Exception as e:
        logger.error("CF AI call failed for @%s: %s", handle, str(e)[:120])
        return {"error": f"AI call failed: {str(e)[:80]}"}

    # Parse response
    ai_text = ""
    try:
        result_data = data.get("result", {})
        ai_text = result_data.get("response", "")
        # response can be a dict (already parsed) or a string
        if isinstance(ai_text, dict):
            parsed = ai_text
        else:
            json_str = str(ai_text).strip()
            if "```" in json_str:
                json_str = json_str.split("```")[1]
                if json_str.startswith("json"):
                    json_str = json_str[4:]
                json_str = json_str.strip()
            parsed = json.loads(json_str)
    except (json.JSONDecodeError, IndexError, KeyError, TypeError) as e:
        logger.warning("Failed to parse AI response for @%s: %s — raw: %s", handle, e, str(ai_text)[:200])
        return {"error": f"Parse failed: {str(ai_text)[:100]}"}

    is_model = parsed.get("is_model", False)
    niches = parsed.get("niches", [])
    reason = parsed.get("reason", "")

    # Validate niches against allowed list
    valid_niches = [n for n in niches if n in NICHE_LIST]

    # Update source
    source.is_model = is_model
    source.niche_labels = valid_niches if is_model else []
    source.qualification_status = "qualified" if is_model else "rejected"
    source.reject_reason = reason if not is_model else None

    # Auto-hide non-model accounts
    if not is_model:
        source.active = False

    await db.commit()

    logger.info(
        "qualified @%s: is_model=%s, niches=%s, reason=%s",
        handle, is_model, valid_niches, reason[:60],
    )

    return {
        "handle": handle,
        "is_model": is_model,
        "niches": valid_niches,
        "reason": reason,
        "status": source.qualification_status,
    }


async def qualify_pending(db: AsyncSession, limit: int = 10) -> list[dict]:
    """Qualify all pending sources (up to limit)."""
    q = (
        select(VeilleSource)
        .where(VeilleSource.qualification_status == "pending")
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
