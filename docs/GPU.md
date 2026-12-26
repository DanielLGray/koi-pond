# Checking the camera on your own GPU

For automatic one-minute checks and short candidate runs, follow [Room setup](ROOM.md) after steps 1–3.

A PC with an NVIDIA card can double-check the AI Camera's work. Every night it copies the study
pictures from the Pi over SSH, runs a much larger detector over them, and writes a one-page
summary of numbers (`summary.txt`) you can paste into a chat. Pictures stay on the Pi and the PC.

Written for a GTX 1070 Ti on Ubuntu 24.04; any NVIDIA card works the same way.

## 1. Driver

GTX 10-series cards need the 580 driver series. It's the last one that supports them; 590
doesn't.

```
sudo apt install nvidia-driver-580 && sudo reboot
nvidia-smi
```

## 2. Code and Python

```
git clone https://github.com/DanielLGray/koi-pond.git ~/koi-pond
sudo apt install python3-venv rsync openjdk-17-jre-headless
~/koi-pond/tools/gpu/setup.sh
```

`setup.sh` makes `~/koi-gpu` with a PyTorch build the card can run (the CUDA 12.6 build, version
2.14 or older: newer builds dropped GTX 10-series cards) and Ultralytics. It checks that the GPU
really works and downloads YOLO11x.

## 3. SSH key to the Pi

Use the user the pond runs as.

```
ssh-keygen -t ed25519            # Enter at every question, no passphrase
ssh-copy-id pi@koipond.local
```

The Pi needs rsync too (`sudo apt install rsync`; the installer adds it from 2.5.0).

## 4. Nightly copy and check

```
~/koi-pond/tools/gpu/install-timer.sh pi@koipond.local 01:30
```

A systemd user timer runs `nightly.sh` at 01:30: `pull.sh` (rsync, only what's new, nothing deleted
on the PC, lowest priority on the Pi), then `analyze.py`. If the PC is off then, it runs when it
next starts. This only checks the camera's pictures; it doesn't train anything. Training is
either by hand (below) or the `auto` timer ([ROOM.md](ROOM.md#automatic-nvidia-workflow)).
Either way the Pi never changes its model by itself.

### Sharing the GPU

The pond's GPU work is never urgent, so it gives way to everything else on the card
(`tools/gpu/gpushare.py`):

* **Adstrip.** While `adstrip.service` is running or starting, or when its timer fires within 30
  minutes, nothing starts. Otherwise a long training run could make Adstrip's own check find the
  GPU busy and skip a slot.
* **Anything else busy on the GPU** (a game, another training). It counts as busy at 50% load or
  more, or under 3 GB of memory free, in 2 of 3 readings a second apart. That's the same test
  Adstrip uses, so neither starts on top of the other.
* The nightly run waits up to 2 hours for the card. If it's still busy, the copy is kept and the
  analysis waits for the next night. The `auto` timer just tries again a minute later.
* The pond's processes cap themselves at 60% of the card's memory, so whatever starts next still
  has room. A step that needs more halves its batches. They also run at the lowest disk priority
  and low CPU priority.

The default 01:30 nightly run finishes well before Adstrip's first run at 3am Pacific. To change
any of this, run `systemctl --user edit koi-pond-nightly.service` and add, for example:

```ini
[Service]
Environment=KOI_GPU_YIELD_TO="adstrip.service ollama.service"
Environment=KOI_GPU_MIN_FREE_MIB=4000
Environment=KOI_GPU_MEMORY_FRACTION=0.5
```

`KOI_GPU_LEAD_MINUTES`, `KOI_GPU_BUSY_PERCENT`, `KOI_GPU_WAIT_MINUTES` (nightly) and
`KOI_GPU_INDEX` work the same way. `python3 tools/gpu/gpushare.py` says now whether the pond
would start, and why not. `grep gpu_busy ~/koi-pond-data/*/gpu-health.log` shows when it waited.
If your PC was set up with 03:30, run `install-timer.sh` again to move it to 01:30.

### Recovering a model comparison

Automatic training checks the card again before each retry. The final comparison uses at
most four pictures at once and respects a smaller training batch. If CUDA runs out of memory,
the worker retries with half the batch size, down to one. After training finishes, the worker
saves the comparison inputs in `pending-validation.json` beside the candidate's dataset.
The next timer run can retry just that comparison with the same weights, held-out examples
and teacher labels. Keep the original study pictures in place until `result.json` appears.

For a manual run, repeat your `train.py` command with `--validate-only --batch 1` and the
same data directory and `--output` if you specified one. The result records both the training
`batch` and `validation_batch`, along with measured peak memory when CUDA reports it.

The Pi sends the camera threshold as a fallback for analysis. The training PC writes that
value to its own `config.toml`. The Pi keeps the complete configuration, including any Shelly
password. If you used a plug password with 2.8.0 or 2.8.1, rotate it after updating both machines.
Old session logs and previous copies of the config may still contain the original password.

| To | Run |
|---|---|
| Run it now | `systemctl --user start koi-pond-nightly.service` |
| See what happened | `tail ~/koi-pond-data/koipond/nightly.log` |
| Stop the nightly runs | `tools/gpu/install-timer.sh --remove` |

## 5. A study with pictures (on the Pi)

```
koi-pond study 14 --pictures
```

Pictures are taken when someone arrives, and every 5 minutes whether or not anyone is seen.
The timed ones reveal the people the camera misses outright.

## 6. Results

In `~/koi-pond-data/<pi>/analysis/`:

- `summary.txt`: what the camera found, missed and made up at each `camera.threshold`, compared
  with the big detector. Also a suggested threshold, misses by size, where made-up people
  cluster, the kid/grown-up size split, and `koi-pond stats` for the same days.
- `review/`: the worst disagreements (green = big detector, red = camera). Start with
  `000-overview.jpg`.
- `heatmap.png`: where people spent their time.

Look at a few review pictures before acting on a big change: the big detector is better, not
perfect, especially from straight overhead.

## Optional: a model trained on your floor

```
~/koi-gpu/bin/python ~/koi-pond/tools/gpu/train.py ~/koi-pond-data/koipond
~/koi-pond/tools/gpu/export.sh <best.pt> <data.yaml>          # train.py prints the paths
```

`train.py` fine-tunes YOLO11n on the study pictures, with the big detector's answers as the labels.
It holds back whole hours of pictures, then scores both the camera and the new model on them.
With a NoIR floor camera, the study also keeps pictures of the AI Camera's own mistakes: legs it
counted nobody on, or someone it counted where the NoIR saw no legs (`reason` "mistake"). Where the
big detector agrees with the NoIR, `train.py` uses the picture as a hard example, twice over (on the
training side only); where it doesn't, one of the two is wrong, and the picture is left out.
`export.sh` converts the model to the IMX500's 8-bit format in its own environment (`~/koi-imx`:
Python 3.10-3.12, Java 17, CPU). It then prints how to package the model on the Pi
(`imx500-package`) and how to switch the pond to it (`camera.model`, `camera.yolo = true`).
Kid/grown-up sizes are kept apart for such a model, so teach it once more (`koi-pond teach adult`,
then `kid`). **Not yet tried on a real AI Camera:** keep the stock model's settings to switch back.

Only YOLO11n and YOLOv8n fit in the IMX500's 8 MB (see the
[Ultralytics IMX500 guide](https://docs.ultralytics.com/integrations/sony-imx500)). The labels keep
the pond's class numbers (0 person, 16 cat, 17 dog), so nothing else on the Pi changes.
