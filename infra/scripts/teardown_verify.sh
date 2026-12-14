#!/usr/bin/env bash
# ==============================================================================
# KnowFlow AI — AWS Free Tier Credit-Protection & Teardown Verification Script
# Stops local production containers (if running on host) and verifies via AWS CLI
# that zero running billable EC2 instances, unassociated Elastic IPs, RDS
# instances, NAT Gateways, or ELBv2 load balancers remain in ap-south-1.
# ==============================================================================
set -euo pipefail

APP_DIR="${APP_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}"
COMPOSE_FILE="${COMPOSE_FILE:-docker-compose.prod.yml}"
AWS_REGION="${AWS_REGION:-${AWS_DEFAULT_REGION:-ap-south-1}}"
REMOVE_VOLUMES="${REMOVE_VOLUMES:-0}"

if command -v docker >/dev/null 2>&1 && [[ -f "${APP_DIR}/${COMPOSE_FILE}" ]]; then
  echo "[1/7] Stopping production containers in ${APP_DIR}..."
  if [[ "${REMOVE_VOLUMES}" == "1" ]]; then
    docker compose -f "${APP_DIR}/${COMPOSE_FILE}" down -v --remove-orphans || true
  else
    docker compose -f "${APP_DIR}/${COMPOSE_FILE}" down --remove-orphans || true
  fi
else
  echo "[1/7] Docker or ${COMPOSE_FILE} not present on this host; skipping container stop."
fi

if ! command -v aws >/dev/null 2>&1; then
  echo "ERROR: AWS CLI ('aws') is required to verify AWS resources." >&2
  exit 1
fi

FAILURES=0

echo "[2/7] Checking running/pending EC2 instances in ${AWS_REGION}..."
RUNNING_EC2="$(aws ec2 describe-instances \
  --region "${AWS_REGION}" \
  --filters "Name=instance-state-name,Values=pending,running,stopping" \
  --query "Reservations[].Instances[].InstanceId" \
  --output text)"
if [[ -n "${RUNNING_EC2}" ]]; then
  echo "ALERT: Active EC2 instances found: ${RUNNING_EC2}" >&2
  FAILURES=$((FAILURES + 1))
else
  echo "OK: 0 running/pending EC2 instances."
fi

echo "[3/7] Checking unassociated Elastic IPs in ${AWS_REGION}..."
UNATTACHED_EIPS="$(aws ec2 describe-addresses \
  --region "${AWS_REGION}" \
  --query "Addresses[?AssociationId==null].PublicIp" \
  --output text)"
if [[ -n "${UNATTACHED_EIPS}" ]]; then
  echo "ALERT: Unassociated Elastic IPs (incurring hourly charges): ${UNATTACHED_EIPS}" >&2
  FAILURES=$((FAILURES + 1))
else
  echo "OK: 0 unassociated Elastic IPs."
fi

echo "[4/7] Checking RDS DB instances in ${AWS_REGION}..."
RDS_INSTANCES="$(aws rds describe-db-instances \
  --region "${AWS_REGION}" \
  --query "DBInstances[].DBInstanceIdentifier" \
  --output text)"
if [[ -n "${RDS_INSTANCES}" ]]; then
  echo "ALERT: RDS DB instances found: ${RDS_INSTANCES}" >&2
  FAILURES=$((FAILURES + 1))
else
  echo "OK: 0 RDS DB instances."
fi

echo "[5/7] Checking NAT Gateways in ${AWS_REGION}..."
NAT_GATEWAYS="$(aws ec2 describe-nat-gateways \
  --region "${AWS_REGION}" \
  --filter "Name=state,Values=pending,available" \
  --query "NatGateways[].NatGatewayId" \
  --output text)"
if [[ -n "${NAT_GATEWAYS}" ]]; then
  echo "ALERT: Active NAT Gateways found: ${NAT_GATEWAYS}" >&2
  FAILURES=$((FAILURES + 1))
else
  echo "OK: 0 active NAT Gateways."
fi

echo "[6/7] Checking ELBv2 load balancers in ${AWS_REGION}..."
ELBV2_LBS="$(aws elbv2 describe-load-balancers \
  --region "${AWS_REGION}" \
  --query "LoadBalancers[].LoadBalancerArn" \
  --output text)"
if [[ -n "${ELBV2_LBS}" ]]; then
  echo "ALERT: ELBv2 load balancers found: ${ELBV2_LBS}" >&2
  FAILURES=$((FAILURES + 1))
else
  echo "OK: 0 ELBv2 load balancers."
fi

echo "[7/7] Listing S3 buckets for review..."
S3_BUCKETS="$(aws s3api list-buckets --region "${AWS_REGION}" --query "Buckets[].Name" --output text)"
if [[ -n "${S3_BUCKETS}" ]]; then
  echo "INFO: S3 buckets present (verify empty/delete if tearing down completely): ${S3_BUCKETS}"
else
  echo "OK: 0 S3 buckets."
fi

if [[ "${FAILURES}" -gt 0 ]]; then
  echo "FAILED: ${FAILURES} billable resource check(s) triggered alerts in ${AWS_REGION}." >&2
  exit 1
fi

echo "SUCCESS: Zero running EC2, unassociated EIPs, RDS instances, NAT Gateways, or ELBv2 load balancers in ${AWS_REGION}."
