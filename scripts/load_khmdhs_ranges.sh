#!/usr/bin/env bash
# Bulk ΚΗΜΔΗΣ load in a chosen order, for a worker container. No alerts, no
# adamChain lookups (khmdhs/references.py groups the acts afterwards).
#
#   load_khmdhs_ranges.sh KEY:FROM:TO:RESOURCE[,RESOURCE...] ...
#
# Steps run in the order given, each up to three times, then the whole list
# again: days ΚΗΜΔΗΣ refused are retried, finished days are skipped. KEY names
# the resume key, KEY-FROM-TO, so a stopped worker continues where it was.
set -u
load() {
  IFS=: read -r key from to resources <<< "$1"
  local flags=()
  for resource in ${resources//,/ }; do flags+=(--resource "$resource"); done
  echo "=== $(date -u +%FT%TZ) $key $from..$to $resources"
  python -m services.ingestion.connectors.khmdhs.cli backfill --raw-root "${RAW_STORE_ROOT:-/var/lib/procintel/raw}" \
    --date-from "$from" --date-to "$to" "${flags[@]}" --window-days 1 --no-adam-chain --no-alerts \
    --continue-on-error --resume-key "$key-$from-$to" 2>&1 | grep -v "skipped (resume)"
}
for round in 1 2 3; do
  for step in "$@"; do
    for attempt in 1 2 3; do load "$step"; sleep 45; done
  done
done
echo "=== $(date -u +%FT%TZ) ALL STEPS DONE"
