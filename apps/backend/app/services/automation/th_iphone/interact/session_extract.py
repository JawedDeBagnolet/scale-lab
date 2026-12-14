"""
th_iphone/interact/session_extract.py — Extraction session Threads via Frida.

Extrait le bearer Threads depuis la memoire de l'app via frida-server,
enrichit avec sessionid (base64), mid et rur (API call).

Le bearer Threads est DIFFERENT du bearer IG :
- ds_user_id = Threads PK (pas IG PK)
- App-ID = 1546306509211461
- User-Agent = Barcelona ... (pas Instagram ...)
- Stocke en memoire, pas dans le plist → extraction via Frida uniquement

Prerequis:
- frida-server sur iPhone (port 27042, tunnel reverse SSH)
- frida-tools installe sur le VPS (pip3 install frida-tools)
- App Threads ouverte et connectee au compte

Usage:
    from ..interact.session_extract import extract_threads_session
"""

import asyncio
import base64
import json
import logging
import os
import re

import httpx

logger = logging.getLogger("automation.th_session_extract")

# Path to the Frida JS script on the VPS
# __file__ = .../app/services/automation/th_iphone/interact/session_extract.py
# target  = .../scripts/threads/frida_extract_bearer.js
# That's 5 levels up from __file__'s dir to reach apps/backend/
FRIDA_JS = os.path.normpath(os.path.join(
    os.path.dirname(__file__),
    "..", "..", "..", "..", "..",  # → apps/backend/
    "scripts", "threads", "frida_extract_bearer.js",
))

TH_APP_ID = "1546306509211461"


async def extract_threads_session(log=print):
    """Extract Threads session via Frida + API enrichment.

    1. Run frida on VPS → connects to iPhone frida-server (port 27042 via tunnel)
    2. Parse bearer, username, ds_user_id, device_id, user_agent from Frida output
    3. Decode sessionid from bearer (base64)
    4. API call to get mid and rur from set-cookie headers
    5. Return full session dict

    Returns dict with session data, or None on failure.
    """
    log("   [session] extraction via Frida...")

    # ── 1. Run Frida ──
    # Use absolute path — systemd services have a stripped-down PATH
    # that may not include /usr/local/bin where pip installs frida-tools
    frida_bin = "/usr/local/bin/frida"
    if not os.path.exists(frida_bin):
        frida_bin = "frida"  # fallback to PATH lookup

    frida_cmd = [
        frida_bin, "-H", "127.0.0.1",
        "-n", "Threads",
        "-l", FRIDA_JS,
        "-q",
    ]

    try:
        proc = await asyncio.create_subprocess_exec(
            *frida_cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=30)
        output = stdout.decode("utf-8", errors="replace")
    except asyncio.TimeoutError:
        log("   [session] ❌ Frida timeout (30s)")
        return None
    except FileNotFoundError:
        log("   [session] ❌ frida-tools non installe (pip3 install frida-tools)")
        return None
    except Exception as e:
        log("   [session] ❌ Frida erreur: %s" % str(e)[:100])
        return None

    # ── 2. Parse BEARER_JSON line ──
    bearer_line = None
    for line in output.splitlines():
        if line.startswith("BEARER_JSON:"):
            bearer_line = line[len("BEARER_JSON:"):]
            break

    if not bearer_line:
        log("   [session] ❌ pas de BEARER_JSON dans la sortie Frida")
        if output.strip():
            # Log first few lines for debugging
            for dbg_line in output.strip().splitlines()[:5]:
                log("   [frida] %s" % dbg_line)
        return None

    try:
        data = json.loads(bearer_line)
    except json.JSONDecodeError:
        log("   [session] ❌ JSON invalide: %s" % bearer_line[:100])
        return None

    bearer = data.get("bearer", "")
    ds_user_id = data.get("ds_user_id", "")
    username = data.get("username", "")
    device_id = data.get("device_id", "")
    user_agent = data.get("user_agent", "")

    if not bearer:
        log("   [session] ❌ bearer vide")
        return None

    log("   [session] ✅ bearer @%s (pk=%s)" % (username, ds_user_id))

    # ── 3. Decode sessionid from bearer ──
    sessionid = ""
    try:
        token_b64 = bearer.replace("Bearer IGT:2:", "")
        decoded = json.loads(base64.b64decode(token_b64))
        sessionid = decoded.get("sessionid", "")
    except Exception:
        log("   [session] ⚠️ impossible de decoder sessionid du bearer")

    if sessionid:
        log("   [session] ✅ sessionid extrait")

    # ── 4. API call for mid + rur ──
    mid = ""
    rur = ""

    cookies = f"ds_user_id={ds_user_id}"
    if sessionid:
        cookies = f"sessionid={sessionid};{cookies}"

    try:
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.get(
                "https://i.instagram.com/api/v1/accounts/current_user/?edit=true",
                headers={
                    "Authorization": bearer,
                    "X-IG-App-ID": TH_APP_ID,
                    "User-Agent": user_agent or "Barcelona 458.0.0.33.128",
                    "X-IG-Device-ID": device_id,
                    "Cookie": cookies,
                },
            )

            # Extract mid from set-cookie header (not ig-set-x-mid anymore)
            for cookie_header in resp.headers.get_list("set-cookie"):
                if cookie_header.startswith("mid="):
                    mid = cookie_header.split(";")[0].replace("mid=", "")
                elif cookie_header.startswith("rur="):
                    rur = cookie_header.split(";")[0].replace("rur=", "").strip('"')

            if mid:
                log("   [session] ✅ mid: %s" % mid)
            else:
                log("   [session] ⚠️ pas de mid (non critique pour lecture)")

    except Exception as e:
        log("   [session] ⚠️ API enrichment echoue: %s" % str(e)[:80])

    # ── 5. Build session dict ──
    session = {
        "bearer": bearer,
        "ds_user_id": ds_user_id,
        "username": username,
        "device_id": device_id,
        "user_agent": user_agent,
        "app_id": TH_APP_ID,
        "sessionid": sessionid,
        "mid": mid,
        "rur": rur,
    }

    log("   [session] ✅ session complete (%d cles)" % len([v for v in session.values() if v]))
    return session


async def check_account_status(sessionid, user_id=None, log=print, proxy=None):
    """Verifie le statut du compte via l'API privee IG."""
    log("-> Verification statut compte")

    status = {
        "active": False,
        "checkpoint": False,
        "banned": False,
        "restricted": False,
        "followers": None,
        "following": None,
        "posts": None,
        "error": None,
    }

    if not sessionid:
        status["error"] = "no_sessionid"
        return status

    headers = {
        "Cookie": "sessionid=%s" % sessionid,
        "User-Agent": "Barcelona 341.0.0.36.109 Android",
        "X-IG-App-ID": "238260118697367",
    }

    try:
        async with httpx.AsyncClient(proxy=proxy, timeout=10) as client:
            # Test 1: timeline feed
            r = await client.get("%s/feed/timeline/" % "https://i.instagram.com/api/v1", headers=headers)

            if r.status_code == 200:
                status["active"] = True
                log("   ✅ session active")

            elif r.status_code == 401:
                status["error"] = "session_expired"
                log("   ❌ session expiree")
                return status

            elif r.status_code == 400:
                try:
                    body = r.json()
                except Exception:
                    body = {}
                if "challenge" in str(body).lower():
                    status["checkpoint"] = True
                    status["error"] = "checkpoint"
                    log("   ⚠️  CHECKPOINT")
                elif "feedback" in str(body).lower():
                    status["restricted"] = True
                    status["error"] = "action_blocked"
                    log("   ⚠️  action bloquee")
                else:
                    status["error"] = "unknown_400"
                    log("   ❌ erreur 400: %s" % str(body)[:100])
                return status

            elif r.status_code == 429:
                status["error"] = "rate_limited"
                log("   ⚠️  rate limited")
                return status

            # Test 2: info du compte
            if user_id:
                r2 = await client.get(
                    "%s/users/%s/info/" % ("https://i.instagram.com/api/v1", user_id),
                    headers=headers,
                )
                if r2.status_code == 200:
                    data = r2.json()
                    user = data.get("user", {})
                    status["followers"] = user.get("follower_count")
                    status["following"] = user.get("following_count")
                    status["posts"] = user.get("media_count")
                    log("   followers=%s following=%s posts=%s" % (
                        status["followers"], status["following"], status["posts"]))

    except httpx.TimeoutException:
        status["error"] = "timeout"
        log("   ❌ timeout")
    except Exception as e:
        status["error"] = str(e)[:100]
        log("   ❌ erreur: %s" % str(e)[:100])

    return status
