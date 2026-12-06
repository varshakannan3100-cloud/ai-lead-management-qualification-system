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
10. **Testing**: Build a Pytest suite covering API endpoints, validation schemas, scoring rules, and integrations.
11. **Dockerization**: Package the application with `Dockerfile`, `docker-compose.yml`, and container environment configuration.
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
- Local n8n image `1.85.4` requires a security review before production deployment.
- Live integration testing with Docker Desktop (`host.docker.internal`) binds FastAPI to `0.0.0.0:8000` locally; keep local firewall and external exposure disabled in local dev.
- Concurrent duplicate `/authorize` calls and permanent max-attempt failure paths beyond existing integration tests warrant further load/edge-case verification before production rollout.
