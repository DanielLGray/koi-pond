#!/usr/bin/env bash
# Koi Pond installer for Raspberry Pi OS Lite (Bookworm or Trixie).
#
#   curl -fsSL https://raw.githubusercontent.com/DanielLGray/koi-pond/main/install.sh | bash
#
# Run it again any time to update. Options (environment variables):
#   KOI_REPO=<git url>       install from a fork   (default: https://github.com/DanielLGray/koi-pond.git)
#   KOI_BRANCH=<branch>      (default: main)
#   KOI_USER=<user>          user the pond runs as (default: whoever runs the installer)
#   KOI_HDMI=1920x1080@60    force this HDMI mode at boot (for projectors that are off when the Pi boots);
#                            KOI_HDMI=auto removes it again
#   KOI_HDMI_PORT=HDMI-A-2   which port KOI_HDMI applies to (Pi 4: HDMI-A-1 = the micro-HDMI next to USB-C)
#   KOI_NO_START=1           install but don't start the service
#   KOI_KIDPROOF=0           leave the keyboard's reboot/power combinations alone (remembered)
#   KOI_APT=1                run apt even if the packages are already installed
#
# Everything is wrapped in main() so a half-downloaded script never runs.

set -euo pipefail

main() {
  local REPO="${KOI_REPO:-https://github.com/DanielLGray/koi-pond.git}"
  local BRANCH="${KOI_BRANCH:-main}"
  local PREFIX=/opt/koi-pond
  local CONF_DIR=/etc/koi-pond
  local STATE_DIR=/var/lib/koi-pond
  local UNIT=/etc/systemd/system/koi-pond.service

  if [ -t 1 ]; then B=$'\e[1m'; G=$'\e[32m'; Y=$'\e[33m'; R=$'\e[31m'; N=$'\e[0m'; else B="" G="" Y="" R="" N=""; fi
  say()  { printf '%s==>%s %s\n' "$G" "$N" "$*"; }
  warn() { printf '%s!!%s  %s\n' "$Y" "$N" "$*" >&2; }
  die()  { printf '%sxx%s  %s\n' "$R" "$N" "$*" >&2; exit 1; }

  command -v apt-get >/dev/null || die "This installer needs Raspberry Pi OS (apt-get not found)."
  if [ -n "${KOI_HDMI:-}" ]; then
    # It goes into cmdline.txt, one line the Pi can't boot without: check it before doing anything
    [[ "$KOI_HDMI" =~ ^([0-9]{3,4}x[0-9]{3,4}(@[0-9]{2,3})?|auto)$ ]] \
      || die "KOI_HDMI should look like 1920x1080@60 (or 1280x720, or auto), not '$KOI_HDMI'"
    [[ "${KOI_HDMI_PORT:-HDMI-A-1}" =~ ^HDMI-A-[12]$ ]] \
      || die "KOI_HDMI_PORT should be HDMI-A-1 or HDMI-A-2, not '${KOI_HDMI_PORT:-}'"
  fi
  local model=""
  [ -r /proc/device-tree/model ] && model=$(tr -d '\0' </proc/device-tree/model)
  local ram_mb
  ram_mb=$(awk '/MemTotal/ {print int($2/1024)}' /proc/meminfo)
  case "$model" in
    *"Raspberry Pi 4"* | *"Compute Module 4"*)  # also matches the Pi 400
      say "Installing Koi Pond on: $model (${ram_mb} MB) - Pi 4 profile: 1280x720 at up to 60 fps" ;;
    *"Raspberry Pi 5"*)
      say "Installing Koi Pond on: $model (${ram_mb} MB) - Pi 4/5 profile (the AI Camera needs its 22-pin cable)" ;;
    *"Raspberry Pi"*)
      say "Installing Koi Pond on: $model (${ram_mb} MB) - Pi 3 profile: 960x540 at 30 fps" ;;
    *) warn "This doesn't look like a Raspberry Pi ($model) - continuing anyway." ;;
  esac

  local SUDO=""
  if [ "$(id -u)" -ne 0 ]; then
    command -v sudo >/dev/null || die "Please install sudo or run as root with KOI_USER=<user>."
    SUDO=sudo
  fi

  local RUN_USER="${KOI_USER:-${SUDO_USER:-$(id -un)}}"
  [ "$RUN_USER" = root ] && die "Don't run the pond as root. Run the installer as your normal user (e.g. pi), or set KOI_USER=<user>."
  id "$RUN_USER" >/dev/null 2>&1 || die "User '$RUN_USER' doesn't exist."
  local RUN_GROUP
  RUN_GROUP=$(id -gn "$RUN_USER")
  say "The pond will run as user '$RUN_USER'."

  # ------------------------------------------------------------------ packages
  # Re-runs (and `koi-pond update`) skip apt when everything is already there: it's slow.
  local missing="" p st
  for p in git ca-certificates python3 python3-numpy python3-pygame python3-picamera2 imx500-all bluez rsync \
           python3-serial espeak-ng qrencode alsa-utils; do
    # shellcheck disable=SC2016  # ${Status} is dpkg-query's field, not a shell variable
    st=$(dpkg-query -W -f='${Status}' "$p" 2>/dev/null || true)
    [ "$st" = "install ok installed" ] || missing="$missing $p"
  done
  if [ -z "$missing" ] && [ "${KOI_APT:-}" != 1 ]; then
    say "Packages already installed (KOI_APT=1 to run apt anyway)"
  else
  say "Installing packages (a few minutes)..."
  $SUDO apt-get update -q
  $SUDO env DEBIAN_FRONTEND=noninteractive apt-get install -y -q --no-install-recommends \
    git ca-certificates python3 python3-numpy python3-pygame
  # Camera stack. --no-install-recommends keeps the desktop/Qt bits off a Lite image.
  if ! $SUDO env DEBIAN_FRONTEND=noninteractive apt-get install -y -q --no-install-recommends python3-picamera2; then
    warn "python3-picamera2 didn't install - the pond will run without the camera."
  fi
  if ! $SUDO env DEBIAN_FRONTEND=noninteractive apt-get install -y -q imx500-all; then
    warn "imx500-all (AI Camera firmware + models) didn't install - use detector = \"motion\" or fix apt."
  fi
  # GPU (KMS/EGL/GLES), a font for on-screen messages, Bluetooth (for a mouse), rsync (for copying
  # the logs to a PC: tools/gpu). Best effort: names vary between releases.
  local p
  # python3-serial: the radar or lidar on a USB serial adapter. espeak-ng: the learning game's voice.
  # qrencode: `koi-pond phone` shows the link as a QR code.
  # alsa-utils: aplay and arecord (a Bluetooth speaker, a USB microphone)
  for p in libegl1 libgles2 libegl-mesa0 libgl1-mesa-dri libgbm1 fonts-freefont-ttf bluez rsync python3-serial \
           espeak-ng qrencode alsa-utils; do
    $SUDO env DEBIAN_FRONTEND=noninteractive apt-get install -y -q --no-install-recommends "$p" >/dev/null 2>&1 \
      || warn "optional package $p not available (usually fine)"
  done
  fi

  # ------------------------------------------------------------------ code
  if [ -n "${KOI_INSTALL_REV:-}" ]; then
    # The CLI already fetched and selected the release. Don't chase a moving branch.
    [ "$($SUDO git -C "$PREFIX" rev-parse HEAD)" = "$KOI_INSTALL_REV" ] ||
      die "The checked-out version changed during the update."
  elif [ -d "$PREFIX/.git" ]; then
    say "Updating $PREFIX"
    $SUDO git -C "$PREFIX" remote set-url origin "$REPO"
    $SUDO git -C "$PREFIX" fetch -q --depth 1 origin "$BRANCH"
    $SUDO git -C "$PREFIX" reset -q --hard FETCH_HEAD
  else
    say "Downloading $REPO ($BRANCH) to $PREFIX"
    $SUDO rm -rf "$PREFIX"
    $SUDO git clone -q --depth 1 --branch "$BRANCH" "$REPO" "$PREFIX"
  fi
  $SUDO chmod 755 "$PREFIX/bin/koi-pond"
  $SUDO ln -sf "$PREFIX/bin/koi-pond" /usr/local/bin/koi-pond

  $SUDO install -d -m 755 "$CONF_DIR"
  if [ ! -f "$CONF_DIR/config.toml" ]; then
    $SUDO install -g "$RUN_GROUP" -m 640 "$PREFIX/config.example.toml" "$CONF_DIR/config.toml"
    say "Created $CONF_DIR/config.toml"
  else
    say "Kept your existing $CONF_DIR/config.toml"
    # Older installations made the config world-readable. It can now contain a plug password.
    if [ "$($SUDO stat -c %a "$CONF_DIR/config.toml")" = 644 ]; then
      $SUDO chgrp "$RUN_GROUP" "$CONF_DIR/config.toml"
      $SUDO chmod 640 "$CONF_DIR/config.toml"
    fi
    # Configs from v1.x pinned 960x540 / 30 fps. Comment those lines out so the Pi's profile applies.
    if $SUDO grep -q '^width = 960          # size the pond is drawn at' "$CONF_DIR/config.toml"; then
      $SUDO sed -i.koi-backup -E 's/^(width|height|fps) = /# &/' "$CONF_DIR/config.toml"
      say "Updated it for hardware profiles (old copy: $CONF_DIR/config.toml.koi-backup)"
    fi
    # Configs from before v2.3 pinned the logs to 200 MB / 30 days: size them to the SD card
    # instead - unless those lines were changed by hand.
    if $SUDO grep -qx 'max_mb = 200            # and keep the whole log folder under this size' "$CONF_DIR/config.toml"; then
      $SUDO sed -i.before-2.3 -E \
        -e 's/^keep_days = 30          # delete logs older than this$/keep_days = 180         # delete logs older than this/' \
        -e 's/^max_mb = 200            # and keep the whole log folder under this size$/max_mb = 0              # keep the whole log folder under this size; 0 = 2% of the SD card/' \
        "$CONF_DIR/config.toml"
      say "Log space now sized to your SD card (old copy: $CONF_DIR/config.toml.before-2.3)"
    fi
    if ! $SUDO grep -q '^\[rest\]' "$CONF_DIR/config.toml"; then   # new in v2.3: add it, with its notes
      { echo; sed -n '/^\[rest\]/,/^\[/{/^\[rest\]/p;/^\[/!p;}' "$PREFIX/config.example.toml"; } |
        $SUDO tee -a "$CONF_DIR/config.toml" >/dev/null
      say "Added the [rest] settings (rest when nobody's around, night hours) to your config"
    fi
    # Before v2.18 the radar, light sensor, lidar, microphone and floor camera port were off until
    # switched on. Now each is used when it's plugged in: lines still as they came become "auto".
    # Once only: the [devices] section added at the end marks it done, so a later "false" stays.
    if ! $SUDO grep -q '^\[devices\]' "$CONF_DIR/config.toml"; then
      local tmp
      tmp=$(mktemp)
      # shellcheck disable=SC2016
      $SUDO awk '
        /^\[/ { sec = $1 }
        (sec == "[radar]" || sec == "[light]" || sec == "[lidar]") && /^enabled = false[ \t]*$/ {
          print "enabled = \"auto\"      # used when it is plugged in; true / false: whatever is plugged in"; next }
        sec == "[sensors]" && /^enabled = false  # loopback sensor events/ {
          print "enabled = true   # listen for floor camera helpers on this Pi (see docs/ROOM.md)"; next }
        sec == "[audio]" && /^microphone = false  *# a USB microphone/ {
          print "microphone = \"auto\"    # a USB microphone: claps, shouts and singing. auto: when one is plugged in. Nothing is recorded"; next }
        { print }
        END {
          print ""
          print "[devices]"
          print "# Optional devices set to \"auto\" (radar, lidar, light sensor, USB microphone and speaker) are"
          print "# used when they are plugged in (docs/ROOM.md). koi-pond devices shows what was found."
          print "auto = true"
        }' "$CONF_DIR/config.toml" > "$tmp"
      $SUDO cp -p "$CONF_DIR/config.toml" "$CONF_DIR/config.toml.before-2.18"
      $SUDO install -g "$RUN_GROUP" -m 640 "$tmp" "$CONF_DIR/config.toml"
      rm -f "$tmp"
      say "Devices are now used when they're plugged in (old copy: $CONF_DIR/config.toml.before-2.18)"
    fi
  fi
  $SUDO install -d -o "$RUN_USER" -g "$RUN_GROUP" -m 755 "$STATE_DIR"

  # ------------------------------------------------------------------ permissions
  local groups="" g
  # (dialout: the radar's USB serial adapter; i2c: the light sensor; bluetooth: reconnecting a
  # Bluetooth speaker)
  for g in video render input audio dialout i2c bluetooth; do
    if getent group "$g" >/dev/null; then
      groups="$groups $g"
      $SUDO usermod -aG "$g" "$RUN_USER"
    fi
  done
  # The service (only) also gets the tty group, to switch the console keyboard off while it runs.
  getent group tty >/dev/null && groups="$groups tty"

  # ------------------------------------------------------------------ kid-proofing
  # Little hands mash keys. The pond itself mutes the console keyboard while it runs; these
  # cover the rest, and the moments the pond isn't running. KOI_KIDPROOF=0 skips them.
  # The choice is remembered, so a later `koi-pond update` doesn't undo KOI_KIDPROOF=0.
  local KIDPROOF="${KOI_KIDPROOF:-}"
  if [ -z "$KIDPROOF" ]; then
    if [ -f "$CONF_DIR/no-kidproof" ]; then KIDPROOF=0; else KIDPROOF=1; fi
  fi
  if [ "$KIDPROOF" = 0 ]; then
    say "Leaving the keyboard's reboot/power combinations alone (KOI_KIDPROOF=0)"
    $SUDO touch "$CONF_DIR/no-kidproof"
    $SUDO rm -f /etc/sysctl.d/90-koi-pond.conf /etc/systemd/system.conf.d/90-koi-pond.conf \
      /etc/systemd/logind.conf.d/90-koi-pond.conf
    $SUDO systemctl unmask -q ctrl-alt-del.target 2>/dev/null || true
    $SUDO sysctl -q --system >/dev/null 2>&1 || true
  else
    $SUDO rm -f "$CONF_DIR/no-kidproof"
    say "Kid-proofing the keyboard (skip with KOI_KIDPROOF=0)"
    printf '%s\n' "# koi-pond: no magic SysRq combos (Alt+PrintScreen+B reboots instantly)" "kernel.sysrq = 0" \
      | $SUDO tee /etc/sysctl.d/90-koi-pond.conf >/dev/null
    $SUDO sysctl -q -p /etc/sysctl.d/90-koi-pond.conf >/dev/null 2>&1 || true
    $SUDO install -d -m 755 /etc/systemd/system.conf.d /etc/systemd/logind.conf.d
    printf '%s\n' "# koi-pond: mashing Ctrl+Alt+Del mustn't reboot the Pi" "[Manager]" "CtrlAltDelBurstAction=none" \
      | $SUDO tee /etc/systemd/system.conf.d/90-koi-pond.conf >/dev/null
    $SUDO systemctl mask -q ctrl-alt-del.target 2>/dev/null || true
    printf '%s\n' "# koi-pond: a keyboard's power/sleep keys mustn't turn the Pi off" "[Login]" \
      "HandlePowerKey=ignore" "HandlePowerKeyLongPress=ignore" "HandleSuspendKey=ignore" \
      "HandleHibernateKey=ignore" "HandleRebootKey=ignore" \
      | $SUDO tee /etc/systemd/logind.conf.d/90-koi-pond.conf >/dev/null
  fi

  # ------------------------------------------------------------------ service
  say "Installing systemd service"
  sed -e "s|@USER@|$RUN_USER|g" -e "s|@GROUP@|$RUN_GROUP|g" -e "s|@GROUPS@|${groups# }|g" \
    "$PREFIX/systemd/koi-pond.service" | $SUDO tee "$UNIT" >/dev/null
  # The nightly timer for [update] overnight (it does nothing while that's off)
  $SUDO install -m 644 "$PREFIX/systemd/koi-pond-update.service" /etc/systemd/system/koi-pond-update.service
  $SUDO install -m 644 "$PREFIX/systemd/koi-pond-update.timer" /etc/systemd/system/koi-pond-update.timer
  $SUDO systemctl daemon-reload
  $SUDO systemctl enable -q koi-pond.service
  $SUDO systemctl enable -q --now koi-pond-update.timer 2>/dev/null || warn "Couldn't start the overnight update timer"

  # ------------------------------------------------------------------ optional HDMI forcing
  if [ -n "${KOI_HDMI:-}" ]; then
    local port="${KOI_HDMI_PORT:-HDMI-A-1}"
    local cmdline=/boot/firmware/cmdline.txt
    [ -f "$cmdline" ] || cmdline=/boot/cmdline.txt
    if [ -f "$cmdline" ]; then
      [ -f "$cmdline.koi-backup" ] || $SUDO cp "$cmdline" "$cmdline.koi-backup"
      if [ "$KOI_HDMI" = auto ]; then
        $SUDO sed -i -E "s/ ?video=HDMI-A-[0-9]:[^ ]*//g" "$cmdline"
        say "Removed any forced HDMI mode from $cmdline. Takes effect after reboot."
      else
        $SUDO sed -i -E "s/ ?video=HDMI-A-[0-9]:[^ ]*//g; 1s/\$/ video=${port}:${KOI_HDMI}D/" "$cmdline"
        say "Forced HDMI mode $KOI_HDMI in $cmdline (backup: $cmdline.koi-backup). Takes effect after reboot."
      fi
    else
      warn "Couldn't find cmdline.txt; KOI_HDMI ignored."
    fi
  fi

  # ------------------------------------------------------------------ checks
  say "Checking..."
  if $SUDO env PYGAME_HIDE_SUPPORT_PROMPT=1 python3 -c "import pygame, numpy" >/dev/null 2>&1; then
    printf '   pygame + numpy ............ ok\n'
  else
    warn "pygame/numpy import failed - see 'koi-pond doctor'"
  fi
  if python3 -c "from picamera2.devices import IMX500" 2>/dev/null; then
    printf '   picamera2 + IMX500 ......... ok\n'
  else
    warn "picamera2 IMX500 support didn't import - see 'koi-pond doctor'"
  fi
  if command -v vcgencmd >/dev/null; then
    local thr temp
    thr=$(vcgencmd get_throttled 2>/dev/null | cut -d= -f2)
    temp=$(vcgencmd measure_temp 2>/dev/null | tr -dc '0-9.')
    if [ -n "$thr" ] && [ "$thr" != "0x0" ]; then
      warn "The Pi reports power/heat problems (get_throttled=$thr). A Pi 4 needs the 5.1 V 3 A USB-C supply."
    fi
    if [ -n "$temp" ] && [ "${temp%.*}" -ge 70 ] 2>/dev/null; then
      warn "CPU is at ${temp} C while idle - fit a heatsink or fan case, especially near the projector."
    fi
  fi
  local outs
  outs=$(grep -l '^connected' /sys/class/drm/card*-HDMI-A-*/status 2>/dev/null | sed -E 's|.*/card[0-9]+-(HDMI-A-[0-9])/status|\1|' | tr '\n' ' ' || true)   # grep finds nothing when the projector is off
  if [ -n "$outs" ]; then
    printf '   projector on ............... %s\n' "$outs"
  else
    warn "No HDMI display connected right now (that's fine if the projector is off)."
  fi
  if command -v rpicam-hello >/dev/null; then
    if timeout 20 rpicam-hello --list-cameras 2>/dev/null | grep -i imx500 >/dev/null; then
      printf '   AI Camera (imx500) ......... found\n'
    else
      warn "No IMX500 camera seen yet. Check the ribbon cable, then reboot."
    fi
  fi

  # Night hours (7pm-7am unless changed) go by this Pi's clock, so its time zone has to be right
  local tz
  tz=$(timedatectl show -p Timezone --value 2>/dev/null || cat /etc/timezone 2>/dev/null || true)
  printf '   time zone .................. %s\n' "${tz:-unknown}"
  case "$tz" in
    "" | Etc/UTC | UTC | Europe/London)
      warn "Night hours (when the floor goes dark) go by this time zone. If it's not yours:"
      warn "  sudo raspi-config  ->  Localisation Options  ->  Timezone   (or: koi-pond night off)" ;;
  esac

  if [ -z "${KOI_NO_START:-}" ]; then
    $SUDO systemctl restart koi-pond.service || warn "Service didn't start - run 'koi-pond logs'"
  fi
  if [ -n "${KOI_UPDATE:-}" ]; then
    say "Updated: $($SUDO git -C "$PREFIX" log -1 --format='%h %s')"
    return 0
  fi

  cat <<EOF

${B}Koi Pond is installed.${N}

  1. Reboot once so the camera firmware and permissions load:   sudo reboot
  2. With the projector on and the floor clear, line up camera + projector:
        koi-pond calibrate      (it also rates how bright the room is for your floor)
     Check focus and brightness on your floor:   koi-pond scene test
  3. Optional: a Bluetooth mouse:  koi-pond pair-mouse
     Teach it kids vs grown-ups:  koi-pond teach adult   then   koi-pond teach kid
     Weather badge location:      koi-pond weather   (set weather.place in koi-pond config)
  4. It goes dark 7pm-7am (a key or the mouse wakes it):
        koi-pond night 8pm-6:30am       koi-pond night off
     After 10 minutes with nobody around it dims:   koi-pond rest 20 | off
  5. Pick a scene (koi, bubbles, race, trains, bowling):
        koi-pond scene bubbles      koi-pond scene next
  6. Watch the logs / tweak settings:
        koi-pond logs        koi-pond config        koi-pond doctor

  How it's doing (logs are kept in /var/lib/koi-pond/logs):
        koi-pond stats       koi-pond report      koi-pond snapshot
     Lots of logs for a couple of weeks, to tune it:   koi-pond study 14

  Other commands: koi-pond mode | rest | night | preview | demo | test-camera | update | uninstall

EOF
}

main "$@"
