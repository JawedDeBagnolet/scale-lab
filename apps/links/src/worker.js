// ═══ Scale Links Worker ═══
// Smart link manager: tracking, landing pages, bot filtering, in-app browser escape
// Separate Worker from Scale Lab gateway — own KV namespace, own custom domains

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const host = url.hostname;
    const path = url.pathname;
    const method = request.method;

    // CORS
    if (method === "OPTIONS") return new Response(null, { status: 204, headers: corsHeaders() });

    // ── API endpoints (called from Scale Lab backend/frontend) ──
    if (path.startsWith("/api/")) {
      // Postback uses token in URL, not header
      if (path === "/api/postback" && method === "GET") return await handlePostback(url, env);

      const auth = request.headers.get("Authorization");
      if (auth !== `Bearer ${env.API_TOKEN}`) return json({ ok: false, error: "unauthorized" }, 401);

      // Domains
      if (path === "/api/domains" && method === "GET") return await listDomains(env);
      if (path === "/api/domains" && method === "POST") return await upsertDomain(request, env);
      if (path === "/api/domains" && method === "DELETE") return await deleteDomain(request, env);

      // Cloudflare zones (available domains on account)
      if (path === "/api/zones" && method === "GET") return await listCFZones(env);

      // Links
      if (path === "/api/links" && method === "GET") return await listLinks(url, env);
      if (path === "/api/links" && method === "POST") return await upsertLink(request, env);
      if (path === "/api/links" && method === "DELETE") return await deleteLink(request, env);

      // Auto-slug: create a slug for an account that points to an existing LP
      if (path === "/api/links/auto-slug" && method === "POST") return await autoSlug(request, env);

      // Attribution
      if (path === "/api/links/assign" && method === "POST") return await assignLink(request, env);
      if (path === "/api/links/unassign" && method === "POST") return await unassignLink(request, env);

      // Analytics
      if (path === "/api/analytics" && method === "GET") return await getAnalytics(url, env);
      if (path === "/api/analytics/clicks" && method === "GET") return await getClicks(url, env);

      // Templates
      if (path === "/api/templates" && method === "GET") return await listTemplates(env);
      if (path === "/api/templates" && method === "POST") return await upsertTemplate(request, env);

      // Leads
      if (path === "/api/leads" && method === "GET") return await listLeads(url, env);
      if (path === "/api/leads/stats" && method === "GET") return await leadStats(url, env);
      if (path === "/api/leads/convert" && method === "POST") return await convertLead(request, env);

      return json({ ok: false, error: "unknown endpoint" }, 404);
    }

    // ── Health ──
    if (path === "/health") return json({ ok: true, worker: "scale-links", ts: Date.now() });

    // ── Button click tracking (called from LP JS, no auth) ──
    if (path === "/e" && method === "POST") return await handleButtonEvent(request, env);

    // ── Public link: detect → route → track ──
    return await handleClick(host, path, request, env);
  }
};


// ═══════════════════════════════════════════════════════════════════════
// CLICK HANDLER — the core routing logic
// ═══════════════════════════════════════════════════════════════════════

async function handleClick(host, path, request, env) {
  const url = new URL(request.url);
  const slug = path.replace(/^\//, "").split("?")[0];
  if (!slug) return new Response("Not Found", { status: 404 });

  // Look up link by domain:slug
  const linkKey = `link:${host}:${slug}`;
  const linkData = await getKV(env, linkKey);
  if (!linkData) return new Response("Not Found", { status: 404 });

  const link = JSON.parse(linkData);

  // ── LP reference resolution: if this slug points to another LP, load it ──
  if (link.lp_ref) {
    const refKey = `link:${link.lp_ref}`;
    const refData = await getKV(env, refKey);
    if (refData) {
      const ref = JSON.parse(refData);
      // Merge: keep slug-specific fields (id, slug, domain, account_id, persona_id, platform)
      // but inherit LP content from the referenced link
      const keepFields = ["id", "slug", "domain", "account_id", "persona_id", "platform", "active", "conditions", "created_at", "lp_ref"];
      for (const [k, v] of Object.entries(ref)) {
        if (!keepFields.includes(k)) link[k] = v;
      }
    }
  }

  // ── Gather visitor info ──
  const ua = request.headers.get("User-Agent") || "";
  const ip = request.headers.get("CF-Connecting-IP") || "";
  const country = request.headers.get("CF-IPCountry") || "XX";
  const asn = request.headers.get("CF-AS-Number") || "";  // Cloudflare provides ASN natively
  const ipHash = hashIP(ip);
  const device = parseDevice(ua);

  // ── Country filter ──
  const conditions = link.conditions || {};
  if (conditions.block_countries && conditions.block_countries.length) {
    if (conditions.block_countries.includes(country)) {
      return new Response("Not available in your region", { status: 403 });
    }
  }
  if (conditions.allow_countries && conditions.allow_countries.length) {
    if (!conditions.allow_countries.includes(country)) {
      return new Response("Not available in your region", { status: 403 });
    }
  }

  // ── Visitor city (Cloudflare geo header) ──
  const city = request.headers.get("CF-IPCity") || "";

  // ── Bot detection (multi-layer) ──
  const botResult = detectBot(ua, request, asn);

  // ── Parse tracking params ──
  const sub1 = url.searchParams.get("sub1") || url.searchParams.get("s1") || "";
  const sub2 = url.searchParams.get("sub2") || url.searchParams.get("s2") || "";
  const sub3 = url.searchParams.get("sub3") || url.searchParams.get("s3") || "";
  const utm_source = url.searchParams.get("utm_source") || "";
  const utm_medium = url.searchParams.get("utm_medium") || "";
  const utm_campaign = url.searchParams.get("utm_campaign") || "";

  // ── Build click event ──
  const rawReferer = (request.headers.get("Referer") || "").substring(0, 200);
  const browser = parseBrowser(ua);
  const click = {
    link_id: link.id,
    slug,
    domain: host,
    ip: ipHash,
    ua: ua.substring(0, 200),
    country,
    city,
    device,
    browser,
    referer: rawReferer,
    referer_label: parseReferer(rawReferer, ua),
    bot_score: botResult.score,
    bot_type: botResult.type,
    sub1, sub2, sub3,
    utm_source, utm_medium, utm_campaign,
    account_id: link.account_id || sub1 || "",
    platform: link.platform || utm_source || "",
    persona_id: link.persona_id || "",
    ts: Date.now(),
    is_unique: false,
  };

  // Check unique visitor (by IP + link_id, 24h window)
  if (botResult.score < 0.5) {
    const uvKey = `uv:${link.id}:${ipHash}`;
    const seen = await getKV(env, uvKey);
    if (!seen) {
      click.is_unique = true;
      await env.LINKS_KV.put(uvKey, "1", { expirationTtl: 86400 });
    }
  }

  // Store click (non-blocking)
  await storeClick(click, env);

  // Create/update lead if not a bot
  if (botResult.score < 0.5) {
    await upsertLead(click, link, env);
  }

  // ════════════════════════════════════════════
  // ROUTING DECISION
  // ════════════════════════════════════════════

  // Helper: serve LP with {city} geo-replacement
  const serveLP = async (renderFn) => {
    let template = { html: "" };
    const tplKey = `template:${link.template_id}`;
    const tplData = await getKV(env, tplKey);
    if (tplData) template = JSON.parse(tplData);
    let html = renderFn(template, link);
    // Replace {city} with visitor's real city from Cloudflare geo headers
    if (city) html = html.replace(/\{city\}/g, esc(city));
    else html = html.replace(/\{city\}/g, "");
    // Inject visitor country as data attribute on body for geo redirect JS
    html = html.replace("<body>", `<body data-country="${country}">`);
    // Also replace {region} and {country} geo tokens
    const region = request.headers.get("CF-IPRegion") || "";
    const countryName = request.headers.get("CF-IPCountry") || "";
    html = html.replace(/\{region\}/g, esc(region));
    html = html.replace(/\{country\}/g, esc(countryName));
    return new Response(html, {
      headers: { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-cache" }
    });
  };

  // 1. BOT → page-level + per-block protection
  if (botResult.score > 0.7) {
    const prot = link.bot_protection || "none";
    // Page-level: strict → block entirely
    if (prot === "strict") return new Response("Not Found", { status: 404 });
    // Page-level: safe → redirect to safe page URL or render safe LP
    if (prot === "safe" && link.safe_page_url) return Response.redirect(link.safe_page_url, 302);
    // Per-block: redirect protection → bot gets redirected
    if (link.type === "lp" && link.blocks && link.blocks.length > 0) {
      const redirectBlock = link.blocks.find((b) => b.protection === "redirect" && b.redirect_url);
      if (redirectBlock) return Response.redirect(redirectBlock.redirect_url, 302);
      // Per-block: safe_page protection → LP without adult blocks
      const hasSafePage = link.blocks.some((b) => b.protection === "safe_page" || b.is_adult);
      if (hasSafePage) {
        const r = await serveLP(renderSafeLP);
        if (r) return r;
      }
    }
    return serveSafePage(link, host);
  }

  // ── A/B variant selection ──
  if (link.type === "lp" && link.ab_variants && link.ab_variants.length > 0) {
    const chosen = pickVariant(link, ipHash);
    if (chosen) {
      // Override link fields with variant data
      if (chosen.display_name) link.display_name = chosen.display_name;
      if (chosen.bio) link.bio = chosen.bio;
      if (chosen.avatar_url) link.avatar_url = chosen.avatar_url;
      if (chosen.background_url) link.background_url = chosen.background_url;
      if (chosen.blocks && chosen.blocks.length) link.blocks = chosen.blocks;
      if (chosen.font != null) link.lp_font = chosen.font;
      if (chosen.block_shape) link._block_shape = chosen.block_shape;
      if (chosen.bg_color) link._bg_color = chosen.bg_color;
      if (chosen.text_color) link._text_color = chosen.text_color;
      if (chosen.btn_color) link._btn_color = chosen.btn_color;
      if (chosen.btn_text_color) link._btn_text_color = chosen.btn_text_color;
      if (chosen.block_border) link._block_border = chosen.block_border;
      if (chosen.verified != null) link.lp_verified = chosen.verified;
      if (chosen.online != null) link._online = chosen.online;
      if (chosen.resp) link._resp = chosen.resp;
      if (chosen.loc) link._loc = chosen.loc;
      if (chosen.loc_fallback) link.lp_location = chosen.loc_fallback;
      if (chosen.socials) link.lp_socials = chosen.socials;
      if (chosen.audio && chosen.audio.on) link.lp_audio = { url: chosen.audio.name || "", text: chosen.audio.cta || "" };
      link._variant_name = chosen.name;
      click.variant = chosen.name;
    }
  }

  // 2. IN-APP BROWSER → per-button escape or global escape page
  const inAppInfo = detectInApp(ua);
  if (inAppInfo.isInApp) {
    if (link.type === "lp" && link.blocks && link.blocks.some((b) => b.escape === "on_load" || b.escape === "on_tap")) {
      const r = await serveLP(renderLP);
      if (r) return r;
    }
    return serveEscapePage(link, host, inAppInfo, url);
  }

  // 3. LANDING PAGE with CAPTCHA check on adult blocks
  // Fire CAPI PageView server event (non-blocking, bypasses ad blockers)
  if (link.type === "lp" && botResult.score < 0.5) {
    sendPageViewCAPI(link, request).catch(() => {});
  }
  if (link.type === "lp") {
    // Challenge: page-level flag OR any block with protection=captcha
    const _chObj = typeof link.challenge === "object" ? link.challenge : { on: !!link.challenge, type: "tap" };
    const hasChallenge = _chObj.on || (link.blocks || []).some((b) => b.protection === "captcha");
    if (hasChallenge) {
      const verified = url.searchParams.get("v");
      if (!verified) {
        const cookie = request.headers.get("Cookie") || "";
        const hasToken = cookie.includes(`sl_v_${link.id}=1`);
        if (!hasToken) {
          return serveChallengePage(link, host, url, _chObj);
        }
      }
    }
    const r = await serveLP(renderLP);
    if (r) return r;
  }

  // 4. DIRECT LINK → 302 redirect (with recovery fallback)
  const dest = link.destination || link.recovery_url || "https://google.com";
  return Response.redirect(dest, 302);
}


// ═══════════════════════════════════════════════════════════════════════
// BOT DETECTION — multi-layer (UA + ASN + headers)
// ═══════════════════════════════════════════════════════════════════════

const META_ASNS = ["32934", "63293"];  // Meta Platforms
const KNOWN_BOT_ASNS = [
  "32934",  // Meta (Facebook, Instagram crawlers)
  "63293",  // Meta
  "13414",  // Twitter
  "14618",  // Amazon AWS
  "16509",  // Amazon AWS
  "15169",  // Google
  "396982", // Google Cloud
  "14061",  // DigitalOcean
  "24940",  // Hetzner
  "16276",  // OVH
  "20473",  // Vultr
  "13335",  // Cloudflare
  "8075",   // Microsoft Azure
];

const BOT_UA_PATTERNS = [
  "bot", "crawler", "spider", "scraper", "curl", "wget", "python", "httpie",
  "headless", "phantom", "selenium", "puppeteer", "facebookexternalhit",
  "meta-externalagent", "meta-externalfetcher", "twitterbot", "linkedinbot",
  "slackbot", "telegrambot", "whatsapp", "googlebot", "bingbot", "yandex",
  "discordbot", "pinterestbot", "applebot",
];

// ═══════════════════════════════════════════════════════════════════════
// A/B VARIANT SELECTION
// ═══════════════════════════════════════════════════════════════════════

/**
 * Pick a variant using weighted random, deterministic per visitor (ipHash).
 * Returns the chosen variant object, or null for the original.
 *
 * Manual mode: uses weights directly.
 * Smart mode: TODO — once analytics are wired, adjust weights based on conversion.
 *   For now, smart mode uses equal weights with floor minimum.
 */
function pickVariant(link, ipHash) {
  const variants = link.ab_variants || [];
  if (!variants.length) return null;

  // Build weight array: [original, variant0, variant1, ...]
  const origW = link.ab_weight != null ? link.ab_weight : 50;
  const weights = [origW];
  for (const v of variants) {
    weights.push(v.weight != null ? v.weight : 50);
  }
  const total = weights.reduce((a, b) => a + b, 0);
  if (total <= 0) return null;

  // Deterministic pick based on ipHash — same visitor always sees same variant
  // Convert hash to a number between 0 and total
  let hashNum = 0;
  for (let i = 0; i < ipHash.length; i++) {
    hashNum = (hashNum * 31 + ipHash.charCodeAt(i)) >>> 0;
  }
  // Mix in link ID for different distribution per link
  const linkId = link.id || "";
  for (let i = 0; i < linkId.length; i++) {
    hashNum = (hashNum * 31 + linkId.charCodeAt(i)) >>> 0;
  }
  const pick = hashNum % total;

  // Walk the weight buckets
  let acc = 0;
  for (let i = 0; i < weights.length; i++) {
    acc += weights[i];
    if (pick < acc) {
      if (i === 0) return null; // original
      return variants[i - 1];
    }
  }
  return null; // fallback: original
}

function detectBot(ua, request, asn) {
  let score = 0;
  let type = "human";
  const lower = (ua || "").toLowerCase();

  // Layer 1: Known bot User-Agent
  for (const pattern of BOT_UA_PATTERNS) {
    if (lower.includes(pattern)) {
      score += 0.8;
      type = "ua_bot";
      // Identify specific bots
      if (lower.includes("facebookexternalhit") || lower.includes("meta-external")) type = "meta_crawler";
      else if (lower.includes("twitterbot")) type = "twitter_crawler";
      else if (lower.includes("googlebot")) type = "google_crawler";
      break;
    }
  }

  // Layer 2: ASN check — datacenter/bot network IPs
  if (asn && KNOWN_BOT_ASNS.includes(asn)) {
    score += 0.3;
    if (META_ASNS.includes(asn)) type = "meta_crawler";
  }

  // Layer 3: Missing browser headers (real browsers always send these)
  if (!ua || ua.length < 20) score += 0.4;
  if (!request.headers.get("Accept-Language")) score += 0.15;
  if (!request.headers.get("Sec-Fetch-Mode")) score += 0.15;
  if (!request.headers.get("Accept")) score += 0.1;

  return { score: Math.min(1, score), type };
}


// ═══════════════════════════════════════════════════════════════════════
// IN-APP BROWSER DETECTION
// ═══════════════════════════════════════════════════════════════════════

function detectInApp(ua) {
  const lower = (ua || "").toLowerCase();
  const isIOS = /iphone|ipad/i.test(ua);
  const isAndroid = /android/i.test(ua);

  // Instagram
  if (/instagram/i.test(ua)) return { isInApp: true, app: "instagram", isIOS, isAndroid };
  // Facebook
  if (/FBAN|FBAV/i.test(ua)) return { isInApp: true, app: "facebook", isIOS, isAndroid };
  // Threads (uses barcelona identifier or Instagram-like UA)
  if (/barcelona/i.test(ua)) return { isInApp: true, app: "threads", isIOS, isAndroid };
  // TikTok
  if (/tiktok/i.test(ua)) return { isInApp: true, app: "tiktok", isIOS, isAndroid };
  // Snapchat
  if (/snapchat/i.test(ua)) return { isInApp: true, app: "snapchat", isIOS, isAndroid };
  // Twitter/X
  if (/twitter/i.test(ua)) return { isInApp: true, app: "twitter", isIOS, isAndroid };
  // Line
  if (/line\//i.test(ua)) return { isInApp: true, app: "line", isIOS, isAndroid };

  return { isInApp: false, app: null, isIOS, isAndroid };
}


// ═══════════════════════════════════════════════════════════════════════
// SAFE PAGE — served to bots (SFW, clean OG tags, NO destination URL)
// ═══════════════════════════════════════════════════════════════════════

function serveSafePage(link, host) {
  const name = link.display_name || host;
  const bio = link.safe_bio || link.bio || "Personal page";
  const avatar = link.safe_avatar_url || link.avatar_url || "";
  const ogImage = link.safe_og_image || avatar || "";
  const ogTitle = link.safe_og_title || name;
  const ogDesc = link.safe_og_description || bio;

  // NO destination URL anywhere in the HTML — bots scan source code
  const html = `<!DOCTYPE html>
<html lang="fr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>${esc(ogTitle)}</title>
<meta property="og:title" content="${esc(ogTitle)}">
<meta property="og:description" content="${esc(ogDesc)}">
${ogImage ? `<meta property="og:image" content="${esc(ogImage)}">` : ""}
<meta property="og:type" content="website">
<meta property="og:url" content="https://${esc(host)}/${esc(link.slug)}">
<meta name="twitter:card" content="summary">
<meta name="twitter:title" content="${esc(ogTitle)}">
<meta name="twitter:description" content="${esc(ogDesc)}">
<style>
*{margin:0;padding:0;box-sizing:border-box}
body{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;background:#0f0f14;color:#fff;min-height:100vh;display:flex;align-items:center;justify-content:center;padding:24px}
.c{text-align:center;max-width:380px}
.av{width:88px;height:88px;border-radius:50%;margin:0 auto 16px;background:#222;overflow:hidden}
.av img{width:100%;height:100%;object-fit:cover}
h1{font-size:18px;font-weight:700;margin-bottom:6px}
p{font-size:13px;color:rgba(255,255,255,.55);line-height:1.5}
</style>
</head>
<body>
<div class="c">
${avatar ? `<div class="av"><img src="${esc(avatar)}" alt=""></div>` : `<div class="av"></div>`}
<h1>${esc(name)}</h1>
<p>${esc(bio)}</p>
</div>
</body>
</html>`;

  return new Response(html, {
    headers: { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-cache" }
  });
}


// ═══════════════════════════════════════════════════════════════════════
// ESCAPE PAGE — breaks out of in-app browser (IG, FB, Threads, TikTok)
// Destination URL is NOT in the HTML source — injected via JS only
// ═══════════════════════════════════════════════════════════════════════

function serveEscapePage(link, host, inAppInfo, originalUrl) {
  const name = link.display_name || host;
  const avatar = link.avatar_url || "";

  // Encode destination as base64 to keep it out of plain-text source scans
  // The JS decodes it at runtime — bots don't execute JS
  const dest = link.destination || "https://google.com";
  const destB64 = btoa(encodeURIComponent(dest));

  // Build the escape technique based on platform
  let escapeJS = "";

  if (inAppInfo.app === "instagram" || inAppInfo.app === "facebook" || inAppInfo.app === "threads") {
    // Meta apps: use instagram://extbrowser/ or barcelona://extbrowser/
    // Must be triggered via meta refresh or direct location change, NOT click handler
    const scheme = inAppInfo.app === "threads" ? "barcelona" : "instagram";
    escapeJS = `
      var d = decodeURIComponent(atob("${destB64}"));
      var here = location.href;
      // Try Meta's native external browser scheme
      var esc = "${scheme}://extbrowser/?url=" + encodeURIComponent(d);
      window.location.href = esc;
      // Fallback: after 1.5s if still here, show manual button
      setTimeout(function() {
        document.getElementById("manual").style.display = "block";
        document.getElementById("open-btn").href = d;
      }, 1500);
    `;
  } else if (inAppInfo.isAndroid) {
    // Android: intent URL to open in Chrome/default browser
    escapeJS = `
      var d = decodeURIComponent(atob("${destB64}"));
      var stripped = d.replace(/^https?:\\/\\//, "");
      window.location.href = "intent://" + stripped + "#Intent;scheme=https;package=com.android.chrome;end";
      setTimeout(function() {
        document.getElementById("manual").style.display = "block";
        document.getElementById("open-btn").href = d;
      }, 1500);
    `;
  } else if (inAppInfo.isIOS) {
    // Other iOS in-app (TikTok, Snapchat): try x-safari scheme
    escapeJS = `
      var d = decodeURIComponent(atob("${destB64}"));
      window.location.href = "x-safari-" + d;
      setTimeout(function() {
        document.getElementById("manual").style.display = "block";
        document.getElementById("open-btn").href = d;
      }, 1500);
    `;
  } else {
    // Generic fallback
    escapeJS = `
      var d = decodeURIComponent(atob("${destB64}"));
      document.getElementById("manual").style.display = "block";
      document.getElementById("open-btn").href = d;
    `;
  }

  const html = `<!DOCTYPE html>
<html lang="fr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>${esc(name)}</title>
<style>
*{margin:0;padding:0;box-sizing:border-box}
body{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;background:#0a0a0f;color:#fff;min-height:100vh;display:flex;flex-direction:column;align-items:center;justify-content:center;padding:20px;text-align:center}
.card{background:rgba(255,255,255,.04);border:1px solid rgba(255,255,255,.08);border-radius:20px;padding:32px 24px;max-width:380px;width:100%}
.av{width:72px;height:72px;border-radius:50%;margin:0 auto 14px;background:linear-gradient(135deg,#833AB4,#E1306C);overflow:hidden;display:flex;align-items:center;justify-content:center}
.av img{width:100%;height:100%;object-fit:cover}
.name{font-size:17px;font-weight:700;margin-bottom:6px}
.sub{font-size:13px;color:rgba(255,255,255,.45);margin-bottom:20px}
.spinner{width:28px;height:28px;border:3px solid rgba(255,255,255,.1);border-top-color:#8B5CF6;border-radius:50%;animation:spin .7s linear infinite;margin:0 auto 14px}
@keyframes spin{to{transform:rotate(360deg)}}
.hint{font-size:12px;color:rgba(255,255,255,.35)}
#manual{display:none;margin-top:16px}
.btn{display:block;width:100%;padding:14px;border-radius:12px;border:none;font-size:15px;font-weight:600;cursor:pointer;text-decoration:none;margin-bottom:10px;transition:transform .15s;color:#fff}
.btn:active{transform:scale(.97)}
.btn-p{background:linear-gradient(135deg,#8B5CF6,#6D28D9)}
.btn-s{background:rgba(255,255,255,.07);border:1px solid rgba(255,255,255,.12)}
</style>
</head>
<body>
<div class="card">
${avatar ? `<div class="av"><img src="${esc(avatar)}" alt=""></div>` : `<div class="av"><span style="font-size:28px">👋</span></div>`}
<div class="name">${esc(name)}</div>
<div class="sub">Redirection en cours...</div>
<div class="spinner"></div>
<div class="hint">Ouverture dans ton navigateur</div>
<div id="manual">
<a class="btn btn-p" id="open-btn" href="#" target="_blank" rel="noopener">Ouvrir ↗</a>
<button class="btn btn-s" id="copy-btn">Copier le lien 📋</button>
<div class="hint" style="margin-top:10px">Si rien ne se passe, appuie sur le bouton</div>
</div>
</div>
<script>
(function(){
${escapeJS}
  // Copy button
  var cb = document.getElementById("copy-btn");
  if (cb) cb.addEventListener("click", function() {
    var d = decodeURIComponent(atob("${destB64}"));
    if (navigator.clipboard) {
      navigator.clipboard.writeText(d).then(function() { cb.textContent = "Copié ✓"; });
    } else {
      var i = document.createElement("input"); i.value = d;
      document.body.appendChild(i); i.select(); document.execCommand("copy");
      document.body.removeChild(i); cb.textContent = "Copié ✓";
    }
  });
})();
</script>
</body>
</html>`;

  return new Response(html, {
    headers: { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-cache" }
  });
}


// ═══════════════════════════════════════════════════════════════════════
// CAPTCHA PAGE — simple verification before showing adult content
// ═══════════════════════════════════════════════════════════════════════

function serveChallengePage(link, host, originalUrl, chObj) {
  const name = link.display_name || host;
  const avatar = link.avatar_url || "";
  const type = chObj.type || "tap";

  // Shared styles
  const sharedCSS = `*{margin:0;padding:0;box-sizing:border-box}
body{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;background:#0a0a0f;color:#fff;min-height:100dvh;display:flex;align-items:center;justify-content:center;padding:20px;-webkit-tap-highlight-color:transparent;user-select:none}
.card{background:rgba(255,255,255,.04);border:1px solid rgba(255,255,255,.08);border-radius:24px;padding:36px 24px;max-width:380px;width:100%;text-align:center;backdrop-filter:blur(20px)}
.av{width:64px;height:64px;border-radius:50%;margin:0 auto 14px;overflow:hidden;border:2px solid rgba(255,255,255,.1)}
.av img{width:100%;height:100%;object-fit:cover}
h2{font-size:17px;font-weight:700;margin-bottom:4px}
.sub{font-size:13px;color:rgba(255,255,255,.45);margin-bottom:24px}
.ok{animation:pop .3s ease}
@keyframes pop{0%{transform:scale(.9);opacity:0}100%{transform:scale(1);opacity:1}}
@keyframes shake{0%,100%{transform:translateX(0)}20%,60%{transform:translateX(-6px)}40%,80%{transform:translateX(6px)}}`;

  const avatarHTML = avatar ? `<div class="av"><img src="${esc(avatar)}" alt=""></div>` : "";
  const cookieId = link.id;

  if (type === "hold") {
    // ── HOLD TO ENTER ──
    const holdMs = chObj.holdMs || 2000;
    const holdLabel = chObj.holdLabel || "Maintenir pour entrer";
    const html = `<!DOCTYPE html>
<html lang="fr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Vérification · ${esc(name)}</title>
<style>${sharedCSS}
.hold-btn{position:relative;width:100%;padding:18px;border-radius:16px;border:none;font-size:15px;font-weight:700;cursor:pointer;color:rgba(255,255,255,.8);background:rgba(255,255,255,.06);border:1px solid rgba(255,255,255,.12);margin-top:8px;overflow:hidden;transition:color .2s}
.hold-btn .fill{position:absolute;inset:0;background:linear-gradient(135deg,#8B5CF6,#6D28D9);transform:scaleX(0);transform-origin:left;transition:transform ${holdMs}ms linear}
.hold-btn.pressing .fill{transform:scaleX(1)}
.hold-btn .label{position:relative;z-index:1}
.hold-btn.done{color:#fff;border-color:transparent}
.hold-btn.done .fill{transform:scaleX(1);transition:none}
.hint{font-size:12px;color:rgba(255,255,255,.3);margin-top:12px}
</style></head><body>
<div class="card">${avatarHTML}<h2>${esc(name)}</h2>
<div class="sub">Vérifie que tu es un humain</div>
<div style="font-size:14px;color:rgba(255,255,255,.6);margin-bottom:16px">Maintiens le bouton enfoncé</div>
<button class="hold-btn" id="hb"><div class="fill" id="fill"></div><span class="label" id="lbl">${esc(holdLabel)}</span></button>
<div class="hint">Reste appuyé ${(holdMs / 1000).toFixed(1)}s</div>
</div>
<script>
(function(){
  var btn=document.getElementById("hb"),fill=document.getElementById("fill"),lbl=document.getElementById("lbl");
  var dur=${holdMs},timer=null,start=0,done=false;
  function begin(e){if(done)return;e.preventDefault();start=Date.now();btn.classList.add("pressing");
    timer=setTimeout(function(){done=true;btn.classList.remove("pressing");btn.classList.add("done","ok");
      lbl.textContent="✓";document.cookie="sl_v_${cookieId}=1;path=/;max-age=86400;SameSite=Lax";
      setTimeout(function(){location.href=location.pathname+"?v=1"},600);
    },dur);}
  function end(){if(done)return;clearTimeout(timer);btn.classList.remove("pressing");fill.style.transition="none";
    fill.style.transform="scaleX(0)";requestAnimationFrame(function(){fill.style.transition="transform ${holdMs}ms linear"});}
  btn.addEventListener("mousedown",begin);btn.addEventListener("touchstart",begin,{passive:false});
  btn.addEventListener("mouseup",end);btn.addEventListener("mouseleave",end);
  btn.addEventListener("touchend",end);btn.addEventListener("touchcancel",end);
})();
</script></body></html>`;
    return new Response(html, { headers: { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-cache" } });
  }

  // ── TAP THE RIGHT ELEMENT (default) ──
  const target = chObj.emoji || "🔥";
  const decoys = chObj.decoys || ["💎", "⭐", "🌈"];
  // Build grid: target + decoys × 2 each, shuffled
  const items = [target];
  for (const d of decoys) { items.push(d, d); }
  // Simple Fisher-Yates shuffle with seed from link id
  const grid = [...items];
  let seed = 0;
  for (let i = 0; i < (link.id || "x").length; i++) seed = (seed * 31 + (link.id || "x").charCodeAt(i)) >>> 0;
  seed = (seed + Date.now()) >>> 0;
  for (let i = grid.length - 1; i > 0; i--) {
    seed = (seed * 1664525 + 1013904223) >>> 0;
    const j = seed % (i + 1);
    [grid[i], grid[j]] = [grid[j], grid[i]];
  }
  const targetIdx = grid.indexOf(target);

  const html = `<!DOCTYPE html>
<html lang="fr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Vérification · ${esc(name)}</title>
<style>${sharedCSS}
.prompt{font-size:15px;color:rgba(255,255,255,.7);margin-bottom:18px;line-height:1.5}
.prompt em{font-style:normal;font-size:28px;vertical-align:middle;margin:0 2px}
.grid{display:grid;grid-template-columns:repeat(${Math.min(grid.length, 4)},1fr);gap:10px;max-width:280px;margin:0 auto}
.cell{width:100%;aspect-ratio:1;border-radius:16px;border:2px solid rgba(255,255,255,.08);background:rgba(255,255,255,.04);display:flex;align-items:center;justify-content:center;font-size:32px;cursor:pointer;transition:all .2s}
.cell:active{transform:scale(.92)}
.cell.wrong{animation:shake .4s;border-color:rgba(248,113,113,.5);background:rgba(248,113,113,.06)}
.cell.right{border-color:rgba(74,222,128,.5);background:rgba(74,222,128,.1);animation:pop .3s}
.hint{font-size:12px;color:rgba(255,255,255,.3);margin-top:14px}
</style></head><body>
<div class="card">${avatarHTML}<h2>${esc(name)}</h2>
<div class="sub">Vérifie que tu es un humain</div>
<div class="prompt">Tape sur <em>${target}</em></div>
<div class="grid" id="gr">
${grid.map((e, i) => `<div class="cell" data-i="${i}">${e}</div>`).join("")}
</div>
<div class="hint" id="hint">Trouve le bon emoji</div>
</div>
<script>
(function(){
  var ok=${targetIdx},done=false;
  document.getElementById("gr").onclick=function(e){
    if(done)return;
    var c=e.target.closest(".cell");if(!c)return;
    var i=parseInt(c.dataset.i);
    if(i===ok){
      done=true;c.classList.add("right");
      document.getElementById("hint").textContent="✓";
      document.cookie="sl_v_${cookieId}=1;path=/;max-age=86400;SameSite=Lax";
      setTimeout(function(){location.href=location.pathname+"?v=1"},500);
    } else {
      c.classList.add("wrong");
      setTimeout(function(){c.classList.remove("wrong")},400);
      document.getElementById("hint").textContent="Mauvais emoji, réessaie";
      document.getElementById("hint").style.color="rgba(248,113,113,.7)";
    }
  };
})();
</script></body></html>`;
  return new Response(html, { headers: { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-cache" } });
}


// ═══════════════════════════════════════════════════════════════════════
// LANDING PAGE RENDERING — 3 layouts (clair, hero, verre) + per-button protection
// ═══════════════════════════════════════════════════════════════════════

// Social icons (Phosphor bold, 256×256 viewBox)
const SOC_ICONS = {
  tiktok: '<svg fill="currentColor" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256"><path d="M232,80v40a8,8,0,0,1-8,8,103.25,103.25,0,0,1-48-11.71V156a76,76,0,0,1-152,0c0-36.9,26.91-69.52,62.6-75.88A8,8,0,0,1,96,88v42.69a8,8,0,0,1-4.57,7.23A20,20,0,1,0,120,156V24a8,8,0,0,1,8-8h40a8,8,0,0,1,8,8,48.05,48.05,0,0,0,48,48A8,8,0,0,1,232,80Z"/></svg>',
  instagram: '<svg fill="currentColor" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256"><path d="M176,24H80A56.06,56.06,0,0,0,24,80v96a56.06,56.06,0,0,0,56,56h96a56.06,56.06,0,0,0,56-56V80A56.06,56.06,0,0,0,176,24ZM128,176a48,48,0,1,1,48-48A48.05,48.05,0,0,1,128,176Zm60-96a12,12,0,1,1,12-12A12,12,0,0,1,188,80Zm-28,48a32,32,0,1,1-32-32A32,32,0,0,1,160,128Z"/></svg>',
  youtube: '<svg fill="currentColor" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256"><path d="M234.33,69.52a24,24,0,0,0-14.49-16.4C185.56,39.88,131,40,128,40s-57.56-.12-91.84,13.12a24,24,0,0,0-14.49,16.4C19.08,79.5,16,97.74,16,128s3.08,48.5,5.67,58.48a24,24,0,0,0,14.49,16.41C69,215.56,120.4,216,127.34,216h1.32c6.94,0,58.37-.44,91.18-13.11a24,24,0,0,0,14.49-16.41c2.59-10,5.67-28.22,5.67-58.48S236.92,79.5,234.33,69.52Zm-73.74,65-40,28A8,8,0,0,1,108,156V100a8,8,0,0,1,12.59-6.55l40,28a8,8,0,0,1,0,13.1Z"/></svg>',
  x: '<svg fill="currentColor" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256"><path d="M215,219.85a8,8,0,0,1-7,4.15H160a8,8,0,0,1-6.75-3.71l-40.49-63.63L53.92,221.38a8,8,0,0,1-11.84-10.76l61.77-68L41.25,44.3A8,8,0,0,1,48,32H96a8,8,0,0,1,6.75,3.71l40.49,63.63,58.84-64.72a8,8,0,0,1,11.84,10.76l-61.77,67.95,62.6,98.38A8,8,0,0,1,215,219.85Z"/></svg>',
  telegram: '<svg fill="currentColor" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256"><path d="M228.88,26.19a9,9,0,0,0-9.16-1.57L17.06,103.93a14.22,14.22,0,0,0,2.43,27.21L72,141.45V200a15.92,15.92,0,0,0,10,14.83,15.91,15.91,0,0,0,17.51-3.73l25.32-26.26L165,220a15.88,15.88,0,0,0,10.51,4,16.3,16.3,0,0,0,5-.79,15.85,15.85,0,0,0,10.67-11.63L231.77,35A9,9,0,0,0,228.88,26.19ZM175.53,208,92.85,135.5l119-85.29Z"/></svg>',
  lien: '<svg fill="currentColor" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256"><path d="M208,32H48A16,16,0,0,0,32,48V208a16,16,0,0,0,16,16H208a16,16,0,0,0,16-16V48A16,16,0,0,0,208,32ZM144.56,173.66l-21.45,21.45a44,44,0,0,1-62.22-62.22l21.45-21.46a8,8,0,0,1,11.32,11.31L72.2,144.2a28,28,0,0,0,39.6,39.6l21.45-21.46a8,8,0,0,1,11.31,11.32Zm-34.9-16a8,8,0,0,1-11.32-11.32l48-48a8,8,0,0,1,11.32,11.32Zm85.45-34.55-21.45,21.45a8,8,0,0,1-11.32-11.31L183.8,111.8a28,28,0,0,0-39.6-39.6L122.74,93.66a8,8,0,0,1-11.31-11.32l21.46-21.45a44,44,0,0,1,62.22,62.22Z"/></svg>',
};
const BLOCK_ICONS = {
  check: '<svg fill="currentColor" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256"><path d="M225.86,102.82c-3.77-3.94-7.67-8-9.14-11.57-1.36-3.27-1.44-8.69-1.52-13.94-.15-9.76-.31-20.82-8-28.51s-18.75-7.85-28.51-8c-5.25-.08-10.67-.16-13.94-1.52-3.56-1.47-7.63-5.37-11.57-9.14C146.28,23.51,138.44,16,128,16s-18.27,7.51-25.18,14.14c-3.94,3.77-8,7.67-11.57,9.14C88,40.64,82.56,40.72,77.31,40.8c-9.76.15-20.82.31-28.51,8S41,67.55,40.8,77.31c-.08,5.25-.16,10.67-1.52,13.94-1.47,3.56-5.37,7.63-9.14,11.57C23.51,109.72,16,117.56,16,128s7.51,18.27,14.14,25.18c3.77,3.94,7.67,8,9.14,11.57,1.36,3.27,1.44,8.69,1.52,13.94.15,9.76.31,20.82,8,28.51s18.75,7.85,28.51,8c5.25.08,10.67.16,13.94,1.52,3.56,1.47,7.63,5.37,11.57,9.14C109.72,232.49,117.56,240,128,240s18.27-7.51,25.18-14.14c3.94-3.77,8-7.67,11.57-9.14,3.27-1.36,8.69-1.44,13.94-1.52,9.76-.15,20.82-.31,28.51-8s7.85-18.75,8-28.51c.08-5.25.16-10.67,1.52-13.94,1.47-3.56,5.37-7.63,9.14-11.57C232.49,146.28,240,138.44,240,128S232.49,109.73,225.86,102.82Zm-52.2,6.84-56,56a8,8,0,0,1-11.32,0l-24-24a8,8,0,0,1,11.32-11.32L112,148.69l50.34-50.35a8,8,0,0,1,11.32,11.32Z"/></svg>',
  store: '<svg fill="currentColor" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256"><path d="M231.69,93.81,217.35,43.6A16.07,16.07,0,0,0,202,32H54A16.07,16.07,0,0,0,38.65,43.6L24.31,93.81A7.94,7.94,0,0,0,24,96v16a40,40,0,0,0,16,32v72a8,8,0,0,0,8,8H208a8,8,0,0,0,8-8V144a40,40,0,0,0,16-32V96A7.94,7.94,0,0,0,231.69,93.81ZM88,112a24,24,0,0,1-35.12,21.26,7.88,7.88,0,0,0-1.82-1.06A24,24,0,0,1,40,112v-8H88Zm64,0a24,24,0,0,1-48,0v-8h48Zm64,0a24,24,0,0,1-11.07,20.2,8.08,8.08,0,0,0-1.8,1.05A24,24,0,0,1,168,112v-8h48Z"/></svg>',
  lock: '<svg fill="currentColor" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256"><path d="M208,80H176V56a48,48,0,0,0-96,0V80H48A16,16,0,0,0,32,96V208a16,16,0,0,0,16,16H208a16,16,0,0,0,16-16V96A16,16,0,0,0,208,80ZM96,56a32,32,0,0,1,64,0V80H96Z"/></svg>',
  gift: '<svg fill="currentColor" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256"><path d="M216,72H180.92c.39-.33.79-.65,1.17-1A29.53,29.53,0,0,0,192,49.57,32.62,32.62,0,0,0,158.44,16,29.53,29.53,0,0,0,137,25.91a54.94,54.94,0,0,0-9,14.48,54.94,54.94,0,0,0-9-14.48A29.53,29.53,0,0,0,97.56,16,32.62,32.62,0,0,0,64,49.57,29.53,29.53,0,0,0,73.91,71c.38.33.78.65,1.17,1H40A16,16,0,0,0,24,88v32a16,16,0,0,0,16,16v64a16,16,0,0,0,16,16h60a4,4,0,0,0,4-4V120H40V88h80v32h16V88h80v32H136v92a4,4,0,0,0,4,4h60a16,16,0,0,0,16-16V136a16,16,0,0,0,16-16V88A16,16,0,0,0,216,72Z"/></svg>',
  chat: '<svg fill="currentColor" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256"><path d="M128,24A104,104,0,0,0,36.18,176.88L24.83,210.93a16,16,0,0,0,20.24,20.24l34.05-11.35A104,104,0,1,0,128,24ZM84,140a12,12,0,1,1,12-12A12,12,0,0,1,84,140Zm44,0a12,12,0,1,1,12-12A12,12,0,0,1,128,140Zm44,0a12,12,0,1,1,12-12A12,12,0,0,1,172,140Z"/></svg>',
};

/**
 * Render a landing page from a template + link data
 *
 * link.blocks[] schema:
 *   { ty: "btn"|"tile"|"half", t: "Title", s: "Subtitle", url: "...", img: "...",
 *     ic: "store"|"lock"|..., pri: true/false,
 *     escape: "none"|"on_tap"|"on_load",          // per-button escape mode
 *     protection: "none"|"safe_page"|"redirect"|"captcha",  // per-button bot protection
 *     is_adult: true/false,                        // hidden from bots in safe_page mode
 *     redirect_url: "..." }                        // used when protection=redirect for bots
 *
 * link.lp_layout: "clair"|"hero"|"verre" (default "clair")
 * link.lp_accent: "#7c5cff" (accent color)
 * link.lp_socials: { tiktok: true, instagram: true, ... }
 * link.lp_chips: [{ on: true, ic: "dot", t: "En ligne" }, ...]
 * link.lp_verified: true/false
 * link.lp_location: "Créatrice · {city}"
 * link.lp_tagline: "..."
 * link.background_url: "..." (for desktop background)
 */
function renderLP(template, link) {
  // ── Extract data from _raw (complete) or flat fields ──
  const raw = link._raw || {};
  const accent = link.lp_accent || "#7c5cff";
  const name = link.display_name || "";
  const avatarUrl = link.avatar_url || (raw.pp && raw.pp.url ? raw.pp.url : "");
  const bgUrl = link.background_url || (raw.bg && raw.bg.url ? raw.bg.url : "");
  const bio = raw.bio || link.bio || "";
  const bioSize = link.lp_bio_size || raw.bioSize || 13;
  const shape = link.lp_block_shape || raw.blockShape || "rounded";
  const isLg = shape === "liquidglass" || shape === "soft";
  const shBr = { rounded: 99, square: 0, soft: 12, liquidglass: 16, glass: 16 }[shape] || 16;
  const bgColor = link.lp_bg_color || raw.bgColor || "#0b0d16";
  const textColor = link.lp_text_color || raw.textColor || "#f2f3fa";
  const btnColor = link.lp_btn_color || raw.btnColor || "";
  const btnTextColor = link.lp_btn_text_color || raw.btnTextColor || "";
  const blurVal = link.lp_blur || raw.blur || 0;
  const blurPx = blurVal === true ? 8 : Math.round(blurVal * 0.2);
  const fadeVal = link.lp_fade || raw.fade || 0;
  const verified = link.lp_verified || raw.verified || false;
  const verifiedColor = raw.verifiedColor || accent;
  const isOnline = raw.online || false;
  const respTime = raw.resp || "";
  const locFallback = link.lp_location || raw.locFallback || "";
  const locDisplay = raw.loc ? raw.loc.display : (locFallback ? 1 : 0);
  const disableLogos = link.lp_disable_logos || raw.disableLogos || false;
  const bdr = link.lp_block_border || raw.blockBorder || { on: false };

  // ── Fonts ──
  const FONT_MAP = ["Manrope:wght@400;500;600;700;800","Playfair+Display:wght@400;600;700","Source+Code+Pro:wght@400;500;600","Nunito:wght@400;600;700","Cormorant+Garamond:wght@400;600;700","Bebas+Neue"];
  const FONT_FAM = ["'Manrope',system-ui,sans-serif","'Playfair Display',Georgia,serif","'Source Code Pro','Courier New',monospace","'Nunito','Trebuchet MS',sans-serif","'Cormorant Garamond','Palatino Linotype',serif","'Bebas Neue',Impact,sans-serif"];
  const fontIdx = link.lp_font || 0;
  let fontFamily = FONT_FAM[fontIdx] || FONT_FAM[0];
  const _cleanFont = (f) => (f || "").split(",")[0].replace(/'/g, "").replace(/"/g, "").trim();
  const customFontRaw = link.lp_font_family || raw.fontFamily || "";
  const customFontName = _cleanFont(customFontRaw);
  if (customFontName && customFontName !== _cleanFont(FONT_FAM[fontIdx])) {
    fontFamily = "'" + customFontName + "'," + fontFamily;
  }
  let fontsUrl = "https://fonts.googleapis.com/css2?family=" + (FONT_MAP[fontIdx] || FONT_MAP[0]);
  if (customFontName && customFontName !== _cleanFont(FONT_FAM[fontIdx])) fontsUrl += "&family=" + encodeURIComponent(customFontName) + ":wght@400;500;600;700;800";
  fontsUrl += "&display=swap";

  // ── Socials ──
  const socs = link.lp_socials || {};
  let socialsArr = Object.keys(socs).filter(k => socs[k] && SOC_ICONS[k]);
  if (raw.socials && Array.isArray(raw.socials)) socialsArr = raw.socials.map(s => s.platform).filter(k => SOC_ICONS[k]);
  const lgCls = isLg ? " lp-lg" : "";
  const socialsHTML = socialsArr.map(k => `<a class="soc-a${lgCls}" href="#" onclick="return false" aria-label="${k}">${SOC_ICONS[k]}</a>`).join("");

  // ── Chips ──
  let chips = (link.lp_chips || []).filter(c => c.on && c.t);
  if (!chips.length) {
    if (isOnline) chips.push({ ic: "dot", t: "En ligne" });
    if (respTime) chips.push({ ic: "clock", t: "Répond en " + respTime });
  }
  const clockSvg = '<svg fill="currentColor" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256" width="12" height="12"><path d="M128,24A104,104,0,1,0,232,128,104.11,104.11,0,0,0,128,24Zm56,112H128a8,8,0,0,1-8-8V72a8,8,0,0,1,16,0v48h48a8,8,0,0,1,0,16Z"/></svg>';
  const chipsHTML = chips.length ? '<div class="chips">' + chips.map(c =>
    `<span class="chip${lgCls}">${c.ic === "dot" ? '<i class="dot"></i>' : clockSvg}${esc(c.t)}</span>`
  ).join("") + '</div>' : "";

  // ── Location ──
  let locHTML = "";
  if (locDisplay > 0) {
    const locText = (locFallback || "{city}").replace(/\{city\}/g, "{city}").replace(/\{region\}/g, "{region}").replace(/\{country\}/g, "{country}");
    locHTML = `<div class="loc${lgCls}"><svg fill="currentColor" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256" width="12" height="12"><path d="M128,16a88.1,88.1,0,0,0-88,88c0,75.3,80,132.17,83.41,134.55a8,8,0,0,0,9.18,0C136,236.17,216,179.3,216,104A88.1,88.1,0,0,0,128,16Zm0,56a32,32,0,1,1-32,32A32,32,0,0,1,128,72Z"/></svg>${esc(locText)}</div>`;
  }

  // ── Blocks ──
  const rawBlocks = raw.blocks || [];
  const workerBlocks = link.blocks || [];
  // Use rawBlocks as primary when available (has full data with images)
  const primaryBlocks = rawBlocks.length > 0 ? rawBlocks : workerBlocks;
  const blocks = primaryBlocks.map((rb, idx) => {
    try {
    const b = workerBlocks[idx] || {};
    const destUrl = rb.url || b.url || link.destination || "#";
    const destB64 = btoa(unescape(encodeURIComponent(destUrl)));
    const escMode = rb.escape || b.escape || "none";
    const geoData = rb.geo || b.geo || [];
    const geoObj = Array.isArray(geoData) ? geoData.reduce((o, g) => { if (!g.hide && g.url) o[g.cc || g.code] = g.url; return o; }, {}) : (typeof geoData === "object" ? geoData : {});
    const geoB64 = Object.keys(geoObj).length ? btoa(unescape(encodeURIComponent(JSON.stringify(geoObj)))) : "";
    const smartData = rb.smart || b.smart || {};
    const smartB64 = smartData.on && smartData.url ? btoa(unescape(encodeURIComponent(smartData.url))) : "";
    const smartAfter = smartData.after || 3;
    const isAdult = rb.age || b.is_adult || false;
    const adultAttr = isAdult ? ' data-adult="1"' : "";
    const dataAttrs = ` data-d="${destB64}" data-esc="${escMode}" data-idx="${idx}"${adultAttr}` +
      (geoB64 ? ` data-geo="${geoB64}"` : "") +
      (smartB64 ? ` data-sm="${smartB64}" data-sma="${smartAfter}"` : "");
    const label = rb.label || b.t || "";
    const sub = rb.desc || b.s || "";
    const effect = rb.effect || (b.ty === "btn" ? "2" : b.ty === "half" ? "5" : "0");
    const rbImgs = rb.imgs || {};
    const imgUrl = (rbImgs.img && rbImgs.img.url) || (rbImgs.main && rbImgs.main.url) || b.img || "";
    const isHalf = (rb.grid === "1x1" || rb.grid === "1x2" || b.ty === "half");
    const span = isHalf ? 1 : 2;
    if (effect === "2" && !imgUrl) {
      return `<a class="lp-blk lp-btn${lgCls}" style="grid-column:span ${span}" href="#" onclick="go(this);return false"${dataAttrs}>${esc(label || "Lien")}</a>`;
    }
    if (imgUrl) {
      return `<a class="lp-blk lp-tile${lgCls}" style="grid-column:span ${span}" href="#" onclick="go(this);return false"${dataAttrs}><img src="${esc(imgUrl)}" alt="" class="tile-img"><span class="tile-ov"></span><span class="t"><b>${esc(label)}</b>${sub ? "<small>" + esc(sub) + "</small>" : ""}</span></a>`;
    }
    return `<a class="lp-blk lp-btn${lgCls}" style="grid-column:span ${span}" href="#" onclick="go(this);return false"${dataAttrs}>${esc(label || "Lien")}</a>`;
    } catch(e) { return `<!-- block ${idx} error: ${e.message} -->`; }
  }).join("\n");

  // ── Verified badge ──
  const verifiedHTML = verified ? `<span class="vf" style="color:${esc(verifiedColor)}">${BLOCK_ICONS.check}</span>` : "";

  // ── Bio ──
  let bioHTML = bio.replace(/\*\*([^*]+)\*\*/g, "⟨b⟩$1⟨/b⟩").replace(/__([^_]+)__/g, "⟨u⟩$1⟨/u⟩").replace(/==(.*?)==/g, "⟨s⟩$1⟨/s⟩");
  bioHTML = esc(bioHTML).replace(/⟨b⟩/g, "<b>").replace(/⟨\/b⟩/g, "</b>").replace(/⟨u⟩/g, "<u>").replace(/⟨\/u⟩/g, "</u>").replace(/⟨s⟩/g, "<s>").replace(/⟨\/s⟩/g, "</s>");

  // ── Audio ──
  let audioHTML = "";
  if (link.lp_audio && link.lp_audio.url) {
    const audioText = esc(link.lp_audio.text || "Écoute mon message");
    audioHTML = `<div class="audio-cta${lgCls}" onclick="var a=document.getElementById('lp-audio');if(a.paused){a.play();this.classList.add('playing')}else{a.pause();this.classList.remove('playing')}"><span class="play-icon">▶</span><span class="audio-label">${audioText}</span></div><audio id="lp-audio" src="${esc(link.lp_audio.url)}" preload="metadata"></audio>`;
  }

  // ── Extra CSS ──
  let borderCss = "";
  if (bdr && bdr.on) {
    const bw = bdr.width || 1, bs = bdr.style || "solid", bc = bdr.color || "#ffffff";
    borderCss = bdr.position === "inside"
      ? `.lp-blk{border:none!important;box-shadow:inset 0 0 0 ${bw}px ${bc}!important}`
      : `.lp-blk{border:${bw}px ${bs} ${bc}!important}`;
  }
  let btnCss = "";
  if (btnColor) btnCss += `.lp-btn:not(.lp-lg){background:${btnColor}!important}`;
  if (btnTextColor) btnCss += `.lp-btn{color:${btnTextColor}!important}`;

  const _hr = hexToRgb(bgColor);

  // ── Full HTML ──
  return `<!DOCTYPE html><html lang="fr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover"><title>${esc(name)}</title>
<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin><link href="${fontsUrl}" rel="stylesheet">
<style>
*{margin:0;padding:0;box-sizing:border-box}a{color:inherit;text-decoration:none}
body{font-family:${fontFamily};color:${textColor};background:${bgColor};-webkit-font-smoothing:antialiased;min-height:100vh;min-height:100dvh;overflow-x:hidden}
.bg{position:fixed;inset:${blurPx > 0 ? -Math.max(12, blurPx) + "px" : "0"};background:${bgUrl ? "url('" + esc(bgUrl) + "') center/cover no-repeat" : bgColor};${blurPx > 0 ? "filter:blur(" + blurPx + "px);" : ""}z-index:0}
${fadeVal > 0 ? `.fade{position:fixed;inset:0;z-index:0;pointer-events:none;background:linear-gradient(180deg,transparent 50%,rgba(${_hr},${(fadeVal/100).toFixed(2)}) 100%)}` : ""}
.col{position:relative;z-index:1;max-width:420px;margin:0 auto;padding:32px 16px 24px;display:flex;flex-direction:column;align-items:center;gap:10px}
.av{position:relative;width:86px;height:86px;border-radius:50%;overflow:hidden}.av img{width:100%;height:100%;object-fit:cover;display:block;border:3px solid rgba(255,255,255,.25);border-radius:50%}.av i{position:absolute;right:2px;bottom:4px;width:16px;height:16px;border-radius:50%;background:#34d399;border:3px solid ${bgColor};box-shadow:0 0 8px rgba(52,211,153,.5)}
h1{font-size:20px;font-weight:700;letter-spacing:-.02em;text-align:center;margin-top:10px}
.vf{display:inline-flex;width:18px;height:18px;vertical-align:-2px;margin-left:3px}.vf svg{width:100%;height:100%}
.bio{text-align:center;font-size:${bioSize}px;line-height:1.5;opacity:.92;margin-top:4px;white-space:pre-wrap}
.loc{display:flex;align-items:center;gap:5px;font-size:11.5px;opacity:.85;padding:4px 10px;border-radius:99px;background:rgba(255,255,255,.1);margin-top:4px}
.chips{display:flex;justify-content:center;flex-wrap:wrap;gap:6px;margin-top:8px}.chip{display:inline-flex;align-items:center;gap:5px;height:26px;padding:0 10px;border-radius:99px;font-size:11.5px;font-weight:600;background:rgba(255,255,255,.1)}.chip .dot{width:7px;height:7px;border-radius:50%;background:#34d399;box-shadow:0 0 8px rgba(52,211,153,.6)}.chip svg{flex-shrink:0}
.soc{display:flex;justify-content:center;gap:${isLg ? "8" : "14"}px;margin-top:10px}.soc-a{display:flex;align-items:center;justify-content:center;${isLg ? "width:40px;height:40px;border-radius:50%;background:rgba(255,255,255,.03);" : "opacity:.9;"}}.soc-a svg{width:20px;height:20px}
.blocks{display:grid;grid-template-columns:1fr 1fr;gap:10px;width:100%;margin-top:6px}
.lp-blk{position:relative;display:block;overflow:hidden;cursor:pointer;-webkit-tap-highlight-color:transparent;transition:transform .15s;border-radius:${Math.min(shBr, 18)}px}.lp-blk:active{transform:scale(.97)}
.lp-btn{grid-column:span 2;display:flex;align-items:center;justify-content:center;gap:9px;min-height:50px;padding:0 16px;font-size:15px;font-weight:600;${isLg ? "" : "background:rgba(255,255,255,.08);border:1px solid rgba(255,255,255,.1);"}}
.lp-tile{aspect-ratio:16/9;grid-column:span 2}.tile-img{position:absolute;inset:0;width:100%;height:100%;object-fit:cover;border-radius:inherit;z-index:0}.tile-ov{position:absolute;inset:0;background:linear-gradient(180deg,rgba(0,0,0,0) 35%,rgba(0,0,0,.65) 100%);border-radius:inherit;z-index:3}.lp-tile .t{position:absolute;left:12px;right:12px;bottom:12px;text-align:center;color:#fff;text-shadow:0 1px 6px rgba(0,0,0,.5);z-index:4}.lp-tile .t b{display:block;font-size:15px;font-weight:700}.lp-tile .t small{display:block;margin-top:2px;font-size:12px;opacity:.85}
.audio-cta{display:flex;align-items:center;gap:8px;padding:10px 16px;border-radius:99px;background:rgba(255,255,255,.1);border:1px solid rgba(255,255,255,.15);cursor:pointer;width:max-content;margin:0 auto;transition:all .2s;font-size:13px;font-weight:600}.audio-cta:active{transform:scale(.97)}.play-icon{font-size:14px}
${isLg ? `.lp-lg{position:relative;isolation:isolate;overflow:hidden;transform:translateZ(0);background:rgba(255,255,255,.03)!important;-webkit-backdrop-filter:blur(1.5px) saturate(135%) brightness(1.08);backdrop-filter:blur(1.5px) saturate(135%) brightness(1.08);border:none!important;box-shadow:inset 0 .5px 0 rgba(255,255,255,.35),inset 0 -1px 2px rgba(0,0,0,.12),0 2px 8px rgba(0,0,0,.18),0 .5px 0 rgba(255,255,255,.08),inset 0 0 0 .5px rgba(255,255,255,.12),0 8px 24px rgba(0,0,0,.15);text-shadow:0 1px 2px rgba(0,0,0,.3)}.lp-lg::before{content:'';position:absolute;inset:0;border-radius:inherit;background:linear-gradient(135deg,rgba(255,255,255,.22) 0%,rgba(255,255,255,.04) 40%,rgba(255,255,255,0) 60%,rgba(255,255,255,.06) 100%);pointer-events:none;z-index:1;opacity:.6}.lp-lg::after{content:'';position:absolute;inset:0;border-radius:inherit;border:1.5px solid transparent;background:linear-gradient(135deg,rgba(255,255,255,.4),rgba(255,255,255,.08) 50%,rgba(255,255,255,.15)) border-box;-webkit-mask:linear-gradient(#fff 0 0) padding-box,linear-gradient(#fff 0 0);-webkit-mask-composite:xor;mask-composite:exclude;pointer-events:none;z-index:2}.lp-btn.lp-lg svg{filter:drop-shadow(0 1px 2px rgba(0,0,0,.3))}#lp-lg-canvas{position:fixed;inset:0;width:100%;height:100%;z-index:0;display:none;pointer-events:none}.lp-refr #lp-lg-canvas{display:block}.lp-refr .lp-lg{-webkit-backdrop-filter:none!important;backdrop-filter:none!important;box-shadow:none!important}.lp-refr .lp-lg::after{display:none}.lp-refr .lp-lg::before{opacity:.45}` : ""}
${borderCss}${btnCss}
</style></head>
<body><div class="bg"></div>${fadeVal > 0 ? '<div class="fade"></div>' : ""}${isLg && shape === "liquidglass" && bgUrl ? '<canvas id="lp-lg-canvas"></canvas>' : ""}
<main class="col">
<div class="av${lgCls}"><img src="${esc(avatarUrl)}" alt="${esc(name)}"></div>
<h1>${esc(name)} ${verifiedHTML}</h1>
${bioHTML ? `<div class="bio">${bioHTML}</div>` : ""}${locHTML}${chipsHTML}
${socialsHTML ? `<nav class="soc">${socialsHTML}</nav>` : ""}${audioHTML}
<section class="blocks">${blocks}</section>
</main>
${_renderDecoderJS(link)}${_renderTrackingPixels(link)}${isLg && shape === "liquidglass" && bgUrl ? _renderWebGLScript(link, bgUrl, blurPx) : ""}
</body></html>`;
}

function hexToRgb(hex) {
  if (!hex || hex[0] !== "#") return "11,13,22";
  const h = hex.length === 4 ? hex[1]+hex[1]+hex[2]+hex[2]+hex[3]+hex[3] : hex.slice(1);
  const n = parseInt(h, 16);
  return ((n >> 16) & 255) + "," + ((n >> 8) & 255) + "," + (n & 255);
}

function _renderDecoderJS(link) {
  return `<script>
(function(){
var ua=navigator.userAgent||"";var isIG=/instagram/i.test(ua);var isFB=/FBAN|FBAV/i.test(ua);var isTH=/barcelona/i.test(ua);var isMeta=isIG||isFB||isTH;var isAndroid=/android/i.test(ua);var isIOS=/iphone|ipad/i.test(ua);var scheme=isTH?"barcelona":"instagram";
function escapeAndGo(d){if(isMeta){location.href=scheme+"://extbrowser/?url="+encodeURIComponent(d)}else if(isAndroid){location.href="intent://"+d.replace(/^https?:\\/\\//,"")+"#Intent;scheme=https;package=com.android.chrome;end"}else if(isIOS){location.href="x-safari-"+d}else{window.open(d,"_blank")}}
function trackBtn(i){try{var d=JSON.stringify({l:"${link.id}",i:i,h:location.hostname,s:"${link.slug}"});if(navigator.sendBeacon)navigator.sendBeacon("/e",d);else{var x=new XMLHttpRequest();x.open("POST","/e",true);x.setRequestHeader("Content-Type","application/json");x.send(d)}}catch(e){}}
function resolveDest(el){var d=decodeURIComponent(atob(el.dataset.d));var geo=el.dataset.geo;if(geo){try{var m=JSON.parse(decodeURIComponent(atob(geo)));var c=document.body.dataset.country||"";if(c&&m[c])d=m[c]}catch(e){}}var sm=el.dataset.sm;if(sm){var sma=parseInt(el.dataset.sma)||3;var key="sl_sm_"+el.dataset.idx;var cnt=parseInt(localStorage.getItem(key)||"0")+1;try{localStorage.setItem(key,String(cnt))}catch(e){}if(cnt>=sma)d=decodeURIComponent(atob(sm))}return d}
function showAgeGate(cb){if(document.getElementById("sl-age"))return;var ov=document.createElement("div");ov.id="sl-age";ov.style.cssText="position:fixed;inset:0;z-index:9999;background:rgba(0,0,0,.55);display:flex;align-items:center;justify-content:center;padding:20px;-webkit-backdrop-filter:blur(6px);backdrop-filter:blur(6px)";var card=document.createElement("div");card.style.cssText="background:rgba(22,24,38,.95);border:1px solid rgba(255,255,255,.12);border-radius:18px;padding:28px 24px;max-width:320px;width:100%;text-align:center;box-shadow:0 20px 50px rgba(0,0,0,.5)";card.innerHTML='<div style="font-size:28px;margin-bottom:12px">\\ud83d\\udd1e</div><div style="font-size:16px;font-weight:700;color:#f2f3fa;margin-bottom:6px">Contenu r\\u00e9serv\\u00e9 aux adultes</div><div style="font-size:13px;color:rgba(255,255,255,.55);margin-bottom:20px;line-height:1.5">Ce lien est r\\u00e9serv\\u00e9 aux personnes majeures.</div><button id="sl-age-yes" style="width:100%;padding:13px;border-radius:12px;border:none;font-size:14px;font-weight:600;color:#fff;background:linear-gradient(135deg,#8B5CF6,#6D28D9);cursor:pointer">J\\u0027ai plus de 18 ans</button><button id="sl-age-no" style="width:100%;padding:11px;margin-top:8px;border-radius:12px;border:1px solid rgba(255,255,255,.1);background:transparent;font-size:13px;color:rgba(255,255,255,.5);cursor:pointer;font-family:inherit">Annuler</button>';ov.appendChild(card);document.body.appendChild(ov);document.getElementById("sl-age-yes").onclick=function(){ov.remove();cb()};document.getElementById("sl-age-no").onclick=function(){ov.remove()};ov.onclick=function(e){if(e.target===ov)ov.remove()}}
window.go=function(el){var d=resolveDest(el);var mode=el.dataset.esc||"none";var idx=el.dataset.idx||"0";if(el.dataset.adult==="1"){showAgeGate(function(){trackBtn(idx);if(mode==="on_tap")escapeAndGo(d);else window.open(d,"_blank")});return}trackBtn(idx);if(mode==="on_tap")escapeAndGo(d);else window.open(d,"_blank")};
var onLoads=document.querySelectorAll('[data-esc="on_load"]');if(onLoads.length>0){var d=decodeURIComponent(atob(onLoads[0].dataset.d));trackBtn(onLoads[0].dataset.idx||"0");setTimeout(function(){escapeAndGo(d)},300)}
})();
</script>`;
}

function _renderTrackingPixels(link) {
  const t = link.lp_tracking || {};
  let s = "";
  if (t.ga) s += `<script async src="https://www.googletagmanager.com/gtag/js?id=${esc(t.ga)}"></script><script>window.dataLayer=window.dataLayer||[];function gtag(){dataLayer.push(arguments)}gtag('js',new Date());gtag('config','${esc(t.ga)}')</script>`;
  if (t.fb) s += `<script>!function(f,b,e,v,n,t,s){if(f.fbq)return;n=f.fbq=function(){n.callMethod?n.callMethod.apply(n,arguments):n.queue.push(arguments)};if(!f._fbq)f._fbq=n;n.push=n;n.loaded=!0;n.version='2.0';n.queue=[];t=b.createElement(e);t.async=!0;t.src=v;s=b.getElementsByTagName(e)[0];s.parentNode.insertBefore(t,s)}(window,document,'script','https://connect.facebook.net/en_US/fbevents.js');fbq('init','${esc(t.fb)}');fbq('track','PageView')</script>`;
  if (t.tt) s += `<script>!function(w,d,t){w.TiktokAnalyticsObject=t;var ttq=w[t]=w[t]||[];ttq.methods=["page","track","identify","instances","debug","on","off","once","ready","alias","group","enableCookie","disableCookie"];ttq.setAndDefer=function(t,e){t[e]=function(){t.push([e].concat(Array.prototype.slice.call(arguments,0)))}};for(var i=0;i<ttq.methods.length;i++)ttq.setAndDefer(ttq,ttq.methods[i]);ttq.instance=function(t){for(var e=ttq._i[t]||[],n=0;n<ttq.methods.length;n++)ttq.setAndDefer(e,ttq.methods[n]);return e};ttq.load=function(e,n){var i="https://analytics.tiktok.com/i18n/pixel/events.js";ttq._i=ttq._i||{};ttq._i[e]=[];ttq._i[e]._u=i;ttq._t=ttq._t||{};ttq._t[e]=+new Date;ttq._o=ttq._o||{};ttq._o[e]=n||{};var o=document.createElement("script");o.type="text/javascript";o.async=!0;o.src=i+"?sdkid="+e+"&lib="+t;var a=document.getElementsByTagName("script")[0];a.parentNode.insertBefore(o,a)};ttq.load('${esc(t.tt)}');ttq.page()}(window,document,'ttq')</script>`;
  if (t.sc) s += `<script>(function(e,t,n){if(e.snaptr)return;var a=e.snaptr=function(){a.handleRequest?a.handleRequest.apply(a,arguments):a.queue.push(arguments)};a.queue=[];var s='script';var r=t.createElement(s);r.async=!0;r.src=n;var u=t.getElementsByTagName(s)[0];u.parentNode.insertBefore(r,u)})(window,document,'https://sc-static.net/scevent.min.js');snaptr('init','${esc(t.sc)}');snaptr('track','PAGE_VIEW')</script>`;
  if (t.x) s += `<script>!function(e,t,n,s,u,a){e.twq||(s=e.twq=function(){s.exe?s.exe.apply(s,arguments):s.queue.push(arguments)},s.version='1.1',s.queue=[],u=t.createElement(n),u.async=!0,u.src='https://static.ads-twitter.com/uwt.js',a=t.getElementsByTagName(n)[0],a.parentNode.insertBefore(u,a))}(window,document,'script');twq('config','${esc(t.x)}')</script>`;
  if (t.hj) s += `<script>(function(h,o,t,j,a,r){h.hj=h.hj||function(){(h.hj.q=h.hj.q||[]).push(arguments)};h._hjSettings={hjid:${esc(t.hj)},hjsv:6};a=o.getElementsByTagName('head')[0];r=o.createElement('script');r.async=1;r.src=t+h._hjSettings.hjid+j;a.appendChild(r)})(window,document,'https://static.hotjar.com/c/hotjar-','.js?sv=6')</script>`;
  return s;
}

function _renderWebGLScript(link, bgUrl, blurPx) {
  return `<script>
(function(){
var LR={create:function(c,vp){var gl=c.getContext("webgl",{alpha:true,premultipliedAlpha:false});if(!gl)return null;
var vs="attribute vec2 p;varying vec2 uv;void main(){uv=p*.5+.5;gl_Position=vec4(p,0,1);}";
var fs="precision highp float;uniform sampler2D tex;uniform vec2 res;uniform float bez;varying vec2 uv;"+"float sdRoundBox(vec2 p,vec2 b,float r){vec2 q=abs(p)-b+r;return length(max(q,0.))-r;}"+"void main(){vec2 px=uv*res;vec2 ctr=res*.5;float r=min(res.x,res.y)*.5;float bz=bez;"+"float d=sdRoundBox(px-ctr,vec2(r-bz),max(r-bz*2.,1.));float edge=smoothstep(0.,-bz,d);"+"if(edge<.001){gl_FragColor=vec4(0);return;}"+"vec2 n=vec2(sdRoundBox(px+vec2(1,0)-ctr,vec2(r-bz),max(r-bz*2.,1.))-d,sdRoundBox(px+vec2(0,1)-ctr,vec2(r-bz),max(r-bz*2.,1.))-d);"+"float ior=.92;vec2 refr=uv+n*ior*.015;float ca=.006;"+"float cr=texture2D(tex,refr+n*ca*.01).r;float cg=texture2D(tex,refr).g;float cb=texture2D(tex,refr-n*ca*.01).b;"+"vec3 col=vec3(cr,cg,cb);float dark=mix(1.,.7,smoothstep(-bz*.5,bz*.3,d));col*=dark;"+"float rim=smoothstep(0.,-bz*.8,d);col+=vec3(.12)*rim*edge;"+"float refl=pow(max(0.,1.-abs(d)/bz),3.)*.15;col+=vec3(refl);"+"gl_FragColor=vec4(col*edge,edge);}";
function sh(t,s){var x=gl.createShader(t);gl.shaderSource(x,s);gl.compileShader(x);return x;}
var pg=gl.createProgram();gl.attachShader(pg,sh(gl.VERTEX_SHADER,vs));gl.attachShader(pg,sh(gl.FRAGMENT_SHADER,fs));gl.linkProgram(pg);gl.useProgram(pg);
var buf=gl.createBuffer();gl.bindBuffer(gl.ARRAY_BUFFER,buf);gl.bufferData(gl.ARRAY_BUFFER,new Float32Array([-1,-1,1,-1,-1,1,1,1]),gl.STATIC_DRAW);
var p=gl.getAttribLocation(pg,"p");gl.enableVertexAttribArray(p);gl.vertexAttribPointer(p,2,gl.FLOAT,false,0,0);
var tx=gl.createTexture();gl.bindTexture(gl.TEXTURE_2D,tx);gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_WRAP_S,gl.CLAMP_TO_EDGE);gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_WRAP_T,gl.CLAMP_TO_EDGE);gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_MIN_FILTER,gl.LINEAR);
var o={bezel:10,setImage:function(img){gl.bindTexture(gl.TEXTURE_2D,tx);gl.texImage2D(gl.TEXTURE_2D,0,gl.RGBA,gl.RGBA,gl.UNSIGNED_BYTE,img);},
draw:function(){var w=vp.clientWidth,h=vp.clientHeight;c.width=w;c.height=h;gl.viewport(0,0,w,h);
gl.uniform2f(gl.getUniformLocation(pg,"res"),w,h);gl.uniform1f(gl.getUniformLocation(pg,"bez"),o.bezel);
gl.enable(gl.BLEND);gl.blendFunc(gl.SRC_ALPHA,gl.ONE_MINUS_SRC_ALPHA);gl.clear(gl.COLOR_BUFFER_BIT);gl.drawArrays(gl.TRIANGLE_STRIP,0,4);}};
return o;}};
var c=document.getElementById("lp-lg-canvas");if(!c)return;var vp=c.parentElement;if(!vp)return;
${blurPx > 0 ? `c.style.filter="blur(${blurPx}px)";` : ""}
try{var ref=LR.create(c,vp);if(!ref)return;ref.bezel=10;
var img=new Image();img.crossOrigin="anonymous";
img.onload=function(){try{ref.setImage(img);ref.draw();vp.classList.add("lp-refr")}catch(e){}};
img.src="${esc(bgUrl)}";
window.addEventListener("resize",function(){try{ref.draw()}catch(e){}});
}catch(e){}
})();
</script>`;
}


/**
 * Render a SAFE version of the LP for bots.
 */
function renderSafeLP(template, link) {
  const safeLink = Object.assign({}, link);
  safeLink.blocks = (link.blocks || []).filter((b) => !b.is_adult);
  safeLink.blocks = safeLink.blocks.map((b) => Object.assign({}, b, { url: "#" }));
  safeLink.destination = "";
  let html = renderLP(template, safeLink);
  html = html.replace(/<script>[\s\S]*?<\/script>/g, "");
  html = html.replace(/onclick="[^"]*"/g, "");
  html = html.replace(/data-d="[^"]*"/g, "");
  html = html.replace(/data-esc="[^"]*"/g, "");
  return html;
}



// ═══════════════════════════════════════════════════════════════════════
// DOMAINS CRUD
// ═══════════════════════════════════════════════════════════════════════

async function listDomains(env) {
  const index = await getKV(env, "index:domains", "[]");
  const domains = JSON.parse(index);
  const result = [];
  for (const id of domains) {
    const d = await getKV(env, `domain:${id}`);
    if (d) result.push(JSON.parse(d));
  }
  return json({ ok: true, domains: result });
}

async function upsertDomain(request, env) {
  const body = await request.json();
  const id = body.id || genId("dom");
  const hostname = (body.hostname || "").toLowerCase().trim();
  if (!hostname) return json({ ok: false, error: "hostname required" }, 400);

  // Auto-setup DNS: configure CNAME + Worker route on Cloudflare
  let dnsStatus = "skipped";
  let dnsError = "";
  if (body.auto_dns !== false && env.CF_API_TOKEN && env.CF_ACCOUNT_ID) {
    try {
      const setup = await setupDomainDNS(hostname, env);
      dnsStatus = setup.ok ? "configured" : "error";
      dnsError = setup.error || "";
    } catch (e) {
      dnsStatus = "error";
      dnsError = e.message || "unknown error";
    }
  }

  const domain = {
    id,
    hostname,
    persona_id: body.persona_id || "",
    max_links: body.max_links || 200,
    active: body.active !== false,
    dns_status: dnsStatus,
    dns_error: dnsError,
    created_at: body.created_at || new Date().toISOString(),
  };
  await setKV(env, `domain:${id}`, JSON.stringify(domain));
  await addToIndex(env, "index:domains", id);
  return json({ ok: true, domain });
}

async function deleteDomain(request, env) {
  const body = await request.json();
  let hostname = body.hostname || null;
  // Look up domain to get hostname for DNS cleanup (by id or hostname)
  if (body.id) {
    const domData = await getKV(env, `domain:${body.id}`);
    if (domData) {
      try {
        const dom = JSON.parse(domData);
        hostname = hostname || dom.hostname;
      } catch {}
    }
    await delKV(env, `domain:${body.id}`);
    await removeFromIndex(env, "index:domains", body.id);
  }
  // Cleanup DNS records + Custom Domain on Cloudflare
  if (hostname && env.CF_API_TOKEN && env.CF_ACCOUNT_ID) {
    try { await cleanupDomainDNS(hostname, env); } catch {}
  }
  return json({ ok: true });
}


// ═══════════════════════════════════════════════════════════════════════
// LIST CLOUDFLARE ZONES (available domains on account)
// ═══════════════════════════════════════════════════════════════════════

async function listCFZones(env) {
  if (!env.CF_API_TOKEN || !env.CF_ACCOUNT_ID) {
    return json({ ok: false, error: "CF credentials not configured" }, 500);
  }
  try {
    // Fetch all active zones (paginate up to 200)
    let allZones = [];
    let page = 1;
    while (page <= 4) {
      const res = await cfFetch(`/zones?account.id=${env.CF_ACCOUNT_ID}&status=active&per_page=50&page=${page}`, env);
      if (!res.success || !res.result) break;
      allZones = allZones.concat(res.result.map(z => ({
        id: z.id,
        name: z.name,
        status: z.status,
        nameservers: z.name_servers || [],
      })));
      if (!res.result_info || page >= res.result_info.total_pages) break;
      page++;
    }
    return json({ ok: true, zones: allZones });
  } catch (e) {
    return json({ ok: false, error: e.message }, 500);
  }
}

// ═══════════════════════════════════════════════════════════════════════
// DNS AUTO-SETUP — Cloudflare API (Zone + CNAME + Worker Custom Domain)
// ═══════════════════════════════════════════════════════════════════════

const CF_API = "https://api.cloudflare.com/client/v4";

async function cfFetch(path, env, options = {}) {
  const resp = await fetch(`${CF_API}${path}`, {
    ...options,
    headers: {
      "Authorization": `Bearer ${env.CF_API_TOKEN}`,
      "Content-Type": "application/json",
      ...options.headers,
    },
  });
  return await resp.json();
}

/**
 * Auto-setup a custom domain to route to this Worker:
 * 1. Find the zone for this hostname
 * 2. Add a proxied CNAME record (or A record) pointing to the Worker
 * 3. Add a Worker Custom Domain (routes all traffic to this Worker)
 */
async function setupDomainDNS(hostname, env) {
  // Step 1: Find the Cloudflare zone for this domain
  // Extract the root domain (e.g. "links.example.com" → "example.com")
  const parts = hostname.split(".");
  const rootDomain = parts.length > 2 ? parts.slice(-2).join(".") : hostname;

  const zones = await cfFetch(`/zones?name=${rootDomain}&status=active`, env);
  if (!zones.success || !zones.result || zones.result.length === 0) {
    // The domain might not be on this Cloudflare account
    return { ok: false, error: `Zone not found for ${rootDomain}. Add the domain to Cloudflare first.` };
  }
  const zoneId = zones.result[0].id;

  // Step 2: Check if DNS record already exists (any type, not just CNAME — Workers-managed records have a different type)
  const existing = await cfFetch(`/zones/${zoneId}/dns_records?name=${hostname}`, env);
  let dnsRecordId = null;

  if (existing.success && existing.result && existing.result.length > 0) {
    // A record already exists for this hostname — use it as-is or update it
    dnsRecordId = existing.result[0].id;
    // Only update if it's a standard CNAME (Workers-managed records can't be PATCHed normally)
    if (existing.result[0].type === "CNAME") {
      await cfFetch(`/zones/${zoneId}/dns_records/${dnsRecordId}`, env, {
        method: "PATCH",
        body: JSON.stringify({
          type: "CNAME",
          name: hostname,
          content: `scale-links.timothee-aubree3.workers.dev`,
          proxied: true,
          ttl: 1,
        }),
      });
    }
    // If Workers-managed, skip — the Custom Domain step will handle routing
  } else {
    // Create new CNAME record pointing to the Worker subdomain
    const created = await cfFetch(`/zones/${zoneId}/dns_records`, env, {
      method: "POST",
      body: JSON.stringify({
        type: "CNAME",
        name: hostname,
        content: `scale-links.timothee-aubree3.workers.dev`,
        proxied: true,
        ttl: 1,
      }),
    });
    if (!created.success) {
      // Error 81062 = Workers-managed record already exists → that's fine, skip
      const errCode = (created.errors || []).map(e => e.code);
      if (!errCode.includes(81062)) {
        return { ok: false, error: `DNS record creation failed: ${JSON.stringify(created.errors)}` };
      }
    } else {
      dnsRecordId = created.result.id;
    }
  }

  // Step 3: Add Worker Custom Domain (routes traffic from this hostname to scale-links Worker)
  const customDomain = await cfFetch(`/accounts/${env.CF_ACCOUNT_ID}/workers/domains`, env, {
    method: "PUT",
    body: JSON.stringify({
      hostname: hostname,
      zone_id: zoneId,
      service: "scale-links",
      environment: "production",
      override_existing_origin: true,
    }),
  });
  if (!customDomain.success) {
    // Custom Domain might already exist, that's fine
    const errMsg = JSON.stringify(customDomain.errors || []);
    if (!errMsg.includes("already exists")) {
      return { ok: false, error: `Worker domain setup failed: ${errMsg}` };
    }
  }

  return { ok: true, zone_id: zoneId, dns_record_id: dnsRecordId };
}

/**
 * Cleanup DNS when removing a domain
 */
async function cleanupDomainDNS(hostname, env) {
  const parts = hostname.split(".");
  const rootDomain = parts.length > 2 ? parts.slice(-2).join(".") : hostname;

  const zones = await cfFetch(`/zones?name=${rootDomain}`, env);
  if (!zones.success || !zones.result || zones.result.length === 0) return;
  const zoneId = zones.result[0].id;

  // Remove DNS record
  const records = await cfFetch(`/zones/${zoneId}/dns_records?name=${hostname}`, env);
  if (records.success && records.result) {
    for (const rec of records.result) {
      await cfFetch(`/zones/${zoneId}/dns_records/${rec.id}`, env, { method: "DELETE" });
    }
  }

  // Remove Worker Custom Domain
  const domains = await cfFetch(`/accounts/${env.CF_ACCOUNT_ID}/workers/domains?hostname=${hostname}`, env);
  if (domains.success && domains.result) {
    for (const d of domains.result) {
      await cfFetch(`/accounts/${env.CF_ACCOUNT_ID}/workers/domains/${d.id}`, env, { method: "DELETE" });
    }
  }
}


// ═══════════════════════════════════════════════════════════════════════
// LINKS CRUD
// ═══════════════════════════════════════════════════════════════════════

async function listLinks(url, env) {
  const domain = url.searchParams.get("domain") || "";
  const account_id = url.searchParams.get("account_id") || "";
  const index = await getKV(env, "index:links", "[]");
  const ids = JSON.parse(index);
  const result = [];
  for (const id of ids) {
    const l = await getKV(env, `link:${id}`);
    if (!l) continue;
    const link = JSON.parse(l);
    if (domain && link.domain !== domain) continue;
    if (account_id && link.account_id !== account_id) continue;
    result.push(link);
  }
  return json({ ok: true, links: result, count: result.length });
}

async function upsertLink(request, env) {
  const body = await request.json();
  const id = body.id || genId("lnk");
  const slug = body.slug || genSlug();
  const link = {
    id,
    slug,
    domain: body.domain,
    type: body.type || "direct",  // "direct" | "lp"
    destination: body.destination || "",
    template_id: body.template_id || "",
    // Display (shown on escape page + LP)
    display_name: body.display_name || "",
    bio: body.bio || "",
    avatar_url: body.avatar_url || "",
    background_url: body.background_url || "",
    // Safe page (shown to bots — SFW, no destination URL)
    safe_bio: body.safe_bio || "",
    safe_avatar_url: body.safe_avatar_url || "",
    safe_og_title: body.safe_og_title || "",
    safe_og_description: body.safe_og_description || "",
    safe_og_image: body.safe_og_image || "",
    // LP layout settings
    lp_layout: body.lp_layout || "clair",      // "clair" | "hero" | "verre"
    lp_accent: body.lp_accent || "#7c5cff",
    lp_socials: body.lp_socials || {},          // { tiktok: true, instagram: true, ... }
    lp_chips: body.lp_chips || [],              // [{ on: true, ic: "dot", t: "En ligne" }]
    lp_verified: body.lp_verified || false,
    lp_location: body.lp_location || "",
    lp_tagline: body.lp_tagline || "",
    // Tracking pixels (browser-side + CAPI server-side)
    lp_tracking: body.lp_tracking || {},  // { ga, fb, fb_capi_token, tt, sc, x, xev, hj }
    // Audio CTA (voice message button)
    lp_audio: body.lp_audio || null,  // { url, text }
    // Font index (0-5)
    lp_font: body.lp_font || 0,
    // Recovery URL (fallback if destination is down)
    recovery_url: body.recovery_url || "",
    // LP blocks — each with per-button protection settings
    // { ty, t, s, url, img, ic, pri, escape, protection, is_adult, redirect_url }
    blocks: body.blocks || [],
    // Legacy LP buttons (kept for compat, prefer blocks[])
    buttons: body.buttons || [],
    // Bot protection (page-level)
    bot_protection: body.bot_protection || "none",  // "none" | "safe" | "strict"
    safe_page_url: body.safe_page_url || "",        // URL bots see when bot_protection=safe
    challenge: typeof body.challenge === "object" ? body.challenge : { on: !!body.challenge, type: "tap", emoji: "🔥", decoys: ["💎","⭐","🌈"], holdMs: 2000, holdLabel: "Maintenir pour entrer" },
    // Deeplink / in-app escape
    deeplink: body.deeplink !== false,
    strict_escape: !!body.strict_escape,
    // Bot redirect (legacy, kept for compat)
    bot_redirect: body.bot_redirect || "",
    // Attribution
    account_id: body.account_id || "",
    platform: body.platform || "",
    persona_id: body.persona_id || "",
    // Status
    active: body.active !== false,
    // Conditions (country filters, etc.)
    conditions: body.conditions || {},
    created_at: body.created_at || new Date().toISOString(),
    // LP reference (multi-slug: this slug serves another LP's content)
    lp_ref: body.lp_ref || "",  // ID of the source link (e.g. "lp_abc123")
    // Theme
    lp_block_shape: body.lp_block_shape || "rounded",
    lp_bg_color: body.lp_bg_color || "",
    lp_text_color: body.lp_text_color || "",
    lp_btn_color: body.lp_btn_color || "",
    lp_btn_text_color: body.lp_btn_text_color || "",
    lp_block_border: body.lp_block_border || null,
    lp_bio_size: body.lp_bio_size || 14,
    lp_blur: body.lp_blur || 0,
    lp_fade: body.lp_fade || 0,
    lp_font_family: body.lp_font_family || "",
    lp_disable_logos: !!body.lp_disable_logos,
    // A/B testing
    ab_mode: body.ab_mode || "manual",       // "manual" | "smart"
    ab_weight: body.ab_weight != null ? body.ab_weight : 100,  // original weight
    ab_floor: body.ab_floor != null ? body.ab_floor : 5,       // smart mode floor %
    ab_variants: body.ab_variants || [],     // full variant data
    // Full LP builder state for complete reload
    _raw: body._raw || null,
  };

  // Store by domain:slug for fast lookup
  await setKV(env, `link:${link.domain}:${slug}`, JSON.stringify(link));
  // Store by id for management
  await setKV(env, `link:${id}`, JSON.stringify(link));
  await addToIndex(env, "index:links", id);

  return json({ ok: true, link });
}

/**
 * Auto-slug: create a lightweight slug for an account that references an existing LP.
 * Body: { username, domain, lp_id, persona_id, platform, account_id }
 * - slug = username (if taken, appends random digit 0-9)
 * - lp_ref = lp_id (the source LP whose content this slug serves)
 */
async function autoSlug(request, env) {
  const body = await request.json();
  const username = (body.username || "").toLowerCase().replace(/[^a-z0-9._-]/g, "");
  if (!username) return json({ ok: false, error: "username required" }, 400);
  if (!body.lp_id) return json({ ok: false, error: "lp_id required" }, 400);

  const domain = body.domain || "links.scalelab.win";
  let slug = username;

  // Check if slug is taken
  let existing = await getKV(env, `link:${domain}:${slug}`);
  if (existing) {
    // Try appending random digit
    for (let attempt = 0; attempt < 10; attempt++) {
      const digit = Math.floor(Math.random() * 10);
      const candidate = username + digit;
      const check = await getKV(env, `link:${domain}:${candidate}`);
      if (!check) { slug = candidate; existing = null; break; }
    }
    if (existing) return json({ ok: false, error: "slug_taken", slug: username }, 409);
  }

  const id = genId("asl");
  const link = {
    id,
    slug,
    domain,
    type: "lp",
    lp_ref: body.lp_id,
    account_id: body.account_id || "",
    persona_id: body.persona_id || "",
    platform: body.platform || "ig",
    active: true,
    created_at: new Date().toISOString(),
  };

  await setKV(env, `link:${domain}:${slug}`, JSON.stringify(link));
  await setKV(env, `link:${id}`, JSON.stringify(link));
  await addToIndex(env, "index:links", id);

  return json({ ok: true, slug, id, domain, url: `https://${domain}/${slug}` });
}

async function deleteLink(request, env) {
  const body = await request.json();
  const link = await getKV(env, `link:${body.id}`);
  if (link) {
    const l = JSON.parse(link);
    await delKV(env, `link:${l.domain}:${l.slug}`);
  }
  await delKV(env, `link:${body.id}`);
  await removeFromIndex(env, "index:links", body.id);
  return json({ ok: true });
}


// ═══════════════════════════════════════════════════════════════════════
// ATTRIBUTION
// ═══════════════════════════════════════════════════════════════════════

async function assignLink(request, env) {
  const body = await request.json();
  const linkData = await getKV(env, `link:${body.link_id}`);
  if (!linkData) return json({ ok: false, error: "link not found" }, 404);
  const link = JSON.parse(linkData);
  link.account_id = body.account_id;
  link.platform = body.platform || link.platform;
  await setKV(env, `link:${link.id}`, JSON.stringify(link));
  await setKV(env, `link:${link.domain}:${link.slug}`, JSON.stringify(link));
  return json({ ok: true, link });
}

async function unassignLink(request, env) {
  const body = await request.json();
  const linkData = await getKV(env, `link:${body.link_id}`);
  if (!linkData) return json({ ok: false, error: "link not found" }, 404);
  const link = JSON.parse(linkData);
  link.account_id = "";
  await setKV(env, `link:${link.id}`, JSON.stringify(link));
  await setKV(env, `link:${link.domain}:${link.slug}`, JSON.stringify(link));
  return json({ ok: true, link });
}


// ═══════════════════════════════════════════════════════════════════════
// ANALYTICS
// ═══════════════════════════════════════════════════════════════════════

// ═══════════════════════════════════════════════════════════════════════
// BUTTON EVENT TRACKING — CTA clicks within LPs for CVR calculation
// Called from LP JS via sendBeacon (no auth, lightweight)
// ═══════════════════════════════════════════════════════════════════════

async function handleButtonEvent(request, env) {
  try {
    const body = await request.json();
    const linkId = body.l || "";
    const blockIdx = body.i || "0";
    const host = body.h || "";
    const slug = body.s || "";

    if (!linkId) return json({ ok: false }, 400);

    const day = new Date().toISOString().split("T")[0];

    // Total CTA clicks for this link (all buttons combined)
    const ctaKey = `cta:${linkId}:${day}`;
    const ctaCur = parseInt(await getKV(env, ctaKey, "0"));
    await setKV(env, ctaKey, String(ctaCur + 1));

    // All-time CTA counter
    const ctaTotalKey = `cta:${linkId}:total`;
    const ctaTotal = parseInt(await getKV(env, ctaTotalKey, "0"));
    await setKV(env, ctaTotalKey, String(ctaTotal + 1));

    // Per-button click counter (by block index)
    const btnKey = `btn:${linkId}:${blockIdx}:${day}`;
    const btnCur = parseInt(await getKV(env, btnKey, "0"));
    await setKV(env, btnKey, String(btnCur + 1));

    // Per-button all-time
    const btnTotalKey = `btn:${linkId}:${blockIdx}:total`;
    const btnTotal = parseInt(await getKV(env, btnTotalKey, "0"));
    await setKV(env, btnTotalKey, String(btnTotal + 1));

    // ── CAPI: send server-side event to Meta Conversions API ──
    // This bypasses ad blockers — same event ID as browser pixel, Meta deduplicates
    const linkFullData = await getKV(env, `link:${linkId}`);
    if (linkFullData) {
      const linkObj = JSON.parse(linkFullData);
      const tracking = linkObj.lp_tracking || {};
      if (tracking.fb && tracking.fb_capi_token) {
        const eventId = `btn_${linkId}_${blockIdx}_${Date.now()}`;
        // Fire and forget — don't block the response
        sendMetaCAPI(tracking.fb, tracking.fb_capi_token, {
          event_name: "ButtonClick",
          event_id: eventId,
          event_time: Math.floor(Date.now() / 1000),
          action_source: "website",
          event_source_url: `https://${host}/${slug}`,
          user_data: { client_ip_address: request.headers.get("CF-Connecting-IP") || "", client_user_agent: request.headers.get("User-Agent") || "" },
          custom_data: { button_index: blockIdx, link_id: linkId },
        }).catch(() => {});
      }
    }

    return new Response("ok", { status: 200, headers: corsHeaders() });
  } catch {
    return new Response("err", { status: 400 });
  }
}


// ═══════════════════════════════════════════════════════════════════════
// META CONVERSIONS API (CAPI) — server-side events that bypass ad blockers
// ═══════════════════════════════════════════════════════════════════════

async function sendMetaCAPI(pixelId, accessToken, eventData) {
  try {
    const payload = { data: [eventData], access_token: accessToken };
    await fetch(`https://graph.facebook.com/v21.0/${pixelId}/events`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
  } catch {}
}

/**
 * Send PageView server event for CAPI (called from handleClick for LP views)
 */
async function sendPageViewCAPI(link, request) {
  const tracking = link.lp_tracking || {};
  if (!tracking.fb || !tracking.fb_capi_token) return;
  const eventId = `pv_${link.id}_${Date.now()}`;
  await sendMetaCAPI(tracking.fb, tracking.fb_capi_token, {
    event_name: "PageView",
    event_id: eventId,
    event_time: Math.floor(Date.now() / 1000),
    action_source: "website",
    event_source_url: `https://${link.domain}/${link.slug}`,
    user_data: {
      client_ip_address: request.headers.get("CF-Connecting-IP") || "",
      client_user_agent: request.headers.get("User-Agent") || "",
    },
  }).catch(() => {});
}


async function storeClick(click, env) {
  const day = new Date(click.ts).toISOString().split("T")[0];

  // Total clicks
  const counterKey = `count:${click.link_id}:${day}`;
  const current = parseInt(await getKV(env, counterKey, "0"));
  await setKV(env, counterKey, String(current + 1));

  // Unique clicks
  if (click.is_unique) {
    const uKey = `unique:${click.link_id}:${day}`;
    const uCur = parseInt(await getKV(env, uKey, "0"));
    await setKV(env, uKey, String(uCur + 1));
  }

  // All-time counter
  const totalKey = `count:${click.link_id}:total`;
  const total = parseInt(await getKV(env, totalKey, "0"));
  await setKV(env, totalKey, String(total + 1));

  // Domain counter
  const domKey = `count:dom:${click.domain}:${day}`;
  const domCur = parseInt(await getKV(env, domKey, "0"));
  await setKV(env, domKey, String(domCur + 1));

  // Bot counter
  if (click.bot_score > 0.7) {
    const botKey = `bots:${click.link_id}:${day}`;
    const botCur = parseInt(await getKV(env, botKey, "0"));
    await setKV(env, botKey, String(botCur + 1));
  }

  // Country counter
  if (click.country && click.country !== "XX") {
    const cKey = `geo:${click.link_id}:${click.country}:${day}`;
    const cCur = parseInt(await getKV(env, cKey, "0"));
    await setKV(env, cKey, String(cCur + 1));
  }

  // Device counter
  if (click.device) {
    const dKey = `dev:${click.link_id}:${click.device}:${day}`;
    const dCur = parseInt(await getKV(env, dKey, "0"));
    await setKV(env, dKey, String(dCur + 1));
    await addToDimKeys(env, `dev_keys:${click.link_id}`, click.device);
  }

  // Referrer counter
  if (click.referer_label) {
    const rKey = `ref:${click.link_id}:${click.referer_label}:${day}`;
    const rCur = parseInt(await getKV(env, rKey, "0"));
    await setKV(env, rKey, String(rCur + 1));
    await addToDimKeys(env, `ref_keys:${click.link_id}`, click.referer_label);
  }

  // Browser counter
  if (click.browser) {
    const brKey = `browser:${click.link_id}:${click.browser}:${day}`;
    const brCur = parseInt(await getKV(env, brKey, "0"));
    await setKV(env, brKey, String(brCur + 1));
    await addToDimKeys(env, `browser_keys:${click.link_id}`, click.browser);
  }

  // City counter
  if (click.city) {
    const ciKey = `city:${click.link_id}:${click.city}:${day}`;
    const ciCur = parseInt(await getKV(env, ciKey, "0"));
    await setKV(env, ciKey, String(ciCur + 1));
    await addToDimKeys(env, `city_keys:${click.link_id}`, click.city);
  }

  // Country dimension keys
  if (click.country && click.country !== "XX") {
    await addToDimKeys(env, `geo_keys:${click.link_id}`, click.country);
  }
}

async function getAnalytics(url, env) {
  const link_id = url.searchParams.get("link_id") || "";
  const domain = url.searchParams.get("domain") || "";
  const days = Math.min(parseInt(url.searchParams.get("days") || "7"), 90);

  const result = {
    total: 0, unique: 0, cta: 0, cvr: 0, by_day: {},
    conversions: 0, revenue: 0, leads: 0, bots: 0,
    by_button: {},
  };

  // Build date strings once
  const dates = [];
  for (let i = 0; i < days; i++) dates.push(new Date(Date.now() - i * 86400000).toISOString().split("T")[0]);

  if (link_id) {
    // Get link data for button labels
    const linkData = await getKV(env, `link:${link_id}`);
    const linkBlocks = linkData ? (JSON.parse(linkData).blocks || []) : [];
    const nBtn = Math.max(linkBlocks.length, 2);

    // ── Batch ALL KV reads in parallel ──
    // Per day: count, unique, bots, cta + nBtn buttons = 4 + nBtn keys per day
    const keysPerDay = 4 + nBtn;
    const dayPromises = [];
    for (const d of dates) {
      dayPromises.push(getKV(env, `count:${link_id}:${d}`, "0"));
      dayPromises.push(getKV(env, `unique:${link_id}:${d}`, "0"));
      dayPromises.push(getKV(env, `bots:${link_id}:${d}`, "0"));
      dayPromises.push(getKV(env, `cta:${link_id}:${d}`, "0"));
      for (let bi = 0; bi < nBtn; bi++) dayPromises.push(getKV(env, `btn:${link_id}:${bi}:${d}`, "0"));
    }
    const dayResults = await Promise.all(dayPromises);

    // Parse daily results
    for (let i = 0; i < dates.length; i++) {
      const off = i * keysPerDay;
      const c = parseInt(dayResults[off]) || 0;
      const u = parseInt(dayResults[off + 1]) || 0;
      const b = parseInt(dayResults[off + 2]) || 0;
      const ct = parseInt(dayResults[off + 3]) || 0;
      result.by_day[dates[i]] = { clicks: c, unique: u, bots: b, cta: ct, cvr: c > 0 ? +(ct / c * 100).toFixed(2) : 0 };
      result.total += c; result.unique += u; result.bots += b; result.cta += ct;
      for (let bi = 0; bi < nBtn; bi++) {
        const btnC = parseInt(dayResults[off + 4 + bi]) || 0;
        if (btnC > 0) {
          if (!result.by_button[bi]) result.by_button[bi] = { clicks: 0, label: linkBlocks[bi] ? (linkBlocks[bi].t || "") : "", type: linkBlocks[bi] ? (linkBlocks[bi].ty || "") : "" };
          result.by_button[bi].clicks += btnC;
        }
      }
    }

    // CVR
    result.cvr = result.total > 0 ? +(result.cta / result.total * 100).toFixed(2) : 0;
    for (const bi of Object.keys(result.by_button)) result.by_button[bi].cvr = result.total > 0 ? +(result.by_button[bi].clicks / result.total * 100).toFixed(2) : 0;

    // ── Dimension breakdowns (parallel) ──
    const dimDefs = [
      { p: "geo",     k: `geo_keys:${link_id}`,     o: "by_country" },
      { p: "dev",     k: `dev_keys:${link_id}`,     o: "by_device" },
      { p: "ref",     k: `ref_keys:${link_id}`,     o: "by_referrer" },
      { p: "browser", k: `browser_keys:${link_id}`, o: "by_browser" },
      { p: "city",    k: `city_keys:${link_id}`,    o: "by_city" },
    ];
    // First: fetch all dim key lists in parallel
    const dimKeyResults = await Promise.all(dimDefs.map(d => getKV(env, d.k, "[]")));
    const dimValsByDef = dimDefs.map((_, i) => { try { return JSON.parse(dimKeyResults[i]); } catch { return []; } });

    // Second: batch all dim value reads in parallel
    const dimReads = [];
    const dimMeta = []; // track which read belongs to which dim/val
    for (let di = 0; di < dimDefs.length; di++) {
      for (const val of dimValsByDef[di]) {
        for (const d of dates) {
          dimReads.push(getKV(env, `${dimDefs[di].p}:${link_id}:${val}:${d}`, "0"));
          dimMeta.push({ di, val });
        }
      }
    }
    const dimResults = dimReads.length ? await Promise.all(dimReads) : [];

    // Aggregate dimension results
    const dimTotals = {};
    for (let r = 0; r < dimResults.length; r++) {
      const { di, val } = dimMeta[r];
      const key = `${di}:${val}`;
      dimTotals[key] = (dimTotals[key] || 0) + (parseInt(dimResults[r]) || 0);
    }
    for (let di = 0; di < dimDefs.length; di++) {
      const breakdown = {};
      for (const val of dimValsByDef[di]) {
        const t = dimTotals[`${di}:${val}`] || 0;
        if (t > 0) breakdown[val] = t;
      }
      result[dimDefs[di].o] = breakdown;
    }

    result.leads = parseInt(await getKV(env, `leads:link:${link_id}`, "0"));

  } else if (domain) {
    // Domain-only analytics (parallel)
    const domPromises = dates.map(d => getKV(env, `count:dom:${domain}:${d}`, "0"));
    const domResults = await Promise.all(domPromises);
    for (let i = 0; i < dates.length; i++) {
      const c = parseInt(domResults[i]) || 0;
      result.by_day[dates[i]] = { clicks: c };
      result.total += c;
    }
  }

  return json({ ok: true, analytics: result });
}

async function getClicks(url, env) {
  return json({ ok: true, clicks: [], note: "detailed click log — coming soon" });
}


// ═══════════════════════════════════════════════════════════════════════
// CRM — LEADS
// ═══════════════════════════════════════════════════════════════════════

async function upsertLead(click, link, env) {
  const leadId = `lead:${click.ip}`;
  const existing = await getKV(env, leadId);

  if (existing) {
    const lead = JSON.parse(existing);
    lead.click_count = (lead.click_count || 1) + 1;
    lead.last_click_ts = click.ts;
    lead.last_link_id = click.link_id;
    lead.last_domain = click.domain;
    lead.last_slug = click.slug;
    if (click.sub1 && !lead.sub1) lead.sub1 = click.sub1;
    if (click.utm_source && !lead.utm_source) lead.utm_source = click.utm_source;
    await setKV(env, leadId, JSON.stringify(lead));
  } else {
    const lead = {
      id: leadId,
      ip: click.ip,
      country: click.country,
      device: click.device,
      status: "new",
      first_click_ts: click.ts,
      last_click_ts: click.ts,
      click_count: 1,
      first_link_id: click.link_id,
      last_link_id: click.link_id,
      first_domain: click.domain,
      last_domain: click.domain,
      first_slug: click.slug,
      last_slug: click.slug,
      account_id: click.account_id,
      platform: click.platform,
      persona_id: click.persona_id,
      sub1: click.sub1, sub2: click.sub2, sub3: click.sub3,
      utm_source: click.utm_source, utm_medium: click.utm_medium, utm_campaign: click.utm_campaign,
      revenue: 0,
      converted_at: "",
    };
    await setKV(env, leadId, JSON.stringify(lead));
    await addToIndex(env, "index:leads", leadId);

    const day = new Date(click.ts).toISOString().split("T")[0];
    const lKey = `leads:${day}`;
    const cur = parseInt(await getKV(env, lKey, "0"));
    await setKV(env, lKey, String(cur + 1));

    const llKey = `leads:link:${click.link_id}`;
    const llCur = parseInt(await getKV(env, llKey, "0"));
    await setKV(env, llKey, String(llCur + 1));
  }
}

async function listLeads(url, env) {
  const status = url.searchParams.get("status") || "";
  const domain = url.searchParams.get("domain") || "";
  const limit = parseInt(url.searchParams.get("limit") || "50");
  const offset = parseInt(url.searchParams.get("offset") || "0");

  const index = await getKV(env, "index:leads", "[]");
  const allIds = JSON.parse(index);

  const leads = [];
  const start = Math.max(0, allIds.length - offset - limit);
  const end = allIds.length - offset;

  for (let i = end - 1; i >= start && leads.length < limit; i--) {
    if (i < 0) break;
    const data = await getKV(env, allIds[i]);
    if (!data) continue;
    const lead = JSON.parse(data);
    if (status && lead.status !== status) continue;
    if (domain && lead.first_domain !== domain && lead.last_domain !== domain) continue;
    leads.push(lead);
  }

  return json({ ok: true, leads, total: allIds.length, count: leads.length });
}

async function leadStats(url, env) {
  const days = parseInt(url.searchParams.get("days") || "7");
  const stats = {
    total_leads: 0, total_conversions: 0, total_revenue: 0, conversion_rate: 0,
    by_day: {}, by_country: {}, by_platform: {}, by_device: {}
  };

  const index = await getKV(env, "index:leads", "[]");
  const allIds = JSON.parse(index);
  const cutoff = Date.now() - days * 86400000;

  const sample = allIds.slice(-500);
  for (const id of sample) {
    const data = await getKV(env, id);
    if (!data) continue;
    const lead = JSON.parse(data);
    if (lead.first_click_ts < cutoff) continue;

    stats.total_leads++;
    if (lead.status === "converted") {
      stats.total_conversions++;
      stats.total_revenue += lead.revenue || 0;
    }

    const day = new Date(lead.first_click_ts).toISOString().split("T")[0];
    stats.by_day[day] = (stats.by_day[day] || 0) + 1;
    stats.by_country[lead.country] = (stats.by_country[lead.country] || 0) + 1;
    stats.by_platform[lead.platform || "direct"] = (stats.by_platform[lead.platform || "direct"] || 0) + 1;
    stats.by_device[lead.device || "other"] = (stats.by_device[lead.device || "other"] || 0) + 1;
  }

  stats.conversion_rate = stats.total_leads > 0 ? +(stats.total_conversions / stats.total_leads * 100).toFixed(2) : 0;
  return json({ ok: true, stats });
}

async function convertLead(request, env) {
  const body = await request.json();
  const data = await getKV(env, body.lead_id);
  if (!data) return json({ ok: false, error: "lead not found" }, 404);

  const lead = JSON.parse(data);
  lead.status = "converted";
  lead.revenue = (lead.revenue || 0) + (body.revenue || 0);
  lead.converted_at = new Date().toISOString();
  await setKV(env, body.lead_id, JSON.stringify(lead));

  const day = new Date().toISOString().split("T")[0];
  const cKey = `conv:${day}`;
  const cur = parseInt(await getKV(env, cKey, "0"));
  await setKV(env, cKey, String(cur + 1));
  if (body.revenue > 0) {
    const rKey = `rev:${day}`;
    const rCur = parseFloat(await getKV(env, rKey, "0"));
    await setKV(env, rKey, String(rCur + body.revenue));
  }

  return json({ ok: true, lead });
}

async function handlePostback(url, env) {
  const token = url.searchParams.get("token") || "";
  if (token !== env.API_TOKEN) return json({ ok: false, error: "unauthorized" }, 401);

  const clickId = url.searchParams.get("click_id") || "";
  const revenue = parseFloat(url.searchParams.get("revenue") || "0");
  if (!clickId) return json({ ok: false, error: "click_id required" }, 400);

  const day = new Date().toISOString().split("T")[0];
  const cKey = `conv:${day}`;
  const cur = parseInt(await getKV(env, cKey, "0"));
  await setKV(env, cKey, String(cur + 1));
  if (revenue > 0) {
    const rKey = `rev:${day}`;
    const rCur = parseFloat(await getKV(env, rKey, "0"));
    await setKV(env, rKey, String(rCur + revenue));
  }

  return json({ ok: true, recorded: true });
}


// ═══════════════════════════════════════════════════════════════════════
// TEMPLATES
// ═══════════════════════════════════════════════════════════════════════

async function listTemplates(env) {
  const index = await getKV(env, "index:templates", "[]");
  const ids = JSON.parse(index);
  const result = [];
  for (const id of ids) {
    const t = await getKV(env, `template:${id}`);
    if (t) result.push(JSON.parse(t));
  }
  return json({ ok: true, templates: result });
}

async function upsertTemplate(request, env) {
  const body = await request.json();
  const id = body.id || genId("tpl");
  const template = {
    id,
    name: body.name,
    html: body.html,
    thumbnail: body.thumbnail || "",
    category: body.category || "general",
    created_at: body.created_at || new Date().toISOString(),
  };
  await setKV(env, `template:${id}`, JSON.stringify(template));
  await addToIndex(env, "index:templates", id);
  return json({ ok: true, template: { id, name: template.name } });
}


// ═══════════════════════════════════════════════════════════════════════
// UTILS
// ═══════════════════════════════════════════════════════════════════════

function json(data, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { "Content-Type": "application/json", ...corsHeaders() }
  });
}

function corsHeaders() {
  return {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET,POST,DELETE,OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type,Authorization",
  };
}

function esc(s) {
  return String(s || "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}

function genId(prefix) {
  return `${prefix}_${Date.now()}_${Math.random().toString(36).substring(2, 7)}`;
}

function genSlug() {
  const chars = "abcdefghjkmnpqrstuvwxyz23456789";
  let s = "";
  for (let i = 0; i < 6; i++) s += chars[Math.floor(Math.random() * chars.length)];
  return s;
}

function hashIP(ip) {
  let hash = 0;
  for (let i = 0; i < ip.length; i++) {
    hash = ((hash << 5) - hash) + ip.charCodeAt(i);
    hash |= 0;
  }
  return hash.toString(36);
}

function parseDevice(ua) {
  if (/iPhone|iPad/i.test(ua)) return "mobile";
  if (/Android.*Mobile/i.test(ua)) return "mobile";
  if (/Android/i.test(ua)) return "tablet";
  if (/iPad/i.test(ua)) return "tablet";
  return "desktop";
}

function parseBrowser(ua) {
  if (/instagram/i.test(ua)) return "Instagram";
  if (/FBAN|FBAV/i.test(ua)) return "Facebook";
  if (/barcelona/i.test(ua)) return "Threads";
  if (/musical_ly|bytedance|tiktok/i.test(ua)) return "TikTok";
  if (/snapchat/i.test(ua)) return "Snapchat";
  if (/twitter|x\.com/i.test(ua)) return "X";
  if (/SamsungBrowser/i.test(ua)) return "Samsung";
  if (/CriOS|Chrome/i.test(ua) && !/Edg/i.test(ua)) return "Chrome";
  if (/Safari/i.test(ua) && !/Chrome/i.test(ua)) return "Safari";
  if (/Firefox/i.test(ua)) return "Firefox";
  if (/Edg/i.test(ua)) return "Edge";
  return "Autre";
}

function parseReferer(ref, ua) {
  if (!ref) {
    if (/instagram/i.test(ua)) return "Instagram";
    if (/FBAN|FBAV/i.test(ua)) return "Facebook";
    if (/barcelona/i.test(ua)) return "Threads";
    if (/musical_ly|bytedance|tiktok/i.test(ua)) return "TikTok";
    if (/snapchat/i.test(ua)) return "Snapchat";
    if (/twitter|x\.com/i.test(ua)) return "X";
    return "Direct";
  }
  if (/instagram\.com/i.test(ref)) return "Instagram";
  if (/facebook\.com|fb\.com/i.test(ref)) return "Facebook";
  if (/threads\.net/i.test(ref)) return "Threads";
  if (/tiktok\.com/i.test(ref)) return "TikTok";
  if (/snapchat\.com/i.test(ref)) return "Snapchat";
  if (/twitter\.com|x\.com/i.test(ref)) return "X";
  if (/t\.me|telegram/i.test(ref)) return "Telegram";
  if (/google\./i.test(ref)) return "Google";
  if (/reddit\.com/i.test(ref)) return "Reddit";
  if (/onlyfans\.com/i.test(ref)) return "OnlyFans";
  return "Autre";
}

async function getKV(env, key, defaultVal) {
  try {
    const v = await env.LINKS_KV.get(key);
    return v || defaultVal || null;
  } catch { return defaultVal || null; }
}

async function setKV(env, key, value) {
  await env.LINKS_KV.put(key, value);
}

async function delKV(env, key) {
  await env.LINKS_KV.delete(key);
}

async function addToIndex(env, indexKey, id) {
  const raw = await getKV(env, indexKey, "[]");
  const arr = JSON.parse(raw);
  if (!arr.includes(id)) {
    arr.push(id);
    await setKV(env, indexKey, JSON.stringify(arr));
  }
}

async function removeFromIndex(env, indexKey, id) {
  const raw = await getKV(env, indexKey, "[]");
  const arr = JSON.parse(raw).filter(x => x !== id);
  await setKV(env, indexKey, JSON.stringify(arr));
}

// Add a unique value to a JSON array stored in KV (dimension tracking)
async function addToDimKeys(env, key, value) {
  if (!value) return;
  const raw = await getKV(env, key, "[]");
  try {
    const arr = JSON.parse(raw);
    if (!arr.includes(value)) {
      arr.push(value);
      await setKV(env, key, JSON.stringify(arr));
    }
  } catch {
    await setKV(env, key, JSON.stringify([value]));
  }
}
