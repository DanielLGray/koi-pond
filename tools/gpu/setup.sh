#!/usr/bin/env bash
# One-time setup of the GPU analysis on your Linux PC (not on the Pi).
#
#   tools/gpu/setup.sh
#
# Makes a Python environment in ~/koi-gpu with PyTorch and Ultralytics, picking the PyTorch build
# your card can actually use, then checks that the GPU really runs. Safe to run again.
#   KOI_VENV=~/somewhere   put the environment elsewhere
#   KOI_TORCH_INDEX=...    force a PyTorch download index (default: chosen from your card)
set -euo pipefail

VENV=${KOI_VENV:-$HOME/koi-gpu}
say() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m!!\033[0m  %s\n' "$*"; }
die() { printf '\033[1;31mxx\033[0m  %s\n' "$*" >&2; exit 1; }

[ "$(uname -s)" = Linux ] || die "This is for a Linux PC."

# ------------------------------------------------------------------ the card and its driver
cap="" driver="" have_gpu=""
if command -v nvidia-smi >/dev/null && nvidia-smi >/dev/null 2>&1; then
  have_gpu=1
  IFS=, read -r name driver cap < <(nvidia-smi --query-gpu=name,driver_version,compute_cap --format=csv,noheader | head -1)
  name=${name## } driver=${driver## } cap=${cap## }
  say "GPU: $name, driver $driver, compute capability $cap"
  if [ "${cap%%.*}" -lt 7 ] 2>/dev/null && [ "${driver%%.*}" -gt 580 ] 2>/dev/null; then
    warn "Driver $driver is newer than the 580 series, the last one for GTX 10-series cards."
  fi
else
  warn "nvidia-smi doesn't work: no NVIDIA driver yet? (see the guide: driver 580). Carrying on for the CPU."
fi

# ------------------------------------------------------------------ Python
py=""
for c in python3.12 python3.11 python3.10 python3; do
  if command -v "$c" >/dev/null && "$c" -c 'import sys; sys.exit(not ((3, 10) <= sys.version_info[:2] <= (3, 12)))'; then
    py=$c; break
  fi
done
if [ -z "$py" ]; then
  py=python3
  warn "No Python 3.10-3.12 found: using $(python3 --version). Fine for the analysis, but exporting a model"
  warn "to the AI Camera needs 3.10-3.12 (sudo apt install python3.12-venv)."
fi
"$py" -c 'import venv, ensurepip' 2>/dev/null || die "Python's venv module is missing: sudo apt install python3-venv"

if [ ! -x "$VENV/bin/python" ]; then
  say "Making $VENV with $($py --version)"
  "$py" -m venv "$VENV"
fi
pip=("$VENV/bin/python" -m pip)
"${pip[@]}" install -q --upgrade pip

# ------------------------------------------------------------------ PyTorch that runs on this card
# PyTorch's CUDA 12.8+ builds dropped GTX 10-series (Pascal, compute capability 6.x) cards; the
# CUDA 12.6 builds still include them, and 2.14 is the last release that ships those.
index=${KOI_TORCH_INDEX:-}
torch_spec=torch
if [ -z "$index" ]; then
  if [ -z "$have_gpu" ]; then
    index=https://download.pytorch.org/whl/cpu
  elif [ -z "$cap" ] || [ "$(printf '%s\n' "$cap" 7.5 | sort -V | head -1)" != 7.5 ]; then   # older than Turing
    index=https://download.pytorch.org/whl/cu126
    torch_spec="torch<2.15"
  fi
fi
if [ -n "$index" ]; then
  say "Installing PyTorch from $index (a few GB, takes a while)"
  "${pip[@]}" install -q "$torch_spec" torchvision --index-url "$index"
else
  say "Installing PyTorch (a few GB, takes a while)"
  "${pip[@]}" install -q torch torchvision
fi
ver=$("$VENV/bin/python" -c 'import torch; print(torch.__version__)')
say "PyTorch $ver"

# Ultralytics, without letting it swap PyTorch for a build the card can't run
cons=$(mktemp)
"$VENV/bin/python" -c 'import torch, torchvision; print(f"torch=={torch.__version__}\ntorchvision=={torchvision.__version__}")' > "$cons"
say "Installing Ultralytics"
"${pip[@]}" install -q ultralytics pillow -c "$cons"
rm -f "$cons"

# ------------------------------------------------------------------ does the GPU really work?
"$VENV/bin/python" - <<'PY'
import torch
if not torch.cuda.is_available():
    print("!!  PyTorch can't see a GPU: the analysis will run on the CPU (slow, but it works).")
else:
    name = torch.cuda.get_device_name(0)
    cap = "sm_%d%d" % torch.cuda.get_device_capability(0)
    archs = torch.cuda.get_arch_list()
    x = torch.rand(512, 512, device="cuda")
    (x @ x).sum().item()     # "no kernel image is available" would show up here
    print(f"==> GPU works: {name} ({cap}); this PyTorch was built for {' '.join(archs)}")
PY

say "Fetching the big detector once (yolo11x, ~110 MB) into $VENV/models"
mkdir -p "$VENV/models"
(cd "$VENV/models" && "$VENV/bin/python" -c 'from ultralytics import YOLO; YOLO("yolo11x.pt")' >/dev/null)

command -v java >/dev/null || warn "No Java: only needed to export a model to the AI Camera (sudo apt install openjdk-17-jre-headless)."
command -v rsync >/dev/null || warn "rsync is missing: sudo apt install rsync"

cat <<EOF

Ready. Next:
  tools/gpu/install-timer.sh <user>@<pi-name>.local    # nightly copy + analysis
  tools/gpu/nightly.sh <user>@<pi-name>.local          # or run it once now
EOF
