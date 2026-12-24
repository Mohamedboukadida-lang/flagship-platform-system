# 0011: Chat turns run in the API process, streamed through Redis

Status: accepted, 2026-12-24 (M2 slice 8).

## Decision

A chat turn (rewrite, retrieve, rerank, answer, store) runs as a background task in the API process that received the message, not as a job for the worker. This is an exception to the rule that anything slow becomes a job (AGENTS.md); spec flow A and section 7 describe it this way.

| Part | Choice |
| --- | --- |
| Start | `POST /v1/chat/threads/{id}/messages` stores the user message and writes the stream's first event in one transaction, then starts the turn with `Resources.spawn` |
| Events | The turn writes `status`, `token` (one per validated sentence), `citations`, then `done` or `error` to the Redis stream `chat:turn:<user message id>`. Event ids are stream ids |
| Response | Reads only the stream, so a dropped connection does not stop the turn. Keep-alive comments every `LOTSE_CHAT_KEEP_ALIVE_SECONDS` (15 s). A stream that stays quiet for longer than a turn may take ends with a `stream_lost` error |
| Resume | The same POST, with the same `Idempotency-Key` and a `Last-Event-ID`, reads the stream after that id. Without `Last-Event-ID`, a replay returns the whole first response. No second turn is made |
| Keys | `Idempotency-Key` claims in Redis with `SET NX`, per tenant, user and scope (`chat.thread`, or `chat.message:<thread id>`), with a hash of the body. Another body with the same key answers 409. A claim whose request fails before it commits is released |
| Lifetime | Streams and keys live `LOTSE_CHAT_STREAM_TTL_SECONDS` (24 hours), so a replay inside the spec's 24-hour window still finds its response. The spec says "short retention" for streams; it does not fit the 24-hour replay rule |
| Order | The answer, its `meta` and its citation rows are stored before any answer event is sent: what a client sees is what history shows |
| Limits | A turn over `LOTSE_CHAT_TURN_SECONDS` (180 s) ends with `turn_timeout`. On shutdown, running turns get `LOTSE_CHAT_DRAIN_SECONDS` (20 s); the rest end with `turn_interrupted` |

## Alternatives

- **A job per turn, in the worker.** Survives an API restart and uses the existing queue. But the reranker is loaded in the API (ADR 0010; a second 650 MiB copy in the worker does not fit the 4 GiB node), and the queue adds a polling delay to every answer. The spec chose the API for interactive answers.
- **Stream straight from the request, no Redis.** Simplest, but a dropped connection would lose the answer's live view and could not be resumed, and a retried POST could not find the running turn.
- **Idempotency keys in PostgreSQL.** Durable, but the spec puts them in Redis, and losing one only allows a duplicate turn, never wrong data.

## Consequences

- An API restart (deploy, crash) drops the turns it was running. Their user messages stay without an answer, and their readers get `stream_lost`. The console must then send the message again with a new `Idempotency-Key`: the old key replays the dead stream.
- Losing Redis forgets keys and streams. A retry after that makes a second turn, with a second copy of the user message. History in PostgreSQL is not affected.
- Answer text sits in Redis for the stream's lifetime. Erasing a tenant or a user (M8) must delete their `chat:turn:*` streams too, or wait out the 24 hours.
- Turns compete with requests for the API's CPU. The reranker is the costly step, and it runs on its own thread (ADR 0010).
