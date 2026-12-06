# Engineering Decisions & Architecture Trade-Offs

This document records the 18 primary architectural and implementation decisions made across Steps 1–12 of the **AI Lead Management & Qualification System**, together with concrete alternatives considered and real trade-offs on resource-constrained local hardware.

---

## 1. Local Ollama Inference vs. External Cloud LLM APIs
- **Decision:** Use a local Ollama runtime (`qwen2.5:1.5b`) accessed over HTTP (`OLLAMA_BASE_URL`).
- **Trade-off:** Eliminates per-token API spend, cloud vendor lock-in, and sending raw business requirements over the public internet. In exchange, cold CPU/RAM inference on an 8 GB RAM laptop takes ~15–25 seconds vs. ~1–2 seconds for hosted frontier APIs, requiring synchronous request bounding (`OLLAMA_TIMEOUT_SECONDS=60.0`) and sequential execution.
- **Reversibility:** Isolated inside `app/services/ollama_client.py` and configurable via `OLLAMA_MODEL` / `OLLAMA_BASE_URL`.

## 2. Selecting `qwen2.5:1.5b` Over Larger Models (`qwen2.5:3b` / `7b`)
- **Decision:** Standardize local development on `qwen2.5:1.5b` (`OLLAMA_TEMPERATURE=0.1`, `OLLAMA_NUM_CTX=2048`, `OLLAMA_MAX_OUTPUT_TOKENS=512`).
- **Trade-off:** Fits comfortably alongside Windows, PostgreSQL, n8n, and Docker Desktop on an 8 GB RAM laptop without severe paging/OOM pressure. Because 1.5B models exhibit lower numeric extraction fidelity and higher susceptibility to injected text than 7B+ models, deterministic extraction (`deterministic_extractor.py`) and semantic reconciliation (`semantic_validator.py`) explicitly compensate for model limitations.

## 3. Hybrid Deterministic Extraction + LLM Analysis + Semantic Reconciliation
- **Decision:** Never trust raw LLM output for numbers, currencies, timelines, or business decisions. Parse structured numeric facts deterministically first (`VerifiedLeadFacts`), run Ollama for qualitative summary/intent/clarity, and pass both through `semantic_validator.py`.
- **Trade-off:** Adds explicit reconciliation rules (detecting hallucinated budgets, swapped min/max values, ambiguous currency symbols like `$`, or suspicious prompt-injection patterns) instead of relying solely on prompt engineering. Result: 100% reproducible handling of explicitly stated numbers even when the 1.5B model omits or misstates them.

## 4. Separating Scoring (`scoring_engine.py`) From LLM Qualification (`qualification_service.py`)
- **Decision:** Build `app/services/scoring_engine.py` as a pure, I/O-free module with explicit Pydantic policy definitions (`app/core/scoring_policy.py`) rather than asking the LLM to output a `0–100` score or `HOT`/`WARM`/`COLD` label.
- **Trade-off:** Deterministic Python scoring runs in milliseconds (`~75ms` end-to-end API call including DB write), yields an auditable criterion breakdown (`budget` 30, `timeline` 25, `requirements` 20, `service_relevance` 15, `completeness` 10), and guarantees identical inputs under `lead_scoring_v1.0` produce identical classifications (`HOT >= 75`, `WARM 40–74`, `COLD 0–39`). Current weights have not yet been calibrated against historical CRM conversion outcomes.

## 5. Multi-Currency Tiers Without Implicit FX Conversion
- **Decision:** Define per-currency thresholds in `ScoringPolicy.currency_budget_tiers` (`USD`, `EUR`, `GBP`, `CAD`, `AUD`, `SGD`, `INR`) rather than hardcoding live or static exchange rates.
- **Trade-off:** Avoids volatile or network-dependent FX lookups and keeps scoring 100% reproducible, while flagging ambiguous currency symbols (`$`, `₹`, `€` without explicit ISO or unambiguous market cues when flagged by validator) for human review. Adding another currency only requires extending the policy table.

## 6. Immutable Historical Snapshots & Input-Fingerprint Staleness
- **Decision:** Append new rows to `lead_analyses` and `lead_scores` instead of updating rows in place, linking each snapshot to a SHA-256 `input_fingerprint` of the lead's business fields.
- **Trade-off:** Preserves complete audit history across prompt (`lead_qualification_v1.1`) and scoring policy (`lead_scoring_v1.0`) versions and catches stale evaluations cleanly (`409 STALE_AI_ANALYSIS` / `is_stale=true`) when a lead is updated via `PATCH`. Requires simple `ORDER BY created_at DESC, id DESC LIMIT 1` queries to fetch the latest state.

## 7. Short-Lived DB Sessions Around Long-Running LLM & Webhook Calls
- **Decision:** Inject `session_factory` into `/qualify`, `/automation`, and `/dispatch` handlers and close the SQLAlchemy session before calling Ollama or n8n, reopening a fresh session only to persist results.
- **Trade-off:** Prevents holding precious pooled PostgreSQL connections idle for 20+ seconds per Ollama inference request and cleanly isolates transaction failures from upstream HTTP errors.

## 8. Transactional Outbox Pattern (`automation_events`) vs. Direct Fire-and-Forget Webhooks
- **Decision:** Persist an `AutomationEvent` row with a deterministic SHA-256 `idempotency_key` before sending any webhook to n8n.
- **Trade-off:** Eliminates lost automation events on transient network failures or n8n restarts, supports bounded exponential retries (`attempt_count < max_attempts`, `next_retry_at`), and prevents duplicate workflows across retried API calls. Increases table count from 3 to 4 and introduces a state machine.

## 9. Two-Step Pre-Execution `/authorize` Check With `SELECT ... FOR UPDATE`
- **Decision:** Before executing workflow branches, n8n calls `POST /api/v1/automation/events/{event_id}/authorize`. FastAPI acquires a row-level database lock (`with_for_update()`), re-evaluates lead status, staleness, human-review flags, and consent rules, and either authorizes or transitions the event to `blocked`.
- **Trade-off:** Fixes a real concurrency hazard discovered during Step 10 testing where simultaneous `/authorize` requests could pass stale unlocked reads. Adds one extra internal HTTP hop inside `a3_lead_net` (`~10ms`) in exchange for transactional safety and decoupled customer-contact governance.

## 10. Safe Dry-Run Mode by Default (`N8N_DRY_RUN_MODE=true`)
- **Decision:** Keep customer outreach strictly disabled by default; n8n executes workflow branching and produces `dry_run_preview` payloads routed back via `/callback` without sending external emails or Slack messages.
- **Trade-off:** Makes live end-to-end verification and recruiter demos safe with synthetic data without external SaaS accounts or risk of accidental email blasts. Enabling live outreach later requires configuring SMTP/Slack credentials in n8n and an opt-in consent record.

## 11. Dedicated FastAPI Validation vs. Putting Business Logic Inside n8n
- **Decision:** Keep n8n (`project1_lead_automation_router.json`) limited to webhook ingress, `/authorize` verification, tier switching (`HOT`/`WARM`/`COLD`/`HUMAN_REVIEW`), dry-run formatting, and `/callback` reporting—while keeping all state transitions, scoring, and guardrails in Python/PostgreSQL.
- **Trade-off:** Keeps business logic unit-testable in Python (`unittest` + `coverage`), version-controlled via Git, and inspectable without reverse-engineering n8n visual node JSON.

## 12. Security Boundary Trade-Off: Webhook Secret + Timestamp vs. Full Body HMAC in n8n
- **Decision:** FastAPI signs outbound webhooks with `X-Automation-Secret`, `X-Automation-Timestamp`, and HMAC-SHA256 `X-Automation-Signature`; n8n validates the secret and 300-second replay timestamp, and authenticates `/authorize` and `/callback` using `N8N_CALLBACK_SECRET` + `X-Automation-Timestamp`.
- **Trade-off:** Full raw-body HMAC verification inside an n8n Code node is omitted in this local setup because n8n parses JSON request bodies before Code nodes and restricts `process.env` access by default (`N8N_BLOCK_ENV_ACCESS_IN_NODE`). Documented explicitly as a hardening item before internet-facing deployment.

## 13. Storing Real Secrets Outside Synced Directories (`~/.config/a3-lead-management/.env`)
- **Decision:** Move active `.env` credentials out of `OneDrive` into `%USERPROFILE%\.config\a3-lead-management\.env` (`resolve_env_file_path()` in `app/core/config.py`), paired with non-secret `DB_HOST_OVERRIDE` for Docker Compose.
- **Trade-off:** Prevents cloud synchronization of PostgreSQL passwords and n8n webhook secrets while preserving zero-friction local host development and containerized `postgres` hostname resolution. Requires fresh installers to pass `--env-file` / `APP_ENV_FILE` explicitly.

## 14. Centralized Domain Exceptions + Sanitized Error Envelope (`ErrorResponse`)
- **Decision:** Raise semantic `AppError` subclasses across services and handle `AppError`, `RequestValidationError`, `StarletteHTTPException`, `SQLAlchemyError`, and uncaught `Exception` centrally in `app/core/exceptions.py`.
- **Trade-off:** Guarantees consistent `{"error": {"code", "message", "request_id"}, "detail"}` payloads, strips sensitive `input` echoes from `422` validation details, and ensures stack traces or database URIs never reach callers.

## 15. Structured Redacted Logging + `X-Request-ID` `ContextVar` Correlation
- **Decision:** Implement `RequestCorrelationMiddleware` (`app/core/middleware.py`) and JSON/console formatters (`app/core/logging.py`) supporting `LOG_FORMAT=json|console`, log-forging neutralization (`sanitize_log_text`), regex credential redaction, and propagation across Ollama and n8n HTTP headers.
- **Trade-off:** Allows correlating an entire lead lifecycle (`request_id`, `lead_id`, `analysis_id`, `score_id`, `automation_event_id`, `external_execution_id`) inside `docker logs a3-lead-api` without storing raw customer emails, requirements, or LLM prompts.

## 16. Separate `/health` vs. Bounded `/ready` Probes
- **Decision:** Split `GET /health` (fast liveness check, zero dependency I/O) from `GET /ready` (`READINESS_CHECK_TIMEOUT_SECONDS=2.0`, treating PostgreSQL as essential `503` vs. Ollama `/api/tags` and n8n `/healthz` as non-essential `degraded` `200`).
- **Trade-off:** Docker `HEALTHCHECK` runs `/health` safely every 30s without inadvertently waking up or holding Ollama's 1.5B model in RAM, while operators get accurate dependency visibility via `/ready`.

## 17. Dockerizing API Around Existing Persistent Infrastructure (`docker-compose.yml` vs. `docker-compose.fresh.yml`)
- **Decision:** Keep native Ollama on the host (`host.docker.internal:11434`), attach `a3-lead-api` to the existing `a3-lead-postgres` (`a3_lead_postgres_data`) and `a3-lead-n8n` (`a3_lead_n8n_data`) via shared private bridge `a3_lead_net` (`docker-compose.yml`), and provide `docker-compose.fresh.yml` separately for greenfield setups.
- **Trade-off:** Avoided containerizing Ollama (preventing extra Docker VM memory overhead on 8 GB RAM) and preserved existing Step 4–10 data untouched. Documenting both Compose files avoids accidental volume overwrites.

## 18. Comprehensive Local `unittest` Suite + Non-Root Minimal Docker Image
- **Decision:** Standardize tests on Python stdlib `unittest` (`89` tests across mocked unit, concurrency, security, and isolated PostgreSQL `lead_management_test` tests) measured with `coverage --branch` (separate `requirements-dev.txt`), and package the API in `python:3.13-slim-bookworm` running as non-root `appuser` (`cap_drop: [ALL]`, `no-new-privileges:true`, bound `127.0.0.1:8000`).
- **Trade-off:** Production Docker image stays compact (`284MB`, `requirements.txt` only without test runners), while `unittest` avoids extra runtime coupling and executes the entire 89-test suite in ~10–11 seconds.
