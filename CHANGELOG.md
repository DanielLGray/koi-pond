# Changelog

## 2.1.0: wood floors

* **`floor.surface`**: `hardwood` (the new default), `dark`, `light` or `white`. It's a preset for
  what you project onto. For hardwood:
  * a black surround so the floor shows through
  * light rims on koi, race cars, train cars and bowling balls
  * lines twice as thick, and ripples bolder and scaled to the resolution
  * bigger, brighter koi and pale-green lily pads
  * a lit road and track bed, with grass and ground left dark
  * bubbles with thicker rims
  * bowling as markings only (`bowling.lane = "lines"`), since your floor is the lane
  * bigger scene text
  Shadows are skipped where they can't show.
* **`koi-pond scene test`**: a floor test pattern with grey steps, colour swatches, line widths,
  focus targets and corner brackets, plus a ring that follows each tracked person.
* **Calibration on dark floors:**
  * bigger dots, with one retry at a larger size
  * a measured contrast (projector white vs the unlit floor) with a verdict on screen, saved in
    calibration.json and checked by `koi-pond stats`
* `tools/floor_sim.py` previews any frame on hardwood, light wood or white, in a dark, dim or lit room.
* Fixed: the installer stopped part-way (before setting up the service) if no HDMI display was
  connected while it ran.
* The new settings `display.outline`, `display.line_scale`, `display.backdrop` and `bowling.lane` can
  each be set by hand.

## 2.0.0: Raspberry Pi 4

* **Built for the Pi 4 (4 GB).** A hardware profile is picked automatically from
  `/proc/device-tree/model`.
  * **Pi 4 / 400 / CM4:** 1280×720 canvas, up to 60 fps, antialiased edges, camera at 30 fps in its
    own process.
  * **Pi 3A+:** keeps the 960×540 / 30 fps settings.
  * Override it with `display.profile`, any single setting, or `KOI_PROFILE`.
* **Camera in its own process.** The camera gets a spare core, free of the render loop's GIL. If it
  crashes, it's restarted with backoff while the scene keeps running. Messages travel over a one-way
  pipe with lock-free flags, so a crashing camera can never leave a lock that freezes the app.
* **Adaptive frame rate.** It steps 60 → 30 → 20 → 15 when the Pi can't keep up, and tries the faster
  rate again later, waiting longer after each failed attempt. Each step divides 60 Hz evenly, so
  motion stays smooth. Changes are logged and shown in `koi-pond stats`.
* **Finds the right DRM card and port.** A Pi 4 has a render-only card plus the display card, and
  two micro-HDMI ports. The app picks the card with the connected port, sets
  `SDL_KMSDRM_DEVICE_INDEX`, and logs which port it used.
* **Installer:** warns about under-voltage and an idle temperature over 70 °C, shows the connected
  port, and adds `KOI_HDMI_PORT`. `koi-pond doctor` shows the profile, RAM, power and heat, and
  both HDMI ports.
* **Stats:** suggestions about frame-rate drops and camera-process restarts.
* Antialiased drawing uses float points directly, which made it 3× cheaper.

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
