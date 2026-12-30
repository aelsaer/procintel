#!/bin/bash
# Nightly backup of the ProcIntel databases on the server, the newest 7 kept.
# Runs from the andreas crontab (docs/runbooks/move-to-server.md). Writes only
# under ~/procintel-backups and never prints passwords. The copies are on the
# server's own disk: they protect against mistakes and a damaged database, not
# against losing the server.
set -uo pipefail
umask 077
DIR=${BACKUP_DIR:-$HOME/procintel-backups}
KEEP=${KEEP:-7}
DB=procintel_candidate_20260807
ENVFILE=$HOME/procintel/infra/docker/.env
setting() { grep -E "^$1=" "$ENVFILE" | cut -d= -f2-; }
PGU=$(setting POSTGRES_USER); PGU=${PGU:-procintel}
KCU=$(setting KEYCLOAK_DB_USER); KCU=${KCU:-keycloak}
KCD=$(setting KEYCLOAK_DB); KCD=${KCD:-keycloak}
stamp=$(date -u +%Y%m%dT%H%MZ)
mkdir -p "$DIR"
log="$DIR/backup.log"
note() { echo "$(date -u +%FT%TZ) $*" >> "$log"; }
fail() { note "FAILED $stamp: $*"; echo "$stamp $*" > "$DIR/LAST_FAILED"; exit 1; }
exec 9> "$DIR/.lock"
flock -n 9 || { note "skipped $stamp: another backup is running"; exit 0; }

part="$DIR/.$stamp"
mkdir "$part" || fail "cannot create $part"
note "start $stamp"
# Roles and their grants live outside the database dump.
docker exec docker-postgres-1 pg_dumpall -U "$PGU" --globals-only > "$part/globals.sql" || fail "roles"
docker exec docker-postgres-1 pg_dump -U "$PGU" -Fc -Z 6 "$DB" > "$part/procintel.dump" || fail "procintel dump"
docker exec docker-keycloak-postgres-1 pg_dump -U "$KCU" -Fc "$KCD" > "$part/keycloak.dump" || fail "keycloak dump"
# A dump whose table of contents cannot be read is not a backup.
docker exec -i docker-postgres-1 pg_restore -l < "$part/procintel.dump" > "$part/procintel.toc" || fail "procintel contents"
for table in tenants business_profiles bid_journal company_facts procurement_acts documents; do
  grep -q "TABLE DATA public $table " "$part/procintel.toc" || fail "dump has no data for $table"
done
(cd "$part" && sha256sum globals.sql procintel.dump keycloak.dump > SHA256SUMS) || fail "checksums"
mv "$part" "$DIR/$stamp" || fail "cannot finish $stamp"
rm -f "$DIR/LAST_FAILED"
echo "$stamp" > "$DIR/LAST_OK"
note "ok $stamp $(du -sh "$DIR/$stamp" | cut -f1)"

# Keep the newest $KEEP good backups; drop unfinished ones older than a day.
ls -1d "$DIR"/20*Z 2>/dev/null | sort | head -n -"$KEEP" | while read -r old; do
  rm -rf "$old" && note "removed $(basename "$old")"
done
find "$DIR" -maxdepth 1 -type d -name '.20*Z' -mmin +1440 -exec rm -rf {} +
