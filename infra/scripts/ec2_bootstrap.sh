#!/usr/bin/env bash
# ==============================================================================
# KnowFlow AI — Idempotent Ubuntu EC2 Bootstrap Script ($0 Free Tier Safe)
# Installs Docker + Compose v2, configures UFW (22/80/443 only), creates 2G swap,
# and prepares .env + docker-compose.prod.yml.
# ==============================================================================
set -euo pipefail

APP_DIR="${APP_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}"
SWAP_SIZE="${SWAP_SIZE:-2G}"

if [[ "${EUID}" -ne 0 ]]; then
  SUDO="sudo"
else
  SUDO=""
fi

echo "[1/5] Updating apt cache and installing base prerequisites..."
${SUDO} apt-get update -y
${SUDO} apt-get install -y --no-install-recommends \
  ca-certificates \
  curl \
  git \
  gnupg \
  lsb-release \
  ufw

echo "[2/5] Installing Docker Engine & Docker Compose v2 (if missing)..."
if ! command -v docker >/dev/null 2>&1; then
  ${SUDO} install -m 0755 -d /etc/apt/keyrings
  if [[ ! -f /etc/apt/keyrings/docker.asc ]]; then
    curl -fsSL https://download.docker.com/linux/ubuntu/gpg | ${SUDO} tee /etc/apt/keyrings/docker.asc >/dev/null
    ${SUDO} chmod a+r /etc/apt/keyrings/docker.asc
  fi

  ARCH="$(dpkg --print-architecture)"
  CODENAME="$(. /etc/os-release && echo "${VERSION_CODENAME}")"
  echo \
    "deb [arch=${ARCH} signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu ${CODENAME} stable" | \
    ${SUDO} tee /etc/apt/sources.list.d/docker.list >/dev/null

  ${SUDO} apt-get update -y
  ${SUDO} apt-get install -y --no-install-recommends \
    docker-ce \
    docker-ce-cli \
    containerd.io \
    docker-buildx-plugin \
    docker-compose-plugin
  ${SUDO} systemctl enable --now docker
else
  echo "Docker already installed: $(docker --version)"
fi

TARGET_USER="${SUDO_USER:-${USER:-ubuntu}}"
if id "${TARGET_USER}" >/dev/null 2>&1; then
  ${SUDO} usermod -aG docker "${TARGET_USER}" || true
fi

echo "[3/5] Configuring UFW firewall (22, 80, 443 only)..."
${SUDO} ufw default deny incoming
${SUDO} ufw default allow outgoing
${SUDO} ufw allow 22/tcp comment "SSH"
${SUDO} ufw allow 80/tcp comment "HTTP (Caddy)"
${SUDO} ufw allow 443/tcp comment "HTTPS (Caddy)"
${SUDO} ufw allow 443/udp comment "HTTP/3 (Caddy)"
${SUDO} ufw --force enable

echo "[4/5] Configuring ${SWAP_SIZE} swap file (if not present)..."
if ! swapon --show | grep -q "/swapfile"; then
  if [[ ! -f /swapfile ]]; then
    ${SUDO} fallocate -l "${SWAP_SIZE}" /swapfile || ${SUDO} dd if=/dev/zero of=/swapfile bs=1M count=2048
    ${SUDO} chmod 600 /swapfile
    ${SUDO} mkswap /swapfile
  fi
  ${SUDO} swapon /swapfile
  if ! grep -q "^/swapfile " /etc/fstab; then
    echo "/swapfile none swap sw 0 0" | ${SUDO} tee -a /etc/fstab >/dev/null
  fi
else
  echo "Swap already active."
fi

echo "[5/5] Preparing application directory (${APP_DIR})..."
cd "${APP_DIR}"
if [[ ! -f docker-compose.prod.yml ]]; then
  echo "ERROR: docker-compose.prod.yml not found in ${APP_DIR}" >&2
  exit 1
fi

if [[ ! -f .env ]]; then
  if [[ -f .env.example ]]; then
    cp .env.example .env
    chmod 600 .env
    echo "Created .env from .env.example. Populate production secrets before running deploy.sh."
  else
    echo "WARNING: Neither .env nor .env.example found in ${APP_DIR}." >&2
  fi
else
  chmod 600 .env
  echo ".env already exists."
fi

echo "Bootstrap complete. Next:"
echo "  1. Populate .env (DOMAIN_NAME=knowflow-ai.duckdns.org, DUCKDNS_TOKEN, JWT_SECRET_KEY, POSTGRES_PASSWORD, S3_BUCKET_NAME, AWS_REGION=ap-south-1)."
echo "  2. If added to the docker group in this session, re-login or run 'newgrp docker'."
echo "  3. Run ./infra/scripts/deploy.sh"
