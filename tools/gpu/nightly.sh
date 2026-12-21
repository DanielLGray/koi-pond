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

# (each step checked by hand: `set -e` does nothing inside a function called with `||` below,
# so a failed copy would otherwise go on to the analysis and the night would count as a success)
run() {
  "$here/pull.sh" "$host" "$dest" || return $?
  if [[ "${mode}" == auto ]]; then
    "$venv/bin/python" "$here/auto.py" "$dest" || return $?
  elif [ -x "$venv/bin/python" ]; then
    nice -n 10 "$venv/bin/python" "$here/analyze.py" "$dest" --quiet || return $?
    echo "$(date '+%F %T') analysis written to $dest/analysis/summary.txt"
  else
    echo "No $venv yet (run tools/gpu/setup.sh): copied, but not analysed."
  fi
}

mode=${2:-nightly}
status=0
run >> "$logf" 2>&1 || status=$?
[ "$status" -eq 0 ] || echo "$(date '+%F %T') FAILED (exit $status) - see above" >> "$logf"
tail -n 5000 "$logf" > "$logf.tmp" && mv "$logf.tmp" "$logf"
exit "$status"
