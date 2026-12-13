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

## 2. CI/CD Pipeline Plan (GitHub Actions)

### Workflow 1: `ci.yml` (Runs on every PR & push to `main`)
1. **Lint & Format:** `ruff check .` and `ruff format --check .`
2. **Type Check:** `mypy apps/api apps/worker` (or `pyright`)
3. **Unit & Integration Tests:** Start `postgres` (`pgvector:pg16`) and `redis` (`7-alpine`) service containers, run `alembic upgrade head`, execute `pytest tests/` against an isolated test database or transactional rollback setup (never against dev/prod data).
4. **Deterministic Evals:** Run `python -m evals.run_retrieval_eval` (verifies Recall@5 and 0% cross-tenant leakage without paid LLM calls).
5. **Container Build Check:** `docker compose build` to verify Dockerfiles stay green.

### Workflow 2: `deploy.yml` (Manual `workflow_dispatch` or tag push)
- SSH/SSM into EC2 instance, `git pull`, `docker compose -f docker-compose.prod.yml pull && docker compose -f docker-compose.prod.yml up -d --build`, run `alembic upgrade head`, and verify `curl -f https://<domain>/readyz`.

---

## 3. $0 AWS Free Tier Deployment Guide (EC2 + Caddy + S3)

### 3.1 Target Topology
- **Compute:** 1x AWS EC2 `t2.micro` or `t3.micro` (Free Tier eligible, Ubuntu 24.04 LTS, 20–30 GB `gp3` EBS, 2 GB swap file configured for Python/embedding memory spikes).
- **Reverse Proxy & TLS:** **Caddy** container on ports `80`/`443` providing automatic Let's Encrypt HTTPS certificates with zero manual renewal.
- **Database & Queue:** PostgreSQL 16 (`pgvector`) + Redis 7 running as containers on the same EC2 host with EBS volume backups (avoids RDS/ElastiCache charges outside free tier limits).
- **Object Storage:** AWS S3 bucket (`knowflow-prod-docs-<account>`) with Block Public Access enabled, server-side encryption (`SSE-S3`), and IAM user/role scoped strictly to `s3:GetObject`, `s3:PutObject`, `s3:DeleteObject` on that bucket.

### 3.2 Credit-Protection Checklist (Strict $0 Guardrails)
1. **AWS Budgets Alert:** Create a Zero-Spend / `$1.00` monthly budget alert in AWS Billing before launching EC2.
2. **No Managed Paid Add-ons:** Do NOT provision NAT Gateways, Application Load Balancers (ALB), RDS Multi-AZ, or ElastiCache. Use Caddy on EC2 + S3.
3. **EBS & Elastic IP Hygiene:** Stay within 30 GB EBS total; release any unattached Elastic IPs immediately (unattached EIPs incur hourly charges).
4. **S3 Lifecycle Rule:** Auto-delete incomplete multipart uploads after 1 day; cap max upload size at `25 MB`.
5. **LLM Cost Cap & Teardown Discipline:** Use free-tier API quotas or local/open-weight models; enforce `max_tokens` and per-run token budgets in `apps/worker`; stop or tear down non-essential cloud resources when not actively testing or demoing.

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
  1. Check worker logs: `docker compose logs --tail=200 worker`
  2. Check Redis queue depth: `docker compose exec redis redis-cli LLEN arq:queue`
  3. Restart worker gracefully: `docker compose restart worker`
- **Database Backup & Restore:**
  - Backup: `docker compose exec -T postgres pg_dump -U knowflow knowflow | gzip > backup_$(date +%F).sql.gz`
  - Restore: `gunzip -c backup_YYYY-MM-DD.sql.gz | docker compose exec -T postgres psql -U knowflow knowflow`
- **Failed Ingestion Job:**
  - Query `ingestion_jobs` for `error_code` / `error_message`; fix or re-upload document (idempotency key prevents duplicate chunks).

### 5.2 Clean AWS Teardown (Zero Ongoing Cost)
1. Stop containers: `docker compose -f docker-compose.prod.yml down -v`
2. Empty and delete the S3 bucket.
3. Terminate the EC2 instance (verify EBS volume is deleted with it).
4. Verify **0** running instances, **0** unattached EBS volumes, and **0** Elastic IPs in AWS Console.
