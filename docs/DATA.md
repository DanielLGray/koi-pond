# Data logs

The pond logs what it's doing, so you can check its health and tune it from real use
instead of guessing. Everything stays on the Pi in `/var/lib/koi-pond/logs/`.

## Quick use

```bash
koi-pond stats              # summary of the last 7 days, with suggestions
koi-pond stats --days 30 --json
koi-pond snapshot           # save what the projector shows + what the camera sees, right now
koi-pond report             # ~/koi-pond-report-<host>-<time>.tar.gz to share for help/tuning
koi-pond logs -p warning    # just warnings and errors from the journal
```

To get help tuning, run `koi-pond report`, copy the file off the Pi, and attach it to a chat.
It contains logs, config, calibration, stats and system info, but **no images** unless you add
`--with-images`.

## How it's built

* **JSON Lines**: one JSON object per line, readable by `jq`, pandas (`pd.read_json(f, lines=True)`),
  or plain Python. `koipond/stats.py` only needs the standard library.
* **Common fields** in every record: `v` (schema version, currently 1), `ts` (Unix time, seconds),
  `sid` (session id, one per start of the program) and `type`.
* **Never blocks the animation.** Records go into a queue. A background thread writes them in batches
  every 10 s. The events file is fsync'd, because it matters most after a crash.
* **Bounded disk use.** There is one file per stream per day, gzipped when the day ends. Anything
  older than `keep_days` is deleted, and the oldest files go first once the folder passes `max_mb`.
  Snapshots are capped at `snapshot_keep`.
* **Crash detection.** A `.running` marker is written at start and removed at a clean exit. If it's
  still there at the next start, a `previous_session_unclean` event is logged (power cut, kernel
  OOM kill or hard crash). `faulthandler` puts a Python stack in the journal for C-level crashes.
* **Times.** The Pi 3A+ has no real-time clock, so `ts` can be wrong until NTP syncs after boot.
  `session_start` records `clock_synced`, `boot_id` and `uptime_s` so that can be accounted for.
* **Privacy.** Detections are numbers only (class, score, position). Camera images are off unless
  `datalog.snapshots = true` or you ask for one. Nothing is uploaded.
* **Versioned.** Every session records the app version, git commit and full effective config, so a
  change in behaviour can be traced to a change in settings or code.

## Files

| File | Written | Contents |
|---|---|---|
| `events-YYYY-MM-DD.jsonl` | as things happen | sessions, visitors, camera status, calibration, snapshots, warnings and errors |
| `metrics-YYYY-MM-DD.jsonl` | every `metrics_seconds` (15 s) | performance, health and activity for that window |
| `detections-YYYY-MM-DD.jsonl` | up to `detections_hz` (2/s) while something is seen | raw camera detections |
| `snapshots/camera-*.jpg`, `pond-*.jpg` | on request / opt-in | camera frame (grey) and projected frame |

Older days end in `.jsonl.gz`.

## Event types (`events-*`)

| type | fields |
|---|---|
| `session_start` | `profile` (pi4 / pi3 / …), `ram_mb`, `camera_mode` (process / thread), `version`, `commit`, `python`, `pygame`, `sdl`, `numpy`, `picamera2`, `os`, `kernel`, `model`, `boot_id`, `uptime_s`, `clock_synced`, `config` (full effective config), `display` {driver, output, canvas, mode}, `calibration` {created, rms_error_px, dots_seen}, `camera` ("ai"/"motion"/"off"), `demo`, `headless` |
| `session_end` | `reason` (signal / quit / frames / error), `frames`, `runtime_s`, `visitors`, `dropped` |
| `scene` | `name`, `reason` (start / request / key / playlist), `build_ms` |
| `previous_session_unclean` | `previous_sid` |
| `fps_change` | `old`, `new`, `reason` ("too slow" / "headroom"), `scene`. The adaptive frame rate stepping down or back up |
| `camera_process_exit` | `code` (negative = killed by that signal), `lived_s`. The camera process died and is being restarted |
| `visitor` | logged when someone leaves: `scene`, `cls` (0 person, 16 cat, 17 dog, 36 ball, -1 motion), `pid`, `dwell_s`, `distance_px`, `calm_s` (time standing still), `max_speed` (px/s), `max_feeding` (most koi circling them at once), `start`, `end` [x, y], `r`, `ongoing` (still there at shutdown) |
| `camera_status` | `status` ("starting camera", "ai", "motion", "camera error: …", "fallback to motion: …"), `detector` |
| `calibration` | `ok`, `ai`, `rms_error_px`, `dots_seen`, `contrast` (projector white vs the unlit floor, as the camera sees it; under 6:1 is too bright a room), `created` or `error` |
| `snapshot` | `kind` (camera/pond), `file`, `reason`, plus `det` (camera) or `state` (pond: every fish, person, pad) |
| `no_display` | `error`. The projector was off or unplugged (logged at most every 10 min) |
| `log` | every WARNING/ERROR message: `level`, `logger`, `msg`, `exc` (traceback), `process` ("camera" if it came from the camera process) |

## Metrics (`metrics-*`)

```json
{"type": "metrics", "window_s": 15.0, "target_fps": 30, "scene": "koi", "frames": 448, "fps": 29.9,
 "frame_ms": {"p50": 33.3, "p95": 36.1, "max": 61.0}, "slow_frames": 2,
 "work_ms": {"update": 2.1, "draw": 11.0, "present": 9.4},
 "people_avg": 0.4, "people_max": 2, "motion_rejected": 0, "visitors_total": 12,
 "gauges": {"feeding": {"avg": 1.2, "max": 9}, "fear": {"avg": 0.08, "max": 0.6}, "ripples": {"avg": 2.3, "max": 7}},
 "counters": {"ripples": 31, "splashes": 1, "footsteps": 9, "gulps": 4},
 "camera": {"status": "ai", "fps": 15.0, "inference_hz": 14.9, "points": 37, "errors": 0},
 "sys": {"temp_c": 61.2, "throttled": 0, "undervolt": false, "mem_avail_mb": 182,
         "rss_mb": 96.3, "cpu_pct": 71.0, "load1": 1.2},
 "log": {"dropped": 0, "write_errors": 0}}
```

* `frame_ms` is the time between frames, and `slow_frames` counts frames over 50 ms. `work_ms` splits
  the time into simulation, drawing and sending the frame to the GPU.
* `sys.throttled` is the firmware's `get_throttled` bit field. Bits 0/16 = under-voltage now/since
  boot, 1/17 = frequency capped, 2/18 = throttled, 3/19 = soft temperature limit. It's polled
  every second and OR-ed over the window, because the kernel's voltage monitor clears the "since
  boot" bits every few seconds. `koi-pond stats` decodes it. The kernel's own "Undervoltage
  detected!" lines are in the report's `system.txt`.
* `camera.points` is how many detections the scene reacted to in the window.
* `gauges` (average and maximum over the window) and `counters` (how many in the window) depend on the scene:

| scene | gauges | counters |
|---|---|---|
| koi | feeding, fear, ripples | ripples, splashes, footsteps, gulps |
| bubbles | bubbles | popped, expired, spawned, streams, splits |
| race | cars_moving, cars_blocked | laps, overtakes, spins, dodges, stops_for_people |
| trains | trains, waiting | trains, horns, signal_waits, crossing_closures |
| bowling | standing | rolls, strikes, spares, gutters, games, kicks |

## Detections (`detections-*`)

```json
{"type": "detections", "kind": "ai",
 "det": [{"c": 0, "s": 0.53, "cam": [322, 241], "r": 48, "pond": [481, 268], "use": true},
         {"c": 0, "s": 0.31, "cam": [101, 400], "r": 40, "pond": [130, 470], "use": false}]}
```

`c` is the COCO class id (0 = person, 16 = cat, 17 = dog, -1 = motion blob), `s` is the score,
`cam` is the box centre in camera pixels (640×480), `r` is the box size, and `pond` is the position
on the canvas (960×540). `use` says whether the koi reacted to it.

Detections between `detection_floor` and `camera.threshold` are logged with `use: false`. That's
how `stats` can tell you the threshold is too strict for a camera looking straight down. Other
classes are logged too: from overhead, a person sometimes scores as something else entirely.

## Analysing on a computer

```python
import pandas as pd, glob
m = pd.concat(pd.read_json(f, lines=True) for f in sorted(glob.glob("logs/metrics-*.jsonl*")))
m["time"] = pd.to_datetime(m.ts, unit="s")
m.set_index("time")[["fps"]].plot()                        # frame rate over time
pd.json_normalize(m.sys).temp_c.plot()                     # temperature
ev = pd.concat(pd.read_json(f, lines=True) for f in glob.glob("logs/events-*.jsonl*"))
ev[ev.type == "visitor"].dwell_s.describe()                # how long people stay
```
