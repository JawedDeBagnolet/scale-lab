"""AI services for media description (vision) and fusion concept generation."""
import base64
import logging
import os

import httpx

from app.config import settings as _cfg

logger = logging.getLogger("veille.ai")

CF_ACCOUNT = _cfg.cf_account
CF_TOKEN = _cfg.cf_token
CF_VISION_MODEL = "@cf/meta/llama-3.2-11b-vision-instruct"
CF_TEXT_MODEL = "@cf/meta/llama-3.1-8b-instruct"
CF_BASE = f"https://api.cloudflare.com/client/v4/accounts/{CF_ACCOUNT}/ai/run"
BASE_URL = "https://api.scalelab.win"
MEDIA_DIR = "/root/scale-lab/media"


async def _load_image_b64(image_url: str) -> str | None:
    """Load an image and return as base64 data URI.

    Tries local file first (for /media/ paths), then HTTP download.
    """
    # Try local file first
    if image_url.startswith("/media/"):
        local_path = os.path.join(MEDIA_DIR, image_url.replace("/media/", ""))
        if os.path.exists(local_path):
            with open(local_path, "rb") as f:
                data = f.read()
            ext = local_path.rsplit(".", 1)[-1].lower()
            mime = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "webp": "image/webp"}.get(ext, "image/jpeg")
            return f"data:{mime};base64,{base64.b64encode(data).decode()}"

    # Download from URL
    url = image_url
    if url.startswith("/media/"):
        url = BASE_URL + url

    try:
        async with httpx.AsyncClient(timeout=15, follow_redirects=True) as client:
            resp = await client.get(url)
            if resp.status_code == 200:
                ct = resp.headers.get("content-type", "image/jpeg")
                return f"data:{ct};base64,{base64.b64encode(resp.content).decode()}"
    except Exception as e:
        logger.warning("Failed to download image %s: %s", url, e)

    return None


async def describe_media(image_url: str, context: str = "") -> str | None:
    """Describe an image using Llama 3.2 Vision.

    Downloads the image and sends as base64 to CF Workers AI.
    """
    if not CF_ACCOUNT or not CF_TOKEN:
        logger.warning("CF credentials not configured")
        return None

    b64 = await _load_image_b64(image_url)
    if not b64:
        logger.warning("Could not load image: %s", image_url)
        return None

    ctx = f" Ce compte est dans la niche {context}." if context else ""
    prompt = (
        "Décris cette image en 2-3 phrases concises pour un brief créatif. "
        "Concentre-toi sur : la pose du sujet, le cadrage/angle, le décor/lieu, "
        "l'ambiance lumineuse, les vêtements/style, et l'émotion dégagée."
        f"{ctx} "
        "Réponds uniquement avec la description, sans introduction ni commentaire."
    )

    payload = {
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": b64}},
                ],
            }
        ],
        "max_tokens": 300,
    }

    try:
        async with httpx.AsyncClient(timeout=45) as client:
            resp = await client.post(
                f"{CF_BASE}/{CF_VISION_MODEL}",
                headers={"Authorization": f"Bearer {CF_TOKEN}"},
                json=payload,
            )
            data = resp.json()

        if not data.get("success"):
            errors = data.get("errors", [])
            logger.warning("CF Vision failed: %s", errors)
            return None

        result = data.get("result", {})
        text = result.get("response", "")
        if not text and isinstance(result, dict):
            choices = result.get("choices", [])
            if choices:
                text = choices[0].get("message", {}).get("content", "")

        return text.strip() if text else None

    except Exception as e:
        logger.error("CF Vision error: %s", e)
        return None


async def generate_fusion_concept(
    sources: list[dict],
    fusion_name: str = "",
) -> dict | None:
    """Generate a creative concept for a fusion using Llama 3.1 8B.

    Args:
        sources: List of source dicts with keys: handle, media_index, fields, description
        fusion_name: Name of the fusion

    Returns:
        Dict with concept, hook, format keys, or None on error
    """
    if not CF_ACCOUNT or not CF_TOKEN:
        logger.warning("CF credentials not configured")
        return None

    # Build prompt from sources
    src_parts = []
    for i, src in enumerate(sources):
        lines = [f"Média {i + 1} (source: @{src.get('handle', '?')})"]
        fields = src.get("fields", {})
        for k, v in fields.items():
            if v and str(v).strip():
                lines.append(f"  - {k}: {v}")
        desc = src.get("description", "")
        if desc:
            lines.append(f"  - Description visuelle: {desc}")
        takes = src.get("takes", [])
        if takes:
            lines.append(f"  - Éléments à reprendre: {', '.join(takes)}")
        src_parts.append("\n".join(lines))

    sources_text = "\n\n".join(src_parts)

    prompt = f"""Tu es un directeur créatif pour des créatrices de contenu sur Instagram.

On te donne {len(sources)} médias sources d'inspirations différentes. L'objectif est de créer UN SEUL nouveau média qui fusionne les meilleurs éléments de chaque source.

Nom de la fusion : {fusion_name or 'Sans nom'}

Sources :
{sources_text}

Génère un concept créatif pour ce nouveau média fusionné. Réponds en JSON avec exactement ces clés :
- "concept": description complète du concept en 2-3 phrases (comment combiner les éléments)
- "hook": la première chose que le viewer voit/lit (1 phrase)
- "format": le format recommandé (ex: Reel 9:16, Carrousel 3 slides, Photo portrait)

Réponds UNIQUEMENT avec le JSON, sans markdown, sans commentaire."""

    payload = {
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": 400,
    }

    try:
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post(
                f"{CF_BASE}/{CF_TEXT_MODEL}",
                headers={"Authorization": f"Bearer {CF_TOKEN}"},
                json=payload,
            )
            data = resp.json()

        if not data.get("success"):
            logger.warning("CF Text AI failed: %s", data.get("errors"))
            return None

        result = data.get("result", {})
        if isinstance(result, str):
            text = result.strip()
        elif isinstance(result, dict):
            resp_val = result.get("response", "")
            text = resp_val if isinstance(resp_val, str) else str(resp_val)
            text = text.strip()
        else:
            text = str(result).strip()
        if not text:
            return None

        # Parse JSON from response (handle markdown code blocks)
        if text.startswith("```"):
            text = text.split("```")[1]
            if text.startswith("json"):
                text = text[4:]
        text = text.strip()

        import json
        try:
            result = json.loads(text)
            return {
                "concept": result.get("concept", ""),
                "hook": result.get("hook", ""),
                "format": result.get("format", ""),
            }
        except json.JSONDecodeError:
            # Fallback: use raw text as concept
            return {"concept": text, "hook": "", "format": ""}

    except Exception as e:
        logger.error("CF Text AI error: %s", e)
        return None
