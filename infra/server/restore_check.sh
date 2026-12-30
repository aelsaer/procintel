#!/bin/bash
# Restores the newest backup into a scratch database, compares row counts
# with the live database, and drops the scratch database. Monthly from the
# andreas crontab, and after setting up backups. Never prints passwords.
set -uo pipefail
umask 077
DIR=${BACKUP_DIR:-$HOME/procintel-backups}
DB=procintel_candidate_20260807
SCRATCH=procintel_restore_check
ENVFILE=$HOME/procintel/infra/docker/.env
PGU=$(grep -E '^POSTGRES_USER=' "$ENVFILE" | cut -d= -f2-); PGU=${PGU:-procintel}
log="$DIR/restore_check.log"
note() { echo "$(date -u +%FT%TZ) $*" >> "$log"; }
psql_at() { docker exec docker-postgres-1 psql -U "$PGU" -d "$1" -At -X -q -c "$2"; }
cleanup() {
  docker exec docker-postgres-1 rm -f /tmp/restore_check.dump
  docker exec docker-postgres-1 psql -U "$PGU" -d postgres -q -c "DROP DATABASE IF EXISTS $SCRATCH" > /dev/null 2>&1
}
fail() { note "FAILED: $*"; echo "$(date -u +%F) $*" > "$DIR/RESTORE_FAILED"; cleanup; exit 1; }
trap cleanup EXIT
exec 9> "$DIR/.lock"
flock 9   # waits for a running backup

latest=$(cat "$DIR/LAST_OK" 2>/dev/null) || fail "no good backup"
B="$DIR/$latest"
(cd "$B" && sha256sum -c --quiet SHA256SUMS) || fail "checksums of $latest"
note "start: restoring $latest into $SCRATCH"
cleanup
docker exec docker-postgres-1 psql -U "$PGU" -d postgres -q -c "CREATE DATABASE $SCRATCH" || fail "create $SCRATCH"
docker cp "$B/procintel.dump" docker-postgres-1:/tmp/restore_check.dump > /dev/null || fail "copy dump"
# Harmless errors (an extension the new database already has) are logged;
# the row counts below decide.
if ! docker exec docker-postgres-1 pg_restore -U "$PGU" -d "$SCRATCH" -j 4 /tmp/restore_check.dump \
     > "$DIR/restore_check.errors" 2>&1; then
  note "pg_restore reported $(grep -c 'error' "$DIR/restore_check.errors") errors (see restore_check.errors)"
fi
differ=0; bad=0
for table in tenants business_profiles bid_journal company_facts tender_verdicts entities procurement_processes \
             procurement_acts documents document_pages company_financials schema_migrations; do
  live=$(psql_at "$DB" "select count(*) from $table") || live=0
  restored=$(psql_at "$SCRATCH" "select count(*) from $table") || restored=-1
  [ "$live" = "$restored" ] || differ=$((differ + 1))
  # Rows written since the dump started may be missing; nothing else may.
  if [ "$restored" -lt 0 ] || [ "$restored" -gt "$live" ] || [ $((restored * 100)) -lt $((live * 99)) ]; then
    bad=$((bad + 1)); note "  $table live=$live restored=$restored  <-- not restored"
  else
    note "  $table live=$live restored=$restored"
  fi
done
[ "$bad" = 0 ] || fail "$bad tables not restored from $latest"
note "ok: $latest restored; $differ tables differ slightly from live (rows written since the dump)"
echo "$(date -u +%F) $latest" > "$DIR/RESTORE_OK"
rm -f "$DIR/RESTORE_FAILED"
