# shellcheck shell=bash
# Shared by pull.sh, nightly.sh and install-timer.sh (sourced, not run).

# The folder name for a Pi: pi@koipond.local -> koipond; pi@192.168.1.50 -> 192.168.1.50
# (an address is kept whole: cutting it at the first dot would give "192" for every Pi)
pi_name() {
  local h=${1#*@}
  if [[ "$h" =~ ^[0-9.]+$ || "$h" == *:* ]]; then
    printf '%s\n' "${h//:/-}"
  else
    printf '%s\n' "${h%%.*}"
  fi
}
