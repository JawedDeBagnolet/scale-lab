"""Session extraction — read cookies/tokens from iPhone via MCP.

ScaleTweak automatically extracts sessions to /tmp/scale_session.json
after 15s of app launch. This service reads that file via SSH and
optionally verifies the session via IG private API.

Ported from VPS th_iphone/interact/session_extract.py.
"""

import json
import logging
from typing import Any

from app.services.dispatch import mcp_call, _ssh_exec, DEFAULT_MCP_PORT, DEFAULT_SSH_PORT

logger = logging.getLogger("session_extract")

# Fallback IG version + build (used only if live detection fails)
_FALLBACK_IG_VERSION = "457.1.0"
_FALLBACK_IG_BUILD = "1129899303"

# iPhone model → (identifier, scale, resolution)
_IPHONE_SPECS: dict[str, tuple[str, str, str]] = {
    "iPhone X":    ("iPhone10,6", "3.00", "1125x2436"),
    "iPhone XS":   ("iPhone11,2", "3.00", "1125x2436"),
    "iPhone 11":   ("iPhone12,1", "2.00", "828x1792"),
    "iPhone 11 Pro": ("iPhone12,3", "3.00", "1125x2436"),
    "iPhone 12":   ("iPhone13,2", "3.00", "1170x2532"),
    "iPhone 12 Pro": ("iPhone13,3", "3.00", "1170x2532"),
    "iPhone 13":   ("iPhone14,5", "3.00", "1170x2532"),
    "iPhone 13 Pro": ("iPhone14,2", "3.00", "1170x2532"),
    "iPhone 14":   ("iPhone14,7", "3.00", "1170x2532"),
    "iPhone 14 Pro": ("iPhone15,2", "3.00", "1179x2556"),
    "iPhone SE":   ("iPhone14,6", "2.00", "750x1334"),
}


async def _detect_ig_version(ssh_port: int, host: str = "127.0.0.1") -> tuple[str, str]:
    """Read the real IG version + build from the iPhone's installed app.

    Parses CFBundleShortVersionString and CFBundleVersion from Info.plist
    via SSH. Returns (version, build) or fallbacks if detection fails.
    """
    cmd = (
        "for d in /var/containers/Bundle/Application/*/Instagram.app/Info.plist; do "
        "cat \"$d\" 2>/dev/null | grep -a -A1 CFBundleShortVersionString | tail -1; "
        "cat \"$d\" 2>/dev/null | grep -a -A1 CFBundleVersion | tail -1; "
        "break; done"
    )
    try:
        ok, output = await _ssh_exec(ssh_port, cmd, host=host, timeout=10)
        if ok and output:
            text = output if isinstance(output, str) else output.decode()
            lines = [l.strip() for l in text.strip().split("\n") if l.strip()]
            version, build = _FALLBACK_IG_VERSION, _FALLBACK_IG_BUILD
            for line in lines:
                # Extract value from XML: <string>457.1.0</string>
                if "<string>" in line:
                    val = line.split("<string>")[1].split("</string>")[0].strip()
                    if "." in val and not val.isdigit():
                        version = val  # CFBundleShortVersionString (e.g. "457.1.0")
                    elif val.isdigit():
                        build = val    # CFBundleVersion (e.g. "1129899303")
            if version != _FALLBACK_IG_VERSION or build != _FALLBACK_IG_BUILD:
                logger.info("ig_version detected: %s (build %s)", version, build)
            return version, build
    except Exception as e:
        logger.warning("ig_version detection failed: %s", e)
    return _FALLBACK_IG_VERSION, _FALLBACK_IG_BUILD


async def _detect_ios_version(ssh_port: int, host: str = "127.0.0.1") -> str:
    """Read the real iOS version from the iPhone via SSH."""
    try:
        ok, output = await _ssh_exec(ssh_port, "sw_vers -productVersion", host=host, timeout=10)
        if ok and output:
            text = (output if isinstance(output, str) else output.decode()).strip()
            if text and text[0].isdigit():
                logger.info("ios_version detected: %s", text)
                return text.replace(".", "_")
    except Exception as e:
        logger.warning("ios_version detection failed: %s", e)
    return "16_7_16"


def _build_user_agent(iphone, ig_version: str = "", ig_build: str = "", ios_ver: str = "") -> str:
    """Build an IG-matching User-Agent from iPhone DB record + detected versions."""
    # Try to match iphone.name to a known model (e.g. "iPhone X #1" → "iPhone X")
    identifier, scale, resolution = "iPhone10,6", "3.00", "1125x2436"
    name = (iphone.name or "").strip()
    for model_name, specs in sorted(_IPHONE_SPECS.items(), key=lambda x: -len(x[0])):
        if model_name.lower() in name.lower():
            identifier, scale, resolution = specs
            break

    if not ios_ver:
        ios_ver = (iphone.ios_version or "").strip().replace(".", "_")
    if not ios_ver or ios_ver == "-":
        ios_ver = "16_7_16"

    v = ig_version or _FALLBACK_IG_VERSION
    b = ig_build or _FALLBACK_IG_BUILD

    return (
        f"Instagram {v} "
        f"({identifier}; iOS {ios_ver}; fr_FR; fr; "
        f"scale={scale}; {resolution}; {b})"
    )


async def extract_session(
    mcp_port: int = DEFAULT_MCP_PORT,
    ssh_port: int = DEFAULT_SSH_PORT,
    *,
    host: str = "127.0.0.1",
    container_uuid: str | None = None,
) -> dict | None:
    """Read the session JSON extracted by ScaleTweak on the iPhone.

    If container_uuid is given, reads the per-container file first
    (/tmp/scale_session_{uuid}.json), then falls back to the global file.

    Returns dict with: sessionid, csrftoken, ds_user_id, mid, ig_did,
    authorization (Bearer IGT:2:...) or None if not found.
    """
    # Build list of files to try: per-container first, then global
    files_to_try = []
    if container_uuid:
        files_to_try.append(f"/tmp/scale_session_{container_uuid}.json")
    files_to_try.append("/tmp/scale_session.json")

    for session_file in files_to_try:
        # Method 1: Read via MCP run_command (faster, no SSH needed for this)
        result = await mcp_call(
            mcp_port, "run_command",
            {"command": f"cat {session_file} 2>/dev/null || echo '{{}}'"},
            timeout=10, host=host,
        )
        if result:
            try:
                content = result.get("content", [{}])
                if content and isinstance(content, list):
                    raw = content[0].get("text", "{}")
                    data = json.loads(raw)
                    if data.get("sessionid") or data.get("authorization"):
                        logger.info("session extracted via MCP from %s: user=%s",
                                    session_file, data.get("ds_user_id", "?"))
                        return data
            except (json.JSONDecodeError, Exception) as e:
                logger.warning("Failed to parse session JSON via MCP (%s): %s", session_file, e)

        # Method 2: Read via SSH (fallback)
        ok, output = await _ssh_exec(
            ssh_port,
            f"cat {session_file} 2>/dev/null || echo '{{}}'",
            host=host, timeout=10,
        )
        if ok and output:
            try:
                text = output if isinstance(output, str) else output.decode()
                data = json.loads(text.strip())
                if data.get("sessionid") or data.get("authorization"):
                    logger.info("session extracted via SSH from %s: user=%s",
                                session_file, data.get("ds_user_id", "?"))
                    return data
            except (json.JSONDecodeError, Exception) as e:
                logger.warning("Failed to parse session JSON via SSH (%s): %s", session_file, e)

    logger.warning("No session found on device (mcp_port=%d, ssh_port=%d)", mcp_port, ssh_port)
    return None


async def verify_session(
    session: dict,
    *,
    platform: str = "ig",
    proxy_url: str | None = None,
) -> dict:
    """Verify a session is still valid via the IG/Threads private API.

    Also extracts csrftoken from the API response if not already present.
    Uses Scrapigo proxy if available to avoid datacenter IP blocks.

    Returns: {"valid": bool, "status": str, "username": str|None, "csrftoken": str|None}
    """
    import httpx

    sessionid = session.get("sessionid", "")
    csrftoken = session.get("csrftoken", "")
    ds_user_id = session.get("ds_user_id", "")
    mid = session.get("mid", "")
    authorization = session.get("authorization", "")

    if not sessionid and not authorization:
        return {"valid": False, "status": "no_session", "username": None, "csrftoken": None}

    # Auto-resolve proxy via Scrapigo if not provided
    if not proxy_url:
        try:
            from app.services.scrapigo import get_scrapigo_client
            sg = await get_scrapigo_client()
            if sg:
                logger.info("verify_session: Scrapigo client OK, generating proxy...")
                proxy_obj = await sg.get_proxy_for_account(ds_user_id or "verify", country="FR")
                if proxy_obj:
                    proxy_url = proxy_obj.url
                    logger.info("verify_session: using Scrapigo proxy %s:%s", proxy_obj.host, proxy_obj.port)
                else:
                    logger.warning("verify_session: Scrapigo proxy generation returned None")
            else:
                logger.warning("verify_session: no Scrapigo client (key missing?)")
        except Exception as e:
            logger.warning("verify_session: Scrapigo proxy error: %s", e)

    cookie_parts = []
    if sessionid:
        cookie_parts.append(f"sessionid={sessionid}")
    if csrftoken:
        cookie_parts.append(f"csrftoken={csrftoken}")
    if ds_user_id:
        cookie_parts.append(f"ds_user_id={ds_user_id}")
    if mid:
        cookie_parts.append(f"mid={mid}")

    # Use the SAME User-Agent the API clients use — must match the session's
    # origin device.  If session_data contains user_agent, prefer it;
    # otherwise fall back to the same default as IGScraperClient / IGApiClient.
    _DEFAULT_IG_UA = "Instagram 457.1.0 (iPhone10,6; iOS 16_7_16; fr_FR; fr; scale=3.00; 1125x2436; 1129899303)"
    _DEFAULT_TH_UA = "Barcelona 345.0.0.24.109 iOS"
    headers = {
        "Cookie": "; ".join(cookie_parts),
        "User-Agent": session.get("user_agent", _DEFAULT_TH_UA if platform == "th" else _DEFAULT_IG_UA),
        "X-IG-App-ID": "238260118697367" if platform == "th" else "124024574287414",
        "X-IG-App-Locale": "fr_FR",
        "X-IG-Device-Locale": "fr_FR",
        "Accept-Language": "fr-FR,fr;q=0.9",
    }
    if csrftoken:
        headers["X-CSRFToken"] = csrftoken
    if authorization:
        headers["Authorization"] = authorization

    try:
        logger.info("verify_session: proxy=%s", proxy_url[:30] if proxy_url else "NONE (direct)")
        async with httpx.AsyncClient(timeout=15, verify=False, proxy=proxy_url) as client:
            # Use /accounts/current_user/ — lighter and more reliable for session check
            url = "https://i.instagram.com/api/v1/accounts/current_user/?edit=true"
            resp = await client.get(url, headers=headers)
            logger.info("verify_session: HTTP %s (via %s)", resp.status_code, "proxy" if proxy_url else "direct")

            # Extract csrftoken from response cookies or headers
            extracted_csrf = None
            for cookie_header in resp.headers.get_list("set-cookie"):
                if "csrftoken=" in cookie_header:
                    extracted_csrf = cookie_header.split("csrftoken=")[1].split(";")[0]
                    break
            if not extracted_csrf:
                extracted_csrf = resp.headers.get("x-csrftoken")

            if resp.status_code == 200:
                data = resp.json()
                username = data.get("user", {}).get("username")
                return {"valid": True, "status": "active", "username": username, "csrftoken": extracted_csrf}
            elif resp.status_code == 401:
                return {"valid": False, "status": "expired", "username": None, "csrftoken": extracted_csrf}
            elif resp.status_code == 400:
                body = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
                if "checkpoint" in str(body):
                    return {"valid": False, "status": "checkpoint", "username": None, "csrftoken": extracted_csrf}
                return {"valid": False, "status": "error_400", "username": None, "csrftoken": extracted_csrf}
            else:
                return {"valid": False, "status": f"http_{resp.status_code}", "username": None, "csrftoken": extracted_csrf}

    except Exception as e:
        logger.warning("Session verification failed: %s", e)
        return {"valid": False, "status": f"error: {str(e)[:100]}", "username": None, "csrftoken": None}


async def get_own_profile(compte) -> dict | None:
    """Fetch the account's own profile using its saved session cookies.

    Uses /api/v1/accounts/current_user/?edit=true with the account's own
    session (not a scraper), via Scrapigo proxy. Returns full profile data
    with accurate is_business, is_professional, account_type, category etc.
    """
    session = compte.session_data or {}
    sessionid = session.get("sessionid")
    csrftoken = session.get("csrftoken")
    ds_user_id = session.get("ds_user_id")
    mid = session.get("mid")
    authorization = session.get("authorization")

    if not sessionid and not authorization:
        logger.warning("get_own_profile: no session for %s", compte.handle)
        return None

    # Get Scrapigo proxy
    proxy_url = None
    try:
        from app.services.scrapigo import get_scrapigo_client
        sg = await get_scrapigo_client()
        if sg:
            proxy_obj = await sg.get_proxy_for_account(ds_user_id or compte.handle, country="FR")
            if proxy_obj:
                proxy_url = proxy_obj.url
    except Exception as e:
        logger.warning("get_own_profile: proxy error: %s", e)

    cookie_parts = []
    if sessionid:
        cookie_parts.append(f"sessionid={sessionid}")
    if csrftoken:
        cookie_parts.append(f"csrftoken={csrftoken}")
    if ds_user_id:
        cookie_parts.append(f"ds_user_id={ds_user_id}")
    if mid:
        cookie_parts.append(f"mid={mid}")

    platform = compte.plateforme or "ig"
    _DEFAULT_UA = "Instagram 457.1.0 (iPhone10,6; iOS 16_7_16; fr_FR; fr; scale=3.00; 1125x2436; 1129899303)"
    headers = {
        "Cookie": "; ".join(cookie_parts),
        "User-Agent": session.get("user_agent", _DEFAULT_UA),
        "X-IG-App-ID": "124024574287414",
        "X-IG-App-Locale": "fr_FR",
        "X-IG-Device-Locale": "fr_FR",
        "Accept-Language": "fr-FR,fr;q=0.9",
    }
    if csrftoken:
        headers["X-CSRFToken"] = csrftoken
    if authorization:
        headers["Authorization"] = authorization

    try:
        import httpx
        async with httpx.AsyncClient(timeout=15, verify=False, proxy=proxy_url) as client:
            url = "https://i.instagram.com/api/v1/accounts/current_user/?edit=true"
            resp = await client.get(url, headers=headers)

            if resp.status_code != 200:
                logger.warning("get_own_profile: HTTP %s for %s", resp.status_code, compte.handle)
                return None

            data = resp.json()
            user = data.get("user", {})
            if not user:
                return None

            # Log all keys for debugging (helps discover age_limit field)
            logger.info("get_own_profile: raw keys for %s: %s", compte.handle, sorted(user.keys()))

            is_pro = (
                user.get("is_business", False)
                or user.get("is_professional", False)
                or (user.get("account_type", 1) or 1) >= 3
                or bool(user.get("category_name") or user.get("category"))
            )

            return {
                "pk": user.get("pk"),
                "username": user.get("username"),
                "full_name": user.get("full_name", ""),
                "biography": user.get("biography", ""),
                "profile_pic_url": user.get("profile_pic_url", ""),
                "hd_profile_pic_url": (user.get("hd_profile_pic_url_info", {}) or {}).get("url", ""),
                "is_verified": user.get("is_verified", False),
                "is_private": user.get("is_private", False),
                "is_business": is_pro,
                "is_professional": user.get("is_professional", False),
                "account_type": user.get("account_type"),
                "follower_count": user.get("follower_count", 0),
                "following_count": user.get("following_count", 0),
                "media_count": user.get("media_count", 0),
                "external_url": user.get("external_url", ""),
                "category": user.get("category_name", user.get("category", "")),
                "phone_number": user.get("phone_number", ""),
                "email": user.get("email", ""),
                "gender": user.get("gender"),  # 1=Homme, 2=Femme, 3=Custom
                "custom_gender": user.get("custom_gender", ""),  # texte libre quand gender=3
            }

    except Exception as e:
        logger.warning("get_own_profile failed for %s: %s", compte.handle, e)
        return None


async def extract_and_store(
    compte_id: str,
    mcp_port: int = DEFAULT_MCP_PORT,
    ssh_port: int = DEFAULT_SSH_PORT,
    *,
    host: str = "127.0.0.1",
    platform: str = "ig",
) -> dict | None:
    """Extract session, verify it, and store in DB for the given account.

    Returns the session dict if valid, None otherwise.
    """
    from uuid import UUID
    from app.db import AsyncSessionLocal
    from app.models.compte import Compte

    # Try to get container_uuid from the compte's env for per-container file
    container_uuid = None
    try:
        async with AsyncSessionLocal() as db_uuid:
            c = await db_uuid.get(Compte, UUID(str(compte_id)))
            if c and c.env:
                container_uuid = c.env.get("container_uuid")
    except Exception:
        pass

    session = await extract_session(mcp_port, ssh_port, host=host, container_uuid=container_uuid)
    if not session:
        return None

    # Verify the session
    check = await verify_session(session, platform=platform)
    logger.info(
        "session verify for %s: valid=%s status=%s",
        compte_id, check["valid"], check["status"],
    )

    if not check["valid"]:
        return None

    # Merge csrftoken from API response into session data
    if check.get("csrftoken") and not session.get("csrftoken"):
        session["csrftoken"] = check["csrftoken"]
        logger.info("csrftoken extracted from API response for %s", compte_id)

    # Build user_agent from live device info (IG version, iOS version, model).
    # Detected fresh each time so IG updates are picked up automatically.
    try:
        # Detect real IG version + iOS version from the iPhone
        ig_version, ig_build = await _detect_ig_version(ssh_port, host=host)
        ios_ver = await _detect_ios_version(ssh_port, host=host)

        async with AsyncSessionLocal() as db_ua:
            from app.models.iphone import IPhone
            compte_tmp = await db_ua.get(Compte, UUID(str(compte_id)))
            if compte_tmp and compte_tmp.device_id:
                iphone = await db_ua.get(IPhone, UUID(str(compte_tmp.device_id)))
                if iphone:
                    # Update iOS version in DB if we detected a real one
                    if ios_ver and ios_ver != "-":
                        iphone.ios_version = ios_ver.replace("_", ".")
                        await db_ua.commit()

                    ua = _build_user_agent(iphone, ig_version=ig_version, ig_build=ig_build, ios_ver=ios_ver)
                    session["user_agent"] = ua
                    logger.info("user_agent built: %s", ua)
    except Exception as e:
        logger.warning("Failed to build user_agent for %s: %s", compte_id, e)

    # ── Safety check: verify extracted session belongs to this compte ──
    # /tmp/scale_session.json is a global file. If the container switch failed
    # or ScaleTweak didn't have time to extract, the file still contains the
    # PREVIOUS account's session. Storing it would corrupt this compte's data.
    session_username = session.get("username", "")
    session_uid = session.get("ds_user_id", "")
    try:
        async with AsyncSessionLocal() as db_check:
            compte_check = await db_check.get(Compte, UUID(str(compte_id)))
            if compte_check:
                handle = (compte_check.handle or "").lower()
                # Check 1: if session has a username, it must match the compte handle
                if session_username and session_username.lower() != handle:
                    logger.warning(
                        "session mismatch for %s: extracted username=%s but compte handle=%s — SKIPPING",
                        compte_id, session_username, handle,
                    )
                    return None
                # Check 2: if compte already has session_data with a different ds_user_id,
                # and the new session has a different uid, warn (but allow first extraction)
                existing = compte_check.session_data or {}
                existing_uid = existing.get("ds_user_id", "")
                if existing_uid and session_uid and existing_uid != session_uid:
                    logger.warning(
                        "session uid changed for %s: was %s, now %s — updating",
                        handle, existing_uid, session_uid,
                    )
    except Exception as e:
        logger.warning("session safety check failed for %s: %s", compte_id, e)

    # Store in DB (update the compte's session_data field if it exists)
    try:
        async with AsyncSessionLocal() as db:
            compte = await db.get(Compte, UUID(str(compte_id)))
            if compte and hasattr(compte, "session_data"):
                compte.session_data = session
                await db.commit()
                logger.info("session stored for compte %s (uid=%s)", compte_id, session_uid)
    except Exception as e:
        logger.warning("Failed to store session for %s: %s", compte_id, e)

    return session
