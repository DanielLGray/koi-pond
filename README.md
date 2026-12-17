# Koi Pond

Interactive scenes projected onto the floor that react to the people walking on them. The main one
is a koi pond. Koi swim, dive under lily pads and leave ripples. Walk through and they scatter, with
ripples at your feet. Stand still and they gather round you: the boldest arrive after 2.5 seconds,
and every koi in the pond has joined them about 6 seconds later.

![The pond](docs/pond.png)

## Scenes

| | |
|---|---|
| `koi` | The koi pond. Koi scatter when you move and flock to you when you stand still. |
| `bubbles` | Iridescent soap bubbles drift around. Step on them to pop them; big ones burst into little ones. A bubble machine sends in new streams now and then. |
| `race` | Race cars lap a circuit with kerbs, start lights and a lap board. Stand on one side of the track and cars steer around you. Block it and they queue up. Stomp on a car and it spins out. |
| `trains` | Two railway lines cross the floor. Steam, freight and express trains come through. Stand on the line and the train brakes, sounds its horn and waits. The lines cross at a diamond with signals, and a road has a level crossing with flashing lights and gates. |
| `bowling` | A bowling lane with the ten pin-spot dots. **Game mode:** stand on the approach and a ball appears at your feet; walk toward the pins and it rolls at your pace (or wait at the foul line and it bowls itself). Kicking pins, or rolling a real ball the camera can see, counts too. Full 10-frame scoring is kept. **Spots mode** (`bowling.mode = "spots"`): just the lane and numbered pin rings, for standing real toy pins on. |

| ![bubbles](docs/scene-bubbles.png) | ![race](docs/scene-race.png) |
|---|---|
| ![trains](docs/scene-trains.png) | ![bowling](docs/scene-bowling.png) |

Switch scenes with `koi-pond scene trains` (or `koi-pond scene next`). The change is instant and is
remembered after a reboot. To rotate automatically, set `scene.playlist` and `scene.rotate_minutes`.
With a USB keyboard plugged into the Pi, the keys **1–5** pick a scene and **N** moves to the next one.

It runs on a **Raspberry Pi 3A+** with **Raspberry Pi OS Lite** (headless, no desktop). The
**Raspberry Pi AI Camera** (Sony IMX500) and a **HAPPRUN H1** projector both hang from the ceiling,
pointing down. The camera runs person detection on the sensor itself, so the Pi's CPU is left free
for the animation. Projected fish never get mistaken for people.

## Hardware

| Part | Notes |
|---|---|
| Raspberry Pi 3A+ | Use a 5 V 2.5 A supply. |
| Raspberry Pi AI Camera (IMX500) | Use the **standard 15-pin** ribbon cable from the box (the 22-pin one is for the Pi 5). Plug it into the CSI port with the silver contacts facing the HDMI port. |
| HAPPRUN H1 projector | Native 1920×1080 over HDMI. The pond is drawn at 960×540, and the Pi's GPU scales it up exactly 2×. |
| Full-size HDMI cable, ceiling mounts | |

### Mounting

* Point both straight down, with the camera right beside the projector lens. The camera's field of
  view (about 66°×52°) is wider than the projector's image, so from there it sees the whole pond.
* The AI Camera's focus is manual: turn the lens until the floor is sharp.
* Leave the projector's keystone at 0. Its orientation doesn't matter, because calibration works out how
  the camera and the projection line up. If the image comes out mirrored, set `flip_x`/`flip_y` in
  the config.
* The H1 is a tabletop projector, so keep its vents clear when it points down. If it runs hot, mount it level
  and bounce the image off a 45° mirror. Calibration copes with that too.
* Dim room light makes the pond look best and helps calibration.

## Install

1. Flash **Raspberry Pi OS Lite (64-bit)** with Raspberry Pi Imager. In the Imager settings, set a
   username, Wi-Fi and **enable SSH**.
2. SSH in and run:

   ```bash
   curl -fsSL https://raw.githubusercontent.com/DanielLGray/koi-pond/main/install.sh | bash
   ```

   This installs the packages (pygame, numpy, picamera2, the IMX500 firmware and models), puts the
   code in `/opt/koi-pond` and the config in `/etc/koi-pond/config.toml`, and sets up a systemd
   service that starts the pond at boot.
3. `sudo reboot`
4. Turn on the projector, clear the floor and run:

   ```bash
   koi-pond calibrate
   ```

   The projector shows 12 white dots one at a time, and the camera finds each one. At the end, a cyan
   outline shows the area the camera can see. Run it again whenever you move the camera or projector.

To update, run the same `curl` line again or `koi-pond update`.

## Commands

| | |
|---|---|
| `koi-pond scene [name]` | Show or switch the scene: `koi`, `bubbles`, `race`, `trains`, `bowling`, or `next`. |
| `koi-pond status` / `logs` | Is it running? Follow the log. |
| `koi-pond calibrate` | Line up the camera with the projection. |
| `koi-pond preview` | Run in the foreground with detection circles and fps drawn on the floor. |
| `koi-pond demo [scene]` | Pretend visitors, no camera. Good for checking the projector. |
| `koi-pond test-camera` | Print detections in the terminal while you walk under the camera. |
| `koi-pond stats` | Summary of the data logs (frame rate, temperature, visitors, detections), with tuning suggestions. |
| `koi-pond snapshot` | Save what the projector shows and what the camera sees, right now. |
| `koi-pond report` | Bundle logs and system info into one file to share when asking for help. |
| `koi-pond config` | Edit settings, then restart. |
| `koi-pond doctor` | Check the camera, display, packages and permissions. |
| `koi-pond update` / `uninstall` | |

Installer options are environment variables: `KOI_USER`, `KOI_REPO`, `KOI_BRANCH`, `KOI_NO_START=1`, and
`KOI_HDMI=1920x1080@60`. That last one forces the HDMI mode at boot, so the pond still appears if the
projector is switched on after the Pi.

## Settings

All settings are in `/etc/koi-pond/config.toml` (see [`config.example.toml`](config.example.toml)).
These are the ones you're most likely to change:

* `pond.background_brightness` (default 0.55) and `pond.fish_brightness` (default 1.2): dark water
  and bright koi read best from a projector. Raise or lower them to suit your floor and room light.
* `pond.style = "dark"` gives a black background, so the fish appear to swim on your actual floor.
* `pond.fish`, `pond.fish_size`, `pond.lily_pads`
* `camera.threshold`: person detection is trained mostly on side-on photos, so from straight overhead
  it's less confident. Try `0.25`–`0.3` if people aren't picked up.
* `camera.detector = "motion"` is the fallback: CPU motion detection, which works from any angle. The
  pond ignores motion where it is drawing fish or ripples, so it doesn't chase its own projection.
* `camera.classes`: the scenes react to people, cats, dogs and balls by default.
* Koi flocking:
  * `behaviour.calm_seconds` (2.5): how long you stand still before the boldest koi come.
  * `behaviour.flock_seconds` (6): how much longer until every koi has joined them.
  * `behaviour.curiosity` (0.5): the share of koi that come straight away.
* Each scene has its own section, `[bubbles]`, `[race]`, `[trains]` and `[bowling]`, for counts,
  speeds and modes.

## Logs and data

The pond keeps its own logs in `/var/lib/koi-pond/logs`. Nothing leaves the Pi.

* **Events:** sessions (with version, config and calibration), each visitor (how long they stayed,
  whether they stood still, how many koi came to them), camera status changes, and every warning
  and error with its traceback.
* **Metrics every 15 s:** frame rate and frame-time percentiles, CPU temperature, under-voltage and
  throttling flags, memory, CPU use, and camera and detection rates.
* **Detections:** raw camera detections, including ones just below the threshold, so the threshold
  can be tuned from real data.

The logs rotate daily, are gzipped, and are capped at 200 MB / 30 days. Camera images are off
unless you turn on `datalog.snapshots` or run `koi-pond snapshot`. Run `koi-pond stats` for a summary
with suggestions. If you want help tuning, run `koi-pond report` and share the file it makes.
[docs/DATA.md](docs/DATA.md) lists every field.

## How it works

```
IMX500 sensor ──boxes──▶ camera thread ──homography──▶ tracker ──▶ pond sim ──▶ pygame ──▶ KMS/DRM ──▶ HDMI ──▶ H1
 (MobileNet-SSD on-chip)   (picamera2)   (calibration)  (who's still,  (koi, ripples,  (no X/Wayland
                                                         who's moving)   lily pads)      needed)
```

* `koipond/scenes/`: the other scenes. `common.py` has the shared parts: the base class, smooth
  spline paths for the tracks, and particles.
* `koipond/koi.py`: each koi is a chain of spine points that follows its head, with a travelling
  wave for the tail beat. It has nine varieties (kohaku, sanke, showa, tancho, ogon and more).
* `koipond/pond.py`: the pre-rendered pond floor, ripples, drifting lily pads, and the reactions to people.
* `koipond/camera.py`: IMX500 detection (or motion detection), mapped into pond pixels.
* `koipond/calibrate.py` + `geometry.py`: the projected-dot calibration and the homography.
* `koipond/display.py`: full-screen output on the Lite console through SDL's `kmsdrm` driver, scaled by the GPU.
* `koipond/datalog.py`, `stats.py`, `report.py`: the data logs, the summary, and the shareable bundle.

## Troubleshooting

* **Nothing on the projector.** Check `koi-pond logs`. "No display" means the projector was off or
  unplugged. The service retries every 5 s. If it never appears, reinstall with
  `KOI_HDMI=1920x1080@60` and reboot.
* **Camera not found.** Run `koi-pond doctor`. Re-seat the ribbon cable (silver contacts facing the
  HDMI port) and reboot. The first start after boot can take a minute or two while the neural network
  firmware uploads to the camera.
* **Fish don't react.** Run `koi-pond test-camera` and walk under the camera. If nothing is printed,
  lower `camera.threshold` or switch to `detector = "motion"`. If detections show up in the wrong place, run
  `koi-pond calibrate` again.
* **Choppy.** Lower `display.fps` to 24, `pond.fish` to 6, or the canvas to 800×450. You can also have the Pi send 720p instead of 1080p by reinstalling with `KOI_HDMI=1280x720@60`.

## Develop on a laptop

```bash
pip install pygame numpy pytest
python3 -m koipond run --windowed --demo      # click = poke the scene, hold the mouse still = a person standing
python3 -m koipond run --windowed --scene race   # keys 1-5 / N switch scenes
python3 -m pytest tests                       # includes an end-to-end calibration with a simulated camera
python3 tools/screenshots.py /tmp pond.fish_brightness=1.4   # re-render the README images with other settings
```

MIT licensed.
