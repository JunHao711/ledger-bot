#!/usr/bin/env bash
# Backup the production database to ./backups/expense_<date>.sql.gz and keep the last 14 days.
# Run from anywhere:  bash scripts/backup.sh
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p backups

FILE="backups/expense_$(date +%F_%H%M%S).sql.gz"
TMP="$FILE.partial"   # written here first, renamed only when complete, so a failed run can never damage a good backup
DC="docker compose --env-file .env.prod -f docker-compose.prod.yml"

if ! $DC exec -T db pg_dump -U expense --no-owner --no-acl expense | gzip > "$TMP"; then
    rm -f "$TMP"; echo "backup FAILED: pg_dump did not finish" >&2; exit 1
fi

# A backup that is empty or half-written is worse than none: check it really contains our tables.
if [ "$(gzip -dc "$TMP" | grep -c '^CREATE TABLE')" -lt 5 ]; then
    rm -f "$TMP"; echo "backup FAILED: dump looks incomplete" >&2; exit 1
fi

mv "$TMP" "$FILE"
find backups -name 'expense_*.sql.gz' -mtime +14 -delete
echo "$(date '+%F %T') backup ok: $FILE ($(du -h "$FILE" | cut -f1))"
