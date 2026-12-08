#!/bin/bash
# ============================================================================
# extract_threads_session.sh — Extract & enrich Threads bearer token
# ============================================================================
#
# Full pipeline:
#   1. Connect to iPhone via Frida (WiFi or tunnel)
#   2. Extract bearer + UA + device_id from Threads app memory
#   3. Enrich with mid (via ig-set-x-mid API header)
#   4. Store to /root/threads_tokens/{pk}.json
#
# Usage:
#   ./extract_threads_session.sh                    # defaults (tunnel)
#   ./extract_threads_session.sh -H 192.168.1.20    # direct WiFi
#
# Requirements:
#   - frida-tools installed (pip3 install frida-tools)
#   - frida-server running on iPhone (-l 0.0.0.0 for WiFi)
#   - Threads app open and logged in on iPhone
#   - For tunnel mode: reverse tunnel -R 27042:localhost:27042
# ============================================================================

set -euo pipefail

# ── Config ────────────────────────────────────────────────────────────────────
FRIDA_HOST="${1:-127.0.0.1}"  # Default: tunnel. Use -H <ip> for WiFi
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
JS_SCRIPT="$SCRIPT_DIR/frida_extract_bearer.js"
TOKENS_DIR="/root/threads_tokens"
TH_APP_ID="1546306509211461"

# Parse -H flag
if [[ "${1:-}" == "-H" ]]; then
    FRIDA_HOST="${2:-127.0.0.1}"
fi

echo "=== Threads Session Extraction ==="
echo "    Frida host: $FRIDA_HOST"
echo ""

# ── 1. Check Threads is running ──────────────────────────────────────────────
echo "[1/5] Checking Threads process..."
THREADS_PID=$(frida-ps -H "$FRIDA_HOST" 2>/dev/null | grep -w "Threads" | awk '{print $1}')

if [ -z "$THREADS_PID" ]; then
    echo "    ✗ Threads not running. Open it on the iPhone first."
    exit 1
fi
echo "    ✓ Threads PID: $THREADS_PID"

# ── 2. Extract bearer via Frida ──────────────────────────────────────────────
echo "[2/5] Extracting bearer via Frida..."
FRIDA_OUTPUT=$(frida -H "$FRIDA_HOST" -n Threads -l "$JS_SCRIPT" -q 2>&1)

BEARER_LINE=$(echo "$FRIDA_OUTPUT" | grep "BEARER_JSON:")
if [ -z "$BEARER_LINE" ]; then
    echo "    ✗ Failed to extract bearer"
    echo "    Output:"
    echo "$FRIDA_OUTPUT" | head -20
    exit 1
fi

# Parse the JSON from BEARER_JSON: prefix
BEARER_JSON=$(echo "$BEARER_LINE" | sed 's/^BEARER_JSON://')
USERNAME=$(echo "$BEARER_JSON" | python3 -c "import sys,json; print(json.load(sys.stdin)['username'])")
DS_USER_ID=$(echo "$BEARER_JSON" | python3 -c "import sys,json; print(json.load(sys.stdin)['ds_user_id'])")
BEARER=$(echo "$BEARER_JSON" | python3 -c "import sys,json; print(json.load(sys.stdin)['bearer'])")
USER_AGENT=$(echo "$BEARER_JSON" | python3 -c "import sys,json; print(json.load(sys.stdin).get('user_agent',''))")
DEVICE_ID=$(echo "$BEARER_JSON" | python3 -c "import sys,json; print(json.load(sys.stdin).get('device_id',''))")

echo "    ✓ @$USERNAME (pk=$DS_USER_ID)"
echo "    ✓ UA: ${USER_AGENT:0:60}..."
echo "    ✓ Device: $DEVICE_ID"

# ── 3. Extract sessionid from bearer ─────────────────────────────────────────
echo "[3/5] Extracting sessionid from bearer..."
SESSIONID=$(python3 -c "
import base64, json
token = '$BEARER'.replace('Bearer IGT:2:', '')
decoded = json.loads(base64.b64decode(token))
print(decoded.get('sessionid', ''))
" 2>/dev/null || echo "")

if [ -n "$SESSIONID" ]; then
    echo "    ✓ sessionid extracted"
else
    echo "    ⚠ Could not extract sessionid from bearer"
fi

# ── 4. Enrich: get mid via API call ──────────────────────────────────────────
echo "[4/5] Fetching mid from API..."

# Build cookie string
COOKIES="ds_user_id=$DS_USER_ID"
if [ -n "$SESSIONID" ]; then
    COOKIES="sessionid=$SESSIONID;$COOKIES"
fi

# Make API call and capture response headers
HEADERS=$(curl -s -D- -o/dev/null \
    "https://i.instagram.com/api/v1/accounts/current_user/?edit=true" \
    -H "Authorization: $BEARER" \
    -H "X-IG-App-ID: $TH_APP_ID" \
    -H "User-Agent: ${USER_AGENT:-Barcelona 457.0.0.35.70}" \
    -H "X-IG-Device-ID: $DEVICE_ID" \
    -b "$COOKIES" 2>&1)

MID=$(echo "$HEADERS" | grep -i "ig-set-x-mid:" | awk '{print $2}' | tr -d '\r')
RUR=$(echo "$HEADERS" | grep -i "ig-set-ig-u-rur:" | awk '{print $2}' | tr -d '\r')

if [ -n "$MID" ]; then
    echo "    ✓ mid: $MID"
else
    echo "    ⚠ No mid in response (not critical for read-only)"
fi

# ── 5. Save token file ──────────────────────────────────────────────────────
echo "[5/5] Saving token..."
mkdir -p "$TOKENS_DIR"

python3 -c "
import json, datetime

data = {
    'bearer': '$BEARER',
    'ds_user_id': '$DS_USER_ID',
    'username': '$USERNAME',
    'device_id': '$DEVICE_ID',
    'user_agent': '''$USER_AGENT''',
    'app_id': '$TH_APP_ID',
    'mid': '$MID',
    'rur': '$RUR',
    'sessionid': '''$SESSIONID''',
    'captured_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
    'updated': datetime.date.today().isoformat(),
}

path = '$TOKENS_DIR/$DS_USER_ID.json'
with open(path, 'w') as f:
    json.dump(data, f, indent=2)
print(f'    ✓ Saved to {path}')
print(json.dumps(data, indent=2))
"

echo ""
echo "=== Done! ==="
echo "    Token: $TOKENS_DIR/$DS_USER_ID.json"
echo "    Restart API: systemctl restart scalelab-api"
