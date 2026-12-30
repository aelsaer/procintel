#!/bin/bash
# One deploy (plan item 0.4): build every app image from the checkout's commit,
# recreate every app service, and confirm each one runs that commit.
#
# Run on the server from the checkout after updating the code
# (git merge --ff-only, docs/runbooks/move-to-server.md):
#
#   infra/server/deploy.sh                     build, recreate, confirm
#   infra/server/deploy.sh --apply-migrations  first apply the pending db/migrations,
#                                              each in one transaction
#   infra/server/deploy.sh --check             only confirm that every service runs
#                                              the checkout's commit
#
# It stops before changing anything when the checkout has local changes, while
# the nightly cycle runs, or when migrations are pending (without
# --apply-migrations). Never prints passwords. Exit 0 only when the API, the
# web, the worker, the scheduler and the maintenance service all report the
# commit. The previous images are kept as <image>:before-<commit>; the
# rollback commands are printed at the end.
set -euo pipefail
umask 077

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
cd "$ROOT"
DOCKER=${DOCKER:-docker}
CURL=${CURL:-curl}
PROJECT=${COMPOSE_PROJECT_NAME:-docker}
SERVICES=(api web job-worker ingestion-scheduler platform-maintenance)
# The services without HTTP write their commit to service_versions (migration 84).
RECORDING=(job-worker ingestion-scheduler platform-maintenance)
WAIT=${DEPLOY_WAIT_SECONDS:-240}
POLL=${DEPLOY_POLL_SECONDS:-5}
LOGDIR=${DEPLOY_LOG_DIR:-$HOME/procintel-deploys}
CYCLE_MARKER=${PROCINTEL_CYCLE_MARKER:-/tmp/procintel-nightly-running}
ENVFILE=infra/docker/.env

mode=deploy
for arg in "$@"; do
  case "$arg" in
    --apply-migrations) mode=deploy-migrate ;;
    --check) mode=check ;;
    -h|--help) sed -n '2,20p' "$0"; exit 0 ;;
    *) echo "unknown option: $arg (see --help)" >&2; exit 2 ;;
  esac
done

note() { echo "$(date -u +%FT%TZ) $*"; }
die() { note "STOPPED: $*"; exit 1; }
setting() { [ -f "$ENVFILE" ] && grep -E "^$1=" "$ENVFILE" | tail -1 | cut -d= -f2- || true; }
compose() { (cd infra/docker && "$DOCKER" compose "$@"); }
PGU=$(setting POSTGRES_USER); PGU=${PGU:-procintel}
DB=$(setting POSTGRES_DB); DB=${DB:-procintel}
API_PORT=$(setting API_PORT); API_PORT=${API_PORT:-8000}
WEB_PORT=$(setting WEB_PORT); WEB_PORT=${WEB_PORT:-3000}
sql() { compose exec -T postgres psql -U "$PGU" -d "$DB" -At -X -q -v ON_ERROR_STOP=1 "$@"; }
health_commit() {
  "$CURL" -s --max-time 5 "http://127.0.0.1:$1/health" 2>/dev/null \
    | sed -n 's/.*"commit" *: *"\([^"]*\)".*/\1/p' || true
}

COMMIT=$(git rev-parse --short=12 HEAD)
mkdir -p "$LOGDIR"
exec 9> "$LOGDIR/.deploy.lock"
flock -n 9 || die "another deploy is running"

if [ "$mode" != check ]; then
  note "deploy $(git log --oneline -1)"
  [ -z "$(git status --porcelain --untracked-files=no)" ] \
    || die "the checkout has local changes; commit or undo them first: $(git status --porcelain --untracked-files=no | tr '\n' ' ')"
  if since=$(compose exec -T ingestion-scheduler cat "$CYCLE_MARKER" 2>/dev/null); then
    die "the nightly cycle is running (since ${since:-?}); deploy after it ends"
  fi

  applied=$(sql -c "SELECT filename FROM schema_migrations") || die "cannot read schema_migrations"
  pending=()
  while read -r file; do
    name=$(basename "$file")
    grep -qxF "$name" <<< "$applied" || pending+=("$name")
  done < <(ls db/migrations/*.sql | sort -V)
  if [ ${#pending[@]} -gt 0 ]; then
    [ "$mode" = deploy-migrate ] || die "migrations not applied yet: ${pending[*]} (run with --apply-migrations)"
    for name in "${pending[@]}"; do
      note "migration $name"
      { echo "SET lock_timeout = '30s';"; cat "db/migrations/$name"; echo
        echo "INSERT INTO schema_migrations(filename) VALUES ('$name');"; } | sql -1 > /dev/null \
        || die "migration $name failed and was rolled back; nothing was rebuilt"
    done
  fi

  for service in "${SERVICES[@]}"; do
    image="$PROJECT-$service"
    if "$DOCKER" image inspect "$image:latest" > /dev/null 2>&1; then
      "$DOCKER" tag "$image:latest" "$image:before-$COMMIT"
    fi
  done

  build_log="$LOGDIR/build-$COMMIT-$(date -u +%Y%m%dT%H%M%SZ).log"
  note "build ${SERVICES[*]} at $COMMIT (log: $build_log)"
  export PROCINTEL_COMMIT=$COMMIT
  compose build --progress plain "${SERVICES[@]}" > "$build_log" 2>&1 \
    || { tail -30 "$build_log"; die "build failed; nothing was restarted"; }
  compose up -d --no-deps "${SERVICES[@]}"
  note "recreated ${SERVICES[*]}"
fi

note "waiting until every service reports $COMMIT"
deadline=$(( $(date +%s) + WAIT ))
while :; do
  declare -A runs=()
  runs[api]=$(health_commit "$API_PORT")
  runs[web]=$(health_commit "$WEB_PORT")
  rows=$(sql -F ' ' -c "SELECT service, commit FROM service_versions" 2>/dev/null || true)
  for service in "${RECORDING[@]}"; do
    runs[$service]=$(awk -v s="$service" '$1 == s {print $2}' <<< "$rows")
  done
  behind=()
  for service in "${SERVICES[@]}"; do
    [ "${runs[$service]}" = "$COMMIT" ] || behind+=("$service=${runs[$service]:-none}")
  done
  [ ${#behind[@]} -eq 0 ] && break
  if [ "$(date +%s)" -ge "$deadline" ]; then
    die "not every service runs $COMMIT after ${WAIT}s: ${behind[*]}"
  fi
  sleep "$POLL"
done
note "every service runs $COMMIT: ${SERVICES[*]}"

if [ "$mode" != check ]; then
  echo "Rollback (code only; migrations stay):"
  echo "  for s in ${SERVICES[*]}; do docker tag $PROJECT-\$s:before-$COMMIT $PROJECT-\$s:latest; done"
  echo "  (cd infra/docker && docker compose up -d --no-deps ${SERVICES[*]})"
fi
