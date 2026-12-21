# 0009: One gateway, logical tiers, Ollama behind every tier

Status: accepted, 2026-12-21 (M2 slice 3). The Ollama-for-all-tiers choice is the owner's.

## Decision

Every chat completion goes through `lotse.llm.gateway.Gateway.complete(ctx, request)`. Callers name a purpose (`rag.answer`) and a logical tier, never a model:

| Tier | Used for | Default model (Ollama) |
| --- | --- | --- |
| `local` | Development, CI smoke tests, tenants that allow no hosted models | `qwen2.5:3b` |
| `cheap` | Query rewrite, routine steps | `qwen2.5:3b` |
| `strong` | Answers, planning | `qwen2.5:7b` |
| `judge` | Evaluation (slice 9, M4) | `llama3.1:8b` |

Settings map each tier to an ordered list of targets (provider, model, input and output price in USD per million tokens), with `LOTSE_LLM_PRICES_AS_OF` recording when the prices were checked. Providers are OpenAI-compatible endpoints (`LOTSE_LLM_PROVIDERS`). Settings refuse to load when a tier has no target or a target names an unknown provider.

For each call the gateway walks the tier's targets in order:

| Rule | How |
| --- | --- |
| Retries | Up to 3 attempts per target on transient errors (timeouts, unreachable, 408, 429, 5xx). Waits of 0.5 s, then 1 s (doubling, capped at 4 s), with ±20 % jitter. A `Retry-After` up to 4 s is waited exactly; a longer one hands over to the next target at once |
| Circuit breaker | One per provider, in process. Opens after 5 consecutive failed targets (each after its retries), stays open 30 s, then lets one trial call through. A failed trial opens it for another 30 s; a rejected request or a cancellation frees the trial without counting |
| Fallback | A target that is open or still failing hands over to the next in the list. A permanent error (a rejected request, a malformed answer) is raised at once: another model would not fix it |
| Nothing answered | `TransientProviderError`, so a job retries later and the API can answer 503 |
| Ledger | One `llm_calls` row per answered call: tenant, user (none for jobs), purpose, tier, model, tokens, cost rounded half up to a millionth of a dollar, latency including retries, prompt hash, trace id. Written in its own transaction, so a paid call stays on record if the caller then rolls back. No prompt or answer text |
| Logs | Ids and counts: tenant, purpose, tier, provider, model, tokens, cost, latency, finish reason |

Budget checks, the cache and the router (spec section 9) come in M7 and run before the call; the request model leaves room for them.

## Why

- One place for retries, fallback and accounting. Spend per tenant and per purpose is only trustworthy if no call can bypass the ledger.
- Logical tiers keep model choice out of application code. Moving `strong` to a hosted model is a settings change, and evaluation can compare models by swapping one tier.
- Ollama for every tier (owner decision): no hosted model, no API key, no cost, and no tenant text leaves the machine, which suits a privacy-first portfolio demo. The judge comes from another model family than the answering model, so it does not share the answerer's blind spots.
- Breaker per provider rather than per model: an outage takes the whole endpoint down, and skipping it saves each request three timed-out attempts.

## Costs of this choice

- Quality and speed are those of 3B to 8B models on a CPU or a small GPU. The evaluation in slice 9 will show how far that goes; a hosted model for `strong` or `judge` stays one settings change away (prices then matter, and the ledger already carries them).
- All tiers share one Ollama, so a fallback target on the same provider adds nothing: when the breaker opens, the tier has no fallback. A second provider in the list is how to get one.
- Breaker state is per process. Each replica learns about an outage on its own, which is acceptable for one API and one worker.

## Alternatives

- Hosted models for `cheap`, `strong` and `judge` (the spec's default): better answers, but an account, a key, money and tenant text leaving the deployment.
- LiteLLM or another proxy as the gateway: retries, fallback and cost tables exist there, but the ledger must be written with tenant context under row-level security, which still needs our own wrapper, and the proxy is one more service on a 4 GiB node.
- Retries inside the client: the client cannot see the tier's chain, so it could not stop retrying early to fall back.
