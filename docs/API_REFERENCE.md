# API Reference

Base URL (local Docker / Uvicorn): `http://127.0.0.1:8000`
Interactive OpenAPI Docs: `http://127.0.0.1:8000/docs` (`openapi.json` available at `/openapi.json`)
API Prefix: `/api/v1`

Every request accepts an optional `X-Request-ID` header (`^[A-Za-z0-9._-]{1,64}$`; otherwise a UUIDv4 is generated) and returns `X-Request-ID` in response headers for structured log correlation.

---

## 1. Endpoint Summary (18 Routes)

| Method | Path | Auth Required | Tag | Purpose |
| --- | --- | --- | --- | --- |
| `GET` | `/` | No | System | Service metadata and status |
| `GET` | `/health` | No | System | Lightweight liveness probe (no external calls) |
| `GET` | `/ready` | No | System | Bounded dependency readiness (PostgreSQL, Ollama, n8n) |
| `POST` | `/api/v1/leads` | No *(Local MVP)* | Leads | Create and validate a new lead |
| `GET` | `/api/v1/leads` | No *(Local MVP)* | Leads | Filter, search, sort, and paginate leads |
| `GET` | `/api/v1/leads/{lead_id}` | No *(Local MVP)* | Leads | Fetch a lead by UUID |
| `PATCH` | `/api/v1/leads/{lead_id}` | No *(Local MVP)* | Leads | Partially update allowed lead fields |
| `POST` | `/api/v1/leads/{lead_id}/qualify` | No *(Local MVP)* | Leads | Run local Ollama AI analysis & persist snapshot |
| `GET` | `/api/v1/leads/{lead_id}/analysis` | No *(Local MVP)* | Leads | Retrieve latest AI analysis + staleness flag |
| `POST` | `/api/v1/leads/{lead_id}/score` | No *(Local MVP)* | Leads | Compute & persist deterministic 0–100 score |
| `GET` | `/api/v1/leads/{lead_id}/score` | No *(Local MVP)* | Leads | Retrieve latest score + live eligibility/staleness |
| `POST` | `/api/v1/leads/{lead_id}/automation` | No *(Local MVP)* | Automation | Create idempotent outbox event (+ optional dispatch) |
| `GET` | `/api/v1/leads/{lead_id}/automation` | No *(Local MVP)* | Automation | List automation event history for a lead |
| `GET` | `/api/v1/automation/events/{event_id}` | No *(Local MVP)* | Automation | Fetch a single automation event by UUID |
| `POST` | `/api/v1/automation/events/{event_id}/authorize` | **Yes (`X-Automation-*`)** | Automation | Real-time pre-execution authorization check for n8n |
| `POST` | `/api/v1/automation/events/{event_id}/callback` | **Yes (`X-Automation-*`)** | Automation | Execution result callback posted by n8n |
| `POST` | `/api/v1/automation/events/{event_id}/dispatch` | **Yes (`X-Automation-*`)** | Automation | Controlled dispatch/retry for a single outbox event |
| `POST` | `/api/v1/automation/dispatch-pending` | **Yes (`X-Automation-*`)** | Automation | Batch dispatch for due `pending` outbox events |

> **Authentication Header Requirements (Protected Automation Endpoints):**
> - `X-Automation-Secret`: Must match `N8N_CALLBACK_SECRET` using constant-time comparison.
> - `X-Automation-Timestamp`: Unix epoch seconds within `AUTOMATION_REPLAY_WINDOW_SECONDS` (default `300s`).
> - Note: `/api/v1/leads*` and read-only automation endpoints do not currently implement end-user JWT/OAuth2 authentication in this local portfolio MVP.

---

## 2. Standard Error Envelope

All errors return a consistent schema (`ErrorResponse`):

```json
{
  "error": {
    "code": "LEAD_NOT_FOUND",
    "message": "Lead not found.",
    "request_id": "5b7c86f4-a1e2-4f9b-9c31-98a0b2c3d4e5"
  },
  "detail": "Lead not found."
}
```

Validation errors (`422 Unprocessable Entity`) include sanitized `error.details` (`loc`, `msg`, `type`) with raw user inputs omitted.

| HTTP Status | Error Code(s) | Trigger |
| --- | --- | --- |
| `401` | `AUTOMATION_AUTH_INVALID`, `AUTOMATION_TIMESTAMP_MISSING`, `AUTOMATION_TIMESTAMP_MALFORMED`, `AUTOMATION_TIMESTAMP_EXPIRED` | Missing/invalid secret or stale timestamp |
| `404` | `LEAD_NOT_FOUND`, `ANALYSIS_NOT_FOUND`, `SCORE_NOT_FOUND`, `AUTOMATION_EVENT_NOT_FOUND` | Missing resource or prerequisite snapshot |
| `409` | `MISSING_AI_ANALYSIS`, `STALE_AI_ANALYSIS`, `UNSUPPORTED_ANALYSIS_VERSION`, `AUTOMATION_PREREQUISITE_ERROR`, `INVALID_AUTOMATION_STATE` | Prerequisite violation or disallowed state transition |
| `422` | `VALIDATION_ERROR` | Schema, UUID path, or query validation error |
| `500` | `DATABASE_ERROR`, `INTERNAL_SERVER_ERROR` | Sanitized persistence/server failure |
| `502` | `OLLAMA_INVALID_RESPONSE`, `N8N_CONNECTION_ERROR`, `N8N_EXECUTION_ERROR` | Upstream malformed response or connection error |
| `503` | `DATABASE_UNAVAILABLE`, `OLLAMA_UNAVAILABLE`, `OLLAMA_MODEL_NOT_FOUND`, `N8N_NOT_CONFIGURED`, `AUTOMATION_AUTH_UNCONFIGURED` | Required or configured service unavailable |
| `504` | `OLLAMA_TIMEOUT` | Ollama exceeded `OLLAMA_TIMEOUT_SECONDS` |

---

## 3. System Endpoints

### `GET /`
Returns service metadata (`message`, `version`, `status="running"`).

### `GET /health`
Returns `200 OK`:
```json
{
  "status": "healthy",
  "application": "AI Lead Management System"
}
```

### `GET /ready`
Checks PostgreSQL (`essential=true`), Ollama (`/api/tags`, `essential=false`), and n8n (`/healthz`, `essential=false`):
- Returns `200 OK` with `"status": "ready"` when all dependencies are up (or `"degraded"` if optional Ollama/n8n is down/unconfigured).
- Returns `503 Service Unavailable` with `"status": "not_ready"` when PostgreSQL fails.

---

## 4. Lead Management Endpoints

### `POST /api/v1/leads` — Submit a New Lead (`201 Created`)
Rejects unknown fields (`extra="forbid"`), normalizes email to lowercase, strips whitespace, and assigns initial `status="new"`.

**Request Body (`LeadCreate`):**
- `name` (`str`, required, `1..100`)
- `email` (`str`, required, `5..254`, validated business email)
- `company` (`str`, required, `1..150`)
- `industry` (`str | null`, optional, `<=100`)
- `requirements` (`str`, required, `1..2000`)
- `budget` (`str | null`, optional, `<=100`)
- `timeline` (`str | null`, optional, `<=100`)

**Example (PowerShell):**
```powershell
$body = @{
  name = "Priya Nair"
  email = "priya.nair@acmecloud.io"
  company = "Acme Cloud"
  industry = "B2B SaaS"
  requirements = "Need AI lead qualification and CRM routing workflow with HubSpot for 500+ inbound leads/month."
  budget = "$12,000"
  timeline = "Within 21 days"
} | ConvertTo-Json

Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/v1/leads" -ContentType "application/json" -Body $body
```

### `GET /api/v1/leads` — List & Filter Leads (`200 OK`)
Query parameters:
- `page` (`int >= 1`, default `1`), `page_size` (`1..100`, default `20`)
- `status` (`new | contacted | qualified | converted | rejected`)
- `industry`, `company`, `email` (case-insensitive exact match, non-blank)
- `search` (case-insensitive literal substring match across `name`, `email`, `company`, `requirements`; LIKE wildcards escaped)
- `sort_by` (`created_at | name | company | status`, default `created_at`)
- `sort_order` (`asc | desc`, default `desc`)

Returns `PaginatedLeadsResponse` (`items`, `total`, `page`, `page_size`, `total_pages`).

### `GET /api/v1/leads/{lead_id}` — Fetch Lead (`200 OK` / `404`)
Returns `LeadResponse`.

### `PATCH /api/v1/leads/{lead_id}` — Partially Update Lead (`200 OK` / `404` / `422`)
Accepts any subset of `LeadUpdate` fields (`name`, `email`, `company`, `industry`, `requirements`, `budget`, `timeline`, `status`). Rejects empty payloads and explicit `null` on non-nullable fields (`name`, `email`, `company`, `requirements`, `status`). Nullable fields (`industry`, `budget`, `timeline`) can be cleared with `null`.

---

## 5. AI Qualification & Deterministic Scoring Endpoints

### `POST /api/v1/leads/{lead_id}/qualify` — Run Local Ollama Qualification (`201 Created`)
Executes synchronous local Ollama structured extraction (`qwen2.5:1.5b`), merges deterministic extracted facts (`VerifiedLeadFacts`), applies `semantic_validator`, and appends an immutable `lead_analyses` record.

### `GET /api/v1/leads/{lead_id}/analysis` — Retrieve Latest AI Analysis (`200 OK` / `404`)
Returns `LeadAnalysisResponse` including `analysis`, `verified_facts`, `requires_human_review`, `verification_notes`, `model_name`, `prompt_version`, `input_fingerprint`, and live `is_stale`.

### `POST /api/v1/leads/{lead_id}/score` — Calculate Deterministic Score (`201 Created` / `404` / `409`)
Requires an existing, non-stale `LeadAnalysis` with supported `prompt_version` (`lead_qualification_v1.1`). Returns `LeadScoreResponse`:
```json
{
  "id": "b1f2...",
  "lead_id": "3fa8...",
  "analysis_id": "9c01...",
  "score": 95,
  "classification": "HOT",
  "score_breakdown": {
    "budget": 30,
    "timeline": 25,
    "requirements": 15,
    "service_relevance": 15,
    "completeness": 10,
    "total": 95
  },
  "qualification_reasons": ["..."],
  "missing_information": [],
  "requires_human_review": false,
  "automation_eligible": true,
  "automation_block_reasons": [],
  "recommended_action": "...",
  "scoring_version": "lead_scoring_v1.0",
  "input_fingerprint": "...",
  "created_at": "2026-12-06T12:00:00Z",
  "is_stale": false
}
```

### `GET /api/v1/leads/{lead_id}/score` — Retrieve Latest Score (`200 OK` / `404`)
Returns the latest persisted `LeadScoreResponse` along with live `is_stale` and live `automation_eligible` re-evaluation (never silently recalculates points or calls Ollama).

---

## 6. Automation Outbox & Callback Endpoints

### `POST /api/v1/leads/{lead_id}/automation` — Create / Dispatch Outbox Event (`201 Created` or `200 OK` if duplicate)
Optional JSON body: `{"dispatch": true|false}` (default `false`). Computes deterministic `idempotency_key`; duplicate requests for the same lead snapshot + score return the existing event (`200 OK`).

```bash
curl -X POST "http://127.0.0.1:8000/api/v1/leads/${LEAD_ID}/automation" \
  -H "Content-Type: application/json" \
  -d '{"dispatch": true}'
```

### `GET /api/v1/leads/{lead_id}/automation` — Lead Automation History (`200 OK`)
Returns `LeadAutomationHistoryResponse` (`lead_id`, `items`, `total`) ordered newest first.

### `GET /api/v1/automation/events/{event_id}` — Event Detail (`200 OK` / `404`)
Returns `AutomationEventResponse` with `status`, `attempt_count`, `external_execution_id`, and `dry_run_preview`.

### `POST /api/v1/automation/events/{event_id}/authorize` *(Protected)*
Called by n8n right before workflow action execution. Locks the event row (`SELECT ... FOR UPDATE`), verifies state and live lead/score freshness, and returns `AutomationAuthorizationResponse` (`authorized`, `event_status`, `workflow_type`, `dry_run`, `contact_authorization`, `block_reasons`).

### `POST /api/v1/automation/events/{event_id}/callback` *(Protected)*
Called by n8n after executing a workflow route. Body (`AutomationCallbackRequest`):
- `status`: `"succeeded" | "failed" | "blocked"`
- `external_execution_id`: optional string (`<=128`)
- `error_code` / `error_message`: optional failure details
- `dry_run_preview`: optional JSON preview payload

### `POST /api/v1/automation/events/{event_id}/dispatch` *(Protected)*
Atomically claims and dispatches a single `pending` or due-retry automation event.

### `POST /api/v1/automation/dispatch-pending?limit=10` *(Protected)*
Sequential batch dispatcher (`limit` `1..50`) returning `DispatchPendingResponse` (`claimed`, `dispatched`, `blocked`, `failed`, `event_ids`).
