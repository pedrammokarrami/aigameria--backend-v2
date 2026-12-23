# Aigameria ADK Backend

Standalone, **$0-cost** gaming coach microservice: internal DeepSearch + a Google ADK
gaming specialist agent + a keyless model bridge pool, behind a multi-tier cache.
Runs completely isolated from `gaming-ai-router` (own folder, own Compose project,
own Redis, own loopback port `8095`, own Nginx route `/aigameria-ai/api/v1/`).

It also carries **«مخزن توکن‌های رایگان» (Free Tokens Repository)** — a separate
section at `/free-tokens` whose agent is the newest DeepSeek model, talking to
DeepSeek only with the visitor's own key (`AIGAMERIA_DEEPSEEK_API_KEY`). That key
is optional: empty keeps the service keyless and the section reports no numbers.

## Architecture

```
client ──► Nginx /aigameria-ai/api/v1/ask
              │
              ▼
        FastAPI (uvicorn, async, port 8095)
              │
        language detect ──► English normalization (cache-key sharing)
              │
        cache tier 1: in-memory LRU (sub-50ms repeats)
        cache tier 2: Redis  aigameria_adk:*  (exact + shared English bundle)
        singleflight: one upstream run shared by all identical concurrent asks
              │
        DeepSearch (keyless: DDGS/DDG-HTML + httpx + BeautifulSoup)
              │        query expansion, page extraction, dedupe, capped context
              ▼
        Google ADK agent (LiteLlm → local OpenAI-compatible layer → bridge pool)
              │        iterative follow-up search when steps are missing
              ▼
        structured JSON (game, topic, summary, steps, loadout_or_settings,
                         pro_tips, sources, language) + markdown
              │
        translate back into the user's exact language (gaming terms preserved)
```

### Anti-rate-limit & speed stack

| Layer | File | What it does |
|---|---|---|
| LRU + Redis answer cache | `app/cache.py` | Exact + normalized keys, 24h answers / 6h shared English bundle, isolated `aigameria_adk:` namespace |
| Request coalescing | `app/singleflight.py` | Identical simultaneous questions run upstream **once**; all waiters share the result |
| Bridge pool | `app/router.py` | Pollinations (OpenAI-compatible), DuckDuckGo AI Chat (`x-vqd-4`), Pollinations text GET, optional local OpenAI-compatible endpoints; UA/session rotation, timeouts, circuit breakers, instant failover |
| Language core | `app/translator.py` | Detect `fa/en/ar/es/fr/de/ru/tr/pt/it/zh/ja/ko/hi/…`; normalize to English for search + cache; translate the answer back through a keyless chain — self-hosted **LibreTranslate** (Compose) → `translate.googleapis.com/translate_a/single` → SimplyTranslate → Argos → Lingva → short Pollinations → deep-translator → bridge — with `L1 R2 FPS DPS FOV ADS DPI` masked so they survive |
| DeepSearch | `app/deep_search.py` | Multi-angle query expansion incl. `site:reddit.com` gaming-subreddit queries, keyless search (DDGS with DuckDuckGo HTML fallback), page fetch + extraction (Reddit rewritten to `old.reddit.com`), line scoring for concrete steps/numbers, dedupe, context cap, verified `sources` |
| ADK agent | `app/adk_agent.py` | `LlmAgent` + `Runner` with the Aigameria Gaming Coach persona, `follow_up_search` tool, JSON contract, router fallback if ADK is unavailable |

## API

| Method | Path (public) | Path (container) | Purpose |
|---|---|---|---|
| GET | `/aigameria-ai/health` | `/health` | Health + redis + bridge circuit state |
| POST | `/aigameria-ai/api/v1/ask` | `/api/v1/ask` | Gaming coach answer |
| GET | `/aigameria-ai/free-tokens` | `/free-tokens` | «مخزن توکن‌های رایگان» page |
| GET | `/aigameria-ai/api/v1/free-tokens` | `/api/v1/free-tokens` | Exact DeepSeek token totals + recent runs |
| POST | `/aigameria-ai/api/v1/free-tokens/run` | `/api/v1/free-tokens/run` | One deep-search run of the DeepSeek agent |
| GET | `/aigameria-ai/api/v1/free-tokens/email` | `/api/v1/free-tokens/email` | Email draft with the exact totals (nothing sent) |
| POST | internal only | `/v1/chat/completions` | OpenAI-compatible layer for the ADK model |
| GET | internal only | `/v1/models` | Model list for the ADK layer |
| GET | internal only | `/docs` | OpenAPI docs |

### `POST /api/v1/ask`

```json
{
  "question": "چطور بهترین تنظیمات حساسیت و لوداوت را در Warzone تنظیم کنم؟",
  "game": "Call of Duty Warzone",
  "topic": "best settings",
  "language": null,
  "include_sources": true,
  "use_cache": true
}
```

Response:

```json
{
  "ok": true,
  "cached": false,
  "cache_tier": "miss",
  "elapsed_ms": 8421,
  "answer_language": "fa",
  "query_english": "How do I set the best sensitivity settings and loadout in Warzone?",
  "markdown": "## Call of Duty Warzone — بهترین تنظیمات ...",
  "structured": {
    "game": "Call of Duty Warzone",
    "topic": "بهترین تنظیمات",
    "summary": "...",
    "steps": ["...", "..."],
    "loadout_or_settings": ["...", "..."],
    "pro_tips": ["..."],
    "sources": [{"title": "...", "url": "https://..."}],
    "language": "fa"
  }
}
```

`cache_tier` is one of `memory`, `redis`, `redis-shared`, `singleflight`, `miss`.

## Free Tokens Repository («مخزن توکن‌های رایگان»)

A section of its own at `/free-tokens` (public: `/aigameria-ai/free-tokens`).
Its agent is the newest DeepSeek model — `deepseek-flash`, served by
**DeepSeek-V4.1-Flash-1214** — called with thinking enabled and DeepSeek's own
server-side web tools (`deepseek_web_search` = deep thinking search, and
`deepseek_read_url`), so the complete deep search runs on DeepSeek's side with
the visitor's own key; this service never searches or fetches for it.

The default prompt (editable on the page, and overridable with
`AIGAMERIA_FREE_TOKENS_PROMPT` in `.env`) asks the agent for one JSON object:
free API tokens / credits / free tiers a developer can still claim today, with
the exact amount, how to claim it, the link, the expiry, whether a card is
needed, the page it was read on and its confidence.

**Exact numbers only.** Every number on the page comes from the `usage` object
of the DeepSeek response — `prompt_tokens`, `completion_tokens`,
`total_tokens`, `prompt_cache_hit_tokens`, `prompt_cache_miss_tokens`,
`completion_tokens_details.reasoning_tokens`, and the server-tool counts — and
is added as an integer to the ledger (`aigameria_adk:free_tokens:ledger` in
Redis, kept 30 days, with an in-memory fallback when Redis is down). No
estimated count is ever recorded; a generation that failed after billing (an
HTTP 200 body carrying `error` **and** `usage`) is still recorded, and a
rejected key (HTTP 401) leaves the ledger untouched.

Set the visitor's key in `.env` (Compose reads that file) or as a platform API
key for the published app:

```bash
# .env next to docker-compose.yml — the DeepSeek key from https://platform.deepseek.com/api_keys
AIGAMERIA_DEEPSEEK_API_KEY=...
```

With it empty the section stays keyless: the page says the key is not set and
`POST /api/v1/free-tokens/run` answers `ok: false`, `error: "no_key"`.

**Email.** `GET /api/v1/free-tokens/email` builds a ready draft — to
`AIGAMERIA_FREE_TOKENS_EMAIL` (default `tokens@aigameria.com`), subject with
the exact total, body with every exact counter and the last five runs — and a
`mailto:` link. The server sends nothing by mail; the page shows the draft and
the link opens it in the visitor's mail app.

```bash
curl -s https://<domain>/aigameria-ai/free-tokens | head
curl -s https://<domain>/aigameria-ai/api/v1/free-tokens | jq .totals
curl -s -X POST https://<domain>/aigameria-ai/api/v1/free-tokens/run \
  -H 'Content-Type: application/json' -d '{"language":"fa"}' | jq .usage, .totals
```

A deep search run takes up to ~180s (`AIGAMERIA_DEEPSEEK_TIMEOUT`); the Nginx
snippet gives `/aigameria-ai/api/v1/free-tokens/` a 200s read timeout. Re-copy
`deploy/nginx/aigameria-ai.conf` and reload Nginx once for the new routes.

## Deploy on the VPS (isolated from gaming-ai-router)

Everything lives in `/opt/aigameria-adk-backend`, in its own Compose project
(`aigameria-adk`), its own Redis container and loopback port `8095`.

The container honours `$PORT`. Compose pins `PORT=8095`; on the app platform
(Cloud Run behind Publish) the platform supplies `PORT=8080`, which is what the
startup probe checks, so publishing works without a fixed port in the image.

Compose also starts `aigameria-adk-libretranslate` (internal only, no published
port) so `fa`/`ar`/`es` translations never depend on public rate limits. The
first boot downloads the Argos models for `en,fa,ar,es` (a few hundred MB) into
the `aigameria-adk-lt-data` volume and needs ~1 GB RAM; after that it is offline
and keyless. Point `AIGAMERIA_LIBRETRANSLATE_URL` elsewhere if you prefer.

```bash
# 1. put this repository on the VPS
sudo git clone <this-repo-url> /opt/aigameria-adk-backend
cd /opt/aigameria-adk-backend

# 2. one-shot deploy: build, start, wait for /health, install Nginx snippet, smoke test
sudo bash scripts/deploy_vps.sh
```

Then add the route to the existing TLS vhost once:

```bash
sudo nano /etc/nginx/sites-available/aipetros
# inside the server { ... } that listens on 443, add:
#   include /etc/nginx/snippets/aigameria-ai.conf;

sudo nginx -t && sudo systemctl reload nginx
```

Verify:

```bash
curl -s https://<domain>/aigameria-ai/health | jq
curl -s -X POST https://<domain>/aigameria-ai/api/v1/ask \
  -H 'Content-Type: application/json' \
  -d '{"question":"بهترین تنظیمات حساسیت وارزون چیست؟"}' | jq '.answer_language, .structured.steps'
python3 scripts/smoke_test.py --base https://<domain>/aigameria-ai
```

Manual control:

```bash
cd /opt/aigameria-adk-backend
sudo docker compose ps
sudo docker compose logs -f --tail=100 aigameria-adk-backend
sudo docker compose restart aigameria-adk-backend
sudo docker compose down          # stops ONLY this service
```

Nothing here touches `gaming-ai-router`: separate images, containers, network,
Redis, port and Nginx location.

## Configuration

Copy `.env.example` → `.env` and edit. Key values:

- `AIGAMERIA_REDIS_URL` — `redis://aigameria-adk-redis:6379/3` inside Compose.
- `AIGAMERIA_REDIS_PREFIX` — `aigameria_adk:` (never collides with other services).
- `AIGAMERIA_LOCAL_OPENAI_BASE` — optional free OpenAI-compatible endpoints, comma separated; tried **before** the keyless public bridges.
- `AIGAMERIA_POLLINATIONS_MODEL` — the newest model the keyless pool can ask for
  (`openai-fast`, GPT-6 Luna); what each source can and cannot serve, and why
  AIFreeForever is not one of them, is in
  [`docs/MODEL_SOURCES.md`](./docs/MODEL_SOURCES.md).
- `AIGAMERIA_ADK_ENABLED` — `false` on the 512Mi platform (ADK+LiteLlm is heavy and its model call loops back through this container); set `true` on a larger VPS, optionally with `AIGAMERIA_ADK_MODEL_BASE` pointing at an external keyless OpenAI-compatible base.
- `AIGAMERIA_CORS_ORIGINS` — `*` or a comma separated origin list.
- `AIGAMERIA_LIBRETRANSLATE_URL` — keyless LibreTranslate base URL
  (`http://aigameria-adk-libretranslate:5000` in Compose); empty falls back to
  the public keyless chain.

No paid API keys, no credit cards, no user signups are required anywhere. The
only paid provider this service can talk to is DeepSeek, and only for the Free
Tokens Repository with the visitor's own key; the `/audit` code scan stays clean
(no literal key in the code, an empty key in `.env.example`).

## Local checks

```bash
pip install -r requirements-dev.txt
pytest -q tests/test_offline.py     # offline unit tests (no network)
python -m app.main                   # run locally on :8095
python scripts/smoke_test.py         # live end-to-end test (needs network)
```

## Live curl evidence

`scripts/live_curl_tests.sh` runs the exact live checks (Persian build/loadout,
English FPS settings, then both repeats) and writes every raw JSON body plus
HTTP code and latency into a timestamped folder:

```bash
# against the container
bash scripts/live_curl_tests.sh http://127.0.0.1:8095

# against Nginx (public route)
bash scripts/live_curl_tests.sh https://<domain>/aigameria-ai
```

Each run prints `HTTP <code> in <ms>` and, when `jq` is installed,
`answer_language`, `cache_tier`, the number of `steps` and a Markdown preview,
so the exact endpoints and outputs can be pasted into a report.

## Deep audit (6 criteria, strict)

```bash
# full suite against the container (or the Nginx route)
python3 scripts/deep_audit_tests.py --base http://127.0.0.1:8095
bash scripts/deep_audit_tests.sh https://<domain>/aigameria-ai

# codebase-only $0 / keyless audit, no server needed
python3 scripts/deep_audit_tests.py --audit-only
```

It prints `[PASS]/[WEAK]/[FAIL]` per check and a summary table with status,
latency, language match, source count and observed weaknesses, then exits `1`
when any check fails. It covers: 4-language native output with gaming terms
intact, cold/warm/burst cache timings, the $0/keyless code+health audit,
freshness via real sources, five-game breadth incl. indie titles, and deep
non-obvious questions plus invalid-input honesty.

The same suite also runs in the browser at **`/audit`** (against the same origin,
so it works on the published app where no shell exists) and stores the table in
the page plus `window.__AUDIT_RESULTS__`. The keyless code audit alone is at
`GET /api/v1/audit/code` (server-side, scans `app/`, `requirements*.txt`,
`.env.example`, `Dockerfile`, `docker-compose.yml` for paid keys/SDKs).

## Notes

- `AIGAMERIA_REQUEST_TIMEOUT` (45s) stays under the 60s gateway in front of the
  container, so a slow question returns a clean JSON 504 instead of a platform
  503; search (6s, concurrent), per-URL fetch (4s, two UAs + reader + snippet
  fallback), the agent pass and the follow-up loop all have their own budgets.
- ADK is off by default on the platform (memory + self-HTTP concurrency); the
  direct keyless router pipeline answers instead. The ADK agent is the same
  code path, enabled by `AIGAMERIA_ADK_ENABLED=true`.
- Translation tries the self-hosted LibreTranslate first, then the keyless
  Google web endpoint, SimplyTranslate, Argos, Lingva, short Pollinations, the
  deep-translator engines and finally the model bridge. If every engine is
  blocked, the answer is returned in English with `language: "en"` rather than
  a wrong label — the `/api/v1/diagnostics` events say which stage failed.
- If a bridge answers 429, it is put on a cooldown (`AIGAMERIA_BRIDGE_COOLDOWN_SECONDS`)
  and skipped, so the pool never stalls on a throttled endpoint.
- If the same question arrives in several languages, they share the single English
  research bundle (one upstream run); only the final translation differs.
- If ADK cannot be imported or errors at runtime, the service logs it and answers
  through the router with the same persona and the same JSON contract.
