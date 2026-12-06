# Security Posture & Known Limitations

This document candidly summarizes implemented security controls alongside **known gaps and non-local deployment blockers** audited through Step 12.

---

## 1. Implemented Security & Reliability Controls

- **Container Hardening (`a3-lead-api`):**
  - Runs as unprivileged non-root `appuser` (`uid=10001`).
  - Drops all Linux kernel capabilities (`cap_drop: [ALL]`) and sets `no-new-privileges:true`.
  - Publishes only to loopback (`127.0.0.1:8000`) while communicating with PostgreSQL (`127.0.0.1:5432`) and n8n (`127.0.0.1:5678`) over private Docker bridge `a3_lead_net`.
- **Secrets Isolation Outside Synced Storage:**
  - Live `.env` credentials are stored at `%USERPROFILE%\.config\a3-lead-management\.env` outside OneDrive, ignored by `.gitignore` and `.dockerignore`.
  - Git working tree and commit history (`9` commits) contain zero private keys, live credentials, or non-synthetic passwords (verified via regex scan).
- **Webhook & Callback Replay Protection:**
  - Protected automation endpoints (`/authorize`, `/callback`, `/dispatch`, `/dispatch-pending`) validate `X-Automation-Secret` using constant-time `hmac.compare_digest` and enforce a 300-second `X-Automation-Timestamp` replay window.
- **Database Concurrency & SQL Injection Safety:**
  - ORM parameterized queries throughout; `LIKE`/`ILIKE` wildcards are escaped for literal substring matching.
  - Pre-execution `/authorize` acquires a row-level lock (`SELECT ... FOR UPDATE`) to serialize concurrent callbacks/triggers.
- **Prompt Injection & AI Guardrails:**
  - `name` and `email` PII are excluded from Ollama prompts (`LeadInferenceInput`).
  - Untrusted text is delimited inside `<lead_data>` tags, ignored for scoring numbers, inspected by `semantic_validator.py` and `_SUSPICIOUS_TEXT_RE`, and automatically routed to `requires_human_review=true` / `HUMAN_REVIEW_WORKFLOW` when injection patterns or unverified claims appear.
- **Sanitized Error & Log Redaction:**
  - Structured logging (`app/core/logging.py`) strips newlines, control characters, and ANSI escape sequences (`sanitize_log_text`) and masks DB URLs, tokens, emails, and requirements. Error payloads exclude stack traces and raw validation input values.
- **Dry-Run Enforcement:**
  - `N8N_DRY_RUN_MODE=true` keeps external customer outreach disabled by default.

---

## 2. Known Limitations & Pre-Production Blockers

| Area | Current State | Risk / Impact | Required Remediation Before Production |
| --- | --- | --- | --- |
| **n8n Container Image (`n8nio/n8n:1.85.4`)** | Local image pinned at `1.85.4`, bound to `127.0.0.1:5678` | Subject to critical upstream CVEs published after `1.85.4` (including `CVE-2025-68613` CVSS 9.9, `CVE-2026-21858` CVSS 10.0, `CVE-2026-21877` CVSS 9.9) | Upgrade `n8nio/n8n` to patched `>= 1.123.x` or `2.x` prior to any shared/internet deployment |
| **Lead Endpoint Authentication** | `/api/v1/leads*`, `POST /qualify`, `POST /score`, `POST /automation`, and read endpoints require no user auth | Intended for local single-developer/demo operation only | Add JWT / OAuth2 / API Key auth + RBAC + rate limiting at gateway |
| **Host Ollama Socket Binding** | Windows Ollama listens on `::` port `11434` (`Get-NetTCPConnection`) rather than strict `127.0.0.1` | Relies on host OS firewall/LAN isolation; any host-reachable network neighbor could probe Ollama if firewall allows | Bind `OLLAMA_HOST=127.0.0.1:11434` or enforce host firewall / private internal network rule |
| **Receiver-Side HMAC in n8n** | FastAPI sends `X-Automation-Signature` (`sha256=...`), but n8n Code node validates only `X-Automation-Secret` + timestamp | Shared-secret + replay check works, without full raw-body integrity checking inside n8n | Verify raw payload HMAC signature at an ingress proxy or custom n8n webhook middleware |
| **Container Env Secret Mounting** | Compose injects `.env` via `env_file` into process environment | Variables visible via `docker inspect` / container env rather than encrypted secrets mount | Migrate to Docker Secrets, HashiCorp Vault, or cloud secret manager (`_FILE` pattern) |
| **Small-Model (`qwen2.5:1.5b`) Bounds** | Lightweight 1.5B quantized model chosen for 8 GB RAM host | Lower semantic nuance than 7B+ or cloud models; relies on Python deterministic fallbacks | Upgrade `OLLAMA_MODEL` on dedicated GPU/server hardware if deeper text nuance is needed |
| **Uncalibrated Scoring Weights** | `lead_scoring_v1.0` thresholds (`75`/`40`) are policy-defined heuristics | Not yet tuned against real historical win/loss CRM conversion data | Calibrate thresholds empirically after collecting labeled conversion outcomes |
