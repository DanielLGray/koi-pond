#!/usr/bin/env bash
# Copy the pond's logs and pictures from the Pi to this PC, over SSH.
#
#   tools/gpu/pull.sh <user>@<pi-name>.local [destination]
#
# Destination defaults to ~/koi-pond-data/<pi-name>. Only what's new is sent (rsync), and nothing
# is ever deleted here, so this PC keeps everything even after the Pi tidies its own logs away.
# Needs an SSH key that logs in to the Pi without a password (see the guide). The Pi side runs at
# low priority so the pond doesn't stutter.
#   KOI_PI_STATE=/var/lib/koi-pond   KOI_PI_CONFIG=/etc/koi-pond/config.toml   (if you moved them)
set -euo pipefail

host=${1:?usage: pull.sh <user>@<pi-name>.local [destination]}
# shellcheck source=tools/gpu/common.sh
. "$(dirname "$0")/common.sh"
name=$(pi_name "$host")
dest=${2:-$HOME/koi-pond-data/$name}
state=${KOI_PI_STATE:-/var/lib/koi-pond}
config=${KOI_PI_CONFIG:-/etc/koi-pond/config.toml}
mkdir -p "$dest/logs"

exec 9>"$dest/.pull.lock"
if ! flock -n 9; then
  echo "Another copy from $host is still running - skipping this one."
  exit 75  # temporary contention: the caller must not process an incomplete copy
fi

ssh_opts=(-o BatchMode=yes -o ConnectTimeout=20 -o ServerAliveInterval=15 -o ServerAliveCountMax=4)
ssh_cmd="ssh ${ssh_opts[*]}"
gentle="nice -n 19 ionice -c3 rsync"     # low CPU and disk priority on the Pi
t0=$(date +%s)
echo "$(date '+%F %T') copying from $host to $dest"
# --partial-dir: a copy cut short waits in a side folder instead of looking like a finished file;
# *.part.*: a picture the Pi is still writing; .compressing-*: a day's log it is still gzipping
rsync -az --partial-dir=.rsync-partial --exclude='*.part.*' --exclude='.compressing-*' --timeout=300 -e "$ssh_cmd" --rsync-path="$gentle" \
  "$host:$state/logs/" "$dest/logs/"
# The only config value used by analysis is the fallback camera threshold. Extract it on
# the Pi so a Shelly password never travels with the config. Send the path as data on stdin.
read_threshold='
import sys, tomllib
with open(sys.stdin.read(), "rb") as f:
    value = tomllib.load(f).get("camera", {}).get("threshold", 0.40)
if type(value) in (float, int) and 0 < value < 1:
    print(float(value))
'
# Only the fixed program expands here. The config path is never part of the remote shell command.
# shellcheck disable=SC2029
if threshold=$(printf '%s' "$config" | ssh "${ssh_opts[@]}" "$host" "python3 -c '$read_threshold'" 2>/dev/null) &&
    [[ $threshold =~ ^0\.[0-9]+$ ]]; then
  printf '[camera]\nthreshold = %s\n' "$threshold" > "$dest/config.toml.tmp"
  mv "$dest/config.toml.tmp" "$dest/config.toml"
fi
for f in "$state/calibration.json" "$state/people.json" "$state/study.json"; do
  rsync -az --timeout=60 -e "$ssh_cmd" --rsync-path="$gentle" "$host:$f" "$dest/" 2>/dev/null || true
done
# The Pi gzips each finished day (events-2026-12-18.jsonl -> .jsonl.gz): drop our stale plain copy
for f in "$dest"/logs/*.jsonl; do
  [ -e "$f" ] && [ -e "$f.gz" ] && rm -f "$f"
done
echo "$(date '+%F %T') done in $(( $(date +%s) - t0 )) s: $(du -sh "$dest" | cut -f1) here," \
  "$(find "$dest/logs/snapshots" -name 'camera-*' 2>/dev/null | wc -l) camera pictures"
