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

      // Links
      if (path === "/api/links" && method === "GET") return await listLinks(url, env);
      if (path === "/api/links" && method === "POST") return await upsertLink(request, env);
      if (path === "/api/links" && method === "DELETE") return await deleteLink(request, env);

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
  const click = {
    link_id: link.id,
    slug,
    domain: host,
    ip: ipHash,
    ua: ua.substring(0, 200),
    country,
    device,
    referer: (request.headers.get("Referer") || "").substring(0, 200),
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

  // 1. BOT → serve safe page (SFW HTML with clean OG tags)
  if (botResult.score > 0.7) {
    return serveSafePage(link, host);
  }

  // 2. IN-APP BROWSER → escape page (deeplink to real browser)
  const inAppInfo = detectInApp(ua);
  if (inAppInfo.isInApp) {
    return serveEscapePage(link, host, inAppInfo, url);
  }

  // 3. LANDING PAGE → render responsive template
  if (link.type === "lp") {
    const tplKey = `template:${link.template_id}`;
    const tplData = await getKV(env, tplKey);
    if (tplData) {
      const template = JSON.parse(tplData);
      return new Response(renderLP(template, link), {
        headers: { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-cache" }
      });
    }
  }

  // 4. DIRECT LINK → 302 redirect
  return Response.redirect(link.destination || "https://google.com", 302);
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
// LANDING PAGE RENDERING — responsive mobile/desktop
// ═══════════════════════════════════════════════════════════════════════

function renderLP(template, link) {
  let html = template.html || "";

  // Replace safe variables (no destination URL in template HTML)
  html = html.replace(/\{\{slug\}\}/g, link.slug || "");
  html = html.replace(/\{\{domain\}\}/g, link.domain || "");
  html = html.replace(/\{\{display_name\}\}/g, link.display_name || "");
  html = html.replace(/\{\{bio\}\}/g, link.bio || "");
  html = html.replace(/\{\{avatar_url\}\}/g, link.avatar_url || "");

  // Buttons — each button has its own destination, encoded in base64
  const buttons = link.buttons || [];
  let buttonsHTML = "";
  for (const btn of buttons) {
    const destB64 = btoa(encodeURIComponent(btn.url || link.destination || "#"));
    buttonsHTML += `<a class="lp-btn" href="#" data-d="${destB64}" onclick="go(this);return false;">${esc(btn.label || "Lien")}</a>\n`;
  }
  html = html.replace(/\{\{buttons\}\}/g, buttonsHTML);

  // Inject the JS decoder at the end (destination URLs only exist in JS runtime)
  const decoderJS = `<script>function go(el){var d=decodeURIComponent(atob(el.dataset.d));window.open(d,'_blank');}</script>`;
  html = html.replace("</body>", decoderJS + "</body>");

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

  const domain = {
    id,
    hostname,
    persona_id: body.persona_id || "",
    max_links: body.max_links || 200,
    active: body.active !== false,
    created_at: body.created_at || new Date().toISOString(),
  };
  await setKV(env, `domain:${id}`, JSON.stringify(domain));
  await addToIndex(env, "index:domains", id);
  return json({ ok: true, domain });
}

async function deleteDomain(request, env) {
  const body = await request.json();
  await delKV(env, `domain:${body.id}`);
  await removeFromIndex(env, "index:domains", body.id);
  return json({ ok: true });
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
    // Safe page (shown to bots — SFW, no destination URL)
    safe_bio: body.safe_bio || "",
    safe_avatar_url: body.safe_avatar_url || "",
    safe_og_title: body.safe_og_title || "",
    safe_og_description: body.safe_og_description || "",
    safe_og_image: body.safe_og_image || "",
    // LP buttons (each with its own destination)
    buttons: body.buttons || [],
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
  };

  // Store by domain:slug for fast lookup
  await setKV(env, `link:${link.domain}:${slug}`, JSON.stringify(link));
  // Store by id for management
  await setKV(env, `link:${id}`, JSON.stringify(link));
  await addToIndex(env, "index:links", id);

  return json({ ok: true, link });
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
  }
}

async function getAnalytics(url, env) {
  const link_id = url.searchParams.get("link_id") || "";
  const domain = url.searchParams.get("domain") || "";
  const days = parseInt(url.searchParams.get("days") || "7");

  const result = { total: 0, unique: 0, by_day: {}, conversions: 0, revenue: 0, leads: 0, bots: 0 };

  for (let i = 0; i < days; i++) {
    const d = new Date(Date.now() - i * 86400000).toISOString().split("T")[0];
    if (link_id) {
      const c = parseInt(await getKV(env, `count:${link_id}:${d}`, "0"));
      const u = parseInt(await getKV(env, `unique:${link_id}:${d}`, "0"));
      const b = parseInt(await getKV(env, `bots:${link_id}:${d}`, "0"));
      result.by_day[d] = { clicks: c, unique: u, bots: b };
      result.total += c;
      result.unique += u;
      result.bots += b;
    } else if (domain) {
      const c = parseInt(await getKV(env, `count:dom:${domain}:${d}`, "0"));
      result.by_day[d] = { clicks: c };
      result.total += c;
    }
    result.conversions += parseInt(await getKV(env, `conv:${d}`, "0"));
    result.revenue += parseFloat(await getKV(env, `rev:${d}`, "0"));
  }

  if (link_id) {
    result.leads = parseInt(await getKV(env, `leads:link:${link_id}`, "0"));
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
  if (/iPhone|iPad/i.test(ua)) return "ios";
  if (/Android/i.test(ua)) return "android";
  if (/Windows/i.test(ua)) return "windows";
  if (/Mac/i.test(ua)) return "mac";
  return "other";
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
