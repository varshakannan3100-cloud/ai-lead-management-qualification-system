# Deployment & Operations Guide

This guide covers prerequisites, environment setup, running against the existing Docker infrastructure vs. a fresh installation, Alembic migrations, workflow setup, logging, health probes, backup/recovery, and pre-production hardening.

> **Important Scope Notice:** This system is a **local containerized portfolio MVP** built for reproducible local evaluation (`127.0.0.1`). Review [SECURITY_LIMITATIONS.md](SECURITY_LIMITATIONS.md) before exposing any port beyond localhost.

---

## 1. Prerequisites & Resource Requirements

- **OS:** Windows 10/11 (PowerShell 5.1+) or Linux / macOS
- **RAM:** 8 GB minimum (recommended: 16 GB+ if keeping Ollama loaded continuously alongside Docker Desktop)
- **Disk Space:** ~5 GB free (Docker images: API ~284 MB, Postgres Alpine ~260 MB, n8n ~1.1 GB, Ollama `qwen2.5:1.5b` ~986 MB)
- **Software:**
  - Docker Engine + Docker Compose v2/v5 (`docker compose`)
  - Ollama installed locally on host (`ollama pull qwen2.5:1.5b`)
  - Python 3.13+ (for running local tests or host CLI tooling)

---

## 2. Environment Configuration (Secrets Outside Synced Folders)

Never store live credentials inside the repository or OneDrive/Dropbox/iCloud folders. Copy `.env.example` to a user-local path outside synced directories:

- **Windows:** `%USERPROFILE%\.config\a3-lead-management\.env`
- **Linux / macOS:** `~/.config/a3-lead-management/.env` (`chmod 600`)

Required variables to customize before starting:

```dotenv
# Primary & Test PostgreSQL URLs
DATABASE_URL="postgresql+psycopg://lead_dev:STRONG_DEV_PASSWORD@127.0.0.1:5432/lead_management"
TEST_DATABASE_URL="postgresql+psycopg://lead_test:STRONG_TEST_PASSWORD@127.0.0.1:5432/lead_management_test"

# Local Ollama
OLLAMA_BASE_URL="http://127.0.0.1:11434"
OLLAMA_MODEL="qwen2.5:1.5b"

# n8n Automation & Security
N8N_WEBHOOK_URL="http://127.0.0.1:5678/webhook/project1-lead-automation"
N8N_WEBHOOK_SECRET="GENERATE_RANDOM_32_BYTE_HEX"
N8N_CALLBACK_SECRET="GENERATE_DIFFERENT_32_BYTE_HEX"
N8N_DRY_RUN_MODE=true

# Additional variables required ONLY when provisioning fresh containers via docker-compose.fresh.yml:
POSTGRES_DB=lead_management
POSTGRES_USER=lead_dev
POSTGRES_PASSWORD="STRONG_DEV_PASSWORD"
N8N_ENCRYPTION_KEY="GENERATE_RANDOM_32_BYTE_HEX"
```

---

## 3. Startup Mode A: Existing Persistent Infrastructure (`docker-compose.yml`)

Use this when `a3-lead-postgres` (`a3_lead_postgres_data`) and `a3-lead-n8n` (`a3_lead_n8n_data`) already exist on the private Docker network `a3_lead_net`.

### Windows PowerShell

```powershell
# 1. Start existing Postgres & n8n if stopped
docker start a3-lead-postgres a3-lead-n8n

# 2. Build and start FastAPI container (uses external .env automatically)
docker compose up -d --build

# 3. Verify health & readiness
curl.exe -s http://127.0.0.1:8000/health
curl.exe -s http://127.0.0.1:8000/ready
```

### Linux / macOS

```bash
docker start a3-lead-postgres a3-lead-n8n
docker compose up -d --build
curl -s http://127.0.0.1:8000/ready
```

---

## 4. Startup Mode B: Fresh Developer Installation (`docker-compose.fresh.yml`)

Use this on a clean machine with **no** existing `a3-lead-postgres` or `a3-lead-n8n` containers. Do not run it concurrently on the same host ports (`5432`, `5678`, `8000`) while Mode A containers are active.

### Windows PowerShell

```powershell
# 1. Export required Compose interpolation vars from your external env or set directly in session
$env:POSTGRES_PASSWORD = "STRONG_DEV_PASSWORD"
$env:N8N_ENCRYPTION_KEY = "GENERATE_RANDOM_32_BYTE_HEX"
$env:APP_ENV_FILE = "$env:USERPROFILE\.config\a3-lead-management\.env"

# 2. Ensure Ollama model is present on host
ollama pull qwen2.5:1.5b

# 3. Build and start PostgreSQL, n8n, and FastAPI
docker compose -f docker-compose.fresh.yml up -d --build

# 4. Run database migrations
docker exec a3-lead-api alembic upgrade head
```

### Linux / macOS

```bash
export APP_ENV_FILE="$HOME/.config/a3-lead-management/.env"
set -a; source "$APP_ENV_FILE"; set +a
ollama pull qwen2.5:1.5b
docker compose -f docker-compose.fresh.yml up -d --build
docker exec a3-lead-api alembic upgrade head
```

### Fresh n8n First-Time Setup

1. Open `http://127.0.0.1:5678` and complete the n8n owner account setup.
2. Import [`workflows/n8n/project1_lead_automation_router.json`](../workflows/n8n/project1_lead_automation_router.json).
3. Configure the workflow's n8n Header Auth credentials (`N8N_WEBHOOK_SECRET` for Webhook Trigger and `N8N_CALLBACK_SECRET` for HTTP callbacks) as documented in [`workflows/n8n/README.md`](../workflows/n8n/README.md) and activate the workflow.
4. *(Optional for running host pytest/unittest integration tests):* Create the isolated `lead_management_test` database and `lead_test` role inside `a3-lead-postgres` matching `TEST_DATABASE_URL`, and apply migrations against `TEST_DATABASE_URL` via Alembic or test setup.

---

## 5. Database Migrations (Alembic)

All schema changes are tracked linearly under `alembic/versions/` (`a8c821dd98b2` through `7b30b444db68`).

```powershell
# Check current revision inside container
docker exec a3-lead-api alembic current

# Verify ORM models match migration head cleanly
docker exec a3-lead-api alembic check

# Apply pending migrations
docker exec a3-lead-api alembic upgrade head
```

Never auto-run `alembic upgrade head` blindly inside multiple concurrent API replicas; run migrations as a discrete release step before scaling.

---

## 6. Monitoring, Logs & Maintenance

- **Swagger UI:** `http://127.0.0.1:8000/docs`
- **Health (Liveness):** `GET http://127.0.0.1:8000/health`
- **Readiness (Dependencies):** `GET http://127.0.0.1:8000/ready`
- **API Logs (JSON lines, rotated 3x10MB):**
  ```powershell
  docker logs --tail 50 a3-lead-api
  ```
- **Memory Management on 8 GB Laptops:** Ollama automatically keeps loaded weights resident briefly after inference. Unload `qwen2.5:1.5b` manually whenever you need host RAM back:
  ```powershell
  ollama stop qwen2.5:1.5b
  ollama ps
  ```

---

## 7. Backup & Recovery

Never execute `docker compose down -v` or `docker volume prune` against persistent data volumes (`a3_lead_postgres_data`, `a3_lead_n8n_data`).

```powershell
# Logical PostgreSQL backup
docker exec a3-lead-postgres pg_dump -U lead_dev -d lead_management -Fc > lead_management_backup.dump

# Verify n8n volume backup
docker run --rm -v a3_lead_n8n_data:/data -v "${PWD}:/backup" alpine tar czf /backup/n8n_data_backup.tar.gz -C /data .
```

---

## 8. Troubleshooting

| Symptom | Likely Cause | Resolution |
| --- | --- | --- |
| `/ready` returns `503` (`not_ready`) | PostgreSQL stopped or mismatched `DATABASE_URL` | Run `docker ps`, start `a3-lead-postgres`, verify `DB_HOST_OVERRIDE=postgres` and password in external `.env` |
| `/ready` returns `200` (`degraded`), `ollama: down` | Host Ollama not running or `host.docker.internal` unreachable | Run `ollama list` or restart Ollama on host; confirm `host.docker.internal:host-gateway` is set in Compose |
| `/ready` returns `200` (`degraded`), `n8n: down` | `a3-lead-n8n` container stopped | Run `docker start a3-lead-n8n` |
| `401 AUTOMATION_TIMESTAMP_EXPIRED` | Host clock skew or delayed replay (`>300s`) | Re-send with fresh epoch timestamp or check host/container clock synchronization |
| `docker compose -f docker-compose.fresh.yml` errors on `POSTGRES_PASSWORD` | Variables not exported in shell | Export `POSTGRES_PASSWORD` & `N8N_ENCRYPTION_KEY` in shell or pass `--env-file` containing them |
| `422` on `docker compose up` in `a3-lead-api` | `APP_ENV_FILE` path missing | Verify `~/.config/a3-lead-management/.env` exists and is readable |

---

## 9. Production Upgrade Blockers

Before moving beyond local localhost demonstration:
1. Upgrade `n8nio/n8n` from `1.85.4` to a current patched release (`>= 1.123.x` or `2.x`) to remediate critical upstream advisories (`CVE-2025-68613`, `CVE-2026-21858`, `CVE-2026-21877`).
2. Add user/client authentication (JWT, OAuth2, or API keys with RBAC) to public `/api/v1/leads*` endpoints and rate limiting at a TLS reverse proxy (Nginx / Caddy / Traefik).
3. Restrict host Ollama socket listener to loopback or private interface and firewall port `11434`.
4. Replace container `.env` file injection with platform secrets (Docker Secrets, Vault, or cloud KMS).
