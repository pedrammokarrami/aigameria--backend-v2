"""The «مخزن توکن‌های رایگان» page served at /free-tokens."""

FREE_TOKENS_HTML = r"""<!doctype html>
<html lang="fa" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>مخزن توکن‌های رایگان — Free Tokens Repository</title>
<style>
:root{color-scheme:dark}
*{box-sizing:border-box}
body{margin:0;padding:18px;font:14px/1.7 ui-sans-serif,system-ui,-apple-system,"Segoe UI",Tahoma,sans-serif;background:radial-gradient(1200px 700px at 50% -10%,#12324a 0%,#070b10 62%);color:#e6edf3;min-height:100vh}
.wrap{max-width:980px;margin:0 auto;display:flex;flex-direction:column;gap:14px}
.head{display:flex;align-items:flex-end;justify-content:space-between;gap:10px;flex-wrap:wrap}
h1{font-size:22px;margin:0}
h2{font-size:15px;margin:0 0 8px}
.sub{color:#8fa3b6;font-size:12px;letter-spacing:.06em;text-transform:uppercase}
.glass{background:linear-gradient(180deg,rgba(20,32,45,.72),rgba(10,16,24,.66));border:1px solid rgba(120,180,230,.18);border-radius:16px;padding:14px;backdrop-filter:blur(14px);box-shadow:0 18px 50px rgba(0,0,0,.35)}
.status{display:flex;gap:10px;align-items:center;flex-wrap:wrap;font-size:12px;color:#9db2c7}
.dot{width:9px;height:9px;border-radius:50%;background:#64748b;display:inline-block}
.dot.ok{background:#4ade80;box-shadow:0 0 10px #4ade80}
.dot.warn{background:#fbbf24;box-shadow:0 0 10px #fbbf24}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px}
.metric{padding:12px;border-radius:14px;background:rgba(12,20,30,.6);border:1px solid rgba(120,180,230,.14)}
.metric .label{font-size:11px;color:#8fa3b6;margin-bottom:4px}
.metric .value{font:600 20px/1.2 ui-monospace,SFMono-Regular,Menlo,monospace;direction:ltr;text-align:right;color:#dff3ff}
.metric.total{border-color:rgba(90,220,255,.5);box-shadow:0 0 22px rgba(70,200,255,.18)}
.metric.total .value{font-size:28px;color:#a9ecff}
textarea{width:100%;min-height:170px;background:rgba(6,12,18,.75);color:#dbe9f5;border:1px solid rgba(120,180,230,.22);border-radius:12px;padding:10px;font:12px/1.6 ui-monospace,Menlo,monospace;resize:vertical;direction:ltr;text-align:left}
.row{display:flex;gap:10px;flex-wrap:wrap;align-items:center;margin-top:10px}
button{border:1px solid rgba(120,200,250,.35);background:linear-gradient(180deg,rgba(40,110,160,.75),rgba(20,60,95,.75));color:#eaf6ff;border-radius:10px;padding:9px 14px;font:600 13px/1 inherit;cursor:pointer}
button.ghost{background:transparent}
button:disabled{opacity:.45;cursor:wait}
select{background:rgba(6,12,18,.75);color:#dbe9f5;border:1px solid rgba(120,180,230,.22);border-radius:10px;padding:8px}
a{color:#7ad7ff}
pre{margin:0;white-space:pre-wrap;overflow-wrap:anywhere;font:12px/1.6 ui-monospace,Menlo,monospace;direction:ltr;text-align:left;background:rgba(6,12,18,.7);border:1px solid rgba(120,180,230,.14);border-radius:12px;padding:10px}
.offers{display:flex;flex-direction:column;gap:10px}
.offer{border:1px solid rgba(120,200,250,.16);border-radius:12px;padding:10px;background:rgba(8,16,24,.55);display:flex;flex-direction:column;gap:4px}
.offer b{color:#bfe9ff}
.muted{color:#8fa3b6;font-size:12px}
.history{display:flex;flex-direction:column}
.hitem{display:flex;justify-content:space-between;gap:10px;flex-wrap:wrap;border-bottom:1px solid rgba(120,180,230,.1);padding:6px 0;font-size:12px}
.num{direction:ltr;font-family:ui-monospace,Menlo,monospace}
summary{cursor:pointer}
</style>
</head>
<body>
<div class="wrap">
  <div class="head">
    <div>
      <h1>مخزن توکن‌های رایگان</h1>
      <div class="sub">Free Tokens Repository · DeepSeek deep-search agent</div>
    </div>
    <div class="status"><span id="dot" class="dot"></span><span id="status">در حال خواندن…</span></div>
  </div>

  <section class="glass">
    <div class="grid">
      <div class="metric total"><div class="label">کل توکن‌های بدست‌آمده (دقیق)</div><div class="value" id="m-total">0</div></div>
      <div class="metric"><div class="label">ورودی (prompt)</div><div class="value" id="m-prompt">0</div></div>
      <div class="metric"><div class="label">خروجی (completion)</div><div class="value" id="m-completion">0</div></div>
      <div class="metric"><div class="label">ورودی از کش</div><div class="value" id="m-hit">0</div></div>
      <div class="metric"><div class="label">توکن فکر (thinking)</div><div class="value" id="m-thinking">0</div></div>
      <div class="metric"><div class="label">جستجوهای وب</div><div class="value" id="m-searches">0</div></div>
      <div class="metric"><div class="label">صفحه‌های خوانده‌شده</div><div class="value" id="m-fetches">0</div></div>
      <div class="metric"><div class="label">اجراها</div><div class="value" id="m-runs">0</div></div>
    </div>
    <p class="muted" id="model-line"></p>
  </section>

  <section class="glass">
    <div class="muted" style="margin-bottom:6px">پرامپت جستجوی عمیق (قابل ویرایش)</div>
    <textarea id="prompt-box" spellcheck="false" placeholder="پرامپت جستجوی عمیق"></textarea>
    <div class="row">
      <select id="lang" aria-label="زبان پاسخ">
        <option value="fa">فارسی</option>
        <option value="en">English</option>
      </select>
      <button id="run-btn" type="button">اجرای جستجوی عمیق</button>
      <button id="email-btn" type="button" class="ghost">ساخت ایمیل گزارش</button>
      <span class="muted" id="run-state"></span>
    </div>
  </section>

  <section class="glass" id="run-card" hidden>
    <div class="head">
      <h2>نتیجهٔ آخرین اجرا</h2>
      <span class="muted num" id="run-meta"></span>
    </div>
    <div class="grid" id="run-usage" style="margin-top:10px"></div>
    <div id="run-body" style="margin-top:12px"></div>
  </section>

  <section class="glass">
    <h2>ایمیل گزارش</h2>
    <p class="muted" id="email-note">هنوز ایمیلی ساخته نشده است.</p>
    <pre id="email-text" hidden style="direction:rtl;text-align:right"></pre>
    <div class="row"><a id="mail-link" href="#" hidden>باز کردن در برنامهٔ ایمیل</a></div>
  </section>

  <section class="glass">
    <h2>اجراهای اخیر</h2>
    <div class="history" id="history"><span class="muted">خالی</span></div>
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

  function paintMetrics(totals) {
    var t = totals || {};
    $("m-total").textContent = fmt(t.total_tokens);
    $("m-prompt").textContent = fmt(t.prompt_tokens);
    $("m-completion").textContent = fmt(t.completion_tokens);
    $("m-hit").textContent = fmt(t.cache_hit_tokens);
    $("m-thinking").textContent = fmt(t.reasoning_tokens);
    $("m-searches").textContent = fmt(t.searches);
    $("m-fetches").textContent = fmt(t.fetches);
    $("m-runs").textContent = fmt(t.runs);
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
        if (offer.amount) {
          parts.push('<div>مقدار: <span class="num">' + esc(offer.amount) + "</span></div>");
        }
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
    out.push('<details style="margin-top:10px"><summary class="muted">JSON پاسخ</summary><pre>' + esc(JSON.stringify(a, null, 2)) + "</pre></details>");
    return out.join("");
  }

  function paintRun(status, data) {
    data = data || {};
    $("run-card").hidden = false;
    var ok = status === 200 && data.ok !== false;
    var note = ok ? "انجام شد" : ("خطا: " + String(data.message || data.error || ("HTTP " + status)));
    $("run-state").textContent = note;
    $("run-meta").textContent = String(data.model || "") + " · " + fmt(data.elapsed_ms) + " ms";
    var usage = data.usage || {};
    var cells = [
      ["total_tokens", "کل توکن این اجرا"],
      ["prompt_tokens", "ورودی"],
      ["completion_tokens", "خروجی"],
      ["cache_hit_tokens", "ورودی از کش"],
      ["cache_miss_tokens", "ورودی بدون کش"],
      ["reasoning_tokens", "توکن فکر"],
      ["searches", "جستجو"],
      ["fetches", "خواندن صفحه"]
    ];
    var grid = $("run-usage");
    grid.innerHTML = "";
    cells.forEach(function (cell) {
      var box = document.createElement("div");
      box.className = "metric";
      box.innerHTML = '<div class="label">' + esc(cell[1]) + '</div><div class="value">' + fmt(usage[cell[0]]) + "</div>";
      grid.appendChild(box);
    });
    var trace = data.trace || {};
    var body = [];
    if (!ok) { body.push("<pre>" + esc(note) + "</pre>"); }
    if (data.answer && typeof data.answer === "object" && Object.keys(data.answer).length) {
      body.push(answerHtml(data.answer));
    }
    if (trace.queries && trace.queries.length) {
      body.push('<div style="margin-top:10px"><b>پرس‌وجوها:</b> <span class="num">' + esc(trace.queries.join(" · ")) + "</span></div>");
    }
    $("run-body").innerHTML = body.join("");
  }

  function paintHistory(runs) {
    var box = $("history");
    box.innerHTML = "";
    if (!runs || !runs.length) {
      box.innerHTML = '<span class="muted">هنوز اجرایی ثبت نشده است.</span>';
      return;
    }
    runs.slice().reverse().forEach(function (item) {
      var usage = (item && item.usage) || {};
      var row = document.createElement("div");
      row.className = "hitem";
      row.innerHTML =
        '<span class="num">' + esc(item.at || "") + "</span>" +
        '<span class="num">' + fmt(usage.total_tokens) + " توکن</span>" +
        '<span class="num">' + fmt(item.elapsed_ms) + " ms</span>" +
        '<span class="muted">' + (item.ok ? "موفق" : "ناموفق") + "</span>";
      box.appendChild(row);
    });
  }

  function applyState(state) {
    state = state || {};
    paintMetrics(state.totals || {});
    var dot = $("dot");
    if (state.configured) {
      dot.className = "dot ok";
      $("status").textContent = "کلید DeepSeek ثبت است";
    } else {
      dot.className = "dot warn";
      $("status").textContent = "کلید DeepSeek ثبت نشده است — AIGAMERIA_DEEPSEEK_API_KEY";
    }
    $("model-line").textContent = "مدل: " + String(state.model || "") + " · بخش: " + String(state.section || "");
    var box = $("prompt-box");
    if (box && !box.value) { box.value = String(state.prompt || ""); }
    paintHistory(state.runs || []);
  }

  async function loadState() {
    try {
      var res = await fetch("api/v1/free-tokens", { headers: { Accept: "application/json" } });
      var state = await res.json();
      applyState(state);
    } catch (e) {
      $("status").textContent = "خواندن وضعیت ناموفق بود: " + String((e && e.message) || e);
    }
  }

  async function runAgent() {
    var button = $("run-btn");
    button.disabled = true;
    $("run-state").textContent = "در حال اجرا… جستجوی عمیق DeepSeek ممکن است یک تا دو دقیقه طول بکشد";
    try {
      var res = await fetch("api/v1/free-tokens/run", {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify({ prompt: $("prompt-box").value, language: $("lang").value })
      });
      var data = await res.json();
      paintRun(res.status, data);
      await loadState();
    } catch (e) {
      $("run-state").textContent = "اجرا ناموفق بود: " + String((e && e.message) || e);
    } finally {
      button.disabled = false;
    }
  }

  async function buildEmail() {
    var button = $("email-btn");
    button.disabled = true;
    try {
      var res = await fetch("api/v1/free-tokens/email", { headers: { Accept: "application/json" } });
      var data = await res.json();
      if (!data.ok) {
        $("email-note").textContent = String(data.message || "ایمیل ساخته نشد");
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
    } finally {
      button.disabled = false;
    }
  }

  $("run-btn").addEventListener("click", runAgent);
  $("email-btn").addEventListener("click", buildEmail);
  loadState();
})();
</script>
</body>
</html>
"""
