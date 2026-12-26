# Troubleshooting with an AI agent

Use the diagnostics JSON when you want help with performance, alignment or the GPU workflow. It is a local summary. Creating it does not start a picture study, open a camera, train a model or send data anywhere.

## Get the summary

On the Pi, open [adult controls](ROOM.md) and select **Privacy and support → Download diagnostics JSON**. This covers seven calendar days. Or run the following from the Pi shell to select a period between 1 and 30 days including today.

```sh
koi-pond diagnostics --days 7 > koi-diagnostics.json
```

For the GTX 1070 Ti workflow, run the following from the **Linux PC** after updating the checkout. Replace the last directory component with the name used by your existing GPU job.

```sh
cd ~/koi-pond
python3 -m koipond.diagnostics ~/koi-pond-data/koipond --days 7 > koi-diagnostics.json
```

The Linux version adds a local GPU 0 sample and recent job outcomes to the Pi data already copied there. It does not initiate a transfer. A failed pull can leave the PC with an older view of the Pi. Use the Pi command for fresh readings. Both commands work with existing metrics. New GPU stage records require the updated timer scripts to have run.

Review the JSON before sharing. Only attach **koi-diagnostics.json**. The older `koi-pond report`, `stats`, `nightly.log`, training results, review folders and raw logs may include personal details even if images are excluded. Existing logging and retention settings are unchanged.

## Ask for a diagnosis

> My Pi 4 runs the projector and IMX500 camera. A separate Linux GTX 1070 Ti runs training. No NoIR camera is installed. Use the attached diagnostics to rank likely causes. Cite the measurements, distinguish missing evidence from failures, and suggest one reversible test per cause. Say what should improve after each test. Avoid requesting personal information or raw captures.

Include the symptom in words, such as “touches land to the left” or “training never starts.” For comparisons, collect summaries over separate periods with the same settings. Overlapping windows include some of the same measurements.

## Read the measurements

| Signal | Interpretation |
|---|---|
| Render FPS, target, update, draw and present | Full-speed windows only. Low FPS with high draw cost suggests rendering pressure. A long present can also mean normal refresh synchronization. The 85% flag is a troubleshooting threshold. |
| Frame p95 | The app measures the 95th percentile frame time inside each window. The export summarizes those window values. It does not compute one percentile across every frame. |
| Requested and observed camera FPS, inference rate, dropped estimate, errors, stalls | A low inference rate with normal capture can indicate a detector bottleneck. Estimated missing frames use sensor timestamp gaps and configured FPS. `camera_stalls_by_day` shows whether stalls happen every day or in one bad stretch. `camera_network_stopped` counts stalls where pictures kept arriving but the AI Camera's network gave no results. `camera_exits_by_code` says how camera processes ended (-15 stopped, -9 killed, 1 an error, "not stopped" stuck in the camera driver until a reboot), and `camera_process_lived_s` how long they ran. |
| Pi power, temperature, available memory and CPU | Check power and cooling before changing model settings. A firmware history flag can persist from an earlier event. |
| Mapping loaded, dot count, RMS error and contrast | The calibration section reads the saved file. A good fit at setup cannot prove the camera has stayed aligned. Test the center and corners after a bump. A manual shift invalidates the old RMS. |
| Five-point alignment and setup | `alignment_max_px` reports the largest measured error in each check. `alignment_check_failed` includes incomplete checks and errors above 12 pixels. `setup_failed` excludes voluntary skips. Clear the floor and run `koi-pond verify` before changing a map. |
| Touch placement | `touch_error_px` summarizes the largest measured offset in each reporting window of the floor test. Repeat the test in several places to separate a misplaced step from a mapping problem. |
| The two cameras together | `fusion` sums the windows' `pairs`, `corrected`, `held`, `touches` and `placed` (see DATA.md). `fusion_gap_pct` and `fusion_gap_p90_pct` (measurements) are how far apart the AI Camera and the low floor camera put the same people, in percent of the floor's short side: a few percent is normal. `fusion_disagree` counts windows over 8%, and three or more suggest calibrating both again. `fusion_settings` are the settings the two cameras were using last (learned with `sensors.tune`): `offset_ms` (how far the low camera's frames are from the AI Camera's in time; 150 ms or more suggests checking the clocks), `side` (match width), `pair` (leg spacing), both as shares of the floor's short side, and `hold_s`. `fusion_tuned` events count how often they changed. `camera_thresholds` are the AI Camera's thresholds for people in bright and dim light as the NoIR refereed them, and `low_camera_maps` counts the low cameras' own maps (`pond`, `learning`, `from_walk`, `from_people`; never which camera). `low_camera_relearn`, `fusion_drift`, `low_camera_mapped`, `camera_tuned` and `walk` events count what the pond did by itself. |
| Looking after itself | Events: `lens_smudged` / `lens_blocked` (a camera's lens looked smudged or covered), `floor_camera_quiet`, `floor_camera_dark` (the infrared light), `floor_camera_power`, `floor_camera_clock`, `checkup_ok` / `checkup_problems` (nightly checkups), `learned_rollback` (the safety net put an earlier day's learned settings back), `camera_mistake` (the floor camera caught the AI Camera out), `game_level` and `favorite`; `speaker_playing`, `speaker_not_connected` and `speaker_unavailable` (the Bluetooth speaker); `microphone_not_listening` windows, and `heard`: how many claps, shouts and moments of singing the microphone heard (nothing else about them). Never which camera, or what it saw or heard. |
| Sensor latency and drift | Each reporting window uses up to 512 nonnegative delays per sensor. The `*_to_present_ms` and `*_to_present_p95_ms` fields measure median and 95th percentile delay through software presentation. Measuring light on the floor requires a separate physical test. Check clock sync. Empty heartbeats carry health information only. Missing optional devices are expected. |
| Linux outcomes and durations | Transfer, analysis, training and full cycle are distinct. A successful cycle can mean no training was due. Waiting for the dataset means fewer than 200 lit pictures. Waiting for a batch means fewer than 50 new ones. Waiting for labels means at least one split lacks confident people. A busy transfer lock stops the cycle before analysis. The next scheduled check retries. |
| Training progress on Linux | `training_status` reads the latest `gpu-progress.json` if updated within 24 hours. It can include the stage, counts of new and eligible pictures, epoch, ETA, batch, peak PyTorch memory, free disk space and validation scores. Check the compared frame count. A waiting stage can retain the previous peak and comparison. |
| GPU memory, temperature and utilization | A single live reading from nvidia-smi. Take it while a job runs to check pressure. Idle readings cannot rule out an earlier out-of-memory failure. |

`flagged_windows` counts affected sampling windows, **not individual incidents**. Microphone clipping and logging errors come from cumulative counters, so a single incident can flag later windows in the same session. Events count matching records. Missing readings mean unavailable evidence. The reporter version identifies the code generating the summary.

The Linux timer keeps the last 2,048 stage entries in `gpu-health.log` after each completed cycle. This is a rolling history independent of `--days`, which filters Pi log files. Each entry has a fixed stage, outcome and whole elapsed seconds. Durations are summarized for successful stages. No shell output is copied into that log.

## Privacy boundary

The exporter constructs a new JSON object from approved numerical measurements and fixed categories. It excludes pictures, recordings, transcripts, coordinates, body measurements, visitor counts and paths, scene history, keystrokes, configuration text, room names, network addresses, machine identifiers, session IDs, exact timestamps, raw errors and filenames. It skips detection and snapshot files. The source event logs can contain private records and are processed locally.

Aggregate diagnostics still reveal equipment capabilities, approximate operating volume, which sensors reported, and whether data collection or training is waiting. This is data minimization, not a formal anonymity guarantee. Share only what you are comfortable disclosing.
