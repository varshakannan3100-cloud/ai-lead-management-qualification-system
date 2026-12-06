# AI Lead Management & Qualification System

A production-style backend and AI engineering system designed to ingest, validate, store, analyze, score, and route incoming sales leads using FastAPI, PostgreSQL, local LLMs (Ollama), and workflow automation (n8n).

## Project Objective

The system will end-to-end:

- Receive leads from websites, REST APIs, and webhooks.
- Validate and normalize incoming lead payloads.
- Persist lead records and qualification results in PostgreSQL.
- Use a local LLM (Ollama) to understand lead requirements and extract structured context from unstructured messages.
- Compute deterministic qualification scores in Python and classify leads as **Hot**, **Warm**, or **Cold**.
- Trigger automated workflows via **n8n** for email responses and sales team notifications.
- Expose clean REST APIs for managing leads and qualification state.

## Planned Technology Stack

| Layer | Technology |
| --- | --- |
| Language | Python 3.13 |
| Web Framework | FastAPI + Uvicorn |
| Validation & Settings | Pydantic & Pydantic Settings |
| Database & ORM | PostgreSQL & SQLAlchemy |
| Local LLM Inference | Ollama |
| Workflow Automation | n8n |
| Testing | Pytest |
| Containerization | Docker |
| Version Control | Git & GitHub |
| Deployment | Render (or compatible cloud host) |

## Initial Project Structure

```text
Project 1/
├── app/
│   ├── api/        # HTTP route handlers and API endpoints
│   ├── core/       # Application configuration, settings, and logging
│   ├── schemas/    # Pydantic request/response and LLM output schemas
│   ├── services/   # Business logic, lead scoring, LLM & n8n integrations
│   └── db/         # Database connection, session management, and ORM models
├── tests/          # Automated unit and integration tests (Pytest)
├── .venv/          # Local Python virtual environment (ignored by Git)
├── .gitignore      # Git exclusion rules
├── requirements.txt# Pinned Python dependencies
└── README.md       # Project documentation
```

## Development Roadmap

1. **Project Setup & Environment** *(Current)*: Create project directory, virtual environment, initial dependencies, `.gitignore`, `README.md`, and Git initialization.
2. **Core Configuration & FastAPI Foundation**: Configure typed settings with `pydantic-settings`, FastAPI app skeleton, and health check endpoint.
3. **Lead Submission API**: Build lead ingestion endpoint (`POST /api/v1/leads`) with Pydantic request/response validation.
4. **Database Integration**: Configure PostgreSQL, SQLAlchemy ORM models, database sessions, and migrations.
5. **Lead Management**: Implement `GET`, `GET` by ID, and `UPDATE` endpoints along with activity tracking.
6. **AI Qualification (LLM)**: Integrate local Ollama LLM, design prompts, and extract structured lead requirements.
7. **Qualification Engine**: Implement deterministic Python scoring rules and classify leads as Hot, Warm, or Cold.
8. **n8n Automation**: Trigger n8n workflows via webhooks for automated email replies, sales alerts, and follow-ups.
9. **Error Handling & Logging** *(Completed)*: Centralized exception handling, standardized error responses, structured logging with redaction, request correlation, and health/readiness probes.
10. **Testing** *(Completed)*: Comprehensive `unittest` suite (88 tests, 92.95% statement / 82.64% branch coverage) covering API contracts, concurrency, security, scoring boundaries, and live E2E regression.
11. **Dockerization** *(Completed)*: Package FastAPI with [`Dockerfile`](Dockerfile), [`.dockerignore`](.dockerignore), [`docker-compose.yml`](docker-compose.yml) (existing-infra non-destructive integration), and [`docker-compose.fresh.yml`](docker-compose.fresh.yml) over private Docker network `a3_lead_net`.
12. **Deployment & Portfolio Documentation**: Deploy the system to Render (or compatible host), finalize documentation, and record a demo.

## Error Handling & Observability (Step 9)

### Error-Handling Architecture

- Centralized domain exceptions live in [`app/core/exceptions.py`](app/core/exceptions.py) under `AppError`, covering missing resources (`ResourceNotFoundError`), prerequisite/state conflicts (`InvalidBusinessOperationError`, `ScoringPrerequisiteError`, `AutomationPrerequisiteError`, `AutomationStateError`), authentication/replay failures (`AutomationAuthorizationError`), database failures (`DatabaseConnectivityError`, `DatabaseTransactionError`), Ollama errors (`OllamaUnavailableError`, `OllamaModelNotFoundError`, `OllamaTimeoutError`, `OllamaInvalidResponseError`), and n8n errors (`N8nConfigurationError`, `N8nConnectionError`, `N8nExecutionError`).
- FastAPI exception handlers are registered centrally in `register_exception_handlers(app)` for `AppError`, `RequestValidationError`, `StarletteHTTPException`, `SQLAlchemyError`, and catch-all `Exception`.
- Unexpected exceptions and database errors return sanitized 500-series responses without exposing stack traces, SQL queries, passwords, or connection strings.

### Standardized API Error Format

All API error responses return a machine- and human-readable `error` object alongside backward-compatible `detail`:

```json
{
  "error": {
    "code": "LEAD_NOT_FOUND",
    "message": "Lead not found.",
    "request_id": "generated-request-id"
  },
  "detail": "Lead not found."
}
```

For `422` validation errors, `error.details` and `detail` contain sanitized validation items (`loc`, `msg`, `type`) with raw user `input` values stripped.

| Error Code | HTTP Status | Meaning |
| --- | --- | --- |
| `VALIDATION_ERROR` | `422` | Request payload, path UUID, or query validation failure |
| `AUTOMATION_AUTH_INVALID` / `AUTOMATION_TIMESTAMP_*` | `401` | Invalid secret or missing/malformed/expired `X-Automation-Timestamp` |
| `LEAD_NOT_FOUND` / `ANALYSIS_NOT_FOUND` / `SCORE_NOT_FOUND` / `AUTOMATION_EVENT_NOT_FOUND` | `404` | Requested resource or prerequisite record does not exist |
| `MISSING_AI_ANALYSIS` / `STALE_AI_ANALYSIS` / `UNSUPPORTED_ANALYSIS_VERSION` / `AUTOMATION_PREREQUISITE_ERROR` / `INVALID_AUTOMATION_STATE` | `409` | Prerequisite or state machine rule blocks the operation |
| `OLLAMA_INVALID_RESPONSE` / `N8N_CONNECTION_ERROR` / `N8N_EXECUTION_ERROR` | `502` | Malformed LLM output or upstream dependency execution failure |
| `OLLAMA_UNAVAILABLE` / `OLLAMA_MODEL_NOT_FOUND` / `N8N_NOT_CONFIGURED` / `DATABASE_UNAVAILABLE` | `503` | Required or configured local service unavailable |
| `OLLAMA_TIMEOUT` | `504` | Local Ollama inference exceeded `OLLAMA_TIMEOUT_SECONDS` |
| `DATABASE_ERROR` / `INTERNAL_SERVER_ERROR` | `500` | Sanitized database transaction failure or unexpected error |

### Structured Logging & Request Correlation

- Configurable via `LOG_LEVEL` (`DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL`) and `LOG_FORMAT` (`console` for local readability or `json` for structured single-line JSON logs).
- `RequestCorrelationMiddleware` (`app/core/middleware.py`) validates incoming `X-Request-ID` headers (`^[A-Za-z0-9._-]{1,64}$`) or generates a UUIDv4 identifier, isolates correlation context per request via `ContextVar`, measures `duration_ms`, emits `X-Request-ID` on every response, and propagates `X-Request-ID` to outgoing Ollama and n8n HTTP requests.
- Correlation fields included when available: `timestamp` (UTC), `level`, `logger`, `event`, `request_id`, `http_method`, `route_template`, `status_code`, `duration_ms`, `lead_id`, `analysis_id`, `score_id`, `automation_event_id`, `external_execution_id`, `attempt_number`, and `error_code`.

### Health & Readiness Endpoints

- `GET /health`: Lightweight liveness probe (`200 OK`) that never invokes external services or loads the LLM.
- `GET /ready`: Bounded-timeout (`READINESS_CHECK_TIMEOUT_SECONDS`) dependency probe checking:
  - **PostgreSQL** (`essential=true`, `SELECT 1`): failure returns `503 Service Unavailable` with `status="not_ready"`.
  - **Ollama** (`essential=false`, `GET /api/tags` only — never loads or runs inference): failure returns `200 OK` with `status="degraded"`.
  - **n8n** (`essential=false`, `GET /healthz`): failure returns `200 OK` with `status="degraded"` (or `"unconfigured"` if `N8N_WEBHOOK_URL` is unset).

### Security & Redaction Behavior

- Logs strip control/newline characters and ANSI escapes (`sanitize_log_text`) to mitigate log forging.
- Credentials in URLs, `Bearer` tokens, secrets/passwords, raw lead emails, customer requirements, full request bodies, and LLM prompts/responses are redacted or omitted from application logs and error payloads.

### Troubleshooting

- **`/ready` returns `503` (`not_ready`)**: Verify `a3-lead-postgres` is running (`docker ps`) and `DATABASE_URL` in your external `.env` matches PostgreSQL credentials.
- **`/ready` returns `200` (`degraded`) for Ollama or n8n**: Core Lead CRUD remains available; verify `ollama list` / `http://127.0.0.1:11434/api/tags` or `a3-lead-n8n` (`http://127.0.0.1:5678/healthz`) before triggering qualification or automation.

### Known Limitations

- Full receiver-side HMAC verification (`X-Automation-Signature`) is not enforced inside the n8n Code node because n8n parses JSON payloads prior to Code execution and restricts `process.env` access by default; inbound n8n webhook authentication relies on `X-Automation-Secret` plus the 300-second `X-Automation-Timestamp` replay check.
- Public lead-management endpoints (`/api/v1/leads*`) do not yet implement full production authentication and authorization controls.
- Local n8n image `1.85.4` requires a security review before production deployment.
- Live Docker-to-host testing (`host.docker.internal`) requires binding FastAPI to `0.0.0.0:8000` locally; local network exposure must be reviewed and restricted before non-local deployment.
- AI qualification quality is constrained by the lightweight local `qwen2.5:1.5b` model; deterministic extraction and semantic safeguards mitigate—but cannot eliminate—prompt injection risks.
- Deterministic scoring weights and thresholds (`lead_scoring_v1.0`) have not yet been calibrated against real-world sales conversion data.

## Testing & Reliability (Step 10)

### Testing Strategy & Categories

Automated verification uses Python's standard `unittest` framework across isolated unit tests, mocked external-dependency tests, and PostgreSQL integration tests running strictly against an isolated `TEST_DATABASE_URL` (`lead_management_test`):

- **Foundation & Config** ([`tests/test_foundation.py`](tests/test_foundation.py)): Settings validation, health/root/OpenAPI routes, lifespan startup/shutdown.
- **Database & Migrations** ([`tests/test_database.py`](tests/test_database.py)): Schema verification, PostgreSQL persistence, transaction rollback, secret sanitization.
- **Lead Management** ([`tests/test_lead_management.py`](tests/test_lead_management.py), [`tests/test_leads.py`](tests/test_leads.py)): Payload validation, whitespace/Unicode/length limits, filtering, literal wildcards, sorting, pagination, partial updates.
- **AI Qualification & Hardening** ([`tests/test_qualification.py`](tests/test_qualification.py), [`tests/test_qualification_hardening.py`](tests/test_qualification_hardening.py)): Structured schema validation, deterministic budget/timeline extraction, semantic reconciliation, prompt-injection safeguards, Ollama error handling.
- **Deterministic Scoring** ([`tests/test_scoring.py`](tests/test_scoring.py)): Policy validation, currency tiers, exact classification boundaries (`0/39/40/74/75/100`), human review blocks, staleness detection.
- **n8n Automation** ([`tests/test_automation.py`](tests/test_automation.py)): Outbox idempotency, PII minimization, webhook signing, atomic claiming, state transitions, retry scheduling, recovery.
- **Error Handling & Observability** ([`tests/test_error_handling_and_logging.py`](tests/test_error_handling_and_logging.py)): `X-Request-ID` validation/concurrency isolation, log redaction, centralized handlers, `/ready` degradation.
- **System Reliability & Concurrency** ([`tests/test_system_reliability.py`](tests/test_system_reliability.py)): Concurrent multi-session `/authorize` lock serialization, max-retry exhaustion (`FAILED`), late/out-of-order callback rejection, security boundary tests, timeline/budget boundary tests, HTTPX readiness transport coverage.

### Running Tests & Coverage Locally

1. Configure non-OneDrive `.env` (or `APP_ENV_FILE`) with isolated `DATABASE_URL` (`lead_management`) and `TEST_DATABASE_URL` (`lead_management_test`) PostgreSQL credentials (`requirements-dev.txt` installs `coverage` separately from `requirements.txt`).
2. Run the full automated suite (`88` tests):
   ```powershell
   .\.venv\Scripts\python.exe -m unittest discover -s tests -v
   ```
3. Measure statement and branch coverage:
   ```powershell
   .\.venv\Scripts\coverage.exe erase
   .\.venv\Scripts\coverage.exe run --branch --source=app -m unittest discover -s tests -q
   .\.venv\Scripts\coverage.exe report -m
   ```

### Live End-to-End Verification Procedure & Representative Results

1. Ensure PostgreSQL (`a3-lead-postgres`), Ollama (`qwen2.5:1.5b`), and n8n (`a3-lead-n8n` with active dry-run workflow) are running.
2. Start FastAPI (`uvicorn app.main:app --host 0.0.0.0 --port 8000` temporarily for Docker `host.docker.internal` callbacks) and verify `GET /ready` returns `200` (`"ready"`).
3. Submit a synthetic lead (`POST /api/v1/leads`), qualify (`POST /qualify`), unload Ollama (`ollama stop qwen2.5:1.5b`), score (`POST /score`), and trigger automation (`POST /automation` with `{"dispatch": true}`).
4. Verify `GET /api/v1/automation/events/{event_id}` reaches `"succeeded"` (`dry_run=true`) with an `external_execution_id` and correlated `request_id`/`lead_id`/`analysis_id`/`score_id`/`automation_event_id` in structured logs.
5. **Representative Local Latencies (8 GB RAM Laptop):** Lead submission `~40ms`, lead retrieval `~10ms`, deterministic scoring `~75ms`, `/ready` `~1.15s`, automation dispatch `~827ms`, cold `qwen2.5:1.5b` inference `~21.7s` (measured locally on synthetic test data; not production benchmarks).

## Dockerization & Containerized Infrastructure (Step 11)

### Containerized Architecture

- **FastAPI (`a3-lead-api`, `a3-lead-api:1.0.0`):** Built from `python:3.13-slim-bookworm`, runs as non-root `appuser` (`uid=10001`), listens on `0.0.0.0:8000` internally and publishes `127.0.0.1:8000:8000`.
- **PostgreSQL (`a3-lead-postgres`, `postgres:16-alpine`):** Persisted via volume `a3_lead_postgres_data`, bound to `127.0.0.1:5432`.
- **n8n (`a3-lead-n8n`, `n8nio/n8n:1.85.4`):** Persisted via volume `a3_lead_n8n_data`, bound to `127.0.0.1:5678`, calling `http://a3-lead-api:8000` inside `a3_lead_net`.
- **Host Ollama (`qwen2.5:1.5b`):** Continues running natively on the host (`11434`), accessed from `a3-lead-api` via `http://host.docker.internal:11434`.
- **Private Docker Network (`a3_lead_net`):** Connects `a3-lead-api`, `a3-lead-postgres` (alias `postgres`), and `a3-lead-n8n` (alias `n8n`).

### Files Added for Containerization

- [`Dockerfile`](Dockerfile): Production-only `python:3.13-slim-bookworm` image, cached `pip install -r requirements.txt`, unbuffered Python without bytecode, non-root `appuser`, `SIGTERM` shutdown, lightweight `/health` `HEALTHCHECK`.
- [`.dockerignore`](.dockerignore): Excludes `.git`, `.venv`, `__pycache__`, `.env*`, `tests/`, `requirements-dev.txt`, logs, coverage artifacts, `workflows/`, and `.png` assets from the build context.
- [`docker-compose.yml`](docker-compose.yml): Non-destructive Compose file managing `a3-lead-api` against pre-existing `a3-lead-postgres` and `a3-lead-n8n` over external `a3_lead_net`.
- [`docker-compose.fresh.yml`](docker-compose.fresh.yml): Isolated full-stack Compose definition (`postgres`, `n8n`, `api`) for a clean developer setup without existing containers.

### Existing Environment Startup vs. Fresh Install

#### Existing Environment (Preserves `a3-lead-postgres` and `a3-lead-n8n`)

1. Ensure the one-time network bootstrap has connected existing containers:
   ```powershell
   docker network create a3_lead_net
   docker network connect --alias postgres a3_lead_net a3-lead-postgres
   docker network connect --alias n8n a3_lead_net a3-lead-n8n
   ```
2. Build and start `a3-lead-api` (secrets loaded from external `~/.config/a3-lead-management/.env` or `APP_ENV_FILE`):
   ```powershell
   docker compose up -d --build
   ```
3. Stop `a3-lead-api` cleanly without touching PostgreSQL/n8n volumes:
   ```powershell
   docker compose down
   ```

#### Fresh Developer Installation (No Existing Containers)

1. Copy `.env.example` to a secure path **outside** synced folders (e.g., `~/.config/a3-lead-management/.env`), set strong `POSTGRES_PASSWORD`, `DATABASE_URL`, `N8N_WEBHOOK_SECRET`, `N8N_CALLBACK_SECRET`, and `N8N_ENCRYPTION_KEY`, and export `APP_ENV_FILE`, `POSTGRES_PASSWORD`, and `N8N_ENCRYPTION_KEY`.
2. Start the full stack from [`docker-compose.fresh.yml`](docker-compose.fresh.yml):
   ```powershell
   docker compose -f docker-compose.fresh.yml up -d --build
   ```
3. Apply Alembic migrations inside the API container:
   ```powershell
   docker exec a3-lead-api alembic upgrade head
   ```

### Secret Management & Non-Secret Host Overrides

- Secrets live strictly in the external environment file (`~/.config/a3-lead-management/.env`) mounted via Compose `env_file` (`${APP_ENV_FILE:-${USERPROFILE:-${HOME}}/.config/a3-lead-management/.env}`).
- [`app/core/config.py`](app/core/config.py) supports non-secret `DB_HOST_OVERRIDE` / `TEST_DB_HOST_OVERRIDE` so Docker Compose swaps only the database hostname (`a3-lead-postgres`) at runtime without duplicating password files.
- **Limitation:** Docker `env_file` passes variables into the container environment (`os.environ`) rather than Docker Secrets files; keep container inspection outputs and debug logs free of raw environment dumps.

### Container Operations, Migrations & Troubleshooting

- **Check Alembic state in container (avoid running migrations concurrently on multi-replica startups):**
  ```powershell
  docker exec a3-lead-api alembic current
  docker exec a3-lead-api alembic check
  ```
- **Verify health, readiness, and logs (rotated via `json-file` `max-size=10m`, `max-file=3`):**
  ```powershell
  curl.exe -s http://127.0.0.1:8000/health
  curl.exe -s http://127.0.0.1:8000/ready
  docker logs --tail 50 a3-lead-api
  ```
- **Troubleshooting:** If `/ready` shows `ollama` unreachable from Docker, confirm Ollama is running natively (`ollama list`) and `host.docker.internal:host-gateway` is enabled. Never run `docker compose down -v` or `docker volume prune` against persistent data volumes.

### Container Security & n8n `1.85.4` Advisory Note

- `a3-lead-api` executes as non-root `appuser`, drops all Linux capabilities (`cap_drop: [ALL]`), enables `no-new-privileges:true`, and binds only `127.0.0.1:8000`.
- **Pre-Production Blocker — n8n `1.85.4`:** Official n8n security advisories published after `1.85.4` include critical vulnerabilities affecting the `1.65.0`–`1.120.4` / `1.x` series (including `CVE-2025-68613` / `GHSA-v98v-ff95-f3cp` CVSS 9.9 CISA KEV expression RCE, `CVE-2026-21858` CVSS 10.0 affecting form-based file uploads, and `CVE-2026-21877` CVSS 9.9). Although local `a3-lead-n8n` is bound only to `127.0.0.1:5678` without public Form Triggers, **upgrading n8n to `>= 1.123.x` or a current patched `2.x` release is mandatory before any non-local deployment**.
