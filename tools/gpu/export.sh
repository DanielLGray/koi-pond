#!/usr/bin/env bash
# Optional: turn a model from train.py into the AI Camera's format (Sony IMX500, 8-bit).
#
#   tools/gpu/export.sh <best.pt> <data.yaml>
#
# Sony's converter wants Python 3.10-3.12, Java 17+ and an older PyTorch than the GPU setup uses,
# so this keeps its own small environment in ~/koi-imx (made on first use) and runs on the CPU
# (a few minutes; the GPU isn't needed, and the GTX 10-series can't run that PyTorch's GPU code).
# Writes <best>_imx_model/ next to the weights: packerOut.zip and labels.txt go to the Pi.
set -euo pipefail

best=${1:?usage: export.sh <best.pt> <data.yaml>}
yaml=${2:?usage: export.sh <best.pt> <data.yaml>}
[ -f "$best" ] || { echo "No such file: $best"; exit 1; }
[ -f "$yaml" ] || { echo "No such file: $yaml"; exit 1; }
VENV=${KOI_IMX_VENV:-$HOME/koi-imx}
command -v java >/dev/null || { echo "Java is needed: sudo apt install openjdk-17-jre-headless"; exit 1; }

if [ ! -x "$VENV/bin/python" ]; then
  py=""
  for c in python3.12 python3.11 python3.10; do
    command -v "$c" >/dev/null && { py=$c; break; }
  done
  [ -n "$py" ] || { echo "Needs Python 3.10-3.12 (sudo apt install python3.12-venv)"; exit 1; }
  echo "==> Making $VENV for the camera converter (once)"
  "$py" -m venv "$VENV"
  "$VENV/bin/python" -m pip install -q --upgrade pip
  # Ultralytics tests the IMX converter with PyTorch 2.9-2.11; the CPU build is plenty for this
  "$VENV/bin/python" -m pip install -q "torch>=2.9,<2.12" torchvision --index-url https://download.pytorch.org/whl/cpu
  cons=$(mktemp)
  "$VENV/bin/python" -c 'import torch, torchvision; print(f"torch=={torch.__version__}\ntorchvision=={torchvision.__version__}")' > "$cons"
  "$VENV/bin/python" -m pip install -q ultralytics -c "$cons"
  rm -f "$cons"
fi

echo "==> Converting $best for the IMX500 (8-bit, calibrated on your pictures)"
CUDA_VISIBLE_DEVICES="" "$VENV/bin/python" - "$best" "$yaml" <<'PY'
import sys
from ultralytics import YOLO
YOLO(sys.argv[1]).export(format="imx", data=sys.argv[2], imgsz=640)
PY
out="${best%.pt}_imx_model"
[ -f "$out/packerOut.zip" ] || { echo "The export didn't produce $out/packerOut.zip - see the messages above."; exit 1; }
cat <<EOF

Done: $out

To try it on the Pi (keep the stock model's line in the config to go back):
  ssh <user>@<pi-name>.local rm -rf koi-model        # (a model copied before would get in the way)
  scp -r "$out" <user>@<pi-name>.local:koi-model
  ssh <user>@<pi-name>.local
    sudo apt install imx500-tools
    imx500-package -i ~/koi-model/packerOut.zip -o ~/koi-model/
    koi-pond config        # [camera]  model = "/home/<user>/koi-model/network.rpk"   yolo = true
    koi-pond test-camera   # walk under it: are you found?
    koi-pond teach adult; koi-pond teach kid   # (sizes are kept apart for this model)
Then run another study and the nightly check, and compare with the stock model's numbers.
EOF
