#!/usr/bin/env bash
# What the nightly timer runs: copy from the Pi, then check the new pictures on the GPU.
#
#   tools/gpu/nightly.sh <user>@<pi-name>.local
#
# The summary lands in ~/koi-pond-data/<pi-name>/analysis/summary.txt; this run's output is
# added to ~/koi-pond-data/<pi-name>/nightly.log (the last 5000 lines are kept).
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
host=${1:?usage: nightly.sh <user>@<pi-name>.local}
# shellcheck source=tools/gpu/common.sh
. "$(dirname "$0")/common.sh"
name=$(pi_name "$host")
dest=${KOI_DATA:-$HOME/koi-pond-data/$name}
venv=${KOI_VENV:-$HOME/koi-gpu}
export KOI_VENV=$venv      # (analyze.py keeps the detector's weights in $KOI_VENV/models)
mkdir -p "$dest"
logf="$dest/nightly.log"
exec 8>"$dest/.cycle.lock"
flock -n 8 || exit 0

# Only fixed stage names, outcomes and elapsed seconds. Never copy command output.
health="$dest/gpu-health.log"
record_stage() {
  printf '%s %s %d\n' "$1" "$2" "$((SECONDS - $3))" >> "$health" || true
}
cycle_start=$SECONDS

# (each step checked by hand: `set -e` does nothing inside a function called with `||` below,
# so a failed copy would otherwise go on to the analysis and the night would count as a success)
run() {
  local rc start
  "$here/pull.sh" "$host" "$dest" || {
    rc=$?
    record_stage pull failed "$cycle_start"
    return "$rc"
  }
  record_stage pull ok "$cycle_start"
  start=$SECONDS
  if [ ! -x "$venv/bin/python" ]; then
    record_stage analysis missing_environment "$start"
    echo "No $venv yet (run tools/gpu/setup.sh): copied, but not analysed."
    [[ "$mode" != auto ]]
    return $?
  fi
  if [[ "${mode}" == auto ]]; then
    "$venv/bin/python" "$here/auto.py" "$dest" || return $?
  else
    # Give way to the GPU's other users (Adstrip, a game): wait up to 2 hours for it, else
    # leave the analysis to tomorrow night - the pictures are copied either way (gpushare.py)
    if ! "$venv/bin/python" "$here/gpushare.py" --wait "${KOI_GPU_WAIT_MINUTES:-120}"; then
      record_stage analysis gpu_busy "$start"
      echo "$(date '+%F %T') the GPU stayed busy: analysis left for the next run"
      return 0
    fi
    nice -n 10 "$venv/bin/python" "$here/analyze.py" "$dest" --quiet || {
      rc=$?
      record_stage analysis failed "$start"
      return "$rc"
    }
    record_stage analysis ok "$start"
    echo "$(date '+%F %T') analysis written to $dest/analysis/summary.txt"
  fi
}

mode=${2:-nightly}
status=0
run >> "$logf" 2>&1 || status=$?
[ "$status" -eq 0 ] || echo "$(date '+%F %T') FAILED (exit $status) - see above" >> "$logf"
if [ "$status" -eq 0 ]; then
  record_stage cycle ok "$cycle_start"
else
  record_stage cycle failed "$cycle_start"
fi
tail -n 2048 "$health" > "$health.tmp" && mv "$health.tmp" "$health" || true
tail -n 5000 "$logf" > "$logf.tmp" && mv "$logf.tmp" "$logf"
exit "$status"
