# 05 — Deployment & Runbook

## 1. Local Docker Compose Workflow ($0 Dev)

All local development runs via `docker-compose.yml` with zero cloud dependencies:
- `postgres`: `pgvector/pgvector:pg16` (port `5432`, persistent volume `pgdata`)
- `redis`: `redis:7-alpine` (port `6379`, persistent volume `redisdata`)
- `minio` *(optional S3-compatible local storage)* or local filesystem mount (`./storage`)
- `api`: FastAPI + Uvicorn (port `8000`, multi-stage non-root Dockerfile)
- `worker`: ARQ async worker (`python -m arq apps.worker.main.WorkerSettings`)
- `web`: Next.js thin client (port `3000`)

### Common Local Commands
```bash
cp .env.example .env
docker compose up -d --build
docker compose exec api alembic upgrade head
docker compose logs -f api worker
```

---

## 2. CI/CD Pipeline (GitHub Actions)

### Workflow 1: `.github/workflows/ci.yml` (Runs on every PR & push to `main`)
1. **`backend-and-evals`:** Starts `postgres` (`pgvector/pgvector:pg16`) and `redis` (`redis:7-alpine`) service containers and runs:
   - `ruff check .`
   - `mypy --explicit-package-bases apps evals`
   - `alembic upgrade head`
   - `pytest -v` (isolated `knowflow_test` DB with transactional rollback)
   - `python -m evals.run_retrieval_eval` (`$0` Recall@5 + 0% cross-tenant leakage)
   - `python -m evals.run_workflow_eval` (`$0` approval gate, SSRF, and citation grounding)
2. **`web`:** Runs `npm ci`, `npm run lint`, `npm run typecheck`, and `npm run build` (`NEXT_PUBLIC_API_BASE_URL=/`) in `apps/web`.
3. **`docker`:** Validates `bash -n infra/scripts/*.sh`, `docker compose -f docker-compose.prod.yml config -q`, and `docker compose -f docker-compose.prod.yml build`.

### Workflow 2: `.github/workflows/deploy.yml` (Manual `workflow_dispatch` or `release` published)
- Targets GitHub `production` environment secrets (never hardcodes secrets or host IPs):
  - Required SSH secrets: `EC2_HOST` (e.g. `knowflow-ai.duckdns.org`), `EC2_USER` (e.g. `ubuntu`), `EC2_SSH_KEY`, optional `EC2_PORT` (`22`) and `EC2_APP_DIR` (`/opt/knowflow-ai`).
  - Optional `.env` provisioning secrets: `PROD_ENV_FILE` (full `.env` payload) and/or individual overrides (`DOMAIN_NAME`, `CORS_ORIGINS`, `NEXT_PUBLIC_API_BASE_URL`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, `JWT_SECRET_KEY`, `STORAGE_BACKEND`, `S3_BUCKET_NAME`, `AWS_REGION`, `EMBEDDING_PROVIDER`, `LLM_PROVIDER`, `GEMINI_API_KEY`, `DUCKDNS_SUBDOMAIN`, `DUCKDNS_TOKEN`).
- Checks out the requested branch/tag, syncs `.env` with `0600` permissions, and runs `SKIP_GIT_PULL=1 ./infra/scripts/deploy.sh`.

---

## 3. $0 AWS Free Tier Deployment Guide (EC2 + DuckDNS + Caddy + S3)

### 3.1 Target Topology (`ap-south-1`)
- **Compute:** 1x AWS EC2 `t3.micro` or `t2.micro` (Free Tier eligible, Ubuntu 24.04 LTS, `<= 30 GB` `gp3` EBS, `2 GB` swap file configured via `infra/scripts/ec2_bootstrap.sh`).
- **Security Group & Firewall:** Inbound ports restricted to `22` (SSH), `80` (HTTP), and `443` (HTTPS/HTTP3). PostgreSQL (`5432`) and Redis (`6379`) stay strictly on the internal `knowflow_internal` Docker bridge network.
- **Dynamic DNS & Automatic TLS:** **DuckDNS** (`knowflow-ai.duckdns.org`) + **Caddy** (`infra/docker/Caddyfile`) on ports `80`/`443`, automatically obtaining and renewing Let's Encrypt HTTPS certificates and routing `/api/*`, `/healthz`, `/readyz`, `/docs`, and `/openapi.json` to `api:8000` and all remaining traffic to `web:3000`.
- **Database & Queue:** PostgreSQL 16 (`pgvector`) + Redis 7 running as containers on the same EC2 host (avoids RDS/ElastiCache charges).
- **Object Storage:** AWS S3 bucket `knowflow-ai-docs-205286070979` (`ap-south-1`, Block Public Access enabled, `SSE-S3` active, 1-day incomplete multipart upload lifecycle rule) accessed via EC2 IAM Instance Profile (or scoped IAM credentials).

### 3.2 First-Time EC2 Bootstrap & Deploy
1. Launch EC2 (`t3.micro`/`t2.micro`, Ubuntu 24.04 LTS, `<= 30 GB` EBS, `ap-south-1`) with SG allowing `22`, `80`, `443` only, and attach the S3 IAM role.
2. Clone the repo into `/opt/knowflow-ai` and run bootstrap:
   ```bash
   chmod +x infra/scripts/*.sh
   ./infra/scripts/ec2_bootstrap.sh
   ```
3. Configure `/opt/knowflow-ai/.env` (never commit `.env`):
   ```bash
   DOMAIN_NAME=knowflow-ai.duckdns.org
   CORS_ORIGINS=https://knowflow-ai.duckdns.org
   NEXT_PUBLIC_API_BASE_URL=/
   DUCKDNS_SUBDOMAIN=knowflow-ai
   DUCKDNS_TOKEN=<your-duckdns-token>
   STORAGE_BACKEND=s3
   S3_BUCKET_NAME=knowflow-ai-docs-205286070979
   AWS_REGION=ap-south-1
   AWS_DEFAULT_REGION=ap-south-1
   S3_REGION=ap-south-1
   ```
   Also set strong `JWT_SECRET_KEY`, `POSTGRES_PASSWORD`, and `GEMINI_API_KEY` (if using Gemini).
4. Deploy and verify:
   ```bash
   ./infra/scripts/deploy.sh
   ```
   `deploy.sh` updates `knowflow-ai.duckdns.org` with the EC2 instance's current public IPv4 (via IMDSv2 + DuckDNS API when `DUCKDNS_TOKEN` is set), builds `docker-compose.prod.yml`, runs `alembic upgrade head`, starts all services, prunes dangling images, and checks `/healthz` and `/readyz` both inside `api` and over `https://knowflow-ai.duckdns.org`.

### 3.3 Dynamic IP Updates After EC2 Stop / Start
Because stopping an EC2 instance releases its ephemeral public IPv4 (avoiding Elastic IP charges), restart workflows should refresh DuckDNS before serving traffic:
- Re-running `./infra/scripts/deploy.sh` (with `DUCKDNS_TOKEN` in `.env`) automatically updates `knowflow-ai.duckdns.org` to the new public IPv4.
- Alternatively, run a lightweight one-line DuckDNS refresh on boot/start without storing the token in git:
  ```bash
  set -a && source /opt/knowflow-ai/.env && set +a
  curl -fsS -G "https://www.duckdns.org/update" --data-urlencode "domains=${DUCKDNS_SUBDOMAIN}" --data-urlencode "token=${DUCKDNS_TOKEN}" --data-urlencode "ip="
  ```

### 3.4 Credit-Protection Checklist (Strict $0 Guardrails)
1. **AWS Budgets Alert:** Create a `$1.00` monthly budget alert in AWS Billing before launching EC2.
2. **No Managed Paid Add-ons:** Do NOT provision NAT Gateways, Application Load Balancers (ALB), RDS Multi-AZ, or ElastiCache. Use Caddy on EC2 + S3.
3. **EBS & Elastic IP Hygiene:** Stay within `<= 30 GB` EBS total; avoid allocating Elastic IPs (use DuckDNS instead—unattached EIPs incur hourly charges).
4. **S3 Lifecycle Rule:** Auto-delete incomplete multipart uploads after 1 day; cap max upload size at `25 MB`.
5. **LLM Cost Cap & Teardown Discipline:** Enforce `WORKFLOW_MAX_STEPS` (`6`, cap `10`) and `WORKFLOW_TOKEN_BUDGET` (`16000`); stop or tear down non-essential cloud resources when not actively testing or demoing.

---

## 4. Observability & Health Checks

- **Structured JSON Logs:** All `api` and `worker` logs emit single-line JSON to `stdout`:
  `{"timestamp": "...", "level": "INFO", "service": "api", "request_id": "...", "tenant_id": "...", "event": "document_uploaded"}`
- **Endpoints:**
  - `GET /healthz`: Fast liveness probe (process up).
  - `GET /readyz`: Verifies PostgreSQL `SELECT 1` and Redis `PING` before Caddy/deploy scripts route traffic.

---

## 5. Incident & Teardown Runbook

### 5.1 Common Incident Procedures
- **Worker Stuck / Queue Backlog:**
  1. Check worker logs: `docker compose -f docker-compose.prod.yml logs --tail=200 worker`
  2. Check Redis queue depth: `docker compose -f docker-compose.prod.yml exec redis redis-cli LLEN arq:queue`
  3. Restart worker gracefully: `docker compose -f docker-compose.prod.yml restart worker`
- **Database Backup & Restore:**
  - Backup: `docker compose -f docker-compose.prod.yml exec -T postgres pg_dump -U knowflow knowflow | gzip > backup_$(date +%F).sql.gz`
  - Restore: `gunzip -c backup_YYYY-MM-DD.sql.gz | docker compose -f docker-compose.prod.yml exec -T postgres psql -U knowflow knowflow`
- **Failed Ingestion Job:**
  - Query `ingestion_jobs` for `error_code` / `error_message`; fix or re-upload document (idempotency key prevents duplicate chunks).

### 5.2 Credit-Safe Stop & Clean AWS Teardown (`ap-south-1`)
- **Pause Between Demos (Keep EBS <= 30 GB & S3 Bucket):**
  1. Stop containers on EC2: `docker compose -f docker-compose.prod.yml down --remove-orphans`
  2. Stop the EC2 instance in AWS Console / CLI (`aws ec2 stop-instances --region ap-south-1 --instance-ids <id>`).
  3. Verify zero active compute/EIP/NAT/ALB spend from your workstation:
     ```bash
     AWS_REGION=ap-south-1 ./infra/scripts/teardown_verify.sh
     ```
- **Full Teardown (Zero Ongoing Cost):**
  1. Stop and remove containers/volumes: `REMOVE_VOLUMES=1 ./infra/scripts/teardown_verify.sh`
  2. Empty and delete `s3://knowflow-ai-docs-205286070979` if no longer needed.
  3. Terminate the EC2 instance (verify its EBS volume has `DeleteOnTermination=true`).
  4. Re-run `AWS_REGION=ap-south-1 ./infra/scripts/teardown_verify.sh` to confirm **0** running/pending EC2 instances, **0** unassociated Elastic IPs, **0** RDS instances, **0** NAT Gateways, and **0** ELBv2 load balancers in `ap-south-1`.
