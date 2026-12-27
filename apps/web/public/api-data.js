// api-data.js — Charge les donnees reelles du backend Scale Lab.
// SCALE_DATA existe immediatement (synchrone), les modules chargent
// leurs donnees specifiques via D.loadModule('nom').

// ── Service Worker registration ──
if ('serviceWorker' in navigator) {
  navigator.serviceWorker.register('./sw.js').catch(function () {});
}

(function () {
  'use strict';

  // ─── Config ──────────────────────────────────────────────────────────
  var API_BASE = 'https://api.scalelab.win/api';
  var AUTH_BASE = 'https://api.scalelab.win';
  var TOKEN = (function () {
    try { return localStorage.getItem('sl_api_token'); } catch (e) { return null; }
  })();

  // ─── Login Gate ─────────────────────────────────────────────────────
  // Si pas de token, afficher un overlay de login et bloquer le chargement.
  if (!TOKEN) {
    // ── Login : fonction globale, appelable depuis onclick inline ──
    window.__slDoLogin = function () {
      var pwInput = document.getElementById('sl-login-pw');
      var btn = document.getElementById('sl-login-btn');
      var errDiv = document.getElementById('sl-login-err');
      if (!pwInput || !btn || !errDiv) { console.warn('[SL] login elements introuvables'); return; }

      var pw = pwInput.value.trim();
      if (!pw) { errDiv.textContent = 'Entrez le mot de passe'; errDiv.style.display = 'block'; return; }
      btn.disabled = true;
      btn.textContent = '...';
      errDiv.style.display = 'none';

      var xhr = new XMLHttpRequest();
      xhr.open('POST', AUTH_BASE + '/auth/login', true);
      xhr.setRequestHeader('Content-Type', 'application/json');
      xhr.onload = function () {
        if (xhr.status === 200) {
          try {
            var resp = JSON.parse(xhr.responseText);
            if (resp.token) {
              try { localStorage.setItem('sl_api_token', resp.token); } catch (e) {}
              location.reload();
              return;
            }
          } catch (e) {}
        }
        errDiv.textContent = 'Mot de passe incorrect';
        errDiv.style.display = 'block';
        btn.disabled = false;
        btn.textContent = 'Connexion';
      };
      xhr.onerror = function () {
        errDiv.textContent = 'Erreur réseau';
        errDiv.style.display = 'block';
        btn.disabled = false;
        btn.textContent = 'Connexion';
      };
      xhr.send(JSON.stringify({ password: pw }));
    };

    (function showLoginOverlay() {
      // HTML avec onclick inline — impossible a perdre par React/support.js
      var html = [
        '<div id="sl-login-overlay" style="position:fixed;inset:0;z-index:99999;background:#0b0d16;display:flex;align-items:center;justify-content:center;font-family:Manrope,system-ui,sans-serif">',
        '  <div style="background:#12141f;border:1px solid rgba(255,255,255,0.06);border-radius:16px;padding:40px;width:360px;text-align:center">',
        '    <div style="font-size:28px;font-weight:700;color:#fff;margin-bottom:6px">Scale Lab</div>',
        '    <div style="font-size:13px;color:#8b8fa3;margin-bottom:28px">Connexion requise</div>',
        '    <input id="sl-login-pw" type="password" placeholder="Mot de passe" autocomplete="current-password"',
        '      onkeydown="if(event.key===\'Enter\'){event.preventDefault();window.__slDoLogin()}"',
        '      style="width:100%;box-sizing:border-box;padding:12px 16px;border-radius:8px;border:1px solid rgba(255,255,255,0.06);background:rgba(255,255,255,0.04);color:#fff;font-size:14px;font-family:inherit;outline:none;margin-bottom:16px" />',
        '    <button id="sl-login-btn" type="button"',
        '      onclick="window.__slDoLogin()"',
        '      style="width:100%;padding:12px;border:none;border-radius:8px;background:linear-gradient(135deg,#6d5ef0,#4b7bf5);color:#fff;font-size:14px;font-weight:600;cursor:pointer;font-family:inherit">Connexion</button>',
        '    <div id="sl-login-err" style="color:#ef4444;font-size:12px;margin-top:12px;display:none"></div>',
        '  </div>',
        '</div>'
      ].join('\n');

      function injectOverlay() {
        // Supprime l'ancien s'il existe
        var old = document.getElementById('sl-login-overlay');
        if (old) old.parentNode.removeChild(old);
        // Insere a la fin de body
        document.body.insertAdjacentHTML('beforeend', html);
        var pw = document.getElementById('sl-login-pw');
        if (pw) pw.focus();
      }

      // Injecter des que body existe
      if (document.body) {
        injectOverlay();
      } else {
        document.addEventListener('DOMContentLoaded', injectOverlay);
      }

      // Polling : si React/support.js supprime l'overlay, on le reinjecte
      setInterval(function () {
        if (!document.getElementById('sl-login-overlay') && !localStorage.getItem('sl_api_token')) {
          if (document.body) injectOverlay();
        }
      }, 1000);

      // Delegation en backup (capture phase)
      document.addEventListener('click', function (e) {
        var t = e.target;
        if (t && (t.id === 'sl-login-btn' || (t.closest && t.closest('#sl-login-btn')))) {
          e.preventDefault();
          window.__slDoLogin();
        }
      }, true);
      document.addEventListener('keydown', function (e) {
        if (e.key === 'Enter' && e.target && e.target.id === 'sl-login-pw') {
          e.preventDefault();
          window.__slDoLogin();
        }
      }, true);
    })();
    // Stop SCALE_DATA initialization — page will reload after login
    window.SCALE_DATA = { _live: false, _loaded: false, _error: 'not authenticated' };
    return;
  }

  // ─── HTTP Helpers ────────────────────────────────────────────────────

  // GET synchrone — retourne le JSON parse ou [] en cas d'erreur
  // ── API cache (sessionStorage, 30s TTL) ──
  var CACHE_TTL = 30000; // 30 seconds
  var CACHE_PREFIX = 'sl_api_';

  function _cacheGet(path) {
    try {
      var raw = sessionStorage.getItem(CACHE_PREFIX + path);
      if (!raw) return null;
      var entry = JSON.parse(raw);
      if (Date.now() - entry.t > CACHE_TTL) return null;
      return entry.d;
    } catch (e) { return null; }
  }

  function _cacheSet(path, data) {
    try {
      sessionStorage.setItem(CACHE_PREFIX + path, JSON.stringify({ t: Date.now(), d: data }));
    } catch (e) {
      // sessionStorage full — clear old entries
      try {
        var keys = [];
        for (var i = 0; i < sessionStorage.length; i++) {
          var k = sessionStorage.key(i);
          if (k && k.indexOf(CACHE_PREFIX) === 0) keys.push(k);
        }
        keys.forEach(function (k) { sessionStorage.removeItem(k); });
        sessionStorage.setItem(CACHE_PREFIX + path, JSON.stringify({ t: Date.now(), d: data }));
      } catch (e2) {}
    }
  }

  function apiFetchSync(path) {
    // Try cache first (instant, no network)
    var cached = _cacheGet(path);
    if (cached !== null) return cached;

    try {
      var x = new XMLHttpRequest();
      x.open('GET', API_BASE + path, false);
      x.setRequestHeader('Authorization', 'Bearer ' + TOKEN);
      x.send();
      if (x.status >= 200 && x.status < 300) {
        var data = JSON.parse(x.responseText);
        _cacheSet(path, data);
        return data;
      }
      console.warn('[Scale Lab] API ' + path + ' → ' + x.status);
    } catch (e) {
      console.warn('[Scale Lab] Erreur fetch ' + path + ' :', e);
    }
    return [];
  }

  // POST synchrone — retourne l'objet cree ou null
  function apiPostSync(path, data) {
    _cacheInvalidatePrefix(path);
    try {
      var x = new XMLHttpRequest();
      x.open('POST', API_BASE + path, false);
      x.setRequestHeader('Authorization', 'Bearer ' + TOKEN);
      x.setRequestHeader('Content-Type', 'application/json');
      x.send(JSON.stringify(data));
      if (x.status >= 200 && x.status < 300) {
        return JSON.parse(x.responseText);
      }
      console.warn('[Scale Lab] POST ' + path + ' → ' + x.status, x.responseText);
    } catch (e) {
      console.warn('[Scale Lab] Erreur POST ' + path + ' :', e);
    }
    return null;
  }

  // PATCH synchrone — retourne l'objet mis a jour ou null
  function apiPatchSync(path, data) {
    _cacheInvalidatePrefix(path);
    try {
      var x = new XMLHttpRequest();
      x.open('PATCH', API_BASE + path, false);
      x.setRequestHeader('Authorization', 'Bearer ' + TOKEN);
      x.setRequestHeader('Content-Type', 'application/json');
      x.send(JSON.stringify(data));
      if (x.status >= 200 && x.status < 300) {
        return JSON.parse(x.responseText);
      }
      console.warn('[Scale Lab] PATCH ' + path + ' → ' + x.status, x.responseText);
    } catch (e) {
      console.warn('[Scale Lab] Erreur PATCH ' + path + ' :', e);
    }
    return null;
  }

  // DELETE synchrone — retourne true/false
  function apiDeleteSync(path) {
    _cacheInvalidatePrefix(path); // invalidate related caches
    try {
      var x = new XMLHttpRequest();
      x.open('DELETE', API_BASE + path, false);
      x.setRequestHeader('Authorization', 'Bearer ' + TOKEN);
      x.send();
      return x.status >= 200 && x.status < 300;
    } catch (e) {
      console.warn('[Scale Lab] Erreur DELETE ' + path + ' :', e);
    }
    return false;
  }

  // Invalidate cache entries whose path starts with the same base
  function _cacheInvalidatePrefix(path) {
    try {
      var base = '/' + path.split('/').filter(Boolean)[0]; // e.g. /comptes
      var keys = [];
      for (var i = 0; i < sessionStorage.length; i++) {
        var k = sessionStorage.key(i);
        if (k && k.indexOf(CACHE_PREFIX + base) === 0) keys.push(k);
      }
      // Mutations on /integrations also invalidate /settings (keys live there)
      if (base === '/integrations') {
        for (var j = 0; j < sessionStorage.length; j++) {
          var k2 = sessionStorage.key(j);
          if (k2 && k2.indexOf(CACHE_PREFIX + '/settings') === 0 && keys.indexOf(k2) === -1) keys.push(k2);
        }
      }
      keys.forEach(function (k) { sessionStorage.removeItem(k); });
    } catch (e) {}
  }

  // PUT synchrone — retourne l'objet ou null
  function apiPutSync(path, data) {
    try {
      var x = new XMLHttpRequest();
      x.open('PUT', API_BASE + path, false);
      x.setRequestHeader('Authorization', 'Bearer ' + TOKEN);
      x.setRequestHeader('Content-Type', 'application/json');
      x.send(JSON.stringify(data));
      if (x.status >= 200 && x.status < 300) {
        return JSON.parse(x.responseText);
      }
      console.warn('[Scale Lab] PUT ' + path + ' -> ' + x.status, x.responseText);
    } catch (e) {
      console.warn('[Scale Lab] Erreur PUT ' + path + ' :', e);
    }
    return null;
  }

  // Async fetch (pour les appels non-bloquants)
  function apiAsync(method, path, data) {
    var opts = {
      method: method,
      headers: { 'Authorization': 'Bearer ' + TOKEN, 'Content-Type': 'application/json' }
    };
    if (data) opts.body = JSON.stringify(data);
    return fetch(API_BASE + path, opts)
      .then(function (r) {
        if (r.status === 204 || r.headers.get('content-length') === '0') return { ok: true };
        return r.json();
      })
      .catch(function (e) { console.warn('[Scale Lab] Async ' + method + ' ' + path + ' :', e); return null; });
  }

  // Upload media file vers R2 via le gateway
  // Retourne { key, url, content_type, size } ou null
  function apiUpload(file, personaId) {
    var form = new FormData();
    form.append('file', file);
    if (personaId) form.append('persona_id', personaId);
    // URL base sans /api : le endpoint est /api/upload/media
    try {
      var xhr = new XMLHttpRequest();
      xhr.open('POST', API_BASE + '/upload/media', false);
      xhr.setRequestHeader('Authorization', 'Bearer ' + TOKEN);
      xhr.send(form);
      if (xhr.status >= 200 && xhr.status < 300) {
        return JSON.parse(xhr.responseText);
      }
      console.warn('[Scale Lab] Upload erreur ' + xhr.status + ' :', xhr.responseText);
    } catch (e) {
      console.warn('[Scale Lab] Upload erreur :', e);
    }
    return null;
  }

  // Upload async (non-bloquant, retourne une Promise)
  function apiUploadAsync(file, personaId) {
    var form = new FormData();
    form.append('file', file);
    if (personaId) form.append('persona_id', personaId);
    return fetch(API_BASE + '/upload/media', {
      method: 'POST',
      headers: { 'Authorization': 'Bearer ' + TOKEN },
      body: form
    })
      .then(function (r) { return r.json(); })
      .catch(function (e) { console.warn('[Scale Lab] Upload async erreur :', e); return null; });
  }

  // Helper : s'assurer qu'on a un array
  function safe(v) { return Array.isArray(v) ? v : []; }

  // ─── Transformations : API snake_case → SCALE_DATA camelCase ───────

  function xPersona(p) {
    return {
      id: p.id,
      prsId: p.prs_id || p.id,
      first: p.first_name,
      last: p.last_name,
      name: p.first_name + ' ' + p.last_name,
      color: p.color || '#8b7cf6',
      market: p.market || 'FR',
      city: p.city || '',
      age: p.age || 0,
      platforms: p.platforms || [],
      niches: p.niches || [],
      tg: p.telegram || null
    };
  }

  function xCompte(c) {
    return {
      id: c.id,
      handle: c.handle,
      persona: c.persona_id,
      persona_id: c.persona_id,
      plat: c.plateforme,
      plateforme: c.plateforme,
      workflow: c.workflow || 'Actif',
      status: c.status || 'idle',
      device: c.device_id || null,
      proxy: c.proxy_id || null,
      env: c.env || null,
      sessions: c.sessions || 0,
      follows: c.follows || 0,
      is_scraper: c.is_scraper || false,
      has_session: c.has_session || false,
      session_data: c.session_data || null,
      profile_pic: c.profile_pic || null,
      created: c.created_at
    };
  }

  function xDevice(d, proxiesMap) {
    var px = proxiesMap[d.proxy_id] || null;
    return {
      id: d.id,
      name: d.name,
      model: d.model || 'iPhone',
      ios: d.ios_version || '',
      rack: d.rack || '',
      status: d.status || 'online',
      market: d.market || 'FR',
      proxy: d.proxy_id || null,
      pxStatus: px ? px.status : 'ok',
      jb: d.jailbreak !== false,
      telemetry: d.telemetry || {},
      rules: { max: d.max_comptes || 6, personas: [], plats: ['ig', 'th', 'x'] }
    };
  }

  function xPreset(b) {
    var cfg = b.config || {};
    return {
      id: b.id,
      plat: b.plateforme,
      icon: cfg.icon || 'sliders',
      name: b.name,
      type: b.session_type || 'feed',
      weight: cfg.weight || 1,
      p: cfg.p || {},
      pauses: (cfg.pauses || []).map(function (x, i) {
        return { id: b.id + 'p' + i, label: x.label || x[0], min: x.min || x[1], max: x.max || x[2], prob: x.prob || x[3], scope: x.scope || 'both' };
      }),
      durations: (cfg.durations || []).map(function (x, i) {
        return { id: b.id + 'd' + i, min: x.min || x[0], max: x.max || x[1], weight: x.weight || x[2] };
      })
    };
  }

  function xScenario(s) {
    return {
      id: s.id,
      name: s.name,
      icon: s.icon || 'lightning',
      origin: s.origin || 'spont',
      couple: !!s.couple,
      plat: s.plateforme || null,
      slots: s.slots || [],
      steps: s.steps || [],
      loop: s.loop || false,
      active: s.active !== false,
      desc: s.description || ''
    };
  }

  function xSlot(s) {
    return {
      id: s.id,
      name: s.name,
      icon: s.icon || 'clock',
      days: s.days || [],
      ranges: s.ranges || []
    };
  }

  function xCollection(c) {
    return {
      id: c.id,
      name: c.name,
      type: c.collection_type || c.type || 'variable',
      collection_type: c.collection_type || c.type || 'variable',
      persona: c.persona_id || c.persona,
      plat: c.plateforme || c.plat || 'ig',
      plateforme: c.plateforme || c.plat || 'ig',
      market: c.market || null,
      ptype: c.post_type || c.ptype || 'reel',
      post_type: c.post_type || c.ptype || 'reel',
      platLabel: c.plat_label || '',
      captions: Array.isArray(c.captions) ? c.captions : [],
      media_ids: Array.isArray(c.media_ids) ? c.media_ids : [],
      media: Array.isArray(c.media_ids) ? c.media_ids : [],
      items: Array.isArray(c.items) ? c.items : [],
      audio: Array.isArray(c.audio) ? c.audio : [],
      media_mode: c.media_mode || 'seq',
      created: c.created_at,
      updated: c.updated_at
    };
  }

  function xCampaign(c) {
    return {
      id: c.id,
      name: c.name,
      icon: c.icon || 'flag',
      persona: c.persona_id || c.persona,
      plat: c.plateforme || c.plat || 'ig',
      market: c.market || null,
      post_type: c.post_type || null,
      collection_id: c.collection_id || null,
      accounts: Array.isArray(c.accounts) ? c.accounts : [],
      post_count: c.post_count || 0,
      status: c.status || 'active',
      scenarios: c.scenarios || [],
      waves: c.waves || [],
      planning: c.planning || {},
      created: c.created_at,
      updated: c.updated_at
    };
  }

  function xProxy(p) {
    var parts = (p.ip || '').split(':');
    return {
      id: p.id,
      pool: p.pool || '',
      type: p.type || '',
      iphone: p.iphone_id || null,
      ip: p.ip || '',
      host: parts.length >= 2 ? parts[0] + ':' + parts[1] : p.ip || '',
      user: parts[2] || '',
      pass: parts[3] || '',
      country: p.country || '',
      latency: p.latency_ms || 0,
      status: p.status || 'online',
      blacklists: p.blacklists || [],
      uptime: p.availability_7d != null ? p.availability_7d : 1,
      created: p.created_at
    };
  }

  function xTarget(t) {
    return {
      id: t.id,
      u: t.handle,
      name: t.handle,
      plat: t.plateforme,
      market: t.market || 'FR',
      niche: t.niche_id || null,
      status: t.status || 'ok',
      src: t.source || 'manual',
      added: t.created_at,
      checked: t.updated_at
    };
  }

  function xRun(r) {
    return {
      id: r.id,
      sc: r.scenario_id,
      accs: r.comptes || [],
      cur: r.current_step || 0,
      status: r.status || 'pending',
      blocked: r.blocked_accounts || [],
      journal: r.journal || [],
      startAt: r.started_at || null,
      endAt: r.finished_at || null,
      created: r.created_at
    };
  }

  // Normaliser les niveaux backend → frontend :
  // critical → error, warning → warn (le frontend n'a que success/info/warn/error)
  var _lvlMap = { critical: 'error', warning: 'warn', debug: 'info' };
  function _normLvl(l) { return _lvlMap[l] || l || 'info'; }

  function xEvent(e) {
    var lvl = _normLvl(e.level);
    return {
      id: e.id,
      t: new Date(e.timestamp).getTime(),
      mod: e.module,
      type: e.event_type,
      lvl: lvl,
      target: e.target || '',
      cause: e.cause || '',
      code: e.code || '',
      msg: e.message,
      meta: e.meta || null,
      key: lvl === 'error' || lvl === 'warn' ? e.module + '|' + e.event_type + '|' + (e.target || '') : null
    };
  }

  function xIncident(inc) {
    return {
      key: inc.key || (inc.module + '|' + inc.event_type + '|' + (inc.target || '')),
      id: inc.id,
      mod: inc.module,
      type: inc.event_type,
      lvl: inc.level || 'error',
      title: inc.title || inc.event_type,
      target: inc.target || '',
      count: inc.event_count || 0,
      first: inc.first_seen ? new Date(inc.first_seen).getTime() : 0,
      last: inc.last_seen ? new Date(inc.last_seen).getTime() : 0,
      status: inc.status || 'open',
      solutions: inc.solutions || [],
      causes: inc.causes || {},
      events: inc.related_events || [],
      meta: inc.meta || null
    };
  }

  function xAlertRule(r) {
    return {
      id: r.id,
      mod: r.module,
      type: r.event_type,
      on: r.tg_enabled !== false,
      th: r.threshold_errors || 3,
      thActions: r.threshold_actions || 10,
      created: r.created_at
    };
  }

  function xMedia(m) {
    return {
      id: m.id,
      persona: m.persona_id || null,
      type: m.media_type || 'image',
      plat: m.plateforme || 'ig',
      plateforme: m.plateforme || 'ig',
      contentType: m.content_type || null,
      content_type: m.content_type || null,
      url: m.url || '',
      thumb: m.thumbnail_url || '',
      dur: m.duration || 0,
      tags: m.tags || [],
      folder: m.folder || '',
      used: m.used || false,
      added: m.created_at
    };
  }

  function xTemplate(t) {
    return {
      id: t.id,
      name: t.name,
      persona: t.persona_id || null,
      plat: t.plateforme || 'ig',
      type: t.template_type || 'post',
      layers: t.layers || [],
      variables: t.variables || {},
      collection: t.collection_id || null,
      media: t.media_ids || [],
      caption: t.caption || '',
      fc: t.first_comment || '',
      sound: t.sound || null,
      ready: t.ready || false,
      created: t.created_at,
      updated: t.updated_at
    };
  }

  function xPublication(p) {
    var pub = {
      id: p.id,
      acc: p.compte_id,
      camp: p.campagne_id || null,
      media: p.media_id || null,
      mediaUrls: p.media_urls || [],
      postType: p.post_type || 'post',
      caption: p.caption || '',
      firstComment: p.first_comment || '',
      date: p.scheduled_at || null,
      status: p.status || 'planned',
      stickers: p.stickers || null,
      postId: p.platform_post_id || null,
      created: p.created_at,
      updated: p.updated_at
    };
    return pub;
  }

  /** Get latest media_stats for a publication by its platform_post_id */
  function pubStats(pub) {
    if (!pub || !pub.postId) return null;
    var ms = mediaStats.filter(function(m) { return m.mediaPk === String(pub.postId); });
    if (!ms.length) return null;
    // Return the most recent snapshot
    ms.sort(function(a, b) { return a.date > b.date ? -1 : 1; });
    return ms[0];
  }

  function xStoryTemplate(t) {
    return {
      id: t.id,
      persona: t.persona_id || null,
      name: t.name || 'Sans titre',
      type: t.story_type || 'lifestyle',
      username: t.username || '',
      color: t.color || '#1b1f33',
      media: t.media_ids || [],
      bgIdx: t.bg_idx != null ? t.bg_idx : -1,
      els: t.elements || [],
      moments: t.moments || [],
      isLiked: t.is_liked || false,
      updated: 0,
      created: t.created_at,
      updatedAt: t.updated_at
    };
  }

  function xStoryCollection(c) {
    return {
      id: c.id,
      persona: c.persona_id || null,
      name: c.name || '',
      kind: c.kind || 'story',
      market: c.market || null,
      type: c.story_type || null,
      tpls: c.template_ids || [],
      byP: c.by_persona || {},
      hlName: c.highlight_name || null,
      hlIcon: c.highlight_icon || null,
      schedule: c.schedule || {},
      created: c.created_at,
      updated: c.updated_at
    };
  }

  function xStoryType(t) {
    return {
      id: t.id,
      slug: t.slug,
      label: t.label,
      color: t.color || '#4ade80',
      icon: t.icon || 'sparkle',
      personas: t.personas || [],
      position: t.position || 0
    };
  }

  function xTrackedLink(l) {
    return {
      id: l.id,
      dom: l.domain_id || null,
      slug: l.slug || '',
      type: l.link_type || 'direct',
      dest: l.destination || '',
      plat: l.plateforme || '',
      persona: l.persona_id || null,
      acc: l.compte_id || null,
      lp: l.landing_page_id || null,
      active: l.active !== false,
      group: l.group_name || null,
      created: l.created_at,
      updated: l.updated_at
    };
  }

  function xDomain(d) {
    return {
      id: d.id,
      host: d.host,
      max: d.max_active_links || 500,
      alertAt: d.alert_threshold || 450,
      dns_status: d.dns_status || null,
      dns_error: d.dns_error || '',
      created: d.created_at,
      updated: d.updated_at
    };
  }

  function xClickEvent(c) {
    return {
      id: c.id,
      link: c.link_id,
      at: c.clicked_at,
      country: c.country || '',
      city: c.city || '',
      device: c.device || '',
      browser: c.browser || '',
      referrer: c.referrer || ''
    };
  }

  function xFan(f) {
    return {
      id: f.id,
      cr: f.creator_id,
      pseudo: f.pseudo,
      plat: f.platform_origin || '',
      acc: f.compte_id || null,
      joined: f.joined_at,
      spent: f.total_spent || 0,
      lastActive: f.last_activity || null,
      note: f.notes || '',
      created: f.created_at
    };
  }

  function xTransaction(t) {
    var d = t.timestamp ? new Date(t.timestamp) : new Date();
    return {
      id: t.id,
      fan: t.fan_id,
      cr: t.creator_id,
      type: t.transaction_type || 'tip',
      amount: t.amount || 0,
      script: t.script_id || null,
      acc: t.compte_id || null,
      d: d.toISOString().slice(0, 10),
      h: d.getHours(),
      at: t.timestamp,
      created: t.created_at
    };
  }

  function xScript(s) {
    return {
      id: s.id,
      group: s.script_group_id || null,
      folder: s.folder || '',
      active: s.active !== false,
      priority: s.priority || false,
      steps: s.steps || [],
      stats: s.stats || {},
      created: s.created_at,
      updated: s.updated_at
    };
  }

  function xVeilleSource(s) {
    return {
      id: s.id,
      u: s.handle,
      name: s.full_name || s.handle,
      plat: s.plateforme,
      niche: s.niche_id || null,
      active: s.active !== false,
      userPk: s.user_pk || null,
      fullName: s.full_name || '',
      pic: s.profile_pic_url || '',
      followers: s.follower_count || 0,
      following: s.following_count || 0,
      verified: s.is_verified || false,
      bio: s.biography || '',
      market: s.market || null,
      qualificationStatus: s.qualification_status || 'pending',
      isModel: s.is_model,
      nicheLabels: s.niche_labels || [],
      rejectReason: s.reject_reason || '',
      lastChecked: s.last_checked || null,
      created: s.created_at,
      updated: s.updated_at
    };
  }

  function xInspiration(i) {
    return {
      id: i.id,
      source: i.source_id,
      url: i.url || '',
      mediaType: i.media_type || 'image',
      caption: i.caption || '',
      mediaPk: i.media_pk || null,
      shortcode: i.shortcode || null,
      views: i.views || 0,
      likes: i.likes || 0,
      comments: i.comments || 0,
      shares: i.shares || 0,
      engagement: i.engagement || 0,
      thumbnailUrl: i.thumbnail_url || '',
      videoUrl: i.video_url || '',
      carouselUrls: i.carousel_urls || null,
      takenAt: i.taken_at || 0,
      audioClusterId: i.audio_cluster_id || null,
      audioTitle: i.audio_title || null,
      audioArtist: i.audio_artist || null,
      isOriginalAudio: i.is_original_audio || false,
      status: i.status || 'new',
      savedAt: i.saved_at || null,
      created: i.created_at
    };
  }

  function xFavorite(f) {
    return {
      id: f.id,
      inspiration: f.inspiration_id,
      album: f.album_id || null,
      notes: f.notes || '',
      meta: f.meta || {},
      created: f.created_at
    };
  }

  function xFusion(f) {
    return {
      id: f.id,
      name: f.name,
      sources: f.sources || [],
      items: (f.sources || []).map(function(s) { return s.post; }).filter(function(v, i, a) { return a.indexOf(v) === i; }),
      idea: f.idea || null,
      status: f.status || 'draft',
      created: f.created_at,
      updated: f.updated_at
    };
  }

  function xSnipe(s) {
    return {
      id: s.id,
      inspiration: s.inspiration_id,
      pool: s.pool_id || null,
      persona: s.target_persona_id || null,
      score: s.score || null,
      avgLikes: s.avg_likes || null,
      repliesRatio: s.replies_ratio || null,
      priority: s.priority || 'medium',
      status: s.status || 'pending',
      due: s.due_date || null,
      created: s.created_at,
      updated: s.updated_at
    };
  }

  function xAlbum(a) {
    return {
      id: a.id,
      name: a.name,
      desc: a.description || '',
      persona: a.persona_id || null,
      items: (a.items || []).map(function(it) {
        return { id: it.id, kind: it.kind, ref: it.ref, sent: it.sent || false };
      }),
      created: a.created_at,
      updated: a.updated_at
    };
  }

  function xDailyStat(s) {
    return {
      id: s.id,
      acc: s.compte_id,
      date: s.date,
      followers: s.followers || 0,
      gained: s.gained || 0,
      lost: s.lost || 0,
      reach: s.reach || 0,
      impressions: s.impressions || 0,
      engagements: s.engagements || 0,
      profileVisits: s.profile_visits || 0,
      bioClicks: s.bio_clicks || 0,
      storyViews: s.story_views || 0,
      postsPublished: s.posts_published || 0,
      storiesPublished: s.stories_published || 0,
      availability: s.availability != null ? s.availability : 1,
      netGain: s.net_gain,
      engRate: s.engagement_rate,
      avgImpr: s.avg_impressions_per_post,
      convRate: s.conversion_rate
    };
  }

  function xMediaStat(s) {
    return {
      id: s.id,
      acc: s.compte_id,
      mediaPk: s.media_pk,
      date: s.date,
      views: s.views || 0,
      likes: s.likes || 0,
      comments: s.comments || 0,
      saves: s.saves || 0,
      reshares: s.reshares || 0,
      reach: s.reach || 0,
      impressions: s.impressions || 0,
      profileVisits: s.profile_visits || 0,
      follows: s.follows || 0,
      shares: s.shares || 0,
    };
  }

  function xWorkspace(w) {
    return {
      name: w.name || 'Scale Lab',
      currency: w.currency || 'EUR',
      timezone: w.timezone || 'Europe/Paris',
      oc: w.oc || { connected: false },
      gms: w.gms || { connected: false },
      tg: w.tg || { connected: false },
      scrapigo: w.scrapigo || { connected: false },
      envProviders: w.env_providers || {},
      notifications: w.notifications || {},
      updated: w.updated_at
    };
  }

  // ─── behaviorParams (config statique) ─────────────────────────────
  var behaviorParams = {
    labels: {
      like: ['Like', 'Probabilite de liker un post vu'],
      comments: ['Lire les commentaires', "Probabilite d'ouvrir les commentaires d'un post"],
      follow: ['Follow', 'Probabilite de suivre un profil visite'],
      cursor: ['Lecture au curseur', 'Probabilite que le curseur suive le texte ligne par ligne'],
      target: ['Visiter une target', "Quand un post vient d'une target non suivie, probabilite d'ouvrir son profil"],
      lambda: ['Visiter un compte lambda', 'Probabilite de visiter un profil hors cibles'],
      scrollback: ['Scroll-back', "Probabilite de remonter d'un post pour le relire"],
      openPost: ['Ouvrir un post', "Probabilite d'ouvrir un post en vue detaillee"],
      likeComment: ['Liker un commentaire', "Dans un post ouvert, probabilite de liker un commentaire"],
      commentAuthor: ['Profil auteur commentaire', "Apres avoir like un commentaire, probabilite de visiter le profil de l'auteur"],
      story: ['Regarder les stories', "Probabilite d'ouvrir les stories en haut du feed"],
      save: ['Enregistrer un post', "Probabilite d'enregistrer un post vu"],
      target_like: ['Like (target)', "Probabilite de liker un post d'une target"],
      target_comments: ['Lire commentaires (target)', "Probabilite d'ouvrir les commentaires d'un post target"],
      target_follow: ['Follow (target)', "Probabilite de suivre une target apres visite profil"],
      target_save: ['Enregistrer (target)', "Probabilite d'enregistrer un post target"],
      target_visit: ['Ouvrir le profil (target)', "Probabilite de visiter le profil d'une target depuis le feed"],
      target_comment_write: ['Commenter (target)', "Probabilite d'ecrire un commentaire sur un post target"]
    },
    lot1: ['like', 'comments', 'follow'],
    lot2: {
      x: ['cursor', 'target', 'lambda', 'scrollback', 'openPost', 'likeComment', 'commentAuthor'],
      ig: ['target', 'lambda', 'scrollback', 'likeComment', 'commentAuthor', 'story', 'save'],
      th: ['target', 'lambda', 'scrollback', 'openPost', 'likeComment', 'commentAuthor']
    },
    lot3: ['target_like', 'target_comments', 'target_follow', 'target_save', 'target_visit', 'target_comment_write'],
    types: {
      x: [['feed', 'Feed Home'], ['hybrid', 'Hybrid'], ['profile', 'Profil']],
      ig: [['feed', 'Feed'], ['reels', 'Reels'], ['profile', 'Profil']],
      th: [['feed', 'Feed'], ['hybrid', 'Hybrid'], ['profile', 'Profil']]
    }
  };

  // ─── Donnees : core (chargees au demarrage) ───────────────────────
  var personas    = [];
  var accounts    = [];
  var devices     = [];
  var behaviors   = [];
  var slots       = [];
  var scenarios   = [];
  var campaigns   = [];
  var collections = [];
  var proxies     = [];
  var likedSounds = [];
  var licenses    = [];
  var ocAccounts  = [];
  var alloc       = { on: true, mode: 'fill', at: 80 };
  var drawMode    = { x: 'weighted', ig: 'uniform', th: 'uniform' };

  // ─── Donnees : module-specific (chargees via loadModule) ──────────
  var targets       = [];
  var runs          = [];
  var logEvents     = [];
  var logIncidents  = [];
  var alertRules    = [];
  var medias        = [];
  var templates     = [];
  var publications  = [];
  var trackedLinks  = [];
  var domains       = [];
  var fans          = [];
  var transactions  = [];
  var crmScripts    = [];
  var veilleSources = [];
  var inspirations  = [];
  var vFavorites    = [];
  var vFusions      = [];
  var snipes        = [];
  var veilleAlbums  = [];
  var dailyStats    = [];
  var mediaStats    = [];
  var storyTemplates = [];
  var storyCollections = [];
  var storyTypes = [];

  // ─── Fonctions de recherche ────────────────────────────────────────
  var PLN = { ig: 'Instagram', th: 'Threads', x: 'X' };

  function pickDevice(market, persona, plat, extra) {
    extra = extra || {};
    var skipped = [], el = [];
    devices.filter(function (d) { return d.market === market; }).forEach(function (d) {
      var n = accounts.filter(function (a) { return a.device === d.id; }).length + (extra[d.id] || 0);
      var R = d.rules; var why = null;
      if (d.status !== 'online') why = 'indisponible';
      else if (d.jb === false) why = 'jailbreak perdu';
      else if (!d.proxy) why = 'sans proxy';
      else if (d.pxStatus === 'down') why = 'proxy hors ligne';
      else if (R.plats.indexOf(plat) < 0) why = (PLN[plat] || plat) + ' non autorise';
      else if (R.personas.length && R.personas.indexOf(persona) < 0) why = 'persona non autorisee';
      else if (n >= R.max) why = 'plein · ' + n + '/' + R.max;
      if (why) skipped.push({ name: d.name, reason: why });
      else el.push({ d: d, n: n, ratio: n / R.max });
    });
    if (!alloc.on) return { device: null, off: true, why: 'Attribution automatique desactivee', skipped: skipped };
    if (!el.length) return { device: null, why: 'Aucun iPhone ' + market + ' ne peut recevoir ce compte', skipped: skipped };
    var ch, why;
    if (alloc.mode === 'fill') {
      var under = el.filter(function (e) { return e.ratio * 100 < alloc.at; });
      if (under.length) {
        ch = under.sort(function (a, b) { return b.ratio - a.ratio || a.d.id.localeCompare(b.d.id); })[0];
        why = ch.n ? 'remplissage en cours, sous le seuil de ' + alloc.at + ' %' : 'iPhone vide, le prochain a remplir';
      } else {
        ch = el.slice().sort(function (a, b) { return a.ratio - b.ratio; })[0];
        why = 'tous les iPhone possibles ont passe ' + alloc.at + ' %, le moins rempli';
      }
    } else {
      ch = el.sort(function (a, b) { return a.ratio - b.ratio; })[0];
      why = 'le moins rempli des iPhone possibles';
    }
    return { device: ch.d, n: ch.n, max: ch.d.rules.max, why: why, skipped: skipped };
  }

  // ─── Etat des integrations (backend reel) ──────────────────────────
  var _apiState = { oc: 'none', gms: 'none' };
  var _apiSync = {};  // timestamps de derniere synchro

  // Mise a jour de l'etat depuis les donnees workspace
  function apiUpdateFromWorkspace(ws) {
    if (!ws) return;
    if (ws.oc) {
      _apiState.oc = ws.oc.connected ? 'ok' : (ws.oc.key_tail ? 'auth' : 'none');
      if (ws.oc.last_sync) _apiSync.oc = new Date(ws.oc.last_sync).getTime();
    }
    if (ws.gms) {
      _apiState.gms = ws.gms.connected ? 'ok' : (ws.gms.key_tail ? 'auth' : 'none');
      if (ws.gms.last_sync) _apiSync.gms = new Date(ws.gms.last_sync).getTime();
    }
  }

  var api = {
    NAMES: { oc: 'OnlyChat', gms: 'GetMySocial' },
    get: function (svc) { return _apiState[svc] || 'none'; },
    set: function (svc, v) {
      _apiState[svc] = v;
      window.dispatchEvent(new Event('scale-api'));
    },
    lastSync: function (svc) { return _apiSync[svc] || 0; },
    stale: function (svc) { var s = api.get(svc); return s === 'down' || s === 'auth' || s === 'rate'; },
    since: function (svc) {
      var ts = api.lastSync(svc);
      if (!ts) return 'jamais';
      var m = Math.round((Date.now() - ts) / 6e4);
      return m < 1 ? 'a l\'instant' : m < 60 ? m + ' min' : Math.floor(m / 60) + ' h' + (m % 60 ? ' ' + String(m % 60).padStart(2, '0') : '');
    },
    retry: function (svc) {
      api.set(svc, 'sync');
      apiAsync('POST', '/integrations/' + svc + '/test', {}).then(function (r) {
        if (r && r.ok) { api.set(svc, 'ok'); _apiSync[svc] = Date.now(); }
        else api.set(svc, 'down');
      });
    },
    // Test a key (async, returns promise)
    testKey: function (svc, key) {
      return apiAsync('POST', '/integrations/' + svc + '/test', { api_key: key || null });
    },
    // Save a key (async, returns promise)
    saveKey: function (svc, key) {
      return apiAsync('PUT', '/integrations/' + svc + '/key', { api_key: key });
    },
    // Remove a key (async)
    removeKey: function (svc) {
      return apiAsync('DELETE', '/integrations/' + svc + '/key', null);
    },
    // Get live status (async)
    getStatus: function (svc) {
      return apiAsync('GET', '/integrations/' + svc + '/status');
    },
    // GMS data proxies
    gmsLinks: function (limit, cursor) {
      var q = '?limit=' + (limit || 25);
      if (cursor) q += '&cursor=' + encodeURIComponent(cursor);
      return apiAsync('GET', '/integrations/gms/links' + q);
    },
    gmsAnalytics: function (timeframe) {
      return apiAsync('GET', '/integrations/gms/analytics/overview?timeframe=' + (timeframe || 'today'));
    },
    // OC data proxies
    ocCreators: function () {
      return apiAsync('GET', '/integrations/oc/creators');
    },
    ocCreatorStats: function (creatorId) {
      return apiAsync('GET', '/integrations/oc/creators/' + encodeURIComponent(creatorId) + '/stats');
    },
    ocCreatorScripts: function (creatorId) {
      return apiAsync('GET', '/integrations/oc/creators/' + encodeURIComponent(creatorId) + '/scripts');
    },
    ocCreatorFans: function (creatorId, limit) {
      var q = limit ? '?limit=' + limit : '';
      return apiAsync('GET', '/integrations/oc/creators/' + encodeURIComponent(creatorId) + '/fans' + q);
    },
    // GMS extended data proxies
    gmsTimeSeries: function (timeframe, interval, metric, linkId) {
      var q = '?timeframe=' + (timeframe || '7') + '&interval=' + (interval || 'day') + '&metric=' + (metric || 'pageviews');
      if (linkId) q += '&link_id=' + encodeURIComponent(linkId);
      return apiAsync('GET', '/integrations/gms/analytics/time-series' + q);
    },
    gmsLinkDetail: function (linkId) {
      return apiAsync('GET', '/integrations/gms/links/' + encodeURIComponent(linkId));
    },
    gmsGroups: function () {
      return apiAsync('GET', '/integrations/gms/groups');
    },
    subscribe: function (fn) {
      window.addEventListener('scale-api', fn);
      return function () { window.removeEventListener('scale-api', fn); };
    },
    banners: function (svcs, compact) {
      return svcs.map(function (svc) {
        var s = api.get(svc), N = api.NAMES[svc], ts = api.lastSync(svc), ago = api.since(svc);
        var t = ts ? new Date(ts) : new Date();
        var hh = String(t.getHours()).padStart(2, '0') + ':' + String(t.getMinutes()).padStart(2, '0');
        if (s === 'ok' || s === 'none') return null;
        var B = {
          sync: ['ph ph-arrows-clockwise', 'Synchronisation ' + N + ' en cours', 'Les donnees se mettent a jour. Elles restent consultables pendant la synchro.', ['#8db4fd', 'rgba(141,180,253,.3)', 'rgba(141,180,253,.06)'], false, false],
          down: ['ph ph-cloud-slash', N + ' ne repond pas', "Donnees de la derniere synchro reussie, a " + hh + " (il y a " + ago + "). Les modifications vers " + N + " sont en attente.", ['#f5c77e', 'rgba(245,199,126,.32)', 'rgba(245,199,126,.06)'], true, true],
          auth: ['ph ph-key', 'Cle API ' + N + ' refusee', "La cle a expire ou a ete revoquee. Donnees figees a " + hh + " (il y a " + ago + ") tant qu'une nouvelle cle n'est pas enregistree.", ['#fda4af', 'rgba(244,114,140,.35)', 'rgba(244,114,140,.07)'], false, true],
          rate: ['ph ph-hourglass-medium', 'Limite de requetes ' + N + ' atteinte', "Nouvel essai automatique dans 4 min. Donnees de " + hh + " (il y a " + ago + ").", ['#f5c77e', 'rgba(245,199,126,.32)', 'rgba(245,199,126,.06)'], true, false]
        }[s];
        if (!B) return null;
        return {
          svc: svc, state: s, icon: B[0], title: B[1], text: compact ? '' : B[2], hasText: !compact,
          canRetry: B[4], retry: function () { api.retry(svc); }, retryLabel: 'Reessayer',
          settings: B[5], settingsHref: 'Module%20Parametres%20v1.dc.html',
          settingsLabel: s === 'auth' ? 'Mettre a jour la cle' : 'Parametres', spin: s === 'sync',
          iconStyle: { fontSize: compact ? 15 : 18, flex: 'none', color: B[3][0] },
          titleStyle: { fontSize: compact ? 12 : 13, fontWeight: 600, color: B[3][0] },
          btnStyle: { display: 'flex', alignItems: 'center', gap: 6, height: 30, padding: '0 11px', borderRadius: 9, fontSize: 12, fontWeight: 600, color: B[3][0], border: '1px solid ' + B[3][1], cursor: 'pointer', whiteSpace: 'nowrap', textDecoration: 'none' },
          box: { display: 'flex', alignItems: compact ? 'center' : 'flex-start', gap: 12, padding: compact ? '8px 12px' : '12px 14px', borderRadius: 12, border: '1px solid ' + B[3][1], background: B[3][2] }
        };
      }).filter(Boolean);
    },
    dim: function (svcs) {
      var st = svcs.some(function (s) { return api.stale(s); });
      return st ? { opacity: .6, filter: 'saturate(.55)', transition: 'opacity .2s' } : { transition: 'opacity .2s' };
    }
  };

  // ─── Fournisseurs d'environnement (localStorage) ──────────────────
  var ENV_KEY = 'scale.envProviders';
  var envs = {
    PROVIDERS: [
      ['gologin', 'GoLogin', 'Navigateur web anti-detection', 'ph ph-globe'],
      ['geelark', 'GeeLark', 'Telephone Android dans le cloud', 'ph ph-device-mobile-camera']
    ],
    all: function () {
      var d = null;
      try { d = JSON.parse(localStorage.getItem(ENV_KEY) || 'null'); } catch (e) {}
      if (!d) d = {};
      return d;
    },
    get: function (k) { return envs.all()[k] || null; },
    set: function (k, v) {
      var d = envs.all();
      if (v) d[k] = v; else delete d[k];
      try { localStorage.setItem(ENV_KEY, JSON.stringify(d)); } catch (e) {}
      window.dispatchEvent(new Event('scale-api'));
    },
    connected: function () {
      var d = envs.all();
      return envs.PROVIDERS.filter(function (p) { return d[p[0]]; }).map(function (p) { return p[1]; });
    },
    ready: function () { return devices.length > 0 || envs.connected().length > 0; }
  };

  // ─── Export synchrone : SCALE_DATA existe des le chargement ────────
  var D = {
    // Core arrays (chargees au demarrage)
    personas: personas,
    accounts: accounts,
    devices: devices,
    behaviors: behaviors,
    behaviorParams: behaviorParams,
    drawMode: drawMode,
    alloc: alloc,
    slots: slots,
    scenarios: scenarios,
    campaigns: campaigns,
    collections: collections,
    proxies: proxies,
    likedSounds: likedSounds,
    licenses: licenses,
    ocAccounts: ocAccounts,
    api: api,
    envs: envs,

    // Module-specific arrays (chargees via loadModule)
    targets: targets,
    runs: runs,
    logEvents: logEvents,
    logIncidents: logIncidents,
    alertRules: alertRules,
    medias: medias,
    templates: templates,
    publications: publications,
    trackedLinks: trackedLinks,
    domains: domains,
    fans: fans,
    transactions: transactions,
    crmScripts: crmScripts,
    veilleSources: veilleSources,
    inspirations: inspirations,
    vFavorites: vFavorites,
    vFusions: vFusions,
    snipes: snipes,
    veilleAlbums: veilleAlbums,
    dailyStats: dailyStats,
    mediaStats: mediaStats,
    storyTemplates: storyTemplates,
    storyCollections: storyCollections,
    storyTypes: storyTypes,

    // Overview/stats objects (populated via loadModule)
    logStats: null,
    statsOverview: null,
    crmOverview: null,
    postingOverview: null,
    dashboardStats: null,
    workspace: null,

    // Flags
    _live: true,
    _loaded: false,
    _error: null,

    // ── Core lookups ──
    persona: function (id) { return personas.find(function (p) { return p.id === id || p.prsId === id; }) || null; },
    account: function (handle) { return accounts.find(function (x) { return x.handle === handle; }) || null; },
    accountById: function (id) { return accounts.find(function (a) { return a.id === id; }) || null; },
    accountsOf: function (pid) { return accounts.filter(function (a) { return a.persona === pid; }); },
    accountPlat: function (handle) { var a = D.account(handle); return a ? a.plat : null; },
    device: function (id) { return devices.find(function (d) { return d.id === id; }) || null; },
    proxy: function (id) { return proxies.find(function (p) { return p.id === id; }) || null; },
    target: function (id) { return targets.find(function (t) { return t.id === id; }) || null; },
    fan: function (id) { return fans.find(function (f) { return f.id === id; }) || null; },
    scenario: function (id) { return scenarios.find(function (s) { return s.id === id; }) || null; },
    collection: function (id) { return collections.find(function (c) { return c.id === id; }) || null; },
    campaign: function (id) { return campaigns.find(function (c) { return c.id === id; }) || null; },
    pickDevice: pickDevice,

    // ── Auth ──
    logout: function () {
      try { localStorage.removeItem('sl_api_token'); } catch (e) {}
      location.reload();
    },

    // ── API helpers (write) ──
    apiPost: apiPostSync,
    apiPatch: apiPatchSync,
    apiPut: apiPutSync,
    apiDelete: apiDeleteSync,
    apiFetch: apiFetchSync,
    apiAsync: apiAsync,
    apiUpload: apiUpload,
    apiUploadAsync: apiUploadAsync,

    // ── Transforms (exposes pour les modules) ──
    x: {
      persona: xPersona, compte: xCompte, device: xDevice, preset: xPreset,
      scenario: xScenario, slot: xSlot, collection: xCollection, campaign: xCampaign,
      proxy: xProxy, target: xTarget, run: xRun, event: xEvent,
      incident: xIncident, alertRule: xAlertRule, media: xMedia,
      template: xTemplate, publication: xPublication, pubStats: pubStats,
      trackedLink: xTrackedLink, domain: xDomain, clickEvent: xClickEvent,
      fan: xFan, transaction: xTransaction, script: xScript,
      veilleSource: xVeilleSource, inspiration: xInspiration,
      favorite: xFavorite, fusion: xFusion, snipe: xSnipe, album: xAlbum,
      dailyStat: xDailyStat, mediaStat: xMediaStat, workspace: xWorkspace
    },

    // ── Module loader (lazy) ──
    loadModule: loadModule,
    refreshModule: function (name) { _moduleLoaded[name] = false; loadModule(name); },
    isModuleLoaded: function (name) { return !!_moduleLoaded[name]; },

  };

  window.SCALE_DATA = D;

  // ─── Chargement ────────────────────────────────────────────────────
  function populate(arr, items) {
    arr.length = 0;
    items.forEach(function (x) { arr.push(x); });
  }

  function computeDeviceRules() {
    devices.forEach(function (d) {
      var ps = [];
      accounts.forEach(function (a) {
        if (a.device === d.id && ps.indexOf(a.persona) < 0) ps.push(a.persona);
      });
      d.rules.personas = ps;
    });
  }

  // ── Chargement core (synchrone au demarrage) ──
  function loadData() {
    try {
      var rawPersonas    = apiFetchSync('/personas');
      var rawComptes     = apiFetchSync('/comptes');
      var rawIphones     = apiFetchSync('/iphones');
      var rawPresets     = apiFetchSync('/presets');
      var rawScenarios   = apiFetchSync('/scenarios');
      var rawPlages      = apiFetchSync('/scenarios/plages');
      var rawCollections = apiFetchSync('/posting/collections');
      var rawCampagnes   = apiFetchSync('/posting/campagnes');
      var rawProxies     = apiFetchSync('/proxies');

      // Map proxy par ID pour lookup rapide dans xDevice
      var proxiesMap = {};
      safe(rawProxies).forEach(function (p) { proxiesMap[p.id] = p; });

      // Transformer et peupler les core arrays
      populate(personas,    safe(rawPersonas).map(xPersona));
      populate(accounts,    safe(rawComptes).map(xCompte));
      populate(devices,     safe(rawIphones).map(function (d) { return xDevice(d, proxiesMap); }));
      populate(behaviors,   safe(rawPresets).map(xPreset));
      populate(scenarios,   safe(rawScenarios).map(xScenario));
      populate(slots,       safe(rawPlages).map(xSlot));
      populate(collections, safe(rawCollections).map(xCollection));
      populate(campaigns,   safe(rawCampagnes).map(xCampaign));
      populate(proxies,     safe(rawProxies).map(xProxy));

      // Liked sounds
      var rawLikedSounds = apiFetchSync('/posting/sounds/liked');
      populate(likedSounds, safe(rawLikedSounds).map(function (t) {
        return {
          id: t.id, title: t.title, artist: t.artist || '',
          rank: null, score: t.ofm_score || 0, uses: t.use_count || 0,
          dur: t.duration_ms ? Math.floor(t.duration_ms / 60000) + ':' + String(Math.floor((t.duration_ms % 60000) / 1000)).padStart(2, '0') : '0:30',
          cover: t.cover_url || '', preview: t.preview_url || '', added: 0,
          source: 'liked', liked: true
        };
      }));

      // Load media stats (used by Comptes, Posting, Stats modules)
      populate(mediaStats, safe(apiFetchSync('/stats/media')).map(xMediaStat));

      // Calculer les regles d'attribution iPhone ↔ comptes
      computeDeviceRules();

      D._loaded = true;
      D._error = null;

      console.log('[Scale Lab] Core charge :', personas.length, 'personas,', accounts.length, 'comptes,', devices.length, 'iPhones,', proxies.length, 'proxies');

    } catch (err) {
      console.error('[Scale Lab] Erreur de chargement API :', err);
      D._error = err;
      D._loaded = true;
    }
  }

  // ── Chargement module-specific (lazy, synchrone a la premiere demande) ──
  var _moduleLoaded = {};

  function loadModule(name) {
    if (_moduleLoaded[name]) return;
    _moduleLoaded[name] = true;

    try {
      switch (name) {

        case 'targets':
          populate(targets, safe(apiFetchSync('/targets')).map(xTarget));
          console.log('[Scale Lab] Module targets :', targets.length, 'targets');
          break;

        case 'scenarios':
          populate(runs, safe(apiFetchSync('/scenarios/runs/list')).map(xRun));
          console.log('[Scale Lab] Module scenarios :', runs.length, 'runs');
          break;

        case 'logs':
          populate(logEvents,    safe(apiFetchSync('/logs/events')).map(xEvent));
          populate(logIncidents, safe(apiFetchSync('/logs/incidents')).map(xIncident));
          populate(alertRules,   safe(apiFetchSync('/logs/rules')).map(xAlertRule));
          D.logStats = apiFetchSync('/logs/stats');
          if (!D.logStats || Array.isArray(D.logStats)) D.logStats = { total_events: 0, errors_24h: 0, open_incidents: 0, modules: {} };
          console.log('[Scale Lab] Module logs :', logEvents.length, 'events,', logIncidents.length, 'incidents');
          // Connecter le WebSocket pour les logs live
          connectLiveWs();
          break;

        case 'stats':
          populate(dailyStats, safe(apiFetchSync('/stats')).map(xDailyStat));
          populate(mediaStats, safe(apiFetchSync('/stats/media')).map(xMediaStat));
          D.statsOverview = apiFetchSync('/stats/overview');
          if (!D.statsOverview || Array.isArray(D.statsOverview)) D.statsOverview = { total_followers: 0, avg_engagement_rate: 0, total_reach_30d: 0, best_day: null };
          console.log('[Scale Lab] Module stats :', dailyStats.length, 'daily stats,', mediaStats.length, 'media stats');
          break;

        case 'veille':
          // Sources are lightweight — load ALL sync (needed for inspiration display)
          populate(veilleSources, safe(apiFetchSync('/veille/sources?limit=500&offset=0')).map(xVeilleSource));
          if (veilleSources.length >= 500) {
            // Load remaining sources sync (still fast, they're small)
            var _srcOff = 500;
            while (true) {
              var _more = safe(apiFetchSync('/veille/sources?limit=500&offset=' + _srcOff)).map(xVeilleSource);
              _more.forEach(function(x) { veilleSources.push(x); });
              if (_more.length < 500) break;
              _srcOff += 500;
            }
          }
          // Inspirations: load first page sync, rest in background
          populate(inspirations,  safe(apiFetchSync('/veille/inspirations?limit=100&offset=0')).map(xInspiration));
          populate(vFavorites,    safe(apiFetchSync('/veille/favorites')).map(xFavorite));
          populate(vFusions,     safe(apiFetchSync('/veille/fusions')).map(xFusion));
          populate(snipes,        safe(apiFetchSync('/veille/snipes')).map(xSnipe));
          populate(veilleAlbums,  safe(apiFetchSync('/veille/albums')).map(xAlbum));
          console.log('[Scale Lab] Module veille :', veilleSources.length, 'sources,', inspirations.length, 'inspirations (page 1)');
          // Background load remaining inspirations
          (function loadRest() {
            var insOffset = 100, insDone = inspirations.length < 100;
            function nextIns() {
              if (insDone) return checkDone();
              apiAsync('GET', '/veille/inspirations?limit=100&offset=' + insOffset).then(function(r) {
                var items = safe(r).map(xInspiration);
                items.forEach(function(x) { inspirations.push(x); });
                insOffset += 100;
                if (items.length < 100) insDone = true;
                nextIns();
              }).catch(function() { insDone = true; checkDone(); });
            }
            function checkDone() {
              if (insDone) {
                console.log('[Scale Lab] Module veille fully loaded:', veilleSources.length, 'sources,', inspirations.length, 'inspirations');
                if (D._moduleReady) D._moduleReady('veille');
              }
            }
            nextIns();
          })();
          break;

        case 'crm':
          populate(fans,         safe(apiFetchSync('/crm/fans')).map(xFan));
          populate(transactions, safe(apiFetchSync('/crm/transactions')).map(xTransaction));
          populate(crmScripts,   safe(apiFetchSync('/crm/scripts')).map(xScript));
          D.crmOverview = apiFetchSync('/crm/overview');
          if (!D.crmOverview || Array.isArray(D.crmOverview)) D.crmOverview = { total_fans: 0, total_revenue: 0, avg_ltv: 0, top_script: null };
          // Load OC data when connected
          if (api.get('oc') === 'ok') {
            try {
              var ocCrm = apiFetchSync('/integrations/oc/creators');
              var ocList = (ocCrm && ocCrm.data) ? ocCrm.data : (Array.isArray(ocCrm) ? ocCrm : []);
              D._ocCreators = ocList;
              D._ocStats = {};
              D._ocFans = {};
              D._ocScripts = {};
              for (var oi = 0; oi < ocList.length; oi++) {
                var ocId = ocList[oi].id;
                try { D._ocStats[ocId] = apiFetchSync('/integrations/oc/creators/' + encodeURIComponent(ocId) + '/stats'); } catch (e2) { D._ocStats[ocId] = {}; }
                try {
                  var fRaw = apiFetchSync('/integrations/oc/creators/' + encodeURIComponent(ocId) + '/fans?limit=200');
                  D._ocFans[ocId] = (fRaw && fRaw.data) ? fRaw.data : (Array.isArray(fRaw) ? fRaw : []);
                } catch (e2) { D._ocFans[ocId] = []; }
                try {
                  var sRaw = apiFetchSync('/integrations/oc/creators/' + encodeURIComponent(ocId) + '/scripts');
                  D._ocScripts[ocId] = (sRaw && sRaw.data) ? sRaw.data : (Array.isArray(sRaw) ? sRaw : []);
                } catch (e2) { D._ocScripts[ocId] = []; }
              }
              console.log('[Scale Lab] OC CRM data :', ocList.length, 'creators');
            } catch (eoc) {
              console.warn('[Scale Lab] Erreur OC CRM :', eoc);
              D._ocCreators = [];
            }
            try { var ocBalR = apiFetchSync('/integrations/oc/status'); if (ocBalR && ocBalR.ok && ocBalR.data && ocBalR.data.balance != null) { D._ocBalance = ocBalR.data.balance; console.log('[Scale Lab] OC balance :', D._ocBalance); } } catch (e3) {}
          } else { D._ocBalance = null; }
          console.log('[Scale Lab] Module CRM :', fans.length, 'fans,', transactions.length, 'transactions,', crmScripts.length, 'scripts');
          break;

        case 'liens':
          populate(trackedLinks, safe(apiFetchSync('/liens')).map(xTrackedLink));
          populate(domains,      safe(apiFetchSync('/liens/domains')).map(xDomain));
          // Load GMS data when connected
          if (api.get('gms') === 'ok') {
            try {
              var gmsRaw = apiFetchSync('/integrations/gms/links?limit=100');
              var gmsList = (gmsRaw && gmsRaw.data) ? gmsRaw.data : (Array.isArray(gmsRaw) ? gmsRaw : []);
              D._gmsLinks = gmsList;
              // Fetch analytics time-series for each link (pageviews, last 90 days)
              D._gmsAnalytics = {};
              for (var gi = 0; gi < gmsList.length; gi++) {
                var gId = gmsList[gi].id;
                try {
                  var tsRaw = apiFetchSync('/integrations/gms/analytics/time-series?timeframe=90&interval=day&metric=pageviews&link_id=' + encodeURIComponent(gId));
                  D._gmsAnalytics[gId] = (tsRaw && tsRaw.data) ? tsRaw.data : (Array.isArray(tsRaw) ? tsRaw : []);
                } catch (e2) { D._gmsAnalytics[gId] = []; }
              }
              // Fetch groups
              try {
                var grpRaw = apiFetchSync('/integrations/gms/groups');
                D._gmsGroups = (grpRaw && grpRaw.data) ? grpRaw.data : (Array.isArray(grpRaw) ? grpRaw : []);
              } catch (e2) { D._gmsGroups = []; }
              console.log('[Scale Lab] GMS liens data :', gmsList.length, 'links');
            } catch (egms) {
              console.warn('[Scale Lab] Erreur GMS liens :', egms);
              D._gmsLinks = [];
            }
          }
          console.log('[Scale Lab] Module liens :', trackedLinks.length, 'liens,', domains.length, 'domaines');
          break;

        case 'posting':
          populate(medias,       safe(apiFetchSync('/posting/medias')).map(xMedia));
          populate(templates,    safe(apiFetchSync('/posting/templates')).map(xTemplate));
          populate(publications, safe(apiFetchSync('/posting/publications')).map(xPublication));
          populate(storyTemplates,   safe(apiFetchSync('/posting/story-templates')).map(xStoryTemplate));
          populate(storyCollections, safe(apiFetchSync('/posting/story-collections')).map(xStoryCollection));
          var rawST = apiFetchSync('/posting/story-types');
          console.log('[Scale Lab] story-types raw:', rawST);
          populate(storyTypes,       safe(rawST).map(xStoryType));
          D.postingOverview = apiFetchSync('/posting/overview');
          if (!D.postingOverview || Array.isArray(D.postingOverview)) D.postingOverview = { total_collections: 0, total_medias: 0, total_templates: 0, total_campagnes: 0, active_campagnes: 0, total_publications: 0, published: 0, planned: 0, failed: 0 };
          console.log('[Scale Lab] Module posting :', medias.length, 'medias,', templates.length, 'templates,', publications.length, 'publications,', storyTemplates.length, 'story tpls');
          break;

        case 'dashboard':
          D.dashboardStats = apiFetchSync('/dashboard/stats');
          if (!D.dashboardStats || Array.isArray(D.dashboardStats)) D.dashboardStats = { total_personas: 0, total_comptes: 0, total_targets: 0, total_presets: 0, total_events: 0, errors_24h: 0, open_incidents: 0, comptes_ok: 0, comptes_error: 0 };
          // Load OC data for dashboard (creators, fans, stats)
          if (api.get('oc') === 'ok') {
            try {
              if (!D._ocCreators) {
                var ocDash = apiFetchSync('/integrations/oc/creators');
                var ocDashList = (ocDash && ocDash.data) ? ocDash.data : (Array.isArray(ocDash) ? ocDash : []);
                D._ocCreators = ocDashList;
                D._ocStats = {}; D._ocFans = {};
                for (var di = 0; di < ocDashList.length; di++) {
                  var dId = ocDashList[di].id;
                  try { D._ocStats[dId] = apiFetchSync('/integrations/oc/creators/' + encodeURIComponent(dId) + '/stats'); } catch (e2) { D._ocStats[dId] = {}; }
                  try {
                    var dfRaw = apiFetchSync('/integrations/oc/creators/' + encodeURIComponent(dId) + '/fans?limit=50');
                    D._ocFans[dId] = (dfRaw && dfRaw.data) ? dfRaw.data : (Array.isArray(dfRaw) ? dfRaw : []);
                  } catch (e2) { D._ocFans[dId] = []; }
                }
              }
              console.log('[Scale Lab] Dashboard OC data :', (D._ocCreators || []).length, 'creators');
            } catch (eoc) { console.warn('[Scale Lab] Erreur dashboard OC :', eoc); }
          }
          // Load GMS link summary for dashboard
          if (api.get('gms') === 'ok') {
            try {
              if (!D._gmsLinks) {
                var gmsDash = apiFetchSync('/integrations/gms/links?limit=50');
                D._gmsLinks = (gmsDash && gmsDash.data) ? gmsDash.data : (Array.isArray(gmsDash) ? gmsDash : []);
              }
              console.log('[Scale Lab] Dashboard GMS data :', (D._gmsLinks || []).length, 'links');
            } catch (egms) { console.warn('[Scale Lab] Erreur dashboard GMS :', egms); }
          }
          console.log('[Scale Lab] Module dashboard : stats chargees');
          break;

        case 'settings':
          var raw = apiFetchSync('/settings');
          if (raw && !Array.isArray(raw)) {
            D.workspace = xWorkspace(raw);
            apiUpdateFromWorkspace(raw);
          } else {
            D.workspace = xWorkspace({});
          }
          // If OC is connected, load OC creators into ocAccounts
          if (api.get('oc') === 'ok') {
            try {
              var ocRaw = apiFetchSync('/integrations/oc/status');
              if (ocRaw && ocRaw.ok && ocRaw.data) {
                var crList = ocRaw.data.creators || [];
                populate(ocAccounts, crList.map(function (c) {
                  return { id: c.id, name: c.name || c.display_name || '', persona: null };
                }));
                console.log('[Scale Lab] OC creators charges :', ocAccounts.length);
                if (ocRaw.data.balance != null) { D._ocBalance = ocRaw.data.balance; console.log('[Scale Lab] OC balance :', D._ocBalance); }
              }
            } catch (e) {
              console.warn('[Scale Lab] Erreur chargement OC creators :', e);
            }
          }
          console.log('[Scale Lab] Module settings : workspace charge, oc=' + api.get('oc') + ', gms=' + api.get('gms'));
          break;

        case 'proxies':
          // Proxies are already loaded in core, but module may want to refresh
          console.log('[Scale Lab] Module proxies :', proxies.length, 'proxies (deja charge)');
          break;

        case 'iphones':
          // Devices already loaded in core, nothing extra to fetch
          console.log('[Scale Lab] Module iphones :', devices.length, 'devices (deja charge)');
          break;

        default:
          console.warn('[Scale Lab] Module inconnu :', name);
      }
    } catch (err) {
      console.error('[Scale Lab] Erreur chargement module ' + name + ' :', err);
    }
  }

  // ── WebSocket live logs ────────────────────────────────────────────
  var _ws = null;
  var _wsListeners = [];
  var _wsReconnectTimer = null;

  function connectLiveWs() {
    if (_ws && (_ws.readyState === 0 || _ws.readyState === 1)) return;

    // Construire l'URL WS a partir de API_BASE : https://api.scalelab.win → wss://api.scalelab.win
    var wsBase = AUTH_BASE.replace('https://', 'wss://').replace('http://', 'ws://');
    var wsUrl = wsBase + '/ws/logs?token=' + TOKEN;

    try {
      _ws = new WebSocket(wsUrl);
    } catch (e) {
      console.warn('[Scale Lab] WS erreur creation :', e);
      scheduleReconnect();
      return;
    }

    _ws.onopen = function () {
      console.log('[Scale Lab] WS connecte');
      if (_wsReconnectTimer) { clearTimeout(_wsReconnectTimer); _wsReconnectTimer = null; }
    };

    _ws.onmessage = function (ev) {
      try {
        var msg = JSON.parse(ev.data);
        if (msg.type === 'pong') return;
        // Pousser l'evenement dans logEvents
        if (msg.id || msg.event || msg.type) {
          var transformed = xEvent(msg);
          logEvents.unshift(transformed);
          if (logEvents.length > 600) logEvents.length = 600;
        }
        // Notifier tous les listeners (modules DC abonnes)
        for (var i = 0; i < _wsListeners.length; i++) {
          try { _wsListeners[i](msg); } catch (e2) { /* ignore */ }
        }
      } catch (e) { /* ignore non-JSON */ }
    };

    _ws.onclose = function () {
      console.log('[Scale Lab] WS ferme, reconnexion dans 5s');
      _ws = null;
      scheduleReconnect();
    };

    _ws.onerror = function () {
      console.warn('[Scale Lab] WS erreur');
      try { _ws.close(); } catch (e) { /* ignore */ }
    };

    // Keepalive ping toutes les 30s
    var pingInterval = setInterval(function () {
      if (_ws && _ws.readyState === 1) {
        _ws.send('ping');
      } else {
        clearInterval(pingInterval);
      }
    }, 30000);
  }

  function scheduleReconnect() {
    if (_wsReconnectTimer) return;
    _wsReconnectTimer = setTimeout(function () {
      _wsReconnectTimer = null;
      connectLiveWs();
    }, 5000);
  }

  D.connectLiveWs = connectLiveWs;
  D.onWsMessage = function (fn) { _wsListeners.push(fn); };
  D.offWsMessage = function (fn) { _wsListeners = _wsListeners.filter(function (f) { return f !== fn; }); };

  // Charger immediatement (synchrone) — les core data sont pretes avant support.js
  loadData();

  // ── Prefetch all module pages for instant navigation ──
  (function prefetchModules() {
    var modules = [
      'Dashboard', 'Comptes', 'Personas', 'Posting', 'Veille',
      'Statistiques', 'CRM', 'Liens', 'Logs', 'Targets',
      'Scenarios', 'Comportements', 'Proxies', 'Parc%20iPhone', 'Parametres'
    ];
    // Delay prefetch to not compete with current page rendering
    setTimeout(function () {
      var current = location.pathname.split('/').pop() || '';
      modules.forEach(function (m) {
        var href = 'Module%20' + m + '%20v1.dc.html';
        if (current.indexOf(m) >= 0) return; // skip current module
        var link = document.createElement('link');
        link.rel = 'prefetch';
        link.href = href;
        link.as = 'document';
        document.head.appendChild(link);
      });
    }, 1500); // prefetch after 1.5s (current page is rendered first)
  })();
})();
