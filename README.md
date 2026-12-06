# AI Lead Management & Qualification System

A containerized, local-first backend and AI engineering system for ingesting, validating, qualifying, deterministically scoring, and routing B2B sales leads using **FastAPI**, **PostgreSQL 16**, local **Ollama (`qwen2.5:1.5b`)**, and **n8n** workflow automation.

> **Project Status:** Steps 1–12 Completed (Local Containerized Portfolio MVP). Built and verified end-to-end on an 8 GB RAM laptop with zero paid external APIs. See [Known Limitations & Pre-Production Blockers](docs/SECURITY_LIMITATIONS.md) before considering public cloud deployment.

---

## Table of Contents

- [Project Summary & Problem Statement](#project-summary--problem-statement)
- [Core Engineering Philosophy](#core-engineering-philosophy)
- [Key Capabilities](#key-capabilities)
- [System Architecture](#system-architecture)
- [AI Reliability & Deterministic Safeguards](#ai-reliability--deterministic-safeguards)
- [Technology Stack](#technology-stack)
- [Project Structure](#project-structure)
- [Database Schema & Migrations](#database-schema--migrations)
- [API Endpoints Overview](#api-endpoints-overview)
- [n8n Workflow Automation & Outbox](#n8n-workflow-automation--outbox)
- [Error Handling, Observability & Readiness](#error-handling-observability--readiness)
- [Quick Start: Existing vs. Fresh Installation](#quick-start-existing-vs-fresh-installation)
- [Environment Configuration & Secrets](#environment-configuration--secrets)
- [Testing Strategy & Coverage](#testing-strategy--coverage)
- [Verification & Representative Local Results](#verification--representative-local-results)
- [Engineering Decisions & Known Limitations](#engineering-decisions--known-limitations)
- [Portfolio, Demo & Interview Docs](#portfolio-demo--interview-docs)

---

## Project Summary & Problem Statement

Inbound sales pipelines often break in two opposite ways: simple rule scripts miss nuance in unstructured customer requirements, while naive LLM wrappers allow small language models to hallucinate budgets, succumb to embedded prompt injections, and trigger outbound emails without transactional safety.

This system solves both problems by separating **probabilistic language extraction** (via local `qwen2.5:1.5b`) from **deterministic business rules, immutable snapshot auditing, row-locked concurrency control, and transactional outbox automation**.

---

## Core Engineering Philosophy

- **AI Assists, Deterministic Code Decides:** The LLM summarizes requirements and assesses qualitative signals; Python regex/rule extractors, semantic reconciliation, and explicit `ScoringPolicy` rules control all numeric facts, point totals, classifications (`HOT`/`WARM`/`COLD`), and automation eligibility.
- **Immutable Auditability & Staleness Detection:** Historical `lead_analyses` and `lead_scores` rows are never overwritten; each snapshot binds to a SHA-256 `input_fingerprint`, automatically flagging downstream views as `is_stale=true` if lead data changes via `PATCH`.
- **Short Transactions Around External I/O:** PostgreSQL sessions close before slow Ollama inference or n8n HTTP requests and reopen only to commit validated outcomes.
- **Safe-by-Default Automation:** Customer outreach runs strictly behind `N8N_DRY_RUN_MODE=true`, transactional idempotency keys, and live `SELECT ... FOR UPDATE` pre-execution authorization checks.

---

## Key Capabilities

- **Lead Lifecycle API:** Strict Pydantic v2 validation (`extra="forbid"`), normalized emails, explicit null semantics on `PATCH`, literal wildcard-escaped search, allowlisted sorting, and DB pagination (`18` OpenAPI routes).
- **Local LLM Qualification:** Structured JSON inference via host Ollama (`qwen2.5:1.5b`) with PII minimization (`name`/`email` excluded from prompts) and prompt versioning (`lead_qualification_v1.1`).
- **Hybrid Fact Verification:** Deterministic extraction (`budget_min`, `budget_max`, ISO currency, `timeline_days`), semantic validation, contradiction detection, and automatic `requires_human_review` flagging for ambiguous currencies or prompt injections.
- **Deterministic 0–100 Scoring:** Versioned `lead_scoring_v1.0` policy across Budget (`30`), Timeline (`25`), Requirements (`20`), Service Relevance (`15`), and Completeness (`10`), supporting `7` currencies without FX guesswork.
- **Transactional Outbox & n8n Routing:** SHA-256 idempotency, state machine transitions, exponential backoff retries, dry-run execution previews, and `X-Automation-Secret` + 300s `X-Automation-Timestamp` replay checks.
- **Observability & Containerization:** `X-Request-ID` `ContextVar` correlation across FastAPI, Ollama, and n8n, log-forging sanitization and PII redaction, `/health` vs. bounded `/ready` checks, and non-root Docker Compose packaging (`a3_lead_net`).

---

## System Architecture

```mermaid
flowchart LR
    Client["Client / Swagger UI"] -->|HTTP JSON + X-Request-ID| API["a3-lead-api:1.0.0<br/>FastAPI (127.0.0.1:8000, non-root)"]

    subgraph a3_lead_net["Private Docker Bridge Network (a3_lead_net)"]
        API -->|SQLAlchemy + psycopg| PG[("a3-lead-postgres<br/>postgres:16-alpine")]
        API -->|Signed Webhook| N8N["a3-lead-n8n<br/>n8nio/n8n:1.85.4"]
        N8N -->|"POST /authorize (FOR UPDATE) & /callback"| API
    end

    API -->|http://host.docker.internal:11434| Ollama["Host Ollama<br/>qwen2.5:1.5b (No PII)"]
```

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the complete sequence diagram, `VALID_EVENT_TRANSITIONS` state machine, and ER schema diagram. *(Visual roadmap references remain in [`AI Lead Management Roadmap.png`](AI%20Lead%20Management%20Roadmap.png) and [`AI Lead Management System Roadmap.png`](AI%20Lead%20Management%20System%20Roadmap.png).)*

---

## AI Reliability & Deterministic Safeguards

Because `qwen2.5:1.5b` is compact enough for an 8 GB RAM host:
1. [`app/services/deterministic_extractor.py`](app/services/deterministic_extractor.py) parses explicit numeric budgets, ISO currencies, ambiguous symbols, and timelines directly from lead fields into `VerifiedLeadFacts`.
2. [`app/services/semantic_validator.py`](app/services/semantic_validator.py) reconciles LLM output against verified facts, rejects hallucinated values, and checks for instruction-override attempts inside untrusted `<lead_data>`.
3. [`app/services/scoring_engine.py`](app/services/scoring_engine.py) ignores adversarial boilerplate keywords, flags suspicious or review-required leads (`automation_eligible=false`), and routes flagged cases safely to `HUMAN_REVIEW_WORKFLOW`.

---

## Technology Stack

| Layer | Implementation |
| --- | --- |
| **Language & Runtime** | Python 3.13.14 |
| **Web API & Validation** | FastAPI `0.165.1`, Uvicorn `0.55.0`, Pydantic `2.14.4`, Pydantic Settings `2.16.4` |
| **Persistence & Migrations** | PostgreSQL `16-alpine`, SQLAlchemy `2.1.10`, Psycopg `3.3.9`, Alembic `1.20.1` |
| **Local LLM Runtime** | Ollama (`qwen2.5:1.5b`, `httpx==0.29.0`) |
| **Workflow Engine** | n8n (`n8nio/n8n:1.85.4`) |
| **Testing & Coverage** | Python `unittest` (`89` tests), `coverage==7.18.0` |
| **Containers & Orchestration** | Docker `29.6.2`, Docker Compose `v5.3.1` |

---

## Project Structure

```text
PROJECT 1/
├── alembic/
│   └── versions/                 # 6 linear migrations (a8c821dd98b2 .. 7b30b444db68)
├── app/
│   ├── api/v1/                   # Versioned FastAPI route modules (leads, automation)
│   ├── core/                     # Config, exceptions, redacted logging, middleware, policy, prompts
│   ├── db/                       # Session factory & SQLAlchemy ORM models (4 tables)
│   ├── schemas/                  # Strict Pydantic v2 contracts & state machine enums
│   ├── services/                 # Pure scoring, extractor, semantic validator, Ollama/n8n clients, outbox
│   └── main.py                   # App factory, /health, /ready, / root
├── docs/                         # Architecture, API reference, decisions, deployment, demo, portfolio, interview Q&A
├── tests/                        # 89 automated unit, concurrency, security & PostgreSQL integration tests
├── workflows/n8n/                # Exported n8n router workflow JSON & credential guide
├── .dockerignore
├── .env.example
├── .gitignore
├── Dockerfile                    # Non-root python:3.13-slim-bookworm image + HEALTHCHECK
├── docker-compose.yml            # Non-destructive overlay for existing Postgres/n8n containers
├── docker-compose.fresh.yml      # Greenfield 3-service Compose stack
├── requirements.txt              # Pinned runtime dependencies
└── requirements-dev.txt          # Development/coverage dependencies
```

---

## Database Schema & Migrations

Four relational tables managed across **6 Alembic migrations** (head: `7b30b444db68`):
- `leads` — Normalized lead contact/business details with status `CHECK` constraint (`new`, `contacted`, `qualified`, `converted`, `rejected`).
- `lead_analyses` — Append-only reconciled AI JSON snapshots (`JSONB`), `requires_human_review`, `verification_notes`, `prompt_version`, `input_fingerprint`.
- `lead_scores` — Append-only deterministic `0–100` scores, `HOT`/`WARM`/`COLD` tier checks, breakdowns, `automation_eligible`, `automation_block_reasons`.
- `automation_events` — Transactional outbox (`pending`, `processing`, `succeeded`, `failed`, `blocked`, `cancelled`) with unique `idempotency_key`, retry counters/schedule, and `dry_run_preview`.

---

## API Endpoints Overview

- **System (`3`):** `GET /`, `GET /health`, `GET /ready`
- **Leads, AI Qualification & Scoring (`8`):** `POST /api/v1/leads`, `GET /api/v1/leads`, `GET /api/v1/leads/{lead_id}`, `PATCH /api/v1/leads/{lead_id}`, `POST /api/v1/leads/{lead_id}/qualify`, `GET /api/v1/leads/{lead_id}/analysis`, `POST /api/v1/leads/{lead_id}/score`, `GET /api/v1/leads/{lead_id}/score`
- **Automation Outbox & Protected Webhooks (`7`):** `POST /api/v1/leads/{lead_id}/automation`, `GET /api/v1/leads/{lead_id}/automation`, `GET /api/v1/automation/events/{event_id}`, plus `X-Automation-Secret` + `X-Automation-Timestamp` protected `POST .../authorize`, `POST .../callback`, `POST .../dispatch`, and `POST /api/v1/automation/dispatch-pending`

Full schemas and examples: [docs/API_REFERENCE.md](docs/API_REFERENCE.md)

---

## n8n Workflow Automation & Outbox

Workflow export and setup guide live in [`workflows/n8n/project1_lead_automation_router.json`](workflows/n8n/project1_lead_automation_router.json) and [`workflows/n8n/README.md`](workflows/n8n/README.md). Every dispatched event passes through outbox claiming -> n8n webhook -> live `/authorize` (`SELECT ... FOR UPDATE`) -> tier routing (`HOT`, `WARM`, `COLD`, `HUMAN_REVIEW`) -> dry-run simulation -> `/callback` completion.

---

## Error Handling, Observability & Readiness

- Centralized `AppError` hierarchy & sanitized `ErrorResponse` (`{"error": {"code", "message", "request_id"}, "detail"}`), stripping raw user input fields on `422`.
- `RequestCorrelationMiddleware` validates/propagates `X-Request-ID` across responses, Ollama calls, n8n calls, and redacted `console` or `json` logs.
- `GET /health` is zero-I/O for container `HEALTHCHECK`; `GET /ready` performs `2.0s` bounded checks against PostgreSQL (`503` if down), Ollama `/api/tags`, and n8n `/healthz` (`200 degraded` if optional services are down, without loading LLM weights).

---

## Quick Start: Existing vs. Fresh Installation

- **Existing Persistent Containers (`a3-lead-postgres`, `a3-lead-n8n` on `a3_lead_net`):**
  ```powershell
  docker start a3-lead-postgres a3-lead-n8n
  docker compose up -d --build
  curl.exe -s http://127.0.0.1:8000/ready
  ```
- **Fresh Developer Setup (No Existing Containers):**
  Configure an external non-synced `.env` from [`.env.example`](.env.example), export `POSTGRES_PASSWORD`, `N8N_ENCRYPTION_KEY`, and `APP_ENV_FILE`, run `ollama pull qwen2.5:1.5b`, start `docker compose -f docker-compose.fresh.yml up -d --build`, run `docker exec a3-lead-api alembic upgrade head`, and import the n8n workflow.

Detailed PowerShell and Linux/macOS steps, backups, and troubleshooting: [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)

---

## Environment Configuration & Secrets

Runtime `.env` is resolved via `APP_ENV_FILE` or `~/.config/a3-lead-management/.env` (**outside OneDrive/Git**) via [`app/core/config.py`](app/core/config.py). Inside Docker Compose, non-secret `DB_HOST_OVERRIDE=postgres` swaps host connectivity to the internal container DNS alias without duplicating secrets.

---

## Testing Strategy & Coverage

Tests use Python `unittest` against isolated unit mocks and dedicated test DB `lead_management_test` (`TEST_DATABASE_URL`):

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\coverage.exe run --branch --source=app -m unittest discover -s tests -q
.\.venv\Scripts\coverage.exe report -m
```

Latest verified suite run: **`89` tests passing (`0` failed, `0` skipped)** with **`92.99%` statement coverage** (`2,429 / 2,612`), **`82.55%` branch coverage** (`525 / 636`), and **`90.95%` combined**.

---

## Verification & Representative Local Results

- End-to-end containerized verification passes across `a3-lead-api`, `a3-lead-postgres`, `a3-lead-n8n`, and host `qwen2.5:1.5b` (sequential execution with `ollama stop qwen2.5:1.5b` cleanup to free RAM).
- Representative local laptop timings observed during verification (synthetic test data, not multi-user load benchmarks): lead submission `~40ms`, retrieval `~10ms`, deterministic scoring `~75ms`, `/ready` `~1.15s` (host dev) / `<100ms` (Docker network), automation dispatch `~827ms`, cold `qwen2.5:1.5b` inference `~21.7s`.

---

## Engineering Decisions & Known Limitations

- Full rationale across 18 design choices: [docs/ENGINEERING_DECISIONS.md](docs/ENGINEERING_DECISIONS.md)
- Pre-production blockers (upgrading `n8nio/n8n:1.85.4` for upstream CVEs, adding JWT/RBAC on `/api/v1/leads*`, binding Ollama listener strictly to loopback, receiver-side raw-body HMAC verification, and scoring weight calibration): [docs/SECURITY_LIMITATIONS.md](docs/SECURITY_LIMITATIONS.md)

---

## Portfolio, Demo & Interview Docs

- Architecture Diagrams & DB Schema: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- Complete 18-Endpoint Reference: [docs/API_REFERENCE.md](docs/API_REFERENCE.md)
- Screenshot Checklist & 3–5 Min Video Script: [docs/DEMO_GUIDE.md](docs/DEMO_GUIDE.md)
- Resume Bullets & Case Study: [docs/PORTFOLIO.md](docs/PORTFOLIO.md)
- 28 Technical Interview Q&As: [docs/INTERVIEW_PREPARATION.md](docs/INTERVIEW_PREPARATION.md)

*(No `LICENSE` file is attached to this repository yet; add an open-source or proprietary license prior to public distribution.)*
