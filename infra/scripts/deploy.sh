#!/usr/bin/env bash
# ==============================================================================
# KnowFlow AI — Production Deploy Script
# Optionally updates DuckDNS dynamic IPv4, pulls latest code, builds images,
# runs Alembic migrations, restarts stack, prunes dangling images, and verifies
# /healthz + /readyz both internally and through Caddy.
# ==============================================================================
set -euo pipefail

APP_DIR="${APP_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}"
COMPOSE_FILE="${COMPOSE_FILE:-docker-compose.prod.yml}"
SKIP_GIT_PULL="${SKIP_GIT_PULL:-0}"
VERIFY_PROXY="${VERIFY_PROXY:-1}"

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
  echo "[1/7] Pulling latest code..."
  git pull --ff-only
else
  echo "[1/7] Skipping git pull."
fi

DOMAIN_NAME="${DOMAIN_NAME:-localhost}"
DUCKDNS_TOKEN="${DUCKDNS_TOKEN:-}"
DUCKDNS_SUBDOMAIN="${DUCKDNS_SUBDOMAIN:-}"
if [[ -z "${DUCKDNS_SUBDOMAIN}" ]] && [[ "${DOMAIN_NAME}" == *.duckdns.org ]]; then
  DUCKDNS_SUBDOMAIN="${DOMAIN_NAME%.duckdns.org}"
fi

if [[ -n "${DUCKDNS_TOKEN}" ]] && [[ -n "${DUCKDNS_SUBDOMAIN}" ]]; then
  echo "[2/7] Updating DuckDNS IPv4 record for ${DUCKDNS_SUBDOMAIN}.duckdns.org..."
  IMDS_TOKEN="$(curl -fsS --max-time 2 -X PUT "http://169.254.169.254/latest/api/token" \
    -H "X-aws-ec2-metadata-token-ttl-seconds: 60" 2>/dev/null || true)"
  PUBLIC_IP=""
  if [[ -n "${IMDS_TOKEN}" ]]; then
    PUBLIC_IP="$(curl -fsS --max-time 2 \
      -H "X-aws-ec2-metadata-token: ${IMDS_TOKEN}" \
      "http://169.254.169.254/latest/meta-data/public-ipv4" 2>/dev/null || true)"
  fi

  DUCKDNS_RESP="$(curl -fsS --max-time 10 -G "https://www.duckdns.org/update" \
    --data-urlencode "domains=${DUCKDNS_SUBDOMAIN}" \
    --data-urlencode "token=${DUCKDNS_TOKEN}" \
    --data-urlencode "ip=${PUBLIC_IP}")"
  if [[ "${DUCKDNS_RESP}" != "OK" ]]; then
    echo "ERROR: DuckDNS update returned unexpected response: ${DUCKDNS_RESP}" >&2
    exit 1
  fi
  echo "DuckDNS record updated for ${DUCKDNS_SUBDOMAIN}.duckdns.org${PUBLIC_IP:+ -> ${PUBLIC_IP}}."
else
  echo "[2/7] Skipping DuckDNS update (DUCKDNS_TOKEN not set)."
fi

echo "[3/7] Building production Docker images..."
docker compose -f "${COMPOSE_FILE}" build

echo "[4/7] Starting postgres and redis..."
docker compose -f "${COMPOSE_FILE}" up -d --wait postgres redis

echo "[5/7] Running Alembic database migrations..."
docker compose -f "${COMPOSE_FILE}" run --rm --no-deps api alembic upgrade head

echo "[6/7] Restarting production services and pruning dangling images..."
docker compose -f "${COMPOSE_FILE}" up -d --remove-orphans
docker image prune -f

echo "[7/7] Verifying /healthz and /readyz..."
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
  echo "ERROR: API failed internal /healthz or /readyz verification." >&2
  docker compose -f "${COMPOSE_FILE}" logs --tail=50 api worker
  exit 1
fi

if [[ "${VERIFY_PROXY}" == "1" ]]; then
  if [[ "${DOMAIN_NAME}" != "localhost" ]]; then
    curl -fsS --retry 8 --retry-delay 5 "https://${DOMAIN_NAME}/healthz" >/dev/null
    curl -fsS --retry 8 --retry-delay 5 "https://${DOMAIN_NAME}/readyz" >/dev/null
    echo "Verified Caddy HTTPS endpoints on https://${DOMAIN_NAME}/{healthz,readyz}."
  else
    curl -fsSk --retry 6 --retry-delay 3 --resolve "localhost:443:127.0.0.1" "https://localhost/healthz" >/dev/null
    curl -fsSk --retry 6 --retry-delay 3 --resolve "localhost:443:127.0.0.1" "https://localhost/readyz" >/dev/null
    echo "Verified Caddy local HTTPS endpoints on https://localhost/{healthz,readyz}."
  fi
fi

echo "Deployment succeeded: /healthz and /readyz are green."
