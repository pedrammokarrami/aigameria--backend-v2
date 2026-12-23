# Model sources

What this service can ask for a model, which model it asks for, and what it was
offered and could not use. Audited 2026-12-14.

## The Free Tokens Repository agent (deepseek-flash)

The «مخزن توکن‌های رایگان» section (`/free-tokens`, `app/free_tokens.py`) is a
second, separate model path. It does not go through the keyless bridge pool: it
calls DeepSeek directly with the visitor's own key
(`AIGAMERIA_DEEPSEEK_API_KEY`, empty by default).

| What | Value |
|---|---|
| Base | `https://api.deepseek.com` (`AIGAMERIA_DEEPSEEK_BASE`) |
| Endpoint | `POST /chat/completions` |
| Model | `deepseek-flash` — served by DeepSeek-V4.1-Flash-1214, the newest in the pricing table on 2026-12-14 |
| Request | `thinking: {"type": "enabled"}` + `tools: [{"type": "deepseek_web_search"}, {"type": "deepseek_read_url"}]` |
| Search | the deep thinking search runs on DeepSeek's side (up to ~20 tool calls), not in this service |
| Usage | read exactly from the response `usage`: prompt/completion/total, cache hit/miss, reasoning tokens, server-tool counts |

With thinking enabled, `deepseek_web_search` is the deep thinking search the
docs describe (search, open_page, find_in_page); it is not billed per search,
only the model tokens are. The ledger of exact counts lives in
`aigameria_adk:free_tokens:ledger`.

## Free Tokens Repository source #2 (NVIDIA)

The same section now has a second source, `app/token_providers.py`:

| What | Value |
|---|---|
| Base | `https://integrate.api.nvidia.com` (`AIGAMERIA_NVIDIA_BASE`) |
| Discovery | `GET /v1/models` (33 models were listed on 2026-12-22) |
| Chat | `POST /chat/completions`, non-streaming only (verified) |
| Key | `AIGAMERIA_NVIDIA_API_KEY` (or `NVIDIA_API_KEY`), empty by default |
| Active models | 7 verified models (see `NVIDIA_ACTIVE_MODELS`) |
| Diagnostic registry | the other 26 listed models (never auto-routed) |
| Usage | `prompt_tokens`, `completion_tokens`, `total_tokens`, `prompt_tokens_details.cached_tokens`, `completion_tokens_details.reasoning_tokens` |
| Baseline | prompt 193 · completion 98 · reasoning 92 · cached 48 · total 291 (historical measurements, NOT quota) |

The verification on 2026-12-22 sent one non-streaming chat completion per
listed model: `max_tokens=16`, `temperature=0`, prompt
`Reply with the single word: ok`. The 7 active models answered HTTP 200 with
usage; the 26 diagnostic ones failed as 11 account-level 404, 4 endpoint/path
404, 3 degraded 400, 1 safety-screening 503 and 7 timeout (no response in
12/60/45/30s, streaming included), and got no other endpoints tried except
`/v1/embeddings` for the five embed models (404 account or 400 degraded).

Verified capabilities only: `chat` = true for the 7; `reasoning` = true for the
6 whose test reported reasoning tokens (laguna reported 0); `visible_text` =
`verified` for ultra and laguna, `empty_at_16_tokens` for the others;
`streaming` and `vision` = `unverified`; `embeddings` = false. The other 26
models keep their failure class in the diagnostic registry, and the background
revalidation re-checks them only when their cooldown is over (discovery is a
live `GET /v1/models` every tick == `AIGAMERIA_NVIDIA_REVALIDATE_INTERVAL`).

## The pool today

Every call funnels through `app/router.py`, which tries the bridges in order and
puts a failing one on a cooldown (`AIGAMERIA_BRIDGE_FAILURE_THRESHOLD`,
`AIGAMERIA_BRIDGE_COOLDOWN_SECONDS`).

| Bridge | Kind | Model asked for | What it actually serves |
|---|---|---|---|
| `local-openai-1..n` | `openai_chat` | `AIGAMERIA_LOCAL_OPENAI_MODEL` | whatever free OpenAI-compatible endpoint you point it at |
| `pollinations-openai` | `openai_chat` | `AIGAMERIA_POLLINATIONS_MODEL` | GPT-6 Luna, no reasoning (Azure), anonymous tier |
| `pollinations-text-post` | `text_post` | same | same, JSON body instead of a long URL |
| `duckduckgo-ai-chat` | `ddg_chat` | `AIGAMERIA_DDG_MODEL` | DuckDuckGo's own chat models |
| `pollinations-text` | `text_get` | same | same, via the short path-based GET |

`GET https://text.pollinations.ai/models` answered on 2026-12-14 with one
anonymous-tier entry:

```json
[{"name":"openai-fast","description":"GPT-6 Luna, no reasoning (Azure)",
  "tier":"anonymous","aliases":["openai","gpt-oss","gpt-oss-20b","ovh-reasoning"]}]
```

That is the newest model the pool can reach without a key, so it is now pinned by
name (`AIGAMERIA_POLLINATIONS_MODEL=openai-fast`) instead of through the
`openai` alias, which could be re-pointed at an older model without the service
noticing. Nothing else changed: the bridge names stay the same, so the health
payload and the audits read exactly as before.

## AIFreeForever (`https://aifreeforever.com`)

Audited as a model source: **it is not one.** Its chat is a web app, not an API.

- **No public API.** `https://aifreeforever.com/api/chat` and
  `https://aifreeforever.com/api/v1/chat` answer `404` with the site's own
  "browse other tools" page. `llms.txt` and `aifreeforever.md` list tools, models
  and pages only, with no endpoint, no key and no SDK.
- **Its "API Tester" is the other direction.** It tests a third-party REST API you
  paste in, with your own key, and explains the response; it does not hand out a
  free endpoint of theirs.
- **The chat page is behind Cloudflare.** `GET /` answers `403` with the
  "verifying you are not a bot" interstitial, and after the first few messages the
  site asks for a one-time code by email, with daily per-model limits under its
  fair-use policy.
- So a bridge to it would mean driving a Cloudflare-protected browser session
  with a verified mailbox, inside a $0 keyless service, against the site's own
  limits — it would fail on the first challenge and stays out of the pool.

## The newest and best model, per its tracker

Its LLM pricing tracker (last checked 2026-12-14) lists which models are free in
its chat. Newest first, the strong free ones:

| Model | Maker | Released | Price / 1M (in, out) | Best for |
|---|---|---|---|---|
| GPT-6.2 Astra | OpenAI | 2026-11-17 | $8.00, $40.00 | the newest top tier |
| Gemini 4 Neon | Google | 2026-11-18 | $3.00, $15.00 | research grounded in fresh pages |
| Kimi K3.1 Pro | Moonshot AI | 2026-10-23 | $2.00, $10.00 | long documents, 1M context |
| Claude Opus 5.5 | Anthropic | 2026-09-22 | $4.00, $20.00 | coding, long documents |
| Claude Sonnet 5.5 | Anthropic | 2026-09-28 | $2.00, $10.00 | code review, 1M context |
| Gemini 3.8 Flash | Google | 2026-09-02 | $0.75, $3.75 | fast, cheap everyday answers |
| Claude Haiku 5.5 | Anthropic | 2026-10-07 | $0.10, $0.50 | fast answers, long input |
| GPT-6 Luna | OpenAI | 2026-09-22 | $0.10, $0.50 | high-volume, low cost |

The pick for this coach — grounded steps, a strict JSON contract and a Persian
answer — is **Claude Opus 5.5**, with **GPT-6.2 Astra** as the second opinion.
Neither is reachable from here as an API, so the tracker is used to *choose* what
the pool asks for, never to call it: the pool keeps asking its own bridge for the
newest model that bridge actually serves (GPT-6 Luna above).

## The prompt

The service sends two layers, both in `app/adk_agent.py`:

1. `SYSTEM_INSTRUCTION` — the persona: the Aigameria gaming coach for every
   genre, answering for the exact game and topic, with a strict JSON contract and
   no invented steps, settings or numbers.
2. `PROMPT_TEMPLATE` — `GAME`, `TOPIC`, `USER QUESTION` and the retrieved live
   context, so the model writes from today's guides and patch notes rather than
   from memory. A failed parse is repaired by the second pass, which is told to
   return one valid JSON object only.

To check a free web model against that contract by hand, pick **Claude Opus 5.5**
(or **GPT-6.2 Astra**) in the AIFreeForever chat and paste:

```text
You are Aigameria, a gaming coach and walkthrough specialist, trained for every
video-game genre: FPS, third-person shooters, MOBA, MMO, battle royale, racing,
sports, fighting, strategy and indie titles.

Answer only for the exact game, mode and version asked. If the game, mode or patch
is unclear, say what you assumed. Never invent a step, a setting value, a loadout
item, a number or a source. If you do not know, say what is missing.

Return one valid JSON object only, no prose around it:
{"game": str, "topic": str, "summary": str, "steps": [str],
 "loadout_or_settings": [str], "pro_tips": [str],
 "sources": [{"title": str, "url": str}], "language": "en"}

GAME (best guess): Call of Duty Warzone
TOPIC: recoil control
USER QUESTION: how do I control recoil on the current meta SMG, step by step?

Steps must be ordered, concrete and testable in one match. Settings must carry the
exact values. Every source must be a real URL you actually read.
```
