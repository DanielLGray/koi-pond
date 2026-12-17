# Changelog

## 1.2.0

* **New scenes:** `bubbles`, `race` (race track), `trains` and `bowling` (lane with pin-spot dots,
  plus a game mode or a spots-only mode for real pins). Switch with `koi-pond scene <name>` or
  `next` (instant, remembered after reboot), the keys 1–5 / N, or a timed playlist
  (`scene.playlist`, `scene.rotate_minutes`).
* **Koi flocking:** after `calm_seconds` the boldest koi come to a still person, and over
  `flock_seconds` the whole pond joins them. They swim straight over, then mill around in a loose crowd.
* The camera now also passes on the detection class, so scenes can tell people from balls. "sports
  ball" was added to the default classes.
* Metrics record the scene, its gauges and its counters. `koi-pond stats` shows time and visitors
  per scene.
* `koi-pond demo <scene>` and `koi-pond preview <scene>`.
* `tools/screenshots.py` re-renders every README image.

## 1.1.0

* **Look:** darker water and brighter koi by default. Both are adjustable with
  `pond.background_brightness` and `pond.fish_brightness`. Shadows now follow the local water
  colour, so they no longer glow near the dark edges.
* **Data logs:** events, metrics, detections and visitors are logged as JSONL in
  `/var/lib/koi-pond/logs`, with daily gzip rotation and size and age limits. There's also crash
  detection, Pi health (temperature, under-voltage, throttling, memory), opt-in camera snapshots
  and `SIGUSR1` snapshots. See `docs/DATA.md`.
* **New commands:** `koi-pond stats`, `koi-pond report`, `koi-pond snapshot`, and
  `koi-pond logs -p warning`.
* **Fixes:**
  * Simulated and real time were mixed in demo and test runs.
  * The camera wasn't released when it failed to start, so every retry failed.
  * `calibrate` and `test-camera` crashed without an AI Camera; they now fall back to the plain camera.
  * Fish heading and tail phase grew without bound.
  * Bad config values crashed the app; they're now type-checked and range-checked with a warning.
  * `koi-pond update` ignored the installed branch.
  * `koi-pond logs` showed nothing for users without journal access.
  * The projector being off at boot spammed the logs; it's now noted at most every 10 minutes.
* `test-camera` now shows near-miss and other-class detections, marking the ones that are used.
* Journal lines carry syslog priorities, so `journalctl -p warning` works. `faulthandler` is on.

## 1.0.0

* First release.
