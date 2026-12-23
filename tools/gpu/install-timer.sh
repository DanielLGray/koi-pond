#!/usr/bin/env bash
# Run nightly.sh every night (copy from the Pi + GPU check), as you, with a systemd user timer.
#
#   tools/gpu/install-timer.sh <user>@<pi-name>.local [HH:MM]     (default 01:30)
#   tools/gpu/install-timer.sh <user>@<pi-name>.local auto       (check every minute, train too)
#   tools/gpu/install-timer.sh --remove
#
# If the PC is off or asleep at that time, it runs the next time it's on. "Linger" is switched on
# for your user, so it runs without you being logged in.
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
unit_dir=$HOME/.config/systemd/user
name=koi-pond-nightly

if [ "${1:-}" = --remove ]; then
  systemctl --user disable --now "$name.timer" 2>/dev/null || true
  rm -f "$unit_dir/$name.service" "$unit_dir/$name.timer"
  systemctl --user daemon-reload
  echo "Removed. (Copied data stays in ~/koi-pond-data.)"
  exit 0
fi

host=${1:?usage: install-timer.sh <user>@<pi-name>.local [HH:MM]   or   --remove}
# (01:30: done before Adstrip's day of runs starts at 3am; either way the GPU work waits its turn
# - see gpushare.py)
at=${2:-01:30}
if ! [[ "$host" =~ ^[a-zA-Z0-9_][a-zA-Z0-9_@.:-]*$ ]]; then
  echo "Not a <user>@<pi-name> I can use: '$host' (letters, digits, @ . : _ - only)" >&2
  exit 1
fi
mode=nightly
if [[ "$at" == auto ]]; then
  mode=auto
  at=01:30
fi
# shellcheck source=tools/gpu/common.sh
. "$here/common.sh"
pi=$(pi_name "$host")
[[ "$at" =~ ^([01]?[0-9]|2[0-3]):[0-5][0-9]$ ]] || { echo "The time should look like 03:30"; exit 1; }
[ ${#at} -eq 4 ] && at="0$at"      # 4:30 -> 04:30

echo "Checking that SSH reaches $host without a password..."
if ! ssh -o BatchMode=yes -o ConnectTimeout=15 "$host" true 2>/dev/null; then
  echo "It doesn't yet. Set up a key first (see the guide):"
  echo "  ssh-keygen -t ed25519      (press Enter at each question)"
  echo "  ssh-copy-id $host"
  exit 1
fi
# The two things a first night would otherwise fail on, found now instead
state=${KOI_PI_STATE:-/var/lib/koi-pond}
if ! ssh -o BatchMode=yes "$host" "command -v rsync" >/dev/null 2>&1; then
  echo "The Pi has no rsync yet: on the Pi, run  sudo apt install rsync  (or koi-pond update), then try again."
  exit 1
fi
if ! ssh -o BatchMode=yes "$host" "test -r $state/logs" 2>/dev/null; then
  echo "Can't read $state/logs on the Pi as ${host%@*}: is the pond installed, and is that the user it runs as?"
  exit 1
fi

schedule="OnCalendar=*-*-* $at:00
RandomizedDelaySec=10min
Persistent=true"
if [[ "$mode" == auto ]]; then
  schedule="OnActiveSec=2s
OnUnitInactiveSec=60s
AccuracySec=1s"
fi
mkdir -p "$unit_dir"
cat > "$unit_dir/$name.service" <<UNIT
[Unit]
Description=Copy the koi pond's logs from $host and check them on the GPU

[Service]
Type=oneshot
Environment=KOI_STATUS_HOST=$host
ExecStart="$here/nightly.sh" "$host" $mode
# Background work: the lowest disk priority and a low CPU one. The GPU gives way to Adstrip and
# to anything busy on it (gpushare.py; KOI_GPU_* settings: systemctl --user edit $name.service)
Nice=15
IOSchedulingClass=idle
TimeoutStartSec=6h
UNIT
cat > "$unit_dir/$name.timer" <<UNIT
[Unit]
Description=Nightly koi pond copy and GPU check

[Timer]
$schedule

[Install]
WantedBy=timers.target
UNIT
systemctl --user daemon-reload
systemctl --user enable --now "$name.timer"
systemctl --user restart "$name.timer"
me=${USER:-$(id -un)}
if [[ "$(loginctl show-user "$me" -p Linger --value 2>/dev/null || true)" != yes ]]; then
  loginctl enable-linger "$me" 2>/dev/null || sudo loginctl enable-linger "$me"
fi
echo
systemctl --user list-timers "$name.timer" --no-pager
cat <<MSG

Schedule ($mode) $schedule
 copy from $host, then the GPU check.
  Run it now:       systemctl --user start $name.service
  What happened:    tail -n 30 ~/koi-pond-data/$pi/nightly.log
  The results:      ~/koi-pond-data/$pi/analysis/summary.txt
  Stop it:          $here/install-timer.sh --remove
MSG
