# Data logs

The pond logs what it's doing, so you can check its health and tune it from real use
instead of guessing. Everything stays on the Pi in `/var/lib/koi-pond/logs/`.

## Study mode

`koi-pond study 14 [--pictures]` logs much more for two weeks (see the README): detections 10
times a second down to score 0.10, metrics every 5 s, visitor paths, and with `--pictures` camera
and pond pictures when people arrive. `study.json` in the state folder holds `started`, `until`,
`days` and `pictures`; `koi-pond report` then covers the whole study and stays under 25 MB.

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

The report rebuilds the configuration from recognized settings, leaving out comments, the plug
address and password, and the alert topic and server. It omits unreadable settings. The report
still contains system information, including the Pi's hostname and service journal. Review the
archive before sharing it.

## How it's built

* **JSON Lines**: one JSON object per line, readable by `jq`, pandas (`pd.read_json(f, lines=True)`),
  or plain Python. `koipond/stats.py` only needs the standard library.
* **Common fields** in every record: `v` (schema version, currently 1), `ts` (Unix time, seconds),
  `sid` (session id, one per start of the program) and `type`.
* **Never blocks the animation.** Records go into a queue. A background thread writes them in batches
  every 10 s. The events file is fsync'd, because it matters most after a crash.
* **Bounded disk use.** There is one file per stream per day, gzipped when the day ends. Anything
  older than `keep_days` (180) is deleted, and the oldest files go first once the folder passes
  `max_mb`. With `max_mb = 0` (the default) that's 2% of the SD card, between 200 MB and 4 GB: about
  2.5 GB on a 128 GB card. If the card ever gets within 1 GB of full, the logs give way too.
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
| `detections-YYYY-MM-DD.jsonl` | up to `detections_hz` (2/s, 10/s in a study) while something is seen; at most 1/s when it's only weak guesses | raw camera detections (the 12 best per record) |
| `camera-YYYY-MM-DD.jsonl` | once a minute | `light`: the room's light as the camera sees it: `lux`, `exposure_us`, `gain`, `dgain`, `colour_k` (from libcamera), `mean` (picture brightness, motion mode). `kpi`: the AI Camera's own timing, averaged over the minute: `dnn_ms` (the network on the sensor), `dsp_ms`, `n`. `fixture` (when learned): something that stays put, so pets or toys on it don't count: `box` (camera pixels: centre, width, height), `cls` (what it was called first), `seen`, `non` and `vis` (smoothed: how often it's there, its best other-class and visitor-class scores) |
| `snapshots/camera-*.jpg`, `pond-*.jpg` | on request / opt-in | camera frame (grey) and projected frame |

Older days end in `.jsonl.gz`.

## Event types (`events-*`)

| type | fields |
|---|---|
| `session_start` | `profile` (pi4 / pi3 / …), `ram_mb`, `camera_mode` (process / thread), `version`, `commit`, `python`, `pygame`, `sdl`, `numpy`, `picamera2`, `os`, `kernel`, `model`, `boot_id`, `uptime_s`, `clock_synced`, `config` (full effective config), `display` {driver, output, canvas, mode}, `calibration` {created, rms_error_px, dots_seen}, `camera` ("ai"/"motion"/"off"), `demo`, `headless`, `people_mode` (auto / kid / adult), `adult_threshold`, `console_muted`, `weather`, `study` (its settings, or null), `input_devices` (names), `glare`, `predict`, `lidar`, `phone`, `keystone` (true = squared up), `calm` (how it's set), `alerts` (true = set up; the topic itself is never logged) |
| `session_end` | `reason` (signal / quit / frames / error / no_display / camera_stalled / projector_on / study_over / setup_requested / camera_stuck), `frames`, `runtime_s`, `visitors`, `dropped` |
| `scene` | `name`, `reason` (start / request / input / playlist), `build_ms` |
| `previous_session_unclean` | `previous_sid` |
| `fps_change` | `old`, `new`, `reason` ("too slow" / "headroom"), `scene`. The adaptive frame rate stepping down or back up |
| `camera_process_exit` | `code` (negative = killed by that signal), `lived_s`. The camera process died and is being restarted |
| `camera_stall` | `silent_s`, `had_frames`. The camera stopped sending results (hung) and was restarted: the camera process on a Pi 4/5, the whole pond on a Pi 3 |
| `visitor` | logged when someone leaves: `scene`, `cls` (0 person, 16 cat, 17 dog, 36 ball, -1 motion), `pid`, `dwell_s`, `distance_px`, `calm_s` (time standing still), `max_speed` (px/s), `max_feeding` (most koi circling them at once), `start`, `end` [x, y], `r`, `ongoing` (still there at shutdown), `kind` (adult / kid / null), `kinds_seen` (both if they flipped), `size_med` / `size_lo` / `size_hi` (median, 10th and 90th percentile of how big they looked, as a fraction of the picture height), `size_n`, `height_m` (how tall the camera measured them, when it could see their whole height), `path` (study mode: [seconds since arriving, x, y] every 0.5 s, thinned to under 240 points for long visits), `pond` (awake / resting / night / projector_off when they left: `stats` counts people who came while it was dark apart) |
| `mouse` | a mouse session ended (untouched for `idle_seconds`): `scene`, `seconds`, `clicks`, `scrolls`, `distance_px` |
| `mash` | a keyboard-mashing session ended (no key for 2.5 s): `scene`, `seconds`, `presses` |
| `mode` | `mode` (auto / kid / adult), `reason` (request / menu) |
| `teach` | `what` (adult / kid), `detector`, `samples`, `ok`, `size` (median), `threshold` (the new kid/grown-up line), `both`, `warning` or `error` |
| `weather` | `ok`; if ok: `ms`, `place`, `code` (WMO), `temp`, `units`, `after_fails`; if not: `error`, `fails` (failures are logged at most hourly) |
| `admin_menu` | someone held Esc for 3 s and opened the grown-up menu |
| `camera_status` | `status` ("starting camera", "ai", "motion", "camera error: …", "fallback to motion: …"), `detector` |
| `calibration` | `ok`, `ai`, `rms_error_px`, `dots_seen`, `contrast` (projector white vs the unlit floor, as the camera sees it; under 6:1 is too bright a room), `created` or `error` |
| `setup` | `ok`, and `rms_error_px`, `dots_seen` or `error`: the guided setup at start-up |
| `align_check` | `scene`, `ok`, `seen` / `of` (dots the camera found), `peaks`, `error_px` (how far off the stored mapping was), `tolerance_px`, `moved` (true = realigned and saved), `rms_px` (the new fit), `why` (if it failed), `aborted` (someone stepped on, the pond went dark, no picture), `failures` (in a row), `display_lag_ms` / `lag_samples` (how late the projector shows a frame, timed with the dots). See ROOM.md, "Staying lined up" |
| `camera_moved` | `scene`, `dx`, `dy` (camera pixels), `deg`: the camera noticed it had been knocked and is following it (an alignment check confirms it once the floor is clear) |
| `plug` | `on`, `night`: the smart plug switched the projector |
| `calm_mode` | `on`, `why` (how it's set: by hand, config, hours). Calm mode started or ended |
| `calm` | `what` (on / off / auto), `reason` (menu / phone). Someone set calm mode by hand |
| `phone` | `action`, `arg`: something done from the phone page |
| `keystone` | `what` (start / done / cancel), `corners` (fractions of the projector's frame, corners 1-4) |
| `lidar_mapped` | `pairs`: the floor lidar learned (or improved) where the picture is |
| `fusion_tuned` | `offset_ms`, `side`, `pair`, `hold_s`, `gain`: the AI Camera and NoIR's learned settings changed (kept in `fusion.json`) |
| `fusion_drift` | `pairs`, `side_med`, `lone`, `unmatched`: the two cameras kept disagreeing; the AI Camera's alignment is checked next |
| `low_camera_relearn` | `why`, `cameras`: the NoIR moved, so its own map is learned again |
| `low_camera_mapped` | `cameras`, `how` (walk / people): a low camera's own map was made |
| `camera_tuned` | `bright` and/or `dim`: the AI Camera's threshold for people, as the NoIR refereed it (kept in `referee.json`) |
| `walk` | `what` start (`why`) or end (`result`, `stars`, `reached`, `ai_seen`, `noir_stars`, `advice`: how many): `koi-pond walk` |
| `lens` | `camera` (ai / floor), `state` (clean / smudged / blocked), `ratios` ([detail, contrast] against its usual picture): a lens looked smudged or covered, or clean again |
| `floor_camera` | `problems` (floor_quiet / floor_dark / floor_power / floor_clock): what the floor camera needs now, when that changes |
| `checkup` | `ok`, `problems`, `worse` (how many), `rolled_back`: the nightly checkup (the whole report is in `checkup.json`) |
| `checkup_note` | `ok`: the morning note went out |
| `camera_mistake` | `kind` (miss / phantom), `cam` (camera pixels: the legs' line of sight, or the spot): the floor camera caught the AI Camera out, and a picture was asked for (in a study with pictures) |
| `devices_changed` | something was plugged in or out: the pond restarts to use it (at a quiet moment, at most every 10 minutes) |
| `game_level` | `scene`, `ease` (above 1 easier, below 1 harder), `was`: a game changed its difficulty for the children playing |
| `favorite` | `scene`: the pond woke up to the kids' favourite scene |
| `speaker` | `state` (connecting / playing / idle / not connected / unavailable): the Bluetooth speaker ([audio] speaker) |
| `speaker_timed` | `latency_ms` (or null), `wired_heard`, `speaker_heard`, `rounds`: `koi-pond speaker test` timed the Bluetooth speaker with the microphone |
| `snapshot` | `kind` (camera/pond), `file`, `reason` (request; periodic = on the `snapshot_minutes` timer when someone is seen, or hourly; timer = a study's every-5-minutes picture, taken whether or not anyone is seen; visitor = someone arrived, in a study), plus `det` (camera) or `state` (pond: every fish, person, pad, and the `rest` state). `mistake`: the floor camera caught the AI Camera out (see `camera_mistake`) |
| `input_devices` | `added`, `removed`, `now`: keyboards and mice the kernel lists, checked every minute (a Bluetooth mouse drops off when it sleeps or loses its connection) |
| `no_display` | `error`. The projector was off or unplugged at start-up (the pond waits for it), or the screen was lost mid-run |
| `projector` | `on` (true / false). The projector was switched off or unplugged while running (nothing is drawn), or came back (the pond then restarts for a fresh video mode) |
| `rest` | `state` (awake / resting / night / projector_off), `previous`, `scene`. Logged on each change |
| `study_end` | `days`. The study's end time passed: the pond restarts (at a quiet moment) to go back to normal logging |
| `night_skip` | `on`, `reason` (menu / request). "No night hours tonight" from the grown-up menu (L) or `koi-pond night skip` |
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
 "log": {"dropped": 0, "write_errors": 0}, "rest": {"awake": 9.0, "resting": 6.0},
 "lag": {"projector_ms": 62.0, "measured": true, "drawing_ms": 21.4, "camera_interval_ms": 66.9, "ahead_ms": 138.1},
 "glare": {"patches": 7, "on": true}, "calm": false}
```

* `lag` (with a camera): how far ahead people are drawn. `projector_ms` is the projector's delay
  (`measured` by the alignment check, or the default/config), `drawing_ms` from using the positions
  to handing the frame over, `ahead_ms` the total on top of each picture's own age.
* `glare`: the shield's patches in the last frame, and `on` = false when it doesn't know where the
  camera is. `calm`: calm mode at the end of the window. `lidar` (with one): `sweeps`, `legs`,
  `mapped` (config / learned / learning / not yet), `pairs`, `silent_s`, `errors`.
* `fusion` (with `sensors.enabled` and `fuse`): the low floor camera and the AI Camera together.
  `pairs`: times the AI Camera's person was on a leg the low camera saw (each frame each person),
  `corrected` how many of those were moved onto it, `side_med`/`side_p90` how far sideways they
  were moved (share of the floor's short side: 0.05 is about 5 cm on a 1 m floor), `held` frames
  someone the AI Camera missed was kept by their legs, `touches` and `placed` (touches put under
  someone the AI Camera saw, rather than on the touch line), `lone` and `unmatched` (pictures
  with one person on the floor and legs seen, and of those, the ones where no legs lined up with
  them: a moved NoIR), and `tuned`: the settings in use (`offset_ms`, `side`, `pair`, `hold_s`,
  `gain`; see "The AI Camera and the NoIR together" in ROOM.md). With a NoIR map of the pond's
  own, `maps`: per camera, `map` (pond / learning), `how` (walk / people), `pairs`, `instead`
  (used in place of the helper's), `rms_px`. With the referee, `referee`: the people thresholds
  `bright` and `dim`, and how much evidence (`legs`, `phantoms`). No positions.

* `rest` is the seconds in the window spent in each state: `awake`, `resting` (dimmed, slower),
  `night` (dark during `rest.night`) and `projector_off`. Only full-speed frames count towards `fps`,
  `frame_ms`, `slow_frames` and `work_ms`, so resting doesn't look like the Pi struggling.

* `frame_ms` is the time between frames, and `slow_frames` counts frames over 50 ms. `work_ms` splits
  the time into simulation, drawing and sending the frame to the GPU.
* `sys` also has `sys_cpu_pct` (the whole Pi, all cores, camera process included; `cpu_pct` is
  the pond's main process alone), `sd_write_mb` (written to the SD card in the window, everything
  on the Pi) and `wifi_dbm` (Wi-Fi signal; below about -75 is weak).
* `sys.throttled` is the firmware's `get_throttled` bit field. Bits 0/16 = under-voltage now/since
  boot, 1/17 = frequency capped, 2/18 = throttled, 3/19 = soft temperature limit. It's polled
  every second and OR-ed over the window, because the kernel's voltage monitor clears the "since
  boot" bits every few seconds. `koi-pond stats` decodes it. The kernel's own "Undervoltage
  detected!" lines are in the report's `system.txt`.
* `camera.points` is how many detections the scene reacted to in the window.
* `input`: `keys`, `key_effects` (splashes made), `keys_dropped` (over `effects_per_second`), `mashes`,
  `clicks`, `right_clicks`, `middle_clicks`, `clicks_dropped`, `scrolls`, `mouse_px` (distance the
  pointer moved), `admin_opens`. Also `adults_max`, `kids_max`, `mode`, and `weather` (true when the
  badge has current weather).
* `gauges` (average and maximum over the window) and `counters` (how many in the window) depend on the scene:

| scene | gauges | counters |
|---|---|---|
| koi | feeding, fear, ripples, big_koi, pellets | ripples, splashes, footsteps, gulps, food, eaten, swirls, rain, big_koi |
| bubbles | bubbles | popped, expired, spawned, streams, splits, blown, gusts, fountains |
| race | cars_moving, cars_blocked, cones | laps, overtakes, spins, dodges, stops_for_people, boosts, cones, mashes |
| trains | trains, waiting | trains, horns, signal_waits, crossing_closures, called, mashes |
| bowling | standing | rolls, strikes, spares, gutters, games, kicks, grabs, racks, steers |

## Detections (`detections-*`)

```json
{"type": "detections", "kind": "ai",
 "det": [{"c": 0, "s": 0.53, "cam": [322, 241], "r": 48, "sz": 0.41, "pond": [481, 268], "use": true},
         {"c": 0, "s": 0.31, "cam": [101, 400], "r": 40, "sz": 0.18, "pond": [130, 470], "use": false}]}
```

`sz` is how big the box looks on the floor: the square root of its area, mapped through the
calibration, as a fraction of the picture height. Grown-ups' heads and shoulders are nearer the
ceiling camera, so they come out bigger. It's what tells kids from grown-ups, and `koi-pond stats`
looks for the two groups in it.

`c` is the COCO class id (0 = person, 16 = cat, 17 = dog, -1 = motion blob), `s` is the score,
`cam` is the box centre in camera pixels (640×480), `r` is the box size, and `pond` is the position
on the canvas (960×540). `use` says whether the koi reacted to it. `m`, when there, is how tall
the camera measured them (metres): only when their whole height is in the picture and the camera
looks at an angle (the glare shield uses it). `fx: 1` marks a pet or toy left out because it sat on
something that stays put, such as the picture itself (`camera.ignore_fixtures`).

Detections between `detection_floor` and `camera.threshold` are logged with `use: false`, unless
they kept someone the camera had already seen clearly (`keep: 1`, `use: true`; see
`camera.keep_threshold`). That's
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
ev[ev.type == "visitor"].size_med.plot.hist(bins=30)       # kids and grown-ups: two humps?
```
