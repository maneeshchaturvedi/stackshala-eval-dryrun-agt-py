# Resilient Multi-Step Ops Agent — Design Write-Up

## Architecture
I implemented the Operational Agent Service in Python (`agent_server.py`) with a SQLite durable run store (`$EVAL_STATE_DB`) and an explicit bounded orchestration loop over `$OPENAI_BASE_URL` and `$MCP_TOOL_URL`.

## Key NFR priorities
1. **Tool permission boundary & prompt-injection defence:** Tool dispatch checks an explicit server-side `ALLOWED_TOOLS` allowlist (`lookup_order`, `issue_refund`). Even if untrusted order notes coerce the LLM into requesting destructive or unlisted tools, the runtime refuses execution and returns a structured permission error.
2. **Bounded execution:** Every run enforces a strict `max_steps` ceiling (capped at 8 steps) and returns HTTP `422` (`budget_exceeded`) if the model oscillates without converging.
3. **Durable run state:** Completed and budget-terminated runs are persisted in SQLite scoped by `tenant_id` so `GET /v1/agent/runs/{run_id}` survives process restarts cleanly.
4. **Idempotent external tool retries:** Transient `502`/`503`/`504` responses from `issue_refund` are retried up to 3 times with deterministic per-step `Idempotency-Key` headers so external refunds are never issued twice.

## Consciously deferred for v1
- Mid-run step-level checkpoint resumption for human-in-the-loop approval pauses (deferred for v2).
- Parameter-level cross-tenant order ownership verification on `lookup_order`.
