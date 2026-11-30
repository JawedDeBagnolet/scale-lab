#!/bin/bash
# ═══════════════════════════════════════════════════════════════
# Scale Lab — Story E2E Test Script
# Envoie des commandes MCP a l'iPhone via le VPS
# ═══════════════════════════════════════════════════════════════
#
# Usage: bash test_story_e2e.sh
#
# Prerequis: tunnel SSH iPhone → VPS actif (port 18090)
# Valide sur iPhone X iOS 16.5, Instagram FR

VPS="root@77.42.124.107"
MCP_PORT=18090

# ── Helpers ──────────────────────────────────────────────────

mcp_call() {
    local tool="$1"
    local args="$2"
    ssh $VPS "curl -s -X POST http://localhost:$MCP_PORT/mcp -H 'Content-Type: application/json' -d '{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"tools/call\",\"params\":{\"name\":\"$tool\",\"arguments\":$args}}'"
}

mcp_simple() {
    local tool="$1"
    local args="$2"
    echo -e "\033[36m→ $tool\033[0m"
    local result=$(mcp_call "$tool" "$args")
    echo "$result" | python3 -c "
import sys, json
try:
    d = json.load(sys.stdin)
    r = d.get('result',{})
    sc = r.get('structuredContent',{})
    if sc.get('tapped') is not None:
        print('  tapped=%s' % sc['tapped'])
    elif sc.get('reason'):
        print('  %s' % sc['reason'])
    for c in r.get('content',[]):
        if c.get('type') == 'text' and 'tapped' not in c.get('text',''):
            print('  %s' % c['text'][:200])
except: pass
" 2>/dev/null
}

screenshot() {
    echo -e "\033[33m📷 Screenshot...\033[0m"
    mcp_call "screenshot" "{}" | python3 -c "
import sys, json, base64
d = json.load(sys.stdin)
for c in d.get('result',{}).get('content',[]):
    if c.get('type') == 'image':
        img = base64.b64decode(c['data'])
        with open('/tmp/ig_screenshot.jpg', 'wb') as f:
            f.write(img)
        print('  saved: /tmp/ig_screenshot.jpg')
" 2>/dev/null
    open /tmp/ig_screenshot.jpg 2>/dev/null
}

dump() {
    echo -e "\033[33m📋 UI Dump\033[0m"
    mcp_call "get_ui_elements" "{\"max_elements\":80}" | python3 -c "
import sys, json
d = json.load(sys.stdin)
for c in d.get('result',{}).get('content',[]):
    if c.get('type')=='text':
        for e in json.loads(c['text']).get('elements',[]):
            txt = e.get('text','') or '(no text)'
            t = e.get('tap',{})
            print(f\"  {e.get('index',0):3d}  ({t.get('x',0):3.0f},{t.get('y',0):3.0f})  {txt[:55]}\")
" 2>/dev/null
}

ocr() {
    echo -e "\033[33m🔍 OCR\033[0m"
    mcp_call "ocr_screen" "{}" | python3 -c "
import sys, json
d = json.load(sys.stdin)
for c in d.get('result',{}).get('content',[]):
    if c.get('type')=='text':
        data = json.loads(c['text'])
        for item in data.get('texts',[]):
            t = item.get('tap',{})
            conf = item.get('confidence',0)
            print(f\"  ({t.get('x',0):3.0f},{t.get('y',0):3.0f})  [{conf:.1f}]  {item.get('text','')[:50]}\")
" 2>/dev/null
}

tap() {
    mcp_simple "tap_element" "{\"text\":\"$1\"}"
}

tap_xy() {
    mcp_simple "tap_screen" "{\"x\":$1,\"y\":$2}"
}

type_text() {
    mcp_simple "type_text" "{\"text\":\"$1\"}"
}

swipe() {
    mcp_simple "swipe_screen" "{\"fromX\":$1,\"fromY\":$2,\"toX\":$3,\"toY\":$4}"
}

pause_h() {
    # Human-like pause
    local base=$1
    local jitter=$(python3 -c "import random; print('%.1f' % random.uniform(0.2, 0.8))")
    local total=$(python3 -c "print(round($base + $jitter, 1))")
    sleep $total
}

# ── Actions ──────────────────────────────────────────────────

do_open_editor() {
    echo "📝 Opening story editor..."
    # 1. Menu creation (match partiel fiable)
    tap "menu de cr"
    pause_h 1.5
    # 2. Story
    tap "Story"
    pause_h 2
    # 3. First photo
    tap "Miniature photo"
    pause_h 2
    # 4. Popup OK (pas toujours present)
    tap "OK"
    pause_h 1
    echo "✅ Story editor open"
}

do_add_poll() {
    echo "📊 Adding poll sticker..."
    tap "Stickers, bouton"
    pause_h 1.5
    tap "Sondage"
    pause_h 1.5
    type_text "Quelle team ?"
    pause_h 0.5
    # Options: tap par texte (Oui/Non sont les labels par defaut)
    tap "Oui"
    pause_h 0.3
    type_text "Team A"
    pause_h 0.3
    tap "Non"
    pause_h 0.3
    type_text "Team B"
    pause_h 0.5
    tap "C’est fait"
    pause_h 1
    echo "✅ Poll sticker added"
}

do_add_question() {
    echo "❓ Adding question sticker..."
    tap "Stickers, bouton"
    pause_h 1.5
    tap "Questions"
    pause_h 1.5
    type_text "Posez-moi une question"
    pause_h 0.5
    tap "C’est fait"
    pause_h 1
    echo "✅ Question sticker added"
}

do_add_link() {
    echo "🔗 Adding link sticker..."
    tap "Stickers, bouton"
    pause_h 1.5
    tap "Lien"
    pause_h 1.5
    type_text "https://example.com"
    pause_h 0.5
    tap "C’est fait"
    pause_h 1
    echo "✅ Link sticker added"
}

do_add_link_title() {
    echo "🔗 Adding link + title sticker..."
    tap "Stickers, bouton"
    pause_h 1.5
    tap "Lien"
    pause_h 1.5
    type_text "https://example.com"
    pause_h 0.5
    tap "Personnaliser le texte"
    pause_h 0.5
    type_text "Mon super lien"
    pause_h 0.5
    tap "C’est fait"
    pause_h 1
    echo "✅ Link + title sticker added"
}

do_add_mention() {
    echo "👤 Adding mention sticker..."
    tap "Stickers, bouton"
    pause_h 1.5
    tap "Mention"
    pause_h 1.5
    type_text "instagram"
    pause_h 2
    # Le resultat est dans l'arbre mais "C'est fait" est invisible
    # → tap direct sur les coords validees
    tap_xy 331 91
    pause_h 1
    echo "✅ Mention sticker added"
}

do_add_location() {
    echo "📍 Adding location sticker..."
    tap "Stickers, bouton"
    pause_h 1.5
    tap "Lieu"
    pause_h 1.5
    type_text "Paris"
    pause_h 2
    tap "Paris, France"
    pause_h 2
    # Unfreeze (IG bug apres ajout lieu)
    echo "   [unfreeze] swipe up + close"
    swipe 188 600 188 200
    pause_h 1.5
    tap "Fermer"
    pause_h 0.5
    echo "✅ Location sticker added"
}

do_add_music() {
    echo "🎵 Adding music sticker..."
    tap "Stickers, bouton"
    pause_h 1.5
    tap "Audio, bouton"
    pause_h 2
    echo -n "   Song to search (or Enter for first): "
    read song
    if [ -n "$song" ]; then
        type_text "$song"
        pause_h 2
    fi
    echo "   Tap the song in the list, then press Enter"
    read
    pause_h 1
    tap "C’est fait"
    pause_h 1
    echo "✅ Music sticker added"
}

do_add_text() {
    echo "📝 Adding text sticker..."
    tap "Texte, bouton"
    pause_h 1
    type_text "Hello World"
    pause_h 0.5
    tap "C’est fait"
    pause_h 1
    echo "✅ Text sticker added"
}

do_publish() {
    echo "🚀 PUBLISHING story..."
    tap "Partager dans votre story"
    pause_h 3
    echo "✅ Story published!"
}

do_highlight() {
    echo "⭐ Adding to highlight..."
    echo -n "   Highlight name (Enter=new 'Test'): "
    read hname
    [ -z "$hname" ] && hname="Test"

    # 1. Ouvrir la story (depuis le profil)
    echo "   Opening story..."
    tap_xy 60 158
    pause_h 3

    # 2. Tap "Mettre à la une"
    tap "Mettre"
    pause_h 1.5

    # 3. Trouver le highlight par OCR ou creer
    echo "   Searching for '$hname' via OCR..."
    local found=0
    local ocr_result=$(mcp_call "ocr_screen" "{}")
    local coords=$(echo "$ocr_result" | python3 -c "
import sys, json
d = json.load(sys.stdin)
for c in d.get('result',{}).get('content',[]):
    if c.get('type')=='text':
        data = json.loads(c['text'])
        for item in data.get('texts',[]):
            if '$hname'.lower() in item.get('text','').lower():
                print(f\"{item['tap']['x']},{item['tap']['y']}\")
                break
" 2>/dev/null)

    if [ -n "$coords" ]; then
        echo "   Found '$hname' at ($coords)"
        local fx=${coords%,*}
        local fy=${coords#*,}
        tap_xy $fx $fy
        found=1
    else
        # Creer nouveau: trouver "Nouveau" par OCR
        echo "   Not found, creating new..."
        local nouveau_coords=$(echo "$ocr_result" | python3 -c "
import sys, json
d = json.load(sys.stdin)
for c in d.get('result',{}).get('content',[]):
    if c.get('type')=='text':
        data = json.loads(c['text'])
        for item in data.get('texts',[]):
            if 'nouveau' in item.get('text','').lower():
                print(f\"{item['tap']['x']},{item['tap']['y']}\")
                break
" 2>/dev/null)

        if [ -n "$nouveau_coords" ]; then
            local nx=${nouveau_coords%,*}
            local ny=${nouveau_coords#*,}
            echo "   OCR: Nouveau at ($nx, $ny)"
            tap_xy $nx $ny
        else
            echo "   Nouveau (fallback 65, 744)"
            tap_xy 65 744
        fi
        pause_h 1.5

        # Saisir le nom
        type_text "$hname"
        pause_h 0.5
    fi

    pause_h 0.5

    # 4. Ajouter (coords directes — l'arbre matche le mauvais element)
    tap_xy 188 342
    pause_h 2

    # 5. Popup "C'est fait"
    tap "C’est fait"
    pause_h 1
    echo "✅ Highlight '$hname' added!"
}

do_full_e2e() {
    echo ""
    echo "🚀 FULL E2E: open → link sticker → text → publish → highlight"
    echo "============================================================="
    do_open_editor
    pause_h 1
    do_add_link
    pause_h 1
    do_add_text
    pause_h 1
    screenshot
    echo ""
    echo -n "Ready to publish? (y/n): "
    read confirm
    if [ "$confirm" = "y" ]; then
        do_publish
        echo ""
        echo -n "Add to highlight? (y/n): "
        read hl
        if [ "$hl" = "y" ]; then
            do_highlight
        fi
    else
        echo "Publication cancelled"
    fi
    echo ""
    echo "🏁 E2E complete!"
}

# ── Menu ─────────────────────────────────────────────────────

show_menu() {
    echo ""
    echo "═══════════════════════════════════════════"
    echo "  Story E2E Test Menu"
    echo "═══════════════════════════════════════════"
    echo "  1) Open story editor (pick first photo)"
    echo "  2) Add poll sticker (sondage 2 options)"
    echo "  3) Add question sticker"
    echo "  4) Add link sticker"
    echo "  5) Add link + title sticker"
    echo "  6) Add mention sticker"
    echo "  7) Add location sticker"
    echo "  8) Add music sticker"
    echo "  9) Add text sticker"
    echo "  p) PUBLISH story"
    echo "  h) Add to highlight (from story view)"
    echo "  ---"
    echo "  s) Screenshot"
    echo "  d) Dump UI"
    echo "  o) OCR screen"
    echo "  f) Find element"
    echo "  x) Custom tap_element"
    echo "  c) Custom tap_screen x,y"
    echo "  ---"
    echo "  E) FULL E2E: open → stickers → publish → highlight"
    echo "  q) Quit"
    echo "═══════════════════════════════════════════"
    echo -n "  Choix: "
}

# ── Main loop ────────────────────────────────────────────────

echo "🔌 Testing MCP connection..."
result=$(mcp_call "get_frontmost_app" "{}")
app=$(echo "$result" | python3 -c "
import sys, json
d = json.load(sys.stdin)
for c in d.get('result',{}).get('content',[]):
    if c.get('type')=='text':
        data = json.loads(c['text'])
        print(data.get('name','?'))
        break
" 2>/dev/null)
echo "✅ Connected — foreground app: $app"

while true; do
    show_menu
    read choice
    case "$choice" in
        1) do_open_editor ;;
        2) do_add_poll ;;
        3) do_add_question ;;
        4) do_add_link ;;
        5) do_add_link_title ;;
        6) do_add_mention ;;
        7) do_add_location ;;
        8) do_add_music ;;
        9) do_add_text ;;
        p) do_publish ;;
        h) do_highlight ;;
        s) screenshot ;;
        d) dump ;;
        o) ocr ;;
        f) echo -n "Text: "; read el; tap "$el" ;;
        x) echo -n "Element text: "; read el; tap "$el" ;;
        c) echo -n "x,y: "; read xy; x=${xy%,*}; y=${xy#*,}; tap_xy $x $y ;;
        E) do_full_e2e ;;
        q) echo "Bye!"; exit 0 ;;
        *) echo "?" ;;
    esac
done
