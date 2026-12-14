#!/usr/bin/env bash
# Daily AGMARKNET ingest for a Mac that can reach data.gov.in.
# Reads keys from the repo .env. Does not embed secrets.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$REPO_ROOT"

mkdir -p "$REPO_ROOT/logs"
LOG_FILE="$REPO_ROOT/logs/ingest.log"

{
  echo "===== $(date '+%Y-%m-%d %H:%M:%S %Z') ====="
  # shellcheck source=/dev/null
  source "$REPO_ROOT/backend/.venv/bin/activate"
  set +e
  python "$REPO_ROOT/backend/scripts/ingest.py"
  status=$?
  set -e
  echo "===== exit ${status} ====="
  exit "${status}"
} >>"$LOG_FILE" 2>&1
