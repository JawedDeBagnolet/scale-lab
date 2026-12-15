"""
Client for the Scale Links Worker API.
Syncs links, domains and templates from the backend to the Worker KV.
"""

import os
import logging
from typing import Any

import httpx

logger = logging.getLogger(__name__)

WORKER_URL = os.getenv("SCALE_LINKS_URL", "https://scale-links.timothee-aubree3.workers.dev")
WORKER_TOKEN = os.getenv("SCALE_LINKS_TOKEN", "")


def _headers() -> dict[str, str]:
    return {
        "Authorization": f"Bearer {WORKER_TOKEN}",
        "Content-Type": "application/json",
    }


async def _post(path: str, data: dict[str, Any]) -> dict:
    """POST to Worker API with error handling."""
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.post(
                f"{WORKER_URL}{path}",
                json=data,
                headers=_headers(),
            )
            result = resp.json()
            if not result.get("ok"):
                logger.warning("Worker API error %s: %s", path, result.get("error"))
            return result
    except Exception as e:
        logger.error("Worker API call failed %s: %s", path, e)
        return {"ok": False, "error": str(e)}


async def _get(path: str, params: dict | None = None) -> dict:
    """GET from Worker API."""
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.get(
                f"{WORKER_URL}{path}",
                params=params,
                headers=_headers(),
            )
            return resp.json()
    except Exception as e:
        logger.error("Worker API GET failed %s: %s", path, e)
        return {"ok": False, "error": str(e)}


async def _delete(path: str, data: dict[str, Any]) -> dict:
    """DELETE on Worker API."""
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.request(
                "DELETE",
                f"{WORKER_URL}{path}",
                json=data,
                headers=_headers(),
            )
            return resp.json()
    except Exception as e:
        logger.error("Worker API DELETE failed %s: %s", path, e)
        return {"ok": False, "error": str(e)}


# ═══════════════════════════════════════════
# DOMAINS
# ═══════════════════════════════════════════


async def sync_domain(domain_id: str, hostname: str, persona_id: str = "",
                      max_links: int = 200, auto_dns: bool = True) -> dict:
    """Create or update a domain on the Worker (with auto DNS setup)."""
    return await _post("/api/domains", {
        "id": domain_id,
        "hostname": hostname,
        "persona_id": persona_id,
        "max_links": max_links,
        "auto_dns": auto_dns,
    })


async def delete_domain(domain_id: str) -> dict:
    """Delete a domain from the Worker (also cleans up DNS)."""
    return await _delete("/api/domains", {"id": domain_id})


# ═══════════════════════════════════════════
# LINKS
# ═══════════════════════════════════════════


async def sync_link(
    link_id: str,
    slug: str,
    domain: str,
    *,
    link_type: str = "direct",
    destination: str = "",
    template_id: str = "",
    display_name: str = "",
    bio: str = "",
    avatar_url: str = "",
    background_url: str = "",
    # Safe page
    safe_bio: str = "",
    safe_avatar_url: str = "",
    safe_og_title: str = "",
    safe_og_description: str = "",
    safe_og_image: str = "",
    # LP settings
    lp_layout: str = "clair",
    lp_accent: str = "#7c5cff",
    lp_socials: dict | None = None,
    lp_chips: list | None = None,
    lp_verified: bool = False,
    lp_location: str = "",
    lp_tagline: str = "",
    # Blocks with per-button protection
    blocks: list | None = None,
    # Attribution
    account_id: str = "",
    platform: str = "",
    persona_id: str = "",
    # Conditions
    conditions: dict | None = None,
    active: bool = True,
) -> dict:
    """Create or update a link on the Worker."""
    return await _post("/api/links", {
        "id": link_id,
        "slug": slug,
        "domain": domain,
        "type": link_type,
        "destination": destination,
        "template_id": template_id,
        "display_name": display_name,
        "bio": bio,
        "avatar_url": avatar_url,
        "background_url": background_url,
        "safe_bio": safe_bio,
        "safe_avatar_url": safe_avatar_url,
        "safe_og_title": safe_og_title,
        "safe_og_description": safe_og_description,
        "safe_og_image": safe_og_image,
        "lp_layout": lp_layout,
        "lp_accent": lp_accent,
        "lp_socials": lp_socials or {},
        "lp_chips": lp_chips or [],
        "lp_verified": lp_verified,
        "lp_location": lp_location,
        "lp_tagline": lp_tagline,
        "blocks": blocks or [],
        "account_id": account_id,
        "platform": platform,
        "persona_id": persona_id,
        "conditions": conditions or {},
        "active": active,
    })


async def delete_link(link_id: str) -> dict:
    """Delete a link from the Worker."""
    return await _delete("/api/links", {"id": link_id})


async def assign_link(link_id: str, account_id: str, platform: str = "") -> dict:
    """Assign a link to a specific account."""
    return await _post("/api/links/assign", {
        "link_id": link_id,
        "account_id": account_id,
        "platform": platform,
    })


async def unassign_link(link_id: str) -> dict:
    """Remove account assignment from a link."""
    return await _post("/api/links/unassign", {"link_id": link_id})


# ═══════════════════════════════════════════
# ANALYTICS (read from Worker)
# ═══════════════════════════════════════════


async def get_analytics(link_id: str = "", domain: str = "", days: int = 7) -> dict:
    """Get click analytics from the Worker."""
    params = {"days": str(days)}
    if link_id:
        params["link_id"] = link_id
    if domain:
        params["domain"] = domain
    return await _get("/api/analytics", params)


async def get_leads(domain: str = "", status: str = "", limit: int = 50) -> dict:
    """Get leads from the Worker CRM."""
    params = {"limit": str(limit)}
    if domain:
        params["domain"] = domain
    if status:
        params["status"] = status
    return await _get("/api/leads", params)


async def get_lead_stats(days: int = 7) -> dict:
    """Get lead statistics from the Worker."""
    return await _get("/api/leads/stats", {"days": str(days)})


# ═══════════════════════════════════════════
# TEMPLATES
# ═══════════════════════════════════════════


async def list_templates() -> dict:
    """List all LP templates from the Worker."""
    return await _get("/api/templates")


async def sync_template(template_id: str, name: str, html: str,
                        category: str = "custom") -> dict:
    """Create or update a LP template on the Worker."""
    return await _post("/api/templates", {
        "id": template_id,
        "name": name,
        "html": html,
        "category": category,
    })
