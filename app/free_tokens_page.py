"""The «مخزن توکن‌های رایگان» admin page served at /free-tokens."""

FREE_TOKENS_HTML = r"""<!doctype html>
<html lang="fa" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>مخزن توکن‌های رایگان — Free Tokens Repository</title>
<style>
:root{color-scheme:dark}
*{box-sizing:border-box}
body{margin:0;padding:18px;font:13px/1.7 ui-sans-serif,system-ui,-apple-system,"Segoe UI",Tahoma,sans-serif;background:radial-gradient(1200px 700px at 50% -10%,#12324a 0%,#070b10 62%);color:#e6edf3;min-height:100vh}
.wrap{max-width:1080px;margin:0 auto;display:flex;flex-direction:column;gap:14px}
.head{display:flex;align-items:flex-end;justify-content:space-between;gap:10px;flex-wrap:wrap}
h1{font-size:22px;margin:0}
h2{font-size:15px;margin:0 0 8px}
h3{font-size:13px;margin:0 0 6px;color:#bfe9ff}
.sub{color:#8fa3b6;font-size:12px;letter-spacing:.06em;text-transform:uppercase}
.glass{background:linear-gradient(180deg,rgba(20,32,45,.72),rgba(10,16,24,.66));border:1px solid rgba(120,180,230,.18);border-radius:16px;padding:14px;backdrop-filter:blur(14px);box-shadow:0 18px 50px rgba(0,0,0,.35)}
.status{display:flex;gap:10px;align-items:center;flex-wrap:wrap;font-size:12px;color:#9db2c7}
.dot{width:9px;height:9px;border-radius:50%;background:#64748b;display:inline-block}
.dot.ok{background:#4ade80;box-shadow:0 0 10px #4ade80}
.dot.warn{background:#fbbf24;box-shadow:0 0 10px #fbbf24}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:10px}
.metric{padding:12px;border-radius:14px;background:rgba(12,20,30,.6);border:1px solid rgba(120,180,230,.14)}
.metric .label{font-size:11px;color:#8fa3b6;margin-bottom:4px}
.metric .value{font:600 20px/1.2 ui-monospace,SFMono-Regular,Menlo,monospace;direction:ltr;text-align:right;color:#dff3ff}
.metric.total{border-color:rgba(90,220,255,.5);box-shadow:0 0 22px rgba(70,200,255,.18)}
.metric.total .value{font-size:26px;color:#a9ecff}
textarea{width:100%;min-height:150px;background:rgba(6,12,18,.75);color:#dbe9f5;border:1px solid rgba(120,180,230,.22);border-radius:12px;padding:10px;font:12px/1.6 ui-monospace,Menlo,monospace;resize:vertical;direction:ltr;text-align:left}
.row{display:flex;gap:10px;flex-wrap:wrap;align-items:center;margin-top:10px}
button{border:1px solid rgba(120,200,250,.35);background:linear-gradient(180deg,rgba(40,110,160,.75),rgba(20,60,95,.75));color:#eaf6ff;border-radius:10px;padding:9px 14px;font:600 13px/1 inherit;cursor:pointer}
button.ghost{background:transparent}
button:disabled{opacity:.45;cursor:wait}
select,input[type=number]{background:rgba(6,12,18,.75);color:#dbe9f5;border:1px solid rgba(120,180,230,.22);border-radius:10px;padding:8px}
input[type=number]{width:110px}
label.chk{display:flex;gap:6px;align-items:center;font-size:12px;color:#9db2c7}
a{color:#7ad7ff}
pre{margin:0;white-space:pre-wrap;overflow-wrap:anywhere;font:12px/1.6 ui-monospace,Menlo,monospace;direction:ltr;text-align:left;background:rgba(6,12,18,.7);border:1px solid rgba(120,180,230,.14);border-radius:12px;padding:10px}
table{border-collapse:collapse;width:100%;font-size:12px}
th,td{border-bottom:1px solid rgba(120,180,230,.12);padding:5px 6px;text-align:right;vertical-align:top;overflow-wrap:anywhere}
th{color:#8fa3b6;font-weight:600;white-space:nowrap}
.scroll{overflow-x:auto}
.offers{display:flex;flex-direction:column;gap:10px}
.offer{border:1px solid rgba(120,200,250,.16);border-radius:12px;padding:10px;background:rgba(8,16,24,.55);display:flex;flex-direction:column;gap:4px}
.offer b{color:#bfe9ff}
.muted{color:#8fa3b6;font-size:12px}
.ok{color:#4ade80}.warn{color:#fbbf24}.bad{color:#f87171}
.num{direction:ltr;font-family:ui-monospace,Menlo,monospace}
.pill{display:inline-block;padding:1px 7px;border-radius:99px;font-size:11px;border:1px solid rgba(120,180,230,.3);white-space:nowrap}
.pill.ok{color:#4ade80;border-color:rgba(74,222,128,.4)}
.pill.warn{color:#fbbf24;border-color:rgba(251,191,36,.4)}
.pill.bad{color:#f87171;border-color:rgba(248,113,113,.4)}
.src{border:1px solid rgba(120,200,250,.16);border-radius:14px;padding:12px;background:rgba(8,16,24,.5);display:flex;flex-direction:column;gap:6px}
details summary{cursor:pointer}
</style>
</head>
<body>
<div class="wrap">
  <div class="head">
    <div>
      <h1>مخزن توکن‌های رایگان</h1>
      <div class="sub">Free Tokens Repository · DeepSeek [1] + NVIDIA [2]</div>
    </div>
    <div class="status"><span id="dot" class="dot"></span><span id="status">در حال خواندن…</span></div>
  </div>

  <section class="glass">
    <div class="grid">
      <div class="metric total"><div class="label">جمع کل (زنده + پایه)</div><div class="value" id="t-total">0</div></div>
      <div class="metric"><div class="label">زنده (اجراهای واقعی)</div><div class="value" id="t-live">0</div></div>
      <div class="metric"><div class="label">پایهٔ تاریخی NVIDIA</div><div class="value" id="t-base">0</div></div>
      <div class="metric"><div class="label">prompt (کل)</div><div class="value" id="t-prompt">0</div></div>
      <div class="metric"><div class="label">completion (کل)</div><div class="value" id="t-completion">0</div></div>
      <div class="metric"><div class="label">reasoning (زیرمجموعهٔ completion)</div><div class="value" id="t-reasoning">0</div></div>
      <div class="metric"><div class="label">cached (زیرمجموعهٔ prompt)</div><div class="value" id="t-cached">0</div></div>
    </div>
    <p class="muted" id="note" style="margin:10px 0 0"></p>
  </section>

  <section class="glass">
    <div class="head" style="margin-bottom:10px">
      <h2>منابع</h2>
      <div class="row" style="margin-top:0">
        <button id="check-btn" type="button" class="ghost">بررسی زندهٔ ارائه‌دهنده‌ها</button>
        <button id="reval-btn" type="button" class="ghost">بازبینی (یک نوبت)</button>
        <button id="verify-btn" type="button">تأیید زندهٔ NVIDIA (۷ مدل)</button>
      </div>
    </div>
    <div class="grid" id="sources"></div>
    <div id="action-out" style="margin-top:10px"></div>
  </section>

  <section class="glass">
    <h2>مدل‌های فعال NVIDIA (۷ مدل تأییدشده)</h2>
    <div class="scroll">
      <table>
        <thead><tr>
          <th>مدل</th><th>وضعیت</th><th>قابلیت‌ها</th><th>پایهٔ توکن</th><th>خطا</th><th>آخرین موفقیت</th><th>بازبینی بعدی</th>
        </tr></thead>
        <tbody id="active-rows"></tbody>
      </table>
    </div>
  </section>

  <section class="glass">
    <details>
      <summary>ثبت تشخیصی (۲۶ مدل غیرفعال — فقط برای بازبینی آینده، هرگز مسیریابی نمی‌شوند)</summary>
      <div class="scroll" style="margin-top:10px">
        <table>
          <thead><tr>
            <th>مدل</th><th>دستهٔ خطا (۲۰۲۶-۱۲-۲۲)</th><th>وضعیت حالا</th><th>خطای فعلی</th><th>بازبینی بعدی</th>
          </tr></thead>
          <tbody id="diag-rows"></tbody>
        </table>
      </div>
    </details>
    <p class="muted" id="discovery-line" style="margin-top:8px"></p>
  </section>

  <section class="glass">
    <h2>اجرای درخواست</h2>
    <div class="row">
      <select id="provider" aria-label="ارائه‌دهنده">
        <option value="auto">auto (هر دو منبع)</option>
        <option value="deepseek">DeepSeek [1]</option>
        <option value="nvidia">NVIDIA [2]</option>
      </select>
      <select id="task" aria-label="نوع کار">
        <option value="chat">chat</option>
        <option value="reasoning">reasoning</option>
        <option value="visible">visible (متن قابل نمایش تأییدشده)</option>
      </select>
      <select id="model" aria-label="مدل"></select>
      <input id="max-tokens" type="number" min="16" max="8192" placeholder="max_tokens">
      <label class="chk"><input id="failover" type="checkbox" checked> failover خودکار</label>
      <button id="run-btn" type="button">اجرا</button>
      <span class="muted" id="run-state"></span>
    </div>
    <div style="margin-top:10px">
      <div class="muted" style="margin-bottom:6px">پرامپت (قابل ویرایش)</div>
      <textarea id="prompt-box" spellcheck="false" placeholder="پرامپت"></textarea>
    </div>
  </section>

  <section class="glass" id="run-card" hidden>
    <div class="head">
      <h2>نتیجهٔ آخرین اجرا</h2>
      <span class="muted num" id="run-meta"></span>
    </div>
    <p id="run-summary" style="margin:6px 0"></p>
    <div id="run-body"></div>
  </section>

  <section class="glass">
    <h2>ایمیل گزارش</h2>
    <p class="muted" id="email-note">هنوز ایمیلی ساخته نشده است.</p>
    <pre id="email-text" hidden style="direction:rtl;text-align:right"></pre>
    <div class="row">
      <button id="email-btn" type="button" class="ghost">ساخت ایمیل گزارش</button>
      <a id="mail-link" href="#" hidden>باز کردن در برنامهٔ ایمیل</a>
    </div>
  </section>

  <section class="glass">
    <h2>اجراهای اخیر</h2>
    <div class="scroll">
      <table>
        <thead><tr><th>زمان</th><th>منبع</th><th>مدل</th><th>نوع</th><th>توکن</th><th>ms</th><th>نتیجه</th></tr></thead>
        <tbody id="history-rows"><tr><td colspan="7" class="muted">خالی</td></tr></tbody>
      </table>
    </div>
  </section>
</div>
<script>
(function () {
  "use strict";

  function $(id) { return document.getElementById(id); }
  function esc(value) {
    return String(value === null || value === undefined ? "" : value)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }
  function fmt(n) {
    var v = Number(n || 0);
    return isFinite(v) ? Math.round(v).toLocaleString("en-US") : "0";
  }
  function safeUrl(url) {
    var s = String(url || "").trim();
    return /^https?:\/\//i.test(s) ? s : "";
  }
  function pill(text, kind) {
    return '<span class="pill ' + esc(kind || "") + '">' + esc(text) + "</span>";
  }
  function statusKind(status) {
    if (status === "healthy") { return "ok"; }
    if (status === "unavailable") { return "bad"; }
    if (status === "degraded") { return "warn"; }
    return "warn";
  }
  function untilText(epoch) {
    var v = Number(epoch || 0);
    if (!v) { return "—"; }
    var left = Math.round(v - Date.now() / 1000);
    if (left <= 0) { return "آزاد"; }
    return "باز است (" + left + "s)";
  }
  function keyValue(obj) {
    return (obj && typeof obj === "object") ? obj : {};
  }

  function paintTotals(totals) {
    var t = keyValue(totals);
    var total = keyValue(t.total), live = keyValue(t.live), base = keyValue(t.baseline);
    $("t-total").textContent = fmt(total.total_tokens);
    $("t-live").textContent = fmt(live.total_tokens);
    $("t-base").textContent = fmt(base.total_tokens);
    $("t-prompt").textContent = fmt(total.prompt_tokens);
    $("t-completion").textContent = fmt(total.completion_tokens);
    $("t-reasoning").textContent = fmt(total.reasoning_tokens);
    $("t-cached").textContent = fmt(total.cached_tokens);
  }

  function usageLine(label, usage) {
    var u = keyValue(usage);
    return '<div class="muted">' + esc(label) + ': <span class="num">' + fmt(u.total_tokens) +
      "</span> (prompt <span class=\"num\">" + fmt(u.prompt_tokens) +
      "</span> · completion <span class=\"num\">" + fmt(u.completion_tokens) +
      "</span> · reasoning <span class=\"num\">" + fmt(u.reasoning_tokens) +
      "</span> · cached <span class=\"num\">" + fmt(u.cached_tokens) + "</span>)</div>";
  }

  function paintSources(sources) {
    var box = $("sources");
    box.innerHTML = "";
    (sources || []).forEach(function (src) {
      var health = keyValue(src.health);
      var usage = keyValue(src.usage);
      var el = document.createElement("div");
      el.className = "src";
      var stateText = src.configured ? (health.last_error_class ? health.last_error_class : "configured") : "not_configured";
      var kind = !src.configured ? "warn" : (health.last_error_class ? "bad" : "ok");
      var balance = src.balance;
      var balanceHtml = balance
        ? '<pre>' + esc(JSON.stringify(balance, null, 2)) + "</pre>"
        : '<div class="muted">موجودی: ' + esc(src.balance_note || "گزارش نشده") + "</div>";
      el.innerHTML =
        '<div class="head"><h3>[' + esc(src.id) + "] " + esc(src.title || src.provider) + "</h3>" + pill(stateText, kind) + "</div>" +
        '<div class="muted">provider: <span class="num">' + esc(src.provider) + "</span> · model: <span class=\"num\">" + esc(src.model || "") + "</span>" +
        " · runs: <span class=\"num\">" + esc(src.runs || 0) + "</span></div>" +
        usageLine("زنده", usage.live) +
        usageLine("پایه", usage.baseline) +
        usageLine("جمع", usage.total) +
        '<div class="muted">discovery: ' + esc(health.last_discovery_at || "—") +
        " · listed: <span class=\"num\">" + fmt(health.listed_count) + "</span>" +
        (health.discovery_error ? ' · ' + esc(health.discovery_error) : "") +
        " · circuit: " + esc(untilText(health.circuit_open_until)) + "</div>" +
        balanceHtml;
      box.appendChild(el);
    });
  }

  function capsText(caps) {
    var c = keyValue(caps);
    return "chat:" + (c.chat ? "✓" : "✗") +
      " · reasoning:" + (c.reasoning ? "✓" : "✗") +
      " · visible:" + esc(c.visible_text || "?") +
      " · streaming:" + esc(c.streaming || "?") +
      " · vision:" + esc(c.vision || "?") +
      " · embeddings:" + (c.embeddings ? "✓" : "✗");
  }

  function paintNvidia(nvidia) {
    var active = $("active-rows");
    active.innerHTML = "";
    ((nvidia || {}).active_models || []).forEach(function (item) {
      var health = keyValue(item.health);
      var base = keyValue(item.baseline);
      var row = document.createElement("tr");
      row.innerHTML =
        '<td class="num">' + esc(item.model) + "</td>" +
        "<td>" + pill(health.status || "unverified", statusKind(health.status)) + "</td>" +
        '<td class="muted">' + esc(capsText(item.capabilities)) + "</td>" +
        '<td class="num">' + fmt(base.total_tokens) + "</td>" +
        "<td>" + (health.error_class ? pill(health.error_class, "bad") : '<span class="muted">—</span>') + "</td>" +
        '<td class="num">' + esc(health.last_success_at || "—") + "</td>" +
        '<td class="num">' + esc(untilText(health.next_revalidation_at)) + "</td>";
      active.appendChild(row);
    });
    var diag = $("diag-rows");
    diag.innerHTML = "";
    ((nvidia || {}).diagnostic_models || []).forEach(function (item) {
      var health = keyValue(item.health);
      var row = document.createElement("tr");
      row.innerHTML =
        '<td class="num">' + esc(item.model) + "</td>" +
        '<td class="num">' + esc(item.failure_class) + "</td>" +
        "<td>" + pill(health.status || "unavailable", statusKind(health.status)) + "</td>" +
        '<td class="muted">' + esc(health.error_class || "") + "</td>" +
        '<td class="num">' + esc(untilText(health.next_revalidation_at)) + "</td>";
      diag.appendChild(row);
    });
    var discovery = keyValue((nvidia || {}).discovery);
    var reval = keyValue((nvidia || {}).revalidation);
    var rstate = keyValue(reval.state);
    $("discovery-line").textContent =
      "discovery آخرین بار: " + (discovery.last_check_at || "—") +
      " · listed: " + fmt(discovery.listed_count) +
      " · revalidation: " + (reval.enabled ? "روشن" : "خاموش") +
      " (هر " + fmt(reval.interval_s) + "s، دستهٔ " + fmt(reval.batch) + ")" +
      " · آخرین بازبینی: " + (rstate.last_tick_at || "—") +
      " (" + (rstate.last_tick_probes || 0) + " کاوش)" +
      ((nvidia || {}).baseline ? " · پایهٔ تست: " + ((nvidia.baseline).measured_at || "") : "");
  }

  function paintModelsSelect(nvidia) {
    var select = $("model");
    var current = select.value;
    select.innerHTML = '<option value="">خودکار (بر اساس task)</option>';
    var groupActive = document.createElement("optgroup");
    groupActive.label = "فعال (۷)";
    ((nvidia || {}).active_models || []).forEach(function (item) {
      var option = document.createElement("option");
      option.value = item.model;
      option.textContent = item.model;
      groupActive.appendChild(option);
    });
    select.appendChild(groupActive);
    var groupDiag = document.createElement("optgroup");
    groupDiag.label = "تشخیصی (۲۶ — فقط آزمایشی)";
    ((nvidia || {}).diagnostic_models || []).forEach(function (item) {
      var option = document.createElement("option");
      option.value = item.model;
      option.textContent = item.model + " · " + item.failure_class;
      groupDiag.appendChild(option);
    });
    select.appendChild(groupDiag);
    if (current) { select.value = current; }
  }

  function paintHistory(sources) {
    var rows = [];
    (sources || []).forEach(function (src) {
      (src.runs_history || []).forEach(function (item) {
        rows.push({ at: String(item.at || ""), provider: String(item.provider || src.provider), model: String(item.model || ""), kind: String(item.kind || ""), usage: keyValue(item.usage), ok: !!item.ok, ms: item.elapsed_ms });
      });
    });
    rows.sort(function (a, b) { return (a.at < b.at) ? 1 : (a.at > b.at ? -1 : 0); });
    var body = $("history-rows");
    body.innerHTML = "";
    if (!rows.length) {
      body.innerHTML = '<tr><td colspan="7" class="muted">هنوز اجرایی ثبت نشده است.</td></tr>';
      return;
    }
    rows.slice(0, 30).forEach(function (row) {
      var tr = document.createElement("tr");
      tr.innerHTML =
        '<td class="num">' + esc(row.at) + "</td>" +
        "<td>" + esc(row.provider) + "</td>" +
        '<td class="num">' + esc(row.model) + "</td>" +
        "<td>" + esc(row.kind) + "</td>" +
        '<td class="num">' + fmt(row.usage.total_tokens) + "</td>" +
        '<td class="num">' + fmt(row.ms) + "</td>" +
        "<td>" + (row.ok ? pill("موفق", "ok") : pill("ناموفق", "bad")) + "</td>";
      body.appendChild(tr);
    });
  }

  function applySnapshot(snap) {
    snap = snap || {};
    $("note").textContent = snap.note || "";
    paintTotals(snap.totals || {});
    paintSources(snap.sources || []);
    paintNvidia(snap.nvidia || {});
    paintModelsSelect(snap.nvidia || {});
    paintHistory(snap.sources || []);
    var box = $("prompt-box");
    if (box && !box.value) { box.value = String(snap.prompt || ""); }
    var configured = (snap.sources || []).filter(function (s) { return s.configured; });
    var dot = $("dot");
    if (configured.length) {
      dot.className = "dot ok";
      $("status").textContent = "آماده — " + configured.map(function (s) { return s.title; }).join(" + ");
    } else {
      dot.className = "dot warn";
      $("status").textContent = "هیچ کلیدی ثبت نشده (AIGAMERIA_DEEPSEEK_API_KEY / AIGAMERIA_NVIDIA_API_KEY)";
    }
  }

  async function loadSnapshot() {
    try {
      var out = await getJson("api/v1/free-tokens");
      if (out.status === 200) {
        applySnapshot(out.data || {});
        return;
      }
      var data = out.data || {};
      $("status").textContent = "وضعیت: " + String(data.error || data.detail || ("HTTP " + out.status));
    } catch (e) {
      $("status").textContent = "خواندن وضعیت ناموفق بود: " + String((e && e.message) || e);
    }
  }

  function adminHeaders(base) {
    var headers = base || {};
    var token = "";
    try { token = sessionStorage.getItem("aigameria.admin") || ""; } catch (e) { token = ""; }
    if (token) { headers["X-Admin-Token"] = token; }
    return headers;
  }

  async function adminFetch(path, options) {
    var tried = 0;
    while (true) {
      var opts = options || {};
      opts.headers = adminHeaders(opts.headers || { Accept: "application/json" });
      var res = await fetch(path, opts);
      if (res.status === 401 && tried === 0) {
        var given = window.prompt("رمز ادمین (X-Admin-Token) را وارد کن:");
        if (given) {
          try { sessionStorage.setItem("aigameria.admin", given); } catch (e) { /* ignore */ }
          tried = 1;
          continue;
        }
      }
      var data = null;
      try { data = await res.json(); } catch (e) { data = { ok: false, error: "bad json" }; }
      if ((res.status === 401 || res.status === 403) && data && data.detail) {
        data = { ok: false, error: String(data.detail) };
      }
      return { status: res.status, data: data || {} };
    }
  }

  async function getJson(path) {
    return adminFetch(path, { method: "GET" });
  }

  async function postJson(path, body) {
    var options = { method: "POST", headers: { "Content-Type": "application/json", Accept: "application/json" } };
    if (body !== undefined) { options.body = JSON.stringify(body); }
    return adminFetch(path, options);
  }

  function showAction(title, data) {
    $("action-out").innerHTML = '<div class="muted" style="margin-bottom:6px">' + esc(title) + "</div><pre>" + esc(JSON.stringify(data, null, 2)) + "</pre>";
  }

  async function checkLive() {
    var button = $("check-btn");
    button.disabled = true;
    try {
      var out = await postJson("api/v1/free-tokens/check");
      showAction("بررسی زندهٔ ارائه‌دهنده‌ها", out.data);
      await loadSnapshot();
    } catch (e) {
      showAction("خطای بررسی زنده", { error: String((e && e.message) || e) });
    } finally { button.disabled = false; }
  }

  async function revalidateNow() {
    var button = $("reval-btn");
    button.disabled = true;
    try {
      var out = await postJson("api/v1/free-tokens/revalidate");
      showAction("نتیجهٔ یک نوبت بازبینی", out.data);
      await loadSnapshot();
    } catch (e) {
      showAction("خطای بازبینی", { error: String((e && e.message) || e) });
    } finally { button.disabled = false; }
  }

  async function verifyNvidia() {
    var button = $("verify-btn");
    button.disabled = true;
    $("run-state").textContent = "تأیید زندهٔ NVIDIA در حال اجراست (۷ درخواست واقعی)…";
    try {
      var out = await postJson("api/v1/free-tokens/verify");
      var data = out.data || {};
      var html = [];
      html.push('<div style="margin-bottom:6px">' + (data.ok ? pill("تأیید شد", "ok") : pill("ناموفق", "bad")) +
        ' <span class="muted num">' + fmt(data.elapsed_ms) + " ms</span></div>");
      var checks = data.checks || [];
      if (checks.length) {
        html.push('<div class="scroll"><table><thead><tr><th>check</th><th>نتیجه</th><th>جزئیات</th></tr></thead><tbody>');
        checks.forEach(function (c) {
          html.push("<tr><td>" + esc(c.check || "") + "</td><td>" + (c.ok ? pill("PASS", "ok") : pill("FAIL", "bad")) + '</td><td class="muted num">' + esc(JSON.stringify(c)) + "</td></tr>");
        });
        html.push("</tbody></table></div>");
      }
      var models = data.models || [];
      if (models.length) {
        html.push('<div class="scroll" style="margin-top:10px"><table><thead><tr><th>مدل</th><th>نتیجه</th><th>prompt</th><th>completion</th><th>reasoning</th><th>cached</th><th>total</th><th>ms</th><th>visible</th></tr></thead><tbody>');
        models.forEach(function (m) {
          var u = keyValue(m.usage);
          html.push("<tr><td class=\"num\">" + esc(m.model) + "</td><td>" + (m.ok ? pill("OK", "ok") : pill("FAIL", "bad")) +
            '</td><td class="num">' + fmt(u.prompt_tokens) + '</td><td class="num">' + fmt(u.completion_tokens) +
            '</td><td class="num">' + fmt(u.reasoning_tokens) + '</td><td class="num">' + fmt(u.cached_tokens) +
            '</td><td class="num">' + fmt(u.total_tokens) + '</td><td class="num">' + fmt(m.elapsed_ms) +
            '</td><td class="num">' + fmt(m.visible_chars) + (m.reasoning_only ? " (فقط فکر)" : "") + "</td></tr>");
        });
        html.push("</tbody></table></div>");
      }
      html.push('<details style="margin-top:10px"><summary class="muted">JSON کامل</summary><pre>' + esc(JSON.stringify(data, null, 2)) + "</pre></details>");
      $("run-card").hidden = false;
      $("run-meta").textContent = "NVIDIA verify";
      $("run-summary").textContent = data.ok ? "تأیید زنده انجام شد" : "تأیید زنده ناموفق بود";
      $("run-body").innerHTML = html.join("");
      $("run-state").textContent = data.ok ? "تأیید زنده انجام شد" : "تأیید زنده ناموفق بود";
      await loadSnapshot();
    } catch (e) {
      $("run-state").textContent = "خطای تأیید زنده: " + String((e && e.message) || e);
    } finally { button.disabled = false; }
  }

  function answerHtml(answer) {
    var a = (answer && typeof answer === "object") ? answer : {};
    var out = [];
    if (a.summary) { out.push("<p>" + esc(a.summary) + "</p>"); }
    if (a.best) { out.push("<p><b>بهترین پیشنهاد:</b> " + esc(a.best) + "</p>"); }
    if (a.offers && a.offers.length) {
      out.push('<div class="offers">');
      a.offers.forEach(function (offer) {
        if (!offer || typeof offer !== "object") { return; }
        var parts = [];
        parts.push("<b>" + esc(offer.provider || "—") + "</b> — " + esc(offer.what || ""));
        if (offer.amount) { parts.push('<div>مقدار: <span class="num">' + esc(offer.amount) + "</span></div>"); }
        if (offer.how) { parts.push("<div>روش گرفتن: " + esc(offer.how) + "</div>"); }
        if (offer.expires) { parts.push("<div>انقضا / محدودیت: " + esc(offer.expires) + "</div>"); }
        if (offer.requires_card === true) { parts.push('<div class="muted">کارت بانکی لازم است</div>'); }
        if (offer.requires_card === false) { parts.push('<div class="muted">بدون کارت بانکی</div>'); }
        if (offer.confidence) { parts.push('<div class="muted">اعتماد: ' + esc(offer.confidence) + "</div>"); }
        var link = safeUrl(offer.link);
        if (link) {
          parts.push('<div><a href="' + esc(link) + '" target="_blank" rel="noreferrer noopener">' + esc(link) + "</a></div>");
        }
        out.push('<div class="offer">' + parts.join("") + "</div>");
      });
      out.push("</div>");
    }
    if (a.steps && a.steps.length) {
      out.push('<div style="margin-top:10px"><b>مراحل:</b><ol>');
      a.steps.forEach(function (step) { out.push("<li>" + esc(step) + "</li>"); });
      out.push("</ol></div>");
    }
    if (a.notes) { out.push('<p class="muted">' + esc(a.notes) + "</p>"); }
    if (a.sources && a.sources.length) {
      out.push('<div style="margin-top:10px"><b>منابع:</b><ul>');
      a.sources.forEach(function (source) {
        var link = safeUrl(source && source.url);
        if (!link) { return; }
        out.push('<li><a href="' + esc(link) + '" target="_blank" rel="noreferrer noopener">' + esc(source.title || link) + "</a></li>");
      });
      out.push("</ul></div>");
    }
    return out.join("");
  }

  function attemptsTable(attempts) {
    if (!attempts || !attempts.length) { return ""; }
    var html = ['<div class="scroll"><table><thead><tr><th>#</th><th>منبع</th><th>مدل</th><th>نتیجه</th><th>prompt</th><th>completion</th><th>reasoning</th><th>cached</th><th>total</th><th>ms</th><th>ثبت شد</th><th>جزئیات</th></tr></thead><tbody>'];
    attempts.forEach(function (item) {
      var u = keyValue(item.usage);
      html.push(
        '<tr><td class="num">' + esc(item.attempt || "") + "</td><td>" + esc(item.provider || "") + "</td>" +
        '<td class="num">' + esc(item.model || "") + "</td>" +
        "<td>" + (item.ok ? pill("OK", "ok") : pill(item.error_class || "FAIL", "bad")) + "</td>" +
        '<td class="num">' + fmt(u.prompt_tokens) + '</td><td class="num">' + fmt(u.completion_tokens) +
        '</td><td class="num">' + fmt(u.reasoning_tokens) + '</td><td class="num">' + fmt(u.cached_tokens) +
        '</td><td class="num">' + fmt(u.total_tokens) + '</td><td class="num">' + fmt(item.elapsed_ms) +
        '</td><td class="num">' + (item.recorded ? "✓" : "—") + '</td><td class="muted">' + esc(item.error || "") + "</td></tr>"
      );
    });
    html.push("</tbody></table></div>");
    return html.join("");
  }

  function paintRun(data) {
    data = data || {};
    $("run-card").hidden = false;
    var ok = data.ok === true;
    $("run-state").textContent = ok
      ? ("انجام شد — " + String(data.provider || "") + " / " + String(data.model || ""))
      : ("خطا: " + String(data.message || data.error || "failed"));
    $("run-meta").textContent = String(data.provider || "") + " · " + String(data.model || "") + " · " + fmt(data.elapsed_ms) + " ms";
    var parts = [];
    parts.push('<p style="margin:4px 0">' + (ok ? pill("موفق", "ok") : pill(String(data.error || "failed"), "bad")) +
      ' <span class="muted">provider: ' + esc(data.provider || "—") + " · model: " + esc(data.model || "—") +
      " · task: " + esc(data.task || "chat") + " · failover از: " + esc((data.failover_from || []).join(" → ") || "—") + "</span></p>");
    parts.push(attemptsTable(data.attempts || []));
    var u = keyValue(data.usage);
    parts.push('<div class="grid" style="margin-top:10px">' +
      '<div class="metric total"><div class="label">توکن این اجرا (دقیق)</div><div class="value">' + fmt(u.total_tokens) + "</div></div>" +
      '<div class="metric"><div class="label">prompt</div><div class="value">' + fmt(u.prompt_tokens) + "</div></div>" +
      '<div class="metric"><div class="label">completion</div><div class="value">' + fmt(u.completion_tokens) + "</div></div>" +
      '<div class="metric"><div class="label">reasoning</div><div class="value">' + fmt(u.reasoning_tokens) + "</div></div>" +
      '<div class="metric"><div class="label">cached</div><div class="value">' + fmt(u.cached_tokens) + "</div></div>" +
      "</div>");
    if (data.reasoning_only) {
      parts.push('<p class="muted">متن قابل نمایش خالی است؛ همهٔ خروجی در توکن‌های فکر (reasoning) مصرف شد و به‌عنوان متن قابل نمایش گزارش نمی‌شود.</p>');
    }
    if (data.text) {
      parts.push('<div style="margin-top:10px"><div class="muted">متن قابل نمایش مدل</div><pre>' + esc(String(data.text).slice(0, 4000)) + "</pre></div>");
    }
    if (data.answer && typeof data.answer === "object" && Object.keys(data.answer).length) {
      parts.push('<div style="margin-top:10px">' + answerHtml(data.answer) + "</div>");
    }
    if (data.skipped && data.skipped.length) {
      parts.push('<details style="margin-top:10px"><summary class="muted">مدل‌های ردشده در مسیریابی</summary><pre>' + esc(JSON.stringify(data.skipped, null, 2)) + "</pre></details>");
    }
    parts.push('<details style="margin-top:10px"><summary class="muted">JSON کامل</summary><pre>' + esc(JSON.stringify(data, null, 2)) + "</pre></details>");
    $("run-body").innerHTML = parts.join("");
  }

  async function runAgent() {
    var button = $("run-btn");
    button.disabled = true;
    $("run-state").textContent = "در حال اجرا…";
    try {
      var body = {
        prompt: $("prompt-box").value,
        provider: $("provider").value,
        task: $("task").value,
        failover: $("failover").checked
      };
      var model = $("model").value;
      if (model) { body.model = model; }
      var maxTokens = $("max-tokens").value;
      if (maxTokens) { body.max_tokens = Number(maxTokens); }
      var out = await postJson("api/v1/free-tokens/run", body);
      paintRun(out.data || {});
      await loadSnapshot();
    } catch (e) {
      $("run-state").textContent = "اجرا ناموفق بود: " + String((e && e.message) || e);
    } finally { button.disabled = false; }
  }

  async function buildEmail() {
    var button = $("email-btn");
    button.disabled = true;
    try {
      var out = await getJson("api/v1/free-tokens/email");
      var data = out.data || {};
      if (out.status !== 200 || !data.ok) {
        $("email-note").textContent = String(data.message || data.error || "ایمیل ساخته نشد");
        return;
      }
      $("email-note").textContent = "به: " + String(data.to || "") + " · موضوع: " + String(data.subject || "");
      var pre = $("email-text");
      pre.hidden = false;
      pre.textContent = String(data.text || "");
      var link = $("mail-link");
      link.hidden = false;
      link.href = String(data.mailto || "#");
    } catch (e) {
      $("email-note").textContent = "ساخت ایمیل ناموفق بود: " + String((e && e.message) || e);
    } finally { button.disabled = false; }
  }

  $("run-btn").addEventListener("click", runAgent);
  $("email-btn").addEventListener("click", buildEmail);
  $("check-btn").addEventListener("click", checkLive);
  $("reval-btn").addEventListener("click", revalidateNow);
  $("verify-btn").addEventListener("click", verifyNvidia);
  loadSnapshot();
})();
</script>
</body>
</html>
"""
