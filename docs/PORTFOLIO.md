# Portfolio Case Study & Resume Assets

Use these verified summaries when presenting the **AI Lead Management & Qualification System** on a resume, LinkedIn profile, or engineering portfolio site. Every number and capability listed below matches verified repository state.

---

## 1. Resume Project Header & Summary

**AI Lead Management & Qualification System** *(Backend / Applied AI Systems Engineering)*
*Tech Stack:* Python 3.13, FastAPI, PostgreSQL 16, SQLAlchemy 2.1, Alembic, Pydantic v2, Ollama (`qwen2.5:1.5b`), n8n, Docker Compose, Structured JSON Logging, `unittest`

Designed and built a containerized, local-first AI lead qualification backend that decouples probabilistic LLM text understanding from deterministic scoring, concurrency-safe transactional outbox orchestration, and audited workflow automation.

---

## 2. Resume Bullet Points (Verified & Fact-Based)

- Engineered a **18-endpoint FastAPI & PostgreSQL backend** across 4 normalized relational tables and 6 Alembic migrations with input-fingerprint staleness tracking, append-only audit history, and strict Pydantic v2 validation.
- Designed a **hybrid AI + deterministic qualification pipeline** combining local Ollama (`qwen2.5:1.5b`) structured JSON output, regex/rule-based numeric fact extraction, semantic reconciliation, and prompt-injection detection to isolate untrusted lead text behind human-review safeguards.
- Implemented a **pure deterministic scoring engine (`0–100`, `HOT`/`WARM`/`COLD`)** with multi-currency tiers (`7` currencies, zero FX assumptions) and live automation eligibility gates, keeping scoring reproducible and independent of LLM latency.
- Built a **transactional outbox and two-step n8n automation integration** featuring SHA-256 idempotency keys, exponential retry scheduling, `SELECT ... FOR UPDATE` row locking on `/authorize`, constant-time secret + 300s timestamp replay defense, and default dry-run execution previews.
- Hardened observability and delivery via **`X-Request-ID` correlation middleware**, log-forging/PII redaction, non-root Docker Compose packaging, and an **89-test `unittest` suite achieving 92.99% statement and 82.55% branch coverage** (verified alongside live end-to-end containerized execution).

---

## 3. Concise Portfolio Case Study

### Problem
Automated sales qualification pipelines frequently fail in two opposite ways: either brittle keyword scripts miss unstructured buyer intent, or naive LLM wrappers let small language models hallucinate budgets, follow embedded prompt injections, and directly trigger customer emails without transactional guarantees.

### Solution Architecture
I split the qualification lifecycle into four strict layers:
1. **Normalized Ingestion (`PostgreSQL` + `Pydantic v2`):** Stores immutable historical snapshots anchored to a SHA-256 `input_fingerprint` so updating a lead automatically flags downstream analyses and scores as stale (`is_stale=true`).
2. **PII-Minimized Local LLM + Semantic Reconciliation (`Ollama qwen2.5:1.5b`):** Sends stripped business fields to a local 1.5B model for qualitative extraction, then reconciles JSON fields against deterministic parsers and injection detectors—flagging mismatches or adversarial inputs for `HUMAN_REVIEW`.
3. **Pure Scoring Policy Engine (`lead_scoring_v1.0`):** Computes deterministic criterion scores (`Budget 30`, `Timeline 25`, `Requirements 20`, `Service Fit 15`, `Completeness 10`) and gates automation separately from external customer contact permission.
4. **Transactional Outbox (`automation_events` + `n8n`):** Persists idempotent events before webhook dispatch, uses row-level locking during `/authorize` callbacks to prevent double execution under race conditions, and logs redacted correlated events (`request_id`, `lead_id`, `score_id`, `automation_event_id`) across Docker containers.

### Key Result
Delivered an end-to-end containerized system capable of running reliably on an **8 GB RAM laptop** at zero cloud API cost, backed by **89 automated tests (`92.99%` statement / `82.55%` branch coverage)** and verified end-to-end across FastAPI, PostgreSQL, Ollama, and n8n containers.

---

## 4. Skills Demonstrated

- **API & Backend Architecture:** FastAPI, REST design, centralized exception envelopes, `ContextVar` request correlation, dependency health vs. readiness design
- **Data Modeling & Concurrency:** PostgreSQL 16 constraints/JSONB, SQLAlchemy 2.x sessions, short-transaction boundary discipline around HTTP/LLM I/O, `SELECT ... FOR UPDATE`, Alembic migrations
- **Applied AI Engineering:** Local LLM integration (`Ollama`), structured JSON output enforcement, prompt versioning, prompt-injection defense, deterministic fallback extraction & semantic validation
- **Automation & Reliability:** Transactional outbox pattern, idempotency keys, retry/backoff state machines, n8n webhook routing, dry-run safety gates
- **DevOps & Quality Engineering:** Multi-stage/minimal non-root `Dockerfile`, `cap_drop: [ALL]`, Docker Compose private bridge networking, external non-synced secret management, automated unit/integration/concurrency testing
