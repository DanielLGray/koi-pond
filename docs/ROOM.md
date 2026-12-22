# Koi Pond room setup

## Guided setup

On a fresh install the pond starts with a setup screen: clear the floor and press any key (or click). It
focuses the camera (30 seconds: turn the focus ring for the highest score), lines the camera up with
the projection and checks the projector's colour. If nobody presses a key within a minute, or there's
no camera, or calibration fails, the pond starts anyway, and setup doesn't offer itself again at
every restart. Run it any time with `koi-pond setup`, or press **Tab, F1, End** one after another on
the keyboard (nothing else in between): the pond restarts into the setup. A pond that was already
calibrated before updating doesn't run it by itself.

## Start with the Pi AI Camera

Install the same revision on the Pi and the Linux PC. The main pond works without a NoIR, Brio, phone or GPU. The examples use the Pi login `pi@koipond.local`. Substitute the service account and hostname from your installation.

1. The default is upside down for a ceiling-mounted projector. With nobody on the floor, choose `koi-pond orientation normal` for a normal mount or `koi-pond orientation inverted` to restore the upside-down default. For just one axis use `display.flip_x` or `flip_y` in the config.
2. If you have a working map, save it first with `koi-pond profile save lounge-day`. Use a new name for each snapshot.
3. Run `koi-pond calibrate --focus --color` with the projector on. Focus the projector first. During the 30-second checkerboard, gently turn the IMX500 focus ring with its lens tool. Watch the current score over SSH. Return to the sharpest position and clear the view. The camera measures 12 dots. The optional color step measures a neutral patch through the camera and reduces strong projector channels by at most 25%. This is approximate white balance. A plain calibration clears the correction.
4. Run `koi-pond scene test`. Verify the ring at the center and four corners. For a constant error only, `koi-pond profile shift 8 -4` moves detections eight logical pixels right and four up at the saved resolution. This example is not a measurement of your room. If errors vary with position, recalibrate. A floor map cannot remove perspective error from a person's head above the floor.
5. After a bump run calibration again, then `koi-pond profile compare lounge-day`. It compares nine sample positions and flags changes above 12 pixels. It cannot see physical drift without fresh calibration. Use `koi-pond profile list` and `koi-pond profile restore lounge-day` to roll back. Changes restart a running service. Automatic backups start with `before-`.

Use `koi-pond projector` for an SSH shell or `koi-pond projector uptime` for one command. SSH, hostname resolution and a login must already work from the pond Pi. Set `KOI_PROJECTOR=pi@projector.local` if needed. No accounts or keys are created.

## Automatic NVIDIA workflow

On the Linux PC follow [GPU steps 1–3](GPU.md) for drivers, environment and key-based SSH. Confirm your GPU with `nvidia-smi`. If you have permission from everyone involved, opt in to a picture study on the Pi with `koi-pond study 7 --pictures`. Stop with `koi-pond study off`. The original grayscale camera images may identify people. This workflow copies all existing logs and snapshots, including earlier captures, and retains them on the PC. Use a private account, review existing files before enabling the timer and remove unwanted data on both machines. No study starts automatically.

On the PC run

```sh
cd ~/koi-pond
tools/gpu/install-timer.sh pi@koipond.local auto
tail -f ~/koi-pond-data/koipond/nightly.log
```

This replaces the nightly schedule. It starts after about two seconds, then checks again a minute after each completed cycle. It uses the existing SSH/rsync pull and a per-folder lock. For an immediate check run `systemctl --user start koi-pond-nightly.service`. Disable future checks with `tools/gpu/install-timer.sh --remove`. To interrupt an active job use `systemctl --user stop koi-pond-nightly.service`.

New lit picture names trigger cached YOLO11x analysis on GPU 0. The first run after upgrading rebuilds the cache for the expanded toy classes. At 200 lit images and at least 50 fresh since the last successful run, the PC tries ten epochs of YOLO11n with batch size four. It trains from pretrained weights on the full eligible set. It requires confident person labels in training and validation. A failed analysis or training run is tried again at the next check; after two failures in a row, every 30 minutes. If either split lacks confident person labels, the timer waits for changed picture names before trying again. Collect examples across multiple hours. The timer cannot make inference, training or conversion instantaneous.

Inspect `analysis/summary.txt`, `analysis/review/` and `candidates/<timestamp>/result.json` under the PC data folder. Compare validation F1 and manually check misses, shadows and toys. The comparison uses only held-out pictures from the current model. Check `pictures_compared` before interpreting a score. If there is no overlap, collect more pictures with that model. Each candidate keeps its own dataset links and weights. Monitor disk space and remove obsolete candidates. The teacher can be wrong and the validation split can change across runs. Use [the export and installation instructions](GPU.md) with that candidate's weights and YAML for IMX500 8-bit conversion. The timer never changes the live model.

## Adult controls and play

Run `ssh -L 8765:127.0.0.1:8765 pi@koipond.local 'koi-pond controls'` from the adult computer. Open the private URL printed in the terminal. Stop with Ctrl+C. Commands use the existing service permissions and require noninteractive sudo on the Pi for privileged changes. Keep the SSH tunnel private. Audio off mutes playback only. To disable the microphone set `microphone = false` in `[audio]` and restart.

Hold the mouse wheel for 1.2 seconds, or left click, to change scenes (left click plays a key in the piano and marks the spot in the floor test). The shrinking bar shows the 15-second lock. Earlier requests are ignored, and `koi-pond scene` says so. Try `koi-pond scene space` and `koi-pond scene piano`. For toy spotlights add `"frisbee"`, `"sports ball"` and `"teddy bear"` to existing `camera.classes`. Recognition depends on the loaded model. Non-person detections show a label or class number.

For microphone response install the Python sounddevice package and PortAudio for the service interpreter, choose the default capture device, set `microphone = true` in `[audio]` and restart. Keep speakers away from the mic to avoid feedback. The app measures level and clipping without saving samples. Missing audio devices leave the pictures running.

## Optional sensors

Set `enabled = true` under `[sensors]` and restart. Keep clocks synchronized. The app listens only on UDP loopback port 8766. Measurements use software timestamps through display presentation, excluding exposure before capture returns and projector processing. Verify actual photon latency with a high-frame-rate recording of a touch and its projected response. Check metrics for delay, silent intervals, clipping, estimated missing AI frames, camera errors and frame rates.

* **Brio** Secure it outside the walking area with a low, slightly downward view and strain relief. Use a computer with OpenCV, NumPy and a desktop. Run `python3 tools/floor_input.py --camera 0 --setup --line .9` while displaying the test pattern. Click the logical corners in order, then leave the floor clear for three seconds. Reuse the saved map without `--setup`. The line is the fractional image height of one contact strip. Motion across it is a touch estimate. Test the strip against shadows and moving projections. A change above 35 grayscale levels suppresses touches until light returns or the background is relearned by restarting.
* **Hands and feet** For a higher camera with a full body view add `--pose /path/to/pose_landmarker_lite.task` with MediaPipe Tasks installed. Use a separate `--map overhead.npy` and run setup for that view. The test scene prompts for hands and feet every five seconds. Check the pink rings. These show alignment and do not adjust depth. The piano uses index landmarks and allows multiple notes.
* **Remote camera** Append `--pipe | ssh pi@koipond.local 'cd /opt/koi-pond && python3 -m koipond.sensors'` to the camera command. Only events and health data cross SSH. On a future Pi 3A+ with Picamera2, OpenCV and a NoIR module, use `--noir --map noir.npy` with setup and the relay. This reads the thermal throttle flag via vcgencmd. Leave this off until installed.
* **iPhone SE** On the Pi run `python3 tools/phone.py HOST CERT.pem KEY.pem` with a LAN hostname and matching TLS certificate trusted by Safari. Restrict TCP 8767 to your LAN. Open the temporary URL, tap Enable motion and allow access. Keep the page awake. A shake sends a timestamped splash. The phone sends no raw motion history. Stop the server after use.
* **Capture** Add `--capture /private/folder` to the camera helper to opt in to up to 100 coarse silhouettes and floor masks per run. No RGB frame or speech is saved by this helper. Treat silhouettes as private. This is separate from the original picture study.

## Reviewed labels and hard negatives

Automatic training covers people, cats, dogs, sports balls, frisbees and teddy bears. The default kid/adult estimate uses apparent size. Teach it with `koi-pond teach adult` and `koi-pond teach kid`. For a custom five-class detector, review complete frames and append one JSON object per line to `reviews.jsonl` in the PC data folder. Example records follow.

```json
{"file":"camera-20261219-120000-001.jpg","reviewed":true,"reason":"adult tagged as kid","split":"train","boxes":[["adult",20,30,250,460],["hand",35,90,75,160]]}
{"file":"camera-20261219-130000-002.jpg","reviewed":true,"reason":"empty spotlight","split":"val","boxes":[]}
```

Use pixel corners x1,y1,x2,y2 in 640×480 frames. Label all visible targets. Only confirmed empty frames get empty boxes. Use kid, adult, hand, foot and toy with all five represented in both splits. Hold out different hours and preferably different sessions. The last reviewed record for each file wins. Run `~/koi-gpu/bin/python tools/gpu/reviewed.py ~/koi-pond-data/koipond`. Review per-class validation and export manually. Keep the exported labels file with the model and enable camera.yolo. This supervised option requires your annotations. No trained custom weights are included.

## Optional audio example

With consent, run `python3 tools/level_clip.py dim-room.wav` once on a host with sounddevice and a microphone. It takes five seconds of loudness readings and writes a noise clip following the envelope at 100 ms intervals. This preserves changes in volume for testing reactive effects while discarding speech content. It does not preserve pitch or support speech training.
