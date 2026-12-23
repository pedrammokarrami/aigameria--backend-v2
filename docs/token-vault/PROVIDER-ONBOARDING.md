# AIGAMERIA Universal Free Token Vault — provider onboarding

The Vault serves consuming projects through capability names only. Adding a
provider is a server-side change in this repository; a consumer's code does
not change.

## What a provider must supply

1. A server-side key (env var or the encrypted Vault store).
2. A chat-completion call that returns **exact** usage counters (prompt,
   completion and — when the provider reports them — reasoning and cached
   tokens as subsets, so nothing is double counted).
3. A model list endpoint the admin `check` can read (auth + `GET /models`),
   or a documented model registry that is verified with one real call per
   model and marked `active` only when it answered.
4. A balance endpoint if the provider exposes one; never invent a balance.

## Steps

1. **Provider module** — add a `TokenProvider` subclass in
   `app/token_providers.py` with `name`, `title`, `source_id`, `key`
   (env var reading), `resolve_key(key=None)` (per-request override),
   `default_model()`, `routes(task, preferred)`, `discover(key=None)`,
   `balance(...)` and `complete(..., key=None)`.
   - Prefix failure classes with the existing vocabulary (`classify_failure`)
     so the circuit breaker applies the right cooldown.
   - Run all error text through `redact_secrets()` before it is kept.
2. **Registry** — add the provider name to `PROVIDER_ORDER`. Register its
   active models (verified by a real call) in its route table; keep
   unverified models in a diagnostic list that is never auto-routed.
3. **Reservoir** — add the provider to `FreeTokenReservoir.providers`
   (it already routes `PROVIDER_ORDER` with failover, health and ledger).
4. **Capability mapping** — extend `TokenVault._capability_states` /
   `public_status` so the new provider's models contribute to the public
   `chat` / `reasoning` / `visible` capability states, still without exposing
   the provider name.
5. **Admin check** — `POST /api/v1/token-vault/admin/providers/{name}/check`
   works from the provider's `discover`/`balance`; add a balance call branch
   only when the new provider's signature differs (as NVIDIA's does).
6. **Key storage** — the admin `PUT /admin/providers/{name}/key` path is
   generic: it encrypts whatever key is uploaded with the master key.
7. **Tests** — add offline tests with `httpx.MockTransport` (no network) for
   discovery, exact usage parsing, failure classification and redaction, and
   a live test file (skipped when the key env var is absent) that runs one
   real call per active model. Never mark a model active without that call.
8. **Docs** — update this file, `docs/token-vault/API.md` (the public
   vocabulary only changes if a new capability is added) and `.env.example`.

## Rules

- The public API never names a provider or a model: the capability registry
  is the only public view.
- A model counts as `available` only after a live successful call is in the
  health tracker and its circuit is closed.
- A provider failure maps to a fixed public error code; raw upstream text,
  headers and hosts stay server-side.
- A provider without a key is `not_configured`, never an error.
