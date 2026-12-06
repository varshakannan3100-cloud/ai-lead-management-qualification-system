# System Architecture

This document describes the architecture, data flow, state machine, database design, security boundaries, and failure handling of the **AI Lead Management & Qualification System (PROJECT 1)**. All diagrams and schema details reflect the actual implemented codebase.

---

## 1. Architectural Principles

1. **AI Assists, Deterministic Code Decides:** The local LLM (`qwen2.5:1.5b` via Ollama) extracts structured meaning (`summary`, `business_need`, `use_cases`, `buying_intent`, `urgency`, `requirements_clarity`, `recommended_next_action`), while deterministic Python code extracts verified numeric facts (`deterministic_extractor.py`), reconciles contradictions or prompt injections (`semantic_validator.py`), calculates scores and classifications (`scoring_engine.py`), and governs n8n automation eligibility.
2. **Short Database Transactions:** `POST /api/v1/leads/{lead_id}/qualify` and webhook dispatchers never hold a SQLAlchemy PostgreSQL session open while waiting on slow HTTP calls (Ollama LLM inference or n8n webhooks).
3. **Immutable Historical Snapshots & Staleness Detection:** Both `lead_analyses` and `lead_scores` store append-only historical rows tied to a SHA-256 `input_fingerprint` of the business fields (`company`, `industry`, `requirements`, `budget`, `timeline`). Modifying lead data via `PATCH` automatically marks older analyses and scores as `is_stale=true` without deleting audit history.
4. **Transactional Outbox & Two-Step Verification:** Outbound automation persists an idempotent `automation_events` record *before* dispatching to n8n. Before acting, n8n calls back into FastAPI (`/authorize`) under row-level locking (`SELECT ... FOR UPDATE`) to re-verify live state, freshness, and external-contact rules.
5. **Local-First & Zero-Cost Inference:** All persistence, inference, and workflow routing run locally across PostgreSQL 16, native Ollama (`qwen2.5:1.5b`), and n8n on an 8 GB RAM development laptop with zero paid API keys.

---

## 2. High-Level System Architecture

```mermaid
flowchart LR
    Client["Client / Swagger UI / curl<br/>(127.0.0.1)"] -->|"HTTP JSON<br/>X-Request-ID"| API["FastAPI Container<br/>a3-lead-api:1.0.0<br/>(127.0.0.1:8000, non-root)"]

    subgraph DockerNet["Private Docker Bridge Network (a3_lead_net)"]
        API -->|"SQLAlchemy + psycopg<br/>Short Transactions"| PG[("PostgreSQL 16 Alpine<br/>a3-lead-postgres<br/>Volume: a3_lead_postgres_data")]
        API -->|"POST Webhook<br/>X-Automation-Secret/Timestamp/Signature"| N8N["n8n Workflow Engine<br/>a3-lead-n8n (n8nio/n8n:1.85.4)<br/>Volume: a3_lead_n8n_data"]
        N8N -->|"POST /authorize & /callback<br/>X-Automation-Secret + X-Automation-Timestamp"| API
    end

    API -->|"http://host.docker.internal:11434<br/>Minimal Non-PII Prompt"| Ollama["Native Host Ollama<br/>qwen2.5:1.5b<br/>(Local CPU/RAM Inference)"]
```

### Component Responsibilities

| Component | Runtime Location | Network Binding | Primary Responsibility |
| --- | --- | --- | --- |
| **FastAPI (`a3-lead-api`)** | Docker container (`python:3.13-slim-bookworm`) | `127.0.0.1:8000` -> `0.0.0.0:8000` | Validation, REST API, deterministic scoring, semantic reconciliation, outbox state machine, structured logging |
| **PostgreSQL (`a3-lead-postgres`)** | Docker container (`postgres:16-alpine`) | `127.0.0.1:5432` + `a3_lead_net` | Authoritative relational storage for `leads`, `lead_analyses`, `lead_scores`, and `automation_events` |
| **Ollama (`qwen2.5:1.5b`)** | Native host service | `::11434` (Windows host listener) | Local structured JSON extraction via `host.docker.internal:11434` |
| **n8n (`a3-lead-n8n`)** | Docker container (`n8nio/n8n:1.85.4`) | `127.0.0.1:5678` + `a3_lead_net` | Dry-run workflow routing (`HOT`, `WARM`, `COLD`, `HUMAN_REVIEW`) with pre-execution `/authorize` check |

---

## 3. End-to-End Lead Processing Pipeline

```mermaid
sequenceDiagram
    autonumber
    actor User as Client / CRM
    participant API as FastAPI API
    participant DB as PostgreSQL
    participant LLM as Host Ollama (qwen2.5:1.5b)
    participant N8N as n8n Workflow

    User->>API: POST /api/v1/leads
    API->>DB: Insert leads row (status='new')
    API-->>User: 201 Created (LeadResponse)

    User->>API: POST /api/v1/leads/{id}/qualify
    API->>DB: Short read lead snapshot & close session
    API->>LLM: Structured prompt (no name/email PII)
    LLM-->>API: JSON LeadAIAnalysis
    Note over API: deterministic_extractor + semantic_validator<br/>reconcile values & set requires_human_review
    API->>DB: Insert lead_analyses snapshot
    API-->>User: 201 Created (LeadAnalysisResponse)

    User->>API: POST /api/v1/leads/{id}/score
    API->>DB: Verify fresh lead_analyses (409 if missing/stale)
    Note over API: Pure scoring_engine.py (0-100, HOT/WARM/COLD)<br/>Evaluate automation_eligible & block_reasons
    API->>DB: Insert lead_scores snapshot
    API-->>User: 201 Created (LeadScoreResponse)

    User->>API: POST /api/v1/leads/{id}/automation {"dispatch": true}
    API->>DB: Insert idempotent outbox event (status='pending')
    API->>DB: Claim event (pending -> processing, attempt_count+1)
    API->>N8N: POST /webhook/project1-lead-automation (dry_run=true)
    N8N->>API: POST /api/v1/automation/events/{event_id}/authorize
    API->>DB: SELECT ... FOR UPDATE, re-verify score & safety gates
    API-->>N8N: 200 OK {authorized: true/false, contact_authorization}
    N8N->>API: POST /api/v1/automation/events/{event_id}/callback
    API->>DB: Update automation_events -> succeeded / blocked / failed
    API-->>N8N: 200 OK
    API-->>User: 201 Created (AutomationEventResponse)
```

---

## 4. Automation Outbox State Machine

Transitions are explicitly enforced by `VALID_EVENT_TRANSITIONS` and `validate_status_transition()` in `app/schemas/automation.py`. Terminal states (`succeeded`, `cancelled`) allow no outbound transitions.

```mermaid
stateDiagram-v2
    [*] --> pending : create_automation_event()

    pending --> processing : claim_event_for_dispatch()<br/>(increments attempt_count)
    pending --> blocked : pre-dispatch block check
    pending --> cancelled : administrative cancellation

    processing --> succeeded : /callback {status: succeeded}
    processing --> blocked : /authorize denied or<br/>/callback {status: blocked}
    processing --> failed : non-retryable failure or<br/>attempt_count >= max_attempts
    processing --> pending : retryable error with attempts remaining<br/>(sets exponential next_retry_at)

    failed --> pending : manual recovery / re-queue
    failed --> cancelled : administrative cancellation

    blocked --> cancelled : administrative cancellation

    succeeded --> [*]
    cancelled --> [*]
```

---

## 5. Database Schema & Constraints

The PostgreSQL schema is managed across six Alembic migrations (`a8c821dd98b2` through `7b30b444db68`).

```mermaid
erDiagram
    leads {
        uuid id PK
        varchar(100) name
        varchar(254) email "Indexed, normalized lowercase"
        varchar(150) company
        varchar(100) industry "Nullable"
        text requirements
        varchar(100) budget "Nullable"
        varchar(100) timeline "Nullable"
        varchar(50) status "CHECK IN (new, contacted, qualified, converted, rejected)"
        timestamptz created_at
    }

    lead_analyses {
        uuid id PK
        uuid lead_id FK "ON DELETE CASCADE"
        jsonb analysis "Reconciled LeadAIAnalysis JSON"
        boolean requires_human_review "Default false"
        jsonb verification_notes "Audit array"
        varchar(100) model_name
        varchar(64) prompt_version
        varchar(64) input_fingerprint "SHA-256 of business fields"
        timestamptz created_at
    }

    lead_scores {
        uuid id PK
        uuid lead_id FK "ON DELETE CASCADE"
        uuid analysis_id FK "ON DELETE CASCADE"
        integer score "CHECK score >= 0 AND <= 100"
        varchar(16) classification "CHECK IN (HOT, WARM, COLD)"
        jsonb score_breakdown
        jsonb qualification_reasons
        jsonb missing_information
        boolean requires_human_review
        boolean automation_eligible
        jsonb automation_block_reasons
        text recommended_action
        varchar(64) scoring_version
        varchar(64) input_fingerprint
        timestamptz created_at
    }

    automation_events {
        uuid id PK
        uuid lead_id FK "ON DELETE CASCADE"
        uuid analysis_id FK "ON DELETE CASCADE"
        uuid score_id FK "ON DELETE CASCADE"
        varchar(64) event_type
        varchar(64) workflow_type
        varchar(32) status "CHECK IN (pending, processing, succeeded, failed, blocked, cancelled)"
        varchar(128) idempotency_key UK "SHA-256(lead_id:score_id:event_type:fingerprint)"
        varchar(64) input_fingerprint
        jsonb payload
        boolean dry_run "Default true"
        integer attempt_count "CHECK >= 0"
        integer max_attempts "CHECK >= 1"
        timestamptz next_retry_at
        varchar(64) last_error_code
        text last_error_message
        varchar(128) external_execution_id
        jsonb dry_run_preview
        timestamptz created_at
        timestamptz updated_at
        timestamptz completed_at
    }

    leads ||--o{ lead_analyses : "has historical analyses"
    leads ||--o{ lead_scores : "has historical scores"
    lead_analyses ||--o{ lead_scores : "scored from snapshot"
    leads ||--o{ automation_events : "triggers automation"
    lead_analyses ||--o{ automation_events : "verified against"
    lead_scores ||--o{ automation_events : "routed from"
```

---

## 6. Deterministic Scoring Engine (`lead_scoring_v1.0`)

`app/services/scoring_engine.py` evaluates five criteria totaling **100 points** configured via `app/core/scoring_policy.py`:

| Criterion | Max Points | Basis |
| --- | --- | --- |
| **Budget** | `30` | Multi-currency numeric tiers (`USD`, `EUR`, `GBP`, `CAD`, `AUD`, `SGD`, `INR` — zero implicit FX assumptions); ambiguous symbols flagged for human review |
| **Timeline** | `25` | Tiers mapped from verified `timeline_days`: `<=30d -> 25`, `<=60d -> 19`, `<=90d -> 13`, `<=180d -> 8`, `<=3650d -> 4` |
| **Requirements Clarity** | `20` | Deterministic checks on operational keywords, scale/tool mentions, business context, and word diversity (excluding prompt-injection boilerplate) |
| **Service Relevance** | `15` | Matched categories across 9 configurable automation/AI service domains |
| **Completeness** | `10` | Presence of structured fields (`company`, `industry`, `requirements`, `budget`, `timeline`) |

- **Classifications:** `HOT` (`>= 75`), `WARM` (`40–74`), `COLD` (`0–39`).
- **Automation Eligibility Gates:** Requires `score >= 40`, zero `requires_human_review` flags, zero stale snapshots, supported prompt version (`lead_qualification_v1.1`), valid lifecycle status (`new` or `qualified`), and non-suspicious text. Note that leads failing eligibility (e.g., `requires_human_review=true` or `COLD` below `40`) still get deterministic outbox routing (`HUMAN_REVIEW_WORKFLOW` or `COLD_LEAD_WORKFLOW`), while external customer contact remains blocked unless consent and non-dry-run conditions are explicitly met.

---

## 7. Security Boundaries, Redaction & Concurrency

- **PII Minimization:** `LeadInferenceInput` strips `name` and `email` before sending prompts to Ollama. n8n automation payloads omit raw `requirements`, `budget`, and `timeline` text and deliver normalized summary metadata.
- **Webhook & Callback Security:** Outbound webhooks include `X-Automation-Secret`, `X-Automation-Timestamp`, and HMAC-SHA256 `X-Automation-Signature`. Protected endpoints (`/authorize`, `/callback`, `/dispatch`, `/dispatch-pending`) enforce constant-time `hmac.compare_digest` verification of `X-Automation-Secret` (`N8N_CALLBACK_SECRET`) plus a 300-second `X-Automation-Timestamp` replay window. *(Known local limitation: receiver-side HMAC body verification inside n8n's Code node is not enabled; see [SECURITY_LIMITATIONS.md](SECURITY_LIMITATIONS.md)).*
- **Concurrency Safety:** `/authorize` locks the target `automation_events` row with `SELECT ... FOR UPDATE` (`with_for_update()`) to prevent concurrent webhook deliveries from authorizing the same event in parallel.
- **Log Redaction & Anti-Forging:** Structured logging in `app/core/logging.py` strips newlines/control characters/ANSI sequences and redacts credentials, tokens, emails, requirements, and raw prompts.
