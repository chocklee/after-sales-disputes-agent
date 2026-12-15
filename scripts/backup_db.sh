#!/usr/bin/env bash
set -euo pipefail

# PostgreSQL 定时备份与完整性校验脚本
# 用法：PGHOST=127.0.0.1 PGUSER=asda_prod PGDATABASE=asda ./scripts/backup_db.sh [backup_dir]

BACKUP_DIR="${1:-./backups}"
TIMESTAMP="$(date +%Y%m%d_%H%M%S)"
TARGET_FILE="${BACKUP_DIR}/asda_${PGDATABASE:-asda}_${TIMESTAMP}.sql.gz"

mkdir -p "${BACKUP_DIR}"
pg_dump --format=plain --no-owner --no-privileges | gzip > "${TARGET_FILE}"
gzip -t "${TARGET_FILE}"

echo "Backup created and verified: ${TARGET_FILE}"
