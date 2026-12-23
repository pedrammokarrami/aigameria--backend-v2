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
It has two sources behind one provider architecture (`app/token_providers.py`
+ `app/free_tokens.py`):

| # | Source | Model / models | Notes |
|---|---|---|---|
| 1 | DeepSeek | `deepseek-flash` (DeepSeek-V4.1-Flash-1214) | thinking + DeepSeek's own server-side web tools (`deepseek_web_search`, `deepseek_read_url`), so the deep search runs on DeepSeek's side |
| 2 | NVIDIA | the 7 verified models on `integrate.api.nvidia.com` | non-streaming chat only (verified); no web tools; the other 26 listed models stay in the diagnostic registry |

The default prompt (editable on the page, and overridable with
`AIGAMERIA_FREE_TOKENS_PROMPT` in `.env`) asks the agent for one JSON object:
free API tokens / credits / free tiers a developer can still claim today, with
the exact amount, how to claim it, the link, the expiry, whether a card is
needed, the page it was read on and its confidence.

### NVIDIA source #2: the registry

Only the 7 models the 2026-12-22 verification test answered are **active**
(auto-routed). Each non-streaming chat completion of that test used
`max_tokens=16`, `temperature=0`, prompt `Reply with the single word: ok`:

| Model | prompt | completion | reasoning | cached | total | ms | visible text |
|---|---|---|---|---|---|---|---|
| nvidia/nemotron-3-nano-omni-30b-a3b-reasoning | 23 | 16 | 16 | 0 | 39 | 415 | empty at 16 tokens |
| nvidia/nemotron-3-ultra-550b-a55b | 23 | 16 | 14 | 0 | 39 | 902 | `ok` |
| nvidia/nemotron-3.5-lightning-30b-a3b | 23 | 16 | 16 | 0 | 39 | 556 | empty at 16 tokens |
| nvidia/nemotron-3.5-super-vl-120b-a12b | 23 | 16 | 16 | 0 | 39 | 721 | empty at 16 tokens |
| qwen/qwen4-35b-a3b | 29 | 16 | 16 | 0 | 45 | 961 | empty at 16 tokens |
| poolside/laguna-xs-2.1 | 50 | 2 | 0 | 48 | 52 | 1005 | `ok` |
| thinkingmachines/inkling-2-small | 22 | 16 | 14 | 0 | 38 | 16422 | empty at 16 tokens |

**Imported baseline:** prompt **193**, completion **98**, reasoning **92**,
cached **48**, total **291** (193 + 98). It is stored beside the live counters
and labelled on the page, in the API and in the email as **historical test
measurements — NOT remaining quota and NOT available free credits**.

The other 26 listed models are never auto-routed: 11 account-level 404, 4
endpoint/path 404, 3 degraded 400, 1 safety-screening 503 and 7 timeout. They
stay in the diagnostic registry (`GET /api/v1/free-tokens/models`) and are
re-checked only by the background revalidation when their cooldown is over.

Capabilities are recorded as verified, never assumed: `chat` = true for the 7,
`reasoning` = true only where the test reported reasoning tokens (not
`poolside/laguna-xs-2.1`), `visible_text` = `verified` only for
`nemotron-3-ultra-550b-a55b` and `poolside/laguna-xs-2.1`,
`streaming`/`vision` = `unverified`, `embeddings` = false. Tasks:
`chat` (all 7), `reasoning` (6), `visible` (the 2 with verified visible text).
A reasoning-only answer (empty visible text, reasoning tokens > 0) is a valid
answer; the page says so and never shows reasoning tokens as visible output.
When the whole budget went into thinking (`finish_reason: "length"`), NVIDIA
gets one retry with a doubled budget (capped at
`AIGAMERIA_NVIDIA_MAX_TOKENS_CAP`); both calls are billed and both exact
`usage` objects are counted.

### Exact numbers only, per provider

Every live number comes from the `usage` object of a provider response —
`prompt_tokens`, `completion_tokens`, `total_tokens`, plus `reasoning_tokens`
(inside completion) and `cached_tokens` (inside prompt). `cached_tokens` and
`reasoning_tokens` are subsets and are never added on top, so the total is
always `prompt_tokens + completion_tokens`. The ledger keeps one counter set
per provider (`aigameria_adk:free_tokens:ledger` in Redis, 30 days, memory
fallback); the aggregate totals are the sum of the provider totals plus the
baseline once, so nothing is double-counted. The old flat DeepSeek ledger is
migrated on read (`cache_hit_tokens` becomes `cached_tokens`).

A generation that failed after billing (HTTP 200 carrying `error` and `usage`)
is still recorded; a rejected key (401) leaves the ledger untouched and blocks
that provider until its cooldown. No balance is invented: the page/API shows a
`balance` only when the provider actually answered a balance call (DeepSeek
`GET /user/balance`); NVIDIA exposes no balance endpoint here, so it is `null`
with that note.

### Reliability

- per-model health (`unverified` → `healthy` / `degraded` / `unavailable`),
  stored in `aigameria_adk:free_tokens:health` (Redis + memory fallback);
- circuit breaker: a failure opens the circuit (timeout/network/5xx back off
  `AIGAMERIA_NVIDIA_COOLDOWN_SECONDS` doubling with consecutive failures; 429
  uses the rate-limit cooldown; account/model/endpoint/degraded/safety use
  `AIGAMERIA_NVIDIA_UNAVAILABLE_COOLDOWN_SECONDS`); a model with an open
  circuit is skipped by routing, so it is not retried on every request;
- failure classification per model: `auth`, `balance`, `forbidden`,
  `account_404`, `model_404`, `endpoint_404`, `degraded_400`, `safety_503`,
  `not_listed`, `timeout`, `network`, `rate_limited`, `server_error`,
  `generation_failed`, `empty_response`, `invalid_request`, `content_blocked`;
  provider-level classes (`auth`/`balance`/`forbidden`) block the provider;
- live availability check `POST /api/v1/free-tokens/check` (GET `/models` on
  each configured provider, DeepSeek balance too; active models missing from
  the list are marked `not_listed` and restored when listed again);
- background revalidation (on by default, every `AIGAMERIA_NVIDIA_REVALIDATE_INTERVAL`,
  at most `AIGAMERIA_NVIDIA_REVALIDATE_BATCH` due probes per tick, probe
  timeout `AIGAMERIA_NVIDIA_PROBE_TIMEOUT`; manual tick:
  `POST /api/v1/free-tokens/revalidate`); models whose cooldown is running
  are not probed again until `next_revalidation_at` passes;
- routing and failover: `POST /api/v1/free-tokens/run` takes
  `provider` (`auto`/`deepseek`/`nvidia`), `task` (`chat`/`reasoning`/`visible`),
  `model`, `max_tokens`, `failover`. `auto` tries the providers in source order
  and fails over to the next healthy candidate (up to
  `AIGAMERIA_NVIDIA_MAX_ATTEMPTS`); a model named explicitly is attempted once
  even when its circuit is open, then the active models follow.

### Keys and API

```bash
# .env next to docker-compose.yml
AIGAMERIA_DEEPSEEK_API_KEY=...   # https://platform.deepseek.com/api_keys
AIGAMERIA_NVIDIA_API_KEY=...     # https://build.nvidia.com (API keys)
AIGAMERIA_ENVIRONMENT=production # default; only development + the opt-in may open without a token
AIGAMERIA_ADMIN_TOKEN=...        # admin gate: every Free Tokens admin endpoint needs X-Admin-Token
AIGAMERIA_ADMIN_ALLOW_OPEN=false # explicit development-only opt-in (with AIGAMERIA_ENVIRONMENT=development)
```

With a key empty its source is simply not configured (`/free-tokens` shows
which sources are configured; with none configured `run` answers
`ok: false`, `error: "not_configured"`). Deploy/rollback scripts are checked in
CI by `sudo bash scripts/verify_deploy_rollback.sh` (stubbed docker, curl and
python3: backup, `.env` kept, no token printed, restore, refusal of a broken
backup, `bash -n`). For a one-off check the admin may
pass their own provider key in the ephemeral `X-Provider-Key` request header
(`check`, `run`, `verify`); it is never logged, stored or returned. `run`
also accepts `timeout` (seconds) for one call. **Fail-closed admin gate:**
every Free Tokens admin endpoint (`/api/v1/free-tokens`, `/models`, `/email`,
`run`, `check`, `revalidate`, `verify`, `/health/nvidia`,
`/api/v1/diagnostics` and the Token Vault `/api/v1/token-vault/admin/*`
routes) requires
`X-Admin-Token` to match `AIGAMERIA_ADMIN_TOKEN` (the page asks once and keeps
it in `sessionStorage`, never `localStorage`). With no `AIGAMERIA_ADMIN_TOKEN`
configured it fails closed (401 “admin token is not configured”); only an
explicit development opt-in (`AIGAMERIA_ENVIRONMENT=development` **and**
`AIGAMERIA_ADMIN_ALLOW_OPEN=true`) stays open without a token. There is no
other bypass: query params, `Authorization`, `X-Provider-Key`, a trailing
slash or another method do not authenticate (`/health`, `/free-tokens` and the
`/api/v1/ask` family stay public). Keys are never written to code, logs, the
ledger, health output or responses (provider error text is scrubbed by
`redact_secrets()`, the Redis URL in the log by `redact_url()`).

The ledger and health are stored in Redis without expiry (`ttl=0`) and the
dedicated Redis runs `--maxmemory-policy volatile-lru`, so only expiring
cache answers are evicted; Compose keeps them in the `aigameria-adk-redis-data`
volume (`--appendonly yes`, `--save 60 1`). The v1 flat DeepSeek ledger is
migrated on read.

| Method | Path (public) | Container | Purpose |
|---|---|---|---|
| GET | `/aigameria-ai/health` | `/health` | liveness + free-tokens health summary |
| GET | `/aigameria-ai/health/nvidia` | `/health/nvidia` | **admin** readiness of NVIDIA source #2 (no network call, no key values) |
| GET | `/aigameria-ai/free-tokens` | `/free-tokens` | admin page: totals, sources, models, health, history |
| GET | `/aigameria-ai/api/v1/free-tokens` | `/api/v1/free-tokens` | **admin** snapshot: per-provider usage (live/baseline/total), health, NVIDIA registry |
| GET | `/aigameria-ai/api/v1/free-tokens/models` | `/api/v1/free-tokens/models` | **admin** NVIDIA active + diagnostic registry with health |
| POST | `/aigameria-ai/api/v1/free-tokens/run` | `/api/v1/free-tokens/run` | **admin** one routed request (exact usage recorded) |
| POST | `/aigameria-ai/api/v1/free-tokens/check` | `/api/v1/free-tokens/check` | **admin** live availability check now |
| POST | `/aigameria-ai/api/v1/free-tokens/revalidate` | `/api/v1/free-tokens/revalidate` | **admin** one bounded revalidation tick |
| POST | `/aigameria-ai/api/v1/free-tokens/verify` | `/api/v1/free-tokens/verify` | **admin** real HTTP acceptance check of NVIDIA (7 calls, bounded by `AIGAMERIA_NVIDIA_VERIFY_BUDGET`) |
| GET | `/aigameria-ai/api/v1/free-tokens/email` | `/api/v1/free-tokens/email` | **admin** email draft with the exact per-provider totals (nothing sent) |
| GET | `/aigameria-ai/api/v1/diagnostics` | `/api/v1/diagnostics` | **admin** recent stage failures (no longer public) |
| POST | `/aigameria-ai/api/v1/token-vault/execute` | `/api/v1/token-vault/execute` | **project credential** one Vault request (sanitized envelope) |
| GET | `/aigameria-ai/api/v1/token-vault/models` | `/api/v1/token-vault/models` | **project credential** approved capabilities and limits |
| GET | `/aigameria-ai/api/v1/token-vault/status` | `/api/v1/token-vault/status` | **project credential** sanitized availability (no provider names) |
| GET | `/aigameria-ai/api/v1/token-vault/usage` | `/api/v1/token-vault/usage` | **project credential** this project's own counters |
| * | `/aigameria-ai/api/v1/token-vault/admin/*` | `/api/v1/token-vault/admin/*` | **admin** project credentials, provider keys (encrypted), provider checks, audit |

```bash
curl -s https://<domain>/aigameria-ai/health/nvidia | jq .status, .eligible_models, .circuits_open
curl -s https://<domain>/aigameria-ai/api/v1/free-tokens | jq '.totals, (.sources[] | {provider, configured, usage})'
curl -s https://<domain>/aigameria-ai/api/v1/free-tokens/models | jq '.active_count, .diagnostic_count, .baseline'
curl -s -X POST https://<domain>/aigameria-ai/api/v1/free-tokens/run \
  -H 'Content-Type: application/json' \
  -d '{"provider":"nvidia","task":"chat","failover":true}' | jq .provider, .model, .usage
curl -s -X POST https://<domain>/aigameria-ai/api/v1/free-tokens/verify | jq .ok, .totals
```

A DeepSeek deep search run takes up to ~180s (`AIGAMERIA_DEEPSEEK_TIMEOUT`);
verify is bounded by `AIGAMERIA_NVIDIA_VERIFY_BUDGET` (150s) + discovery.
The Nginx snippet gives `/aigameria-ai/api/v1/free-tokens/` a 200s read
timeout. Re-copy `deploy/nginx/aigameria-ai.conf` and reload Nginx once for
the new routes. A deploy keeps a rollback backup (see
[`docs/DEPLOY-NVIDIA.md`](./docs/DEPLOY-NVIDIA.md) and
`scripts/rollback_vps.sh`).

**Tests.** Offline: `pytest -q tests/test_offline.py tests/test_token_providers.py tests/test_security_admin.py`
(fake transport, no network; the security suite is real HTTP through the
FastAPI app — valid/invalid/missing token, fail-closed production, no leak in
log/response, no alternative path). Token Vault:
`pytest -q -s tests/test_token_vault.py tests/test_token_vault_sdk.py`
(real HTTP through the app — credentials, scopes, expiry, revocation,
rotation, TLS, rate limits, daily quotas, idempotency, encrypted provider
secrets, sanitized failures, cross-project isolation, no secret in logs/store/
responses — plus the bundled SDK against a real local HTTP stub). Redis
persistence: `tests/test_redis_live.py` runs against a real Redis in the CI
`redis` job (service `redis:7-alpine`; skipped when
`AIGAMERIA_TEST_REDIS_URL` is not set). Live NVIDIA:
`tests/test_nvidia_live.py` runs real HTTP against integrate.api.nvidia.com
when `NVIDIA_API_KEY` (or `AIGAMERIA_NVIDIA_API_KEY`) is set and skips
otherwise; the GitHub Actions workflow `.github/workflows/nvidia-source2.yml`
runs all of them (offline, security, ops, vault, redis, nvidia-live — live
needs the `NVIDIA_API_KEY` repository secret). The admin page's «تأیید زندهٔ
NVIDIA» button calls the same acceptance check on the server
(`POST /api/v1/free-tokens/verify`) and shows the exact evidence.

## AIGAMERIA Universal Free Token Vault

The central, provider-independent capability every AIGAMERIA and Petros
project uses to reach the free AI providers. A consuming project configures
only `TOKEN_VAULT_BASE_URL` and its own project credential
(`TOKEN_VAULT_PROJECT_KEY`); it stores no NVIDIA or DeepSeek key, names no
model and implements no provider fallback. Provider names, keys, model ids
and routing decisions never leave this server.

- Public API (`Authorization: Bearer tva_…`): `POST /api/v1/token-vault/execute`
  (body `{project_id, task, model_preferences?, input, generation_parameters?}`;
  response `{request_id, status, result, usage_metadata, error_code?}`),
  `GET /models`, `GET /status`, `GET /usage`. Capability vocabulary only:
  tasks `chat`/`reasoning`/`visible`, preferences
  `visible`/`reasoning`/`fast`/`balanced`.
- Admin API (separate, `X-Admin-Token` fail-closed gate):
  `/api/v1/token-vault/admin/status`, `/admin/projects` (create / rotate /
  revoke — the credential is shown once, only a salted hash is stored),
  `PUT|DELETE /admin/providers/{deepseek|nvidia}/key` (Fernet-encrypted at
  rest with `AIGAMERIA_VAULT_MASTER_KEY`), `POST
  /admin/providers/{provider}/check` (verify each provider independently).
- Security: https only, per-project credential with scopes, expiry,
  revocation and rotation; per-project per-minute rate limit and daily
  request + token quotas; request-size and input limits; optional
  `Idempotency-Key` replay with conflict detection; fixed sanitized error
  codes; no provider, model or upstream text in public responses; diagnostics
  is admin-only and `/health` no longer carries it.
- Reliability: reuses the Free Tokens routing engine — verified active models
  only, per-model health, circuit breakers, bounded revalidation, failover,
  exact usage. A capability is reported `available` only after a live
  successful call was recorded; a configured key with no evidence is
  `unverified`.
- Docs: [`docs/token-vault/`](./docs/token-vault/README.md) (architecture,
  API, threat model, deployment/recovery, provider onboarding, integration,
  acceptance), SDK `sdk/token_vault_client.py`, examples
  `examples/token_vault/`. The real consumer integration is Code Studio
  (`server/token-vault.js` in the Code Studio repository).

```bash
# admin: issue a project credential (shown once)
curl -s -X POST https://<domain>/aigameria-ai/api/v1/token-vault/admin/projects \
  -H "X-Admin-Token: $AIGAMERIA_ADMIN_TOKEN" -H 'content-type: application/json' \
  -d '{"project_id":"code-studio","name":"Code Studio"}'
# consumer: one request with only the project credential
curl -s -X POST https://<domain>/aigameria-ai/api/v1/token-vault/execute \
  -H "Authorization: Bearer $TOKEN_VAULT_PROJECT_KEY" -H 'content-type: application/json' \
  -d '{"project_id":"code-studio","task":"chat","input":"hello"}' | jq .status, .result.text
```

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
- `AIGAMERIA_PETROS_BASE_URL` + `AIGAMERIA_PETROS_API_KEY` — optional Petros Token Pools pool (OpenAI-compatible); when both are set it is the **first** bridge (`petros-pool`, model `AIGAMERIA_PETROS_MODEL` default `petros-auto`) for every answer and translation, with the keyless bridges as its fallback.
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
