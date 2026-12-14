#!/usr/bin/env bash
# ==============================================================================
# KnowFlow AI — Production Deploy Script
# Pulls latest code, builds images, runs Alembic migrations, restarts stack,
# prunes dangling images, and verifies /healthz + /readyz.
# ==============================================================================
set -euo pipefail

APP_DIR="${APP_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}"
COMPOSE_FILE="${COMPOSE_FILE:-docker-compose.prod.yml}"
SKIP_GIT_PULL="${SKIP_GIT_PULL:-0}"

cd "${APP_DIR}"

if [[ ! -f "${COMPOSE_FILE}" ]]; then
  echo "ERROR: ${COMPOSE_FILE} not found in ${APP_DIR}" >&2
  exit 1
fi

if [[ ! -f .env ]]; then
  echo "ERROR: .env file is missing in ${APP_DIR}. Copy .env.example and set production secrets." >&2
  exit 1
fi

set -a
# shellcheck disable=SC1091
source .env
set +a

if [[ "${SKIP_GIT_PULL}" != "1" ]] && [[ -d .git ]]; then
  echo "[1/6] Pulling latest code..."
  git pull --ff-only
else
  echo "[1/6] Skipping git pull."
fi

echo "[2/6] Building production Docker images..."
docker compose -f "${COMPOSE_FILE}" build

echo "[3/6] Starting postgres and redis..."
docker compose -f "${COMPOSE_FILE}" up -d --wait postgres redis

echo "[4/6] Running Alembic database migrations..."
docker compose -f "${COMPOSE_FILE}" run --rm --no-deps api alembic upgrade head

echo "[5/6] Restarting production services and pruning dangling images..."
docker compose -f "${COMPOSE_FILE}" up -d --remove-orphans
docker image prune -f

echo "[6/6] Verifying /healthz and /readyz..."
HEALTH_OK=0
for attempt in $(seq 1 12); do
  if docker compose -f "${COMPOSE_FILE}" exec -T api \
    python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3); urllib.request.urlopen('http://127.0.0.1:8000/readyz', timeout=3)" \
    >/dev/null 2>&1; then
    HEALTH_OK=1
    break
  fi
  echo "Waiting for API readiness (${attempt}/12)..."
  sleep 5
done

if [[ "${HEALTH_OK}" -ne 1 ]]; then
  echo "ERROR: API failed /healthz or /readyz verification." >&2
  docker compose -f "${COMPOSE_FILE}" logs --tail=50 api worker
  exit 1
fi

echo "Deployment succeeded: /healthz and /readyz are green."
