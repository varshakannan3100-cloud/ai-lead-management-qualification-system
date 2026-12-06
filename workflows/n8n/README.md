# PROJECT 1 n8n Workflows

Portable, credential-free workflow exports for the **AI Lead Management & Qualification System**.

## Included Workflow

- [`project1_lead_automation_router.json`](project1_lead_automation_router.json) — Receives authenticated outbox events from FastAPI (`POST /webhook/project1-lead-automation`), deduplicates by `idempotency_key`, calls FastAPI's protected `/authorize` endpoint right before acting, routes deterministically across `hot_lead_workflow`, `warm_lead_workflow`, `cold_lead_workflow`, and `human_review_workflow` in **dry-run mode**, and posts execution results back to `/callback`.

## Security & Credentials (Never Stored in JSON)

1. In n8n **Credentials**, create two **Header Auth** credentials (names are local to your n8n instance):
   - **Inbound Webhook Auth:** Header Name `X-Automation-Secret`, Value = `<your N8N_WEBHOOK_SECRET>`
   - **FastAPI Callback Auth:** Header Name `X-Automation-Secret`, Value = `<your N8N_CALLBACK_SECRET>`
2. Attach the inbound credential to **Webhook Trigger (Authenticated)** and the callback credential to **Authorize Execution with FastAPI** and **Send Callback to FastAPI**.
3. Never hardcode secrets inside workflow nodes or commit credentials into Git.

## Authentication, Replay & Deduplication Guarantees

- **Inbound Webhook (`FastAPI -> n8n`):**
  - FastAPI sends `X-Automation-Secret`, `X-Automation-Timestamp`, `X-Automation-Signature` (HMAC-SHA256 over `timestamp.raw_body`), and `X-Idempotency-Key`.
  - n8n's built-in **Header Auth** on **Webhook Trigger (Authenticated)** verifies `X-Automation-Secret` before accepting the request (returning `202` only when authenticated).
  - The **Validate Payload & Deduplicate** node additionally enforces `X-Automation-Timestamp` freshness within a 300-second replay window.
  - **HMAC Verification Limitation:** n8n parses the incoming JSON body before JavaScript Code nodes run and blocks `process.env` access inside Code nodes by default (`N8N_BLOCK_ENV_ACCESS_IN_NODE=true`). Therefore, inbound authentication inside n8n relies on `X-Automation-Secret` + `X-Automation-Timestamp` rather than raw-body HMAC verification.
- **Callbacks (`n8n -> FastAPI`):**
  - Both `/authorize` and `/callback` require `X-Automation-Secret` (`N8N_CALLBACK_SECRET`, constant-time check) and a fresh `X-Automation-Timestamp` within `AUTOMATION_REPLAY_WINDOW_SECONDS`.
- **Idempotency & Deduplication:**
  - n8n's `$getWorkflowStaticData('global').seenKeys` provides a best-effort 500-key fast filter, while PostgreSQL's unique `automation_events.idempotency_key` constraint and atomic `UPDATE ... RETURNING` claiming remain the authoritative source of truth across restarts.

## Docker Networking (Containerized FastAPI <-> n8n Container)

- Both `a3-lead-api` (FastAPI) and `a3-lead-n8n` (n8n) communicate over the private Docker bridge network `a3_lead_net` (with alias `n8n` and container name `a3-lead-api`).
- Therefore, the workflow HTTP Request nodes target `http://a3-lead-api:8000/api/v1/automation/...` directly inside `a3_lead_net`, and containerized FastAPI dispatches outbound webhooks to `http://a3-lead-n8n:5678/webhook/project1-lead-automation` (host-run FastAPI uses `http://127.0.0.1:5678/webhook/project1-lead-automation`).
- If running FastAPI directly on the Windows host instead of Docker, use `http://host.docker.internal:8000/api/v1/automation/...` in the workflow nodes.
