#!/usr/bin/env bash
# Prove that the newest backup can really be restored: load it into a throw-away database, count rows, delete it.
# Your real data is not touched. Run once after setting up backups, then every month.
#   bash scripts/restore_drill.sh
set -euo pipefail
cd "$(dirname "$0")/.."

LATEST="$(ls -1t backups/expense_*.sql.gz | head -1)"
DC="docker compose --env-file .env.prod -f docker-compose.prod.yml exec -T db"

$DC psql -U expense -d postgres -q -c "DROP DATABASE IF EXISTS expense_drill" -c "CREATE DATABASE expense_drill"
gzip -dc "$LATEST" | $DC psql -U expense -d expense_drill -q -v ON_ERROR_STOP=1 >/dev/null

echo "restored $LATEST into a temporary database. Row counts:"
$DC psql -U expense -d expense_drill -At -c "
  select 'users', count(*) from users union all
  select 'reminders', count(*) from reminders union all
  select 'weekly_reminders', count(*) from weekly_reminders union all
  select 'recurring_items', count(*) from recurring_items"

$DC psql -U expense -d postgres -q -c "DROP DATABASE expense_drill"
echo "restore drill OK (temporary database removed)"
