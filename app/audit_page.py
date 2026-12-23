"""Browser-run strict 6-criteria audit page served at /audit."""

AUDIT_HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Aigameria audit</title>
<style>
:root{color-scheme:dark}
body{font:13px/1.45 ui-monospace,SFMono-Regular,Menlo,monospace;background:#0b0f14;color:#e6edf3;margin:0;padding:18px}
h1{font-size:16px;margin:0 0 8px}
p{margin:4px 0 12px;color:#9aa7b4}
table{border-collapse:collapse;width:100%;min-width:880px}
#scroll{overflow-x:auto}
th,td{border-bottom:1px solid #1f2937;padding:4px 6px;text-align:left;vertical-align:top;overflow-wrap:anywhere}
th{color:#9aa7b4;font-weight:600}
.PASS{color:#4ade80}.WEAK{color:#fbbf24}.FAIL{color:#f87171}
#summary{white-space:pre-wrap;background:#111827;border:1px solid #1f2937;padding:10px;border-radius:6px;margin-top:14px}
</style>
</head>
<body>
<h1>Aigameria backend — strict 6-criteria audit</h1>
<p id="status">RUNNING…</p>
<div id="scroll">
<table>
<thead><tr>
<th style="width:24px">#</th><th>test</th><th style="width:60px">status</th>
<th style="width:74px">ms</th><th style="width:44px">lang</th>
<th style="width:54px">src</th><th>detail</th>
</tr></thead>
<tbody id="rows"></tbody>
</table>
</div>
<pre id="summary"></pre>
<script>
(function () {
  "use strict";

  var ROWS = [];
  var tbody = document.getElementById("rows");
  var statusEl = document.getElementById("status");
  var summaryEl = document.getElementById("summary");
  var TERMS = ["L1","L2","L3","R1","R2","R3","FPS","DPI","ADS","FOV","DPS","Meta","HUD","MMR"];
  var ES_WORDS = {"el":1,"la":1,"los":1,"las":1,"de":1,"que":1,"para":1,"como":1,"con":1,"una":1,"del":1,"tu":1,"mejor":1,"por":1,"esta":1,"cómo":1,"qué":1};
  var EN_WORDS = {"the":1,"and":1,"for":1,"with":1,"your":1,"how":1,"best":1,"this":1,"that":1};
  var MECHANICS = ["ms","dpi","sensitivity","frame","iframe","cooldown","window","recoil","ads","aim","hitbox","animation","cancel","input","buffer","parry","dodge","spacing","crosshair"];

  var LANGS = {
    fa: { game: "Call of Duty Warzone", topic: "best settings", question: "چطور بهترین تنظیمات حساسیت، DPI و ADS را در Warzone تنظیم کنم؟" },
    en: { game: "Counter-Strike 2", topic: "best settings", question: "Best FPS settings, DPI and ADS sensitivity for Counter-Strike 2?" },
    ar: { game: "Elden Ring", topic: "boss guide", question: "كيف أهزم Malenia في Elden Ring وما أفضل إعدادات اللعب؟" },
    es: { game: "EA Sports FC 25", topic: "best settings", question: "¿Cómo configuro el ADS, DPI y FPS para EA Sports FC 25?" }
  };

  function addRow(c, name, status, ms, lang, src, detail) {
    ROWS.push({
      c: String(c), name: String(name), status: String(status),
      ms: Math.round(ms || 0),
      lang: lang ? String(lang) : "",
      src: (src === null || src === undefined) ? "" : String(src),
      detail: detail ? String(detail) : ""
    });
    statusEl.textContent = "RUNNING… " + ROWS.length + " checks recorded";
  }

  function post(body) {
    var ctrl = new AbortController();
    var timer = setTimeout(function () { ctrl.abort(); }, 150000);
    var payload = { include_sources: true, use_cache: true };
    Object.keys(body).forEach(function (k) { payload[k] = body[k]; });
    var started = performance.now();
    return fetch("api/v1/ask", {
      method: "POST",
      headers: { "Content-Type": "application/json", "Accept": "application/json" },
      body: JSON.stringify(payload),
      signal: ctrl.signal
    }).then(function (res) {
      return res.text().then(function (text) {
        var data = null;
        try { data = JSON.parse(text); } catch (e) { data = { raw: String(text).slice(0, 400) }; }
        return { status: res.status, data: data || {}, ms: performance.now() - started };
      });
    }).catch(function (e) {
      return { status: 0, data: { error: String((e && e.message) || e) }, ms: performance.now() - started };
    }).then(function (out) { clearTimeout(timer); return out; });
  }

  function answerText(body) {
    var st = (body && body.structured) || {};
    var out = [String(body.markdown || ""), String(st.summary || "")];
    ["steps", "loadout_or_settings", "pro_tips"].forEach(function (k) {
      (st[k] || []).forEach(function (item) { out.push(String(item)); });
    });
    return out.filter(function (x) { return x; }).join(String.fromCharCode(10));
  }
  function stepsOf(body) { return (((body || {}).structured || {}).steps) || []; }
  function sourcesOf(body) { return (((body || {}).structured || {}).sources) || []; }
  function termsIn(text) {
    var words = String(text).toLowerCase().split(/[^a-z0-9]+/);
    var seen = {};
    words.forEach(function (w) { seen[w] = true; });
    return TERMS.filter(function (t) { return seen[String(t).toLowerCase()]; });
  }
  function nativeText(text, lang) {
    var value = String(text || "");
    if (!value.trim()) { return false; }
    if (lang === "fa" || lang === "ar") {
      var arabic = value.match(/[\u0600-\u06FF]/g) || [];
      return arabic.length >= 10;
    }
    var words = value.toLowerCase().split(/[^a-z\u00e1\u00e9\u00ed\u00f3\u00fa\u00f1\u00fc]+/);
    var hits = 0;
    words.forEach(function (w) {
      if (lang === "es") { if (ES_WORDS[w]) { hits++; } }
      else if (EN_WORDS[w]) { hits++; }
    });
    return hits >= 2;
  }
  function info(body, ms) {
    var st = (body && body.structured) || {};
    return {
      text: answerText(body),
      steps: stepsOf(body).length,
      sources: sourcesOf(body).length,
      lang: String((body && body.answer_language) || ""),
      tier: String((body && body.cache_tier) || ""),
      cached: !!(body && body.cached),
      loadout: (st.loadout_or_settings || []).length,
      tips: (st.pro_tips || []).length
    };
  }
  function mapLimit(items, limit, fn) {
    var next = 0;
    function worker() {
      var i = next;
      next += 1;
      if (i >= items.length) { return Promise.resolve(); }
      return Promise.resolve(fn(items[i], i)).then(function () { return worker(); });
    }
    var workers = [];
    var count = Math.min(limit, items.length);
    for (var k = 0; k < count; k++) { workers.push(worker()); }
    return Promise.all(workers);
  }

  async function criterion1() {
    await mapLimit(Object.keys(LANGS), 2, async function (lang) {
      var r = await post(LANGS[lang]);
      var body = r.data || {};
      var d = info(body, r.ms);
      if (r.status !== 200) {
        addRow("1", lang + " HTTP", "FAIL", r.ms, d.lang, d.sources, "status=" + r.status + " " + JSON.stringify(body).slice(0, 120));
        return;
      }
      addRow("1", lang + " HTTP", "PASS", r.ms, d.lang, d.sources, "tier=" + d.tier + " steps=" + d.steps);
      addRow("1", lang + " answer_language", d.lang === lang ? "PASS" : "FAIL", 0, d.lang, d.sources, "expected " + lang + " got " + d.lang);
      addRow("1", lang + " native text", nativeText(d.text, lang) ? "PASS" : "FAIL", 0, d.lang, d.sources, "chars=" + d.text.length);
      addRow("1", lang + " complete steps", d.steps >= 3 ? "PASS" : "WEAK", 0, d.lang, d.sources, "steps=" + d.steps);
      var terms = termsIn(d.text);
      addRow("1", lang + " gaming terms kept", terms.length ? "PASS" : "WEAK", 0, d.lang, d.sources, "terms=" + terms.join(","));
    });

    var diag = { events: [] };
    try { diag = await (await fetch("api/v1/diagnostics")).json(); } catch (e) { diag = { events: [] }; }
    (diag.events || []).slice(-8).forEach(function (ev) {
      addRow("1", "diag " + ev.stage, "WEAK", 0, "", "", String(ev.message || "").slice(0, 200));
    });
  }

  async function criterion2() {
    var payload = { game: "Counter-Strike 2", topic: "best settings", question: "Best FPS settings and DPI for Counter-Strike 2" };
    var cold = await post({ game: payload.game, topic: payload.topic, question: payload.question, use_cache: false });
    var c = info(cold.data || {}, cold.ms);
    if (cold.status !== 200) {
      addRow("2", "cold request", "FAIL", cold.ms, c.lang, c.sources, "status=" + cold.status);
      return;
    }
    addRow("2", "cold request (no cache)", "PASS", cold.ms, c.lang, c.sources, "tier=" + c.tier);

    var warm = await post(payload);
    var w = info(warm.data || {}, warm.ms);
    addRow("2", "first cached request", (warm.status === 200 && w.cached) ? "PASS" : "FAIL", warm.ms, w.lang, w.sources, "tier=" + w.tier);

    var warm2 = await post(payload);
    var w2 = info(warm2.data || {}, warm2.ms);
    var fast = warm2.ms < Math.max(250, cold.ms / 2);
    addRow("2", "repeat cached + fast", (warm2.status === 200 && fast) ? "PASS" : "FAIL", warm2.ms, w2.lang, w2.sources, "tier=" + w2.tier);

    var burst = await Promise.all([0,1,2,3,4,5].map(function () { return post(payload); }));
    var codes = burst.map(function (b) { return b.status; });
    var tiers = burst.map(function (b) { return info(b.data || {}, b.ms).tier; });
    var maxMs = Math.max.apply(null, burst.map(function (b) { return b.ms; }));
    var bad = codes.filter(function (code) { return code !== 200; });
    addRow("2", "burst of 6 identical", bad.length === 0 ? "PASS" : "FAIL", maxMs, "", "", "codes=" + Array.from(new Set(codes)).join(",") + " tiers=" + Array.from(new Set(tiers)).join(","));
    addRow("2", "no rate-limit/bridge errors", bad.length === 0 ? "PASS" : "FAIL", maxMs, "", "", "failed codes=" + (Array.from(new Set(bad)).join(",") || "none"));
  }

  async function criterion3() {
    var code = null;
    try {
      var res = await fetch("api/v1/audit/code");
      code = await res.json();
    } catch (e) {
      code = { error: String((e && e.message) || e) };
    }
    if (code && typeof code.findings !== "undefined") {
      addRow("3", "codebase $0/keyless scan", code.findings.length ? "FAIL" : "PASS", 0, "", code.scanned || 0, "scanned=" + (code.scanned || 0) + " findings=" + code.findings.length + (code.findings[0] ? " | " + code.findings[0] : ""));
      code.findings.slice(1, 5).forEach(function (finding) {
        addRow("3", "finding", "FAIL", 0, "", "", String(finding));
      });
    } else {
      addRow("3", "codebase $0/keyless scan", "FAIL", 0, "", 0, "audit endpoint failed: " + JSON.stringify(code).slice(0, 140));
    }
    var health = {};
    try {
      var hres = await fetch("health");
      health = await hres.json();
    } catch (e) {
      health = {};
    }
    var bridges = (health.bridges || []).map(function (b) { return String(b.name || ""); });
    var allowed = ["petros-pool", "pollinations-openai", "pollinations-text-post", "duckduckgo-ai-chat", "pollinations-text", "local-openai"];
    var keyless = bridges.length > 0 && bridges.every(function (name) { return allowed.indexOf(name) >= 0; });
    addRow("3", "health runtime", health.status === "ok" ? "PASS" : "FAIL", 0, "", bridges.length, "redis=" + health.redis + " adk=" + health.adk_enabled);
    addRow("3", "health keyless bridges", keyless ? "PASS" : "FAIL", 0, "", bridges.length, "bridges=" + bridges.join(","));
    addRow("3", "health has no key fields", (JSON.stringify(health).toLowerCase().indexOf("api_key") < 0) ? "PASS" : "FAIL", 0, "", bridges.length, "");
  }

  async function criterion4() {
    var queries = [
      { game: "Call of Duty Warzone", topic: "latest patch notes", question: "What changed in the latest Warzone patch notes and meta loadout?" },
      { game: "Elden Ring", topic: "latest patch notes", question: "What changed in the most recent Elden Ring patch notes?" }
    ];
    await mapLimit(queries, 2, async function (q) {
      var r = await post(q);
      var body = r.data || {};
      var d = info(body, r.ms);
      if (r.status !== 200) {
        addRow("4", q.game + " freshness", "FAIL", r.ms, d.lang, 0, "status=" + r.status);
        return;
      }
      var blob = JSON.stringify(body).toLowerCase();
      var freshTerms = ["patch","season","update","meta","buff","nerf","tier"].filter(function (t) { return blob.indexOf(t) >= 0; });
      var titles = sourcesOf(body).slice(0, 3).map(function (s) { return String(s.title || "").slice(0, 50); });
      var verdict = (d.sources && freshTerms.length) ? "PASS" : (d.sources ? "WEAK" : "FAIL");
      addRow("4", q.game + " freshness", verdict, r.ms, d.lang, d.sources, "fresh_terms=" + freshTerms.join(",") + " titles=" + titles.join(" | "));
    });
  }

  async function criterion5() {
    var games = [
      { game: "Counter-Strike 2", question: "Best FPS settings and DPI for CS2" },
      { game: "Elden Ring", question: "How do I beat Malenia in Elden Ring?" },
      { game: "EA Sports FC 25", question: "Best timed finishing and controller settings in EA FC 25" },
      { game: "Balatro", question: "Best joker build strategy for Balatro runs" },
      { game: "Deep Rock Galactic", question: "Best Scout loadout for Deep Rock Galactic" }
    ];
    await mapLimit(games, 2, async function (q) {
      var r = await post(q);
      var body = r.data || {};
      var d = info(body, r.ms);
      if (r.status !== 200) {
        addRow("5", q.game, "FAIL", r.ms, d.lang, 0, "status=" + r.status);
        return;
      }
      var fallback = stepsOf(body).some(function (step) {
        return /no verified|did not return|no research context/i.test(String(step));
      });
      var verdict = (d.steps && d.sources && !fallback) ? "PASS" : (d.steps ? "WEAK" : "FAIL");
      addRow("5", q.game, verdict, r.ms, d.lang, d.sources, "steps=" + d.steps + " fallback=" + fallback);
    });
  }

  async function criterion6() {
    var edges = [
      { game: "Counter-Strike 2", question: "What is the exact counter-strafe timing and movement accuracy mechanic in CS2?" },
      { game: "Elden Ring", question: "How do I dodge Malenia's Waterfowl Dance without taking damage?" },
      { game: "Call of Duty Warzone", question: "Which aim assist setting is best for a controller on PC and why?" },
      { game: "EA Sports FC 25", question: "What is the exact green timing window for timed finishing in EA FC 25?" }
    ];
    await mapLimit(edges, 2, async function (q) {
      var r = await post(q);
      var body = r.data || {};
      var d = info(body, r.ms);
      if (r.status !== 200) {
        addRow("6", q.game, "FAIL", r.ms, d.lang, 0, "status=" + r.status);
        return;
      }
      var text = d.text.toLowerCase();
      var digits = (text.match(/\b\d+(?:\.\d+)?\b/g) || []).length;
      var mechanics = MECHANICS.filter(function (w) { return text.indexOf(w) >= 0; });
      addRow("6", q.game, (digits && mechanics.length && d.steps) ? "PASS" : "WEAK", r.ms, d.lang, d.sources, "numbers=" + digits + " mechanics=" + mechanics.slice(0, 6).join(",") + " tips=" + d.tips);
    });

    var empty = await post({ question: "", use_cache: false });
    addRow("6", "empty question rejected", empty.status === 422 ? "PASS" : "FAIL", empty.ms, "", 0, "status=" + empty.status);

    var unknown = await post({ question: "How do I beat the secret boss in game Zxqv-9999?", game: "Zxqv-9999", use_cache: false });
    var ui = info(unknown.data || {}, unknown.ms);
    var utxt = ui.text.toLowerCase();
    var fake = (utxt.match(/\b\d{2,}\b/g) || []).length > 0 && ui.sources === 0;
    var honest = /no verified|did not return|no specific|not found|unknown/i.test(utxt);
    addRow("6", "unknown game honest failure", (unknown.status === 200 && !fake && (honest || ui.steps === 0)) ? "PASS" : "FAIL", unknown.ms, ui.lang, ui.sources, "steps=" + ui.steps + " fabricated=" + fake + " honest=" + honest);
  }

  function render() {
    tbody.innerHTML = "";
    ROWS.sort(function (a, b) { return Number(a.c) - Number(b.c); });
    ROWS.forEach(function (r) {
      var tr = document.createElement("tr");
      [r.c, r.name, r.status, r.ms + "ms", r.lang || "-", r.src || "-", r.detail].forEach(function (value, index) {
        var td = document.createElement("td");
        if (index === 2) { td.className = r.status; }
        td.textContent = String(value);
        tr.appendChild(td);
      });
      tbody.appendChild(tr);
    });
  }

  async function main() {
    var started = performance.now();
    try {
      addRow("0", "target origin", "PASS", 0, "", 0, location.origin);
      await criterion3();
      await criterion1();
      await criterion2();
      await criterion4();
      await criterion5();
      await criterion6();
    } catch (e) {
      addRow("9", "suite crashed", "FAIL", 0, "", 0, String((e && e.message) || e));
    }
    render();
    var counts = { PASS: 0, WEAK: 0, FAIL: 0 };
    ROWS.forEach(function (r) { counts[r.status] = (counts[r.status] || 0) + 1; });
    var lines = [];
    lines.push("RESULT: " + (counts.FAIL ? "FAILED" : (counts.WEAK ? "PASSED with WEAK rows" : "PASSED (all checks)")));
    lines.push("checks=" + ROWS.length + " pass=" + counts.PASS + " weak=" + counts.WEAK + " fail=" + counts.FAIL);
    lines.push("total_wall_ms=" + Math.round(performance.now() - started));
    var mismatches = ROWS.filter(function (r) { return r.name.indexOf("answer_language") >= 0 && r.status !== "PASS"; });
    lines.push("language_mismatches=" + (mismatches.map(function (r) { return r.name + "(" + r.detail + ")"; }).join(", ") || "none"));
    lines.push("weaknesses:");
    var weakRows = ROWS.filter(function (r) { return r.status !== "PASS"; });
    if (!weakRows.length) { lines.push("  - none"); }
    weakRows.forEach(function (r) { lines.push("  - [" + r.status + "] " + r.name + ": " + r.detail); });
    summaryEl.textContent = lines.join(String.fromCharCode(10));
    statusEl.textContent = "DONE — " + lines[0];
    statusEl.className = counts.FAIL ? "FAIL" : "PASS";
    document.title = "DONE " + lines[0];
    window.__AUDIT_RESULTS__ = ROWS;
    window.__AUDIT_SUMMARY__ = lines.join(String.fromCharCode(10));
    window.__AUDIT_DONE__ = true;
  }

  main();
})();
</script>
</body>
</html>
"""
