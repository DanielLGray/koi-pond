# Changelog

## 2.18.1: fixes

* **A low rumble was taken for singing** - a truck going by, footsteps, a washing machine, the lava
  scene's own background - at around 1000 Hz, or even a note below zero. That kept the pond from
  resting (a voice wakes it), set off the scenes' singing reactions, and in the piano scene
  **crashed the pond** (it restarted a few seconds later). A note now has to be a real one: the
  sound repeating, from 90 to 1000 Hz. The piano ignores a note that isn't one, whatever happens.
* The microphone's thread keeps listening after an odd moment instead of stopping until a restart
  (one way was a race while timing the Bluetooth speaker).
* Finding devices: one USB serial device that errors when read (busy, or something else entirely)
  stopped every other device being found - the microphone, the USB speaker, the light sensor. Now
  it's passed over. What an adapter was last time is checked again, so a radar and a lidar swapped
  between adapters are still found. `enabled = "auto"` with a port of its own is used when that
  port is there.
* Something plugged in while people played: the pond no longer reads a file every frame while it
  waits for a quiet moment.
* The Bluetooth speaker's thread no longer trips over the stream being closed at shutdown.

## 2.18.0: plug it in and it works

* **Optional devices are found by themselves** (detect.py, `[devices] auto`): the radar and the
  floor lidar (each USB serial adapter listened to at each one's speed, so both can be plugged in
  at once), a light sensor on I2C, a USB microphone, and a USB speaker for the wired sound
  (`[audio] output = "auto"`). Their `enabled` is now "auto" by default: used when plugged in;
  true / false still say so whatever is plugged in.
* **Plugged in or out while it runs**: checked every 30 seconds; the pond restarts at the next quiet
  moment to use it (at most every 10 minutes).
* The floor camera's port is always listened on (`[sensors] enabled` is true by default).
* `koi-pond devices` shows what was found; `koi-pond microphone auto`.
* `koi-pond update` switches an existing config's untouched device lines to "auto" once (old copy:
  config.toml.before-2.18); lines set by hand are kept.
* A microphone's or webcam's headphone socket (a Yeti, a Brio...) is never taken for the speaker.

## 2.17.0: sound where you want it, and a microphone

* **Where each kind of sound plays**: background, voice and touch sounds each on the wired speaker,
  the Bluetooth one or both - the phone page's Sound buttons, `koi-pond speaker mode`, or `[audio]`
  background / voice / touch. With "both" the wired voice waits for the Bluetooth one.
* **A USB microphone** (hearing.py, `koi-pond microphone on|off|test`): read with arecord, no extra
  Python packages. It hears claps, stomps and shouts (like mashing the keys: rain, fountains, every
  mole up) and singing with its note (coloured ripples on the koi pond, bubbles blown in, fireflies
  lit, shooting stars, the piano's key of the note you sang), and a voice or clap wakes a resting
  pond. A steady hum is a machine and ignored; the pond's own sounds aren't heard. Nothing is
  recorded and it doesn't listen for words: only loudness, claps, shouts and a note's pitch, counted
  in the logs. Unplugged, it looks again every 30 s; the checkup notices.
* **The Bluetooth speaker timed by ear**: `koi-pond speaker test` beeps on each speaker and the
  microphone hears how much later the Bluetooth one plays (kept in speaker.json, used by "both").
* The old sounddevice microphone code is gone (the sound module no longer opens a microphone).
* The installer adds alsa-utils (aplay, arecord).

## 2.16.0: a Bluetooth speaker

* **`koi-pond speaker pair NAME`** (speaker.py): a Bluetooth speaker such as a Google Home for what
  can come a moment late: each scene's background sound and the voice. Splashes, stomps and piano
  notes stay on the wired speaker. Through BlueALSA (installed the first time, set to play to
  speakers only), fed by the pond's own mix with a small pipe, while the pond is awake or has
  something to say; everything falls back to the wired speaker while it isn't connected, and it's
  retried every 30 s (5 minutes after ten tries). `koi-pond speaker test`, `koi-pond speaker off`,
  `[audio] speaker_volume`; its state is on the phone page and in the metrics.
* The pond's user is in the `bluetooth` group (to reconnect the speaker).

## 2.15.0: it looks after itself

* **The floor camera** (care.py): its helper sends its own Pi's health every 3 s (temperature, power
  and heat flags, clock sync, frame rate, and a lens sample every 30 s with the strip clear). The pond
  tells a phone when it goes quiet for 10 minutes while the pond is awake or resting, when its
  picture is too dark to see feet for 5 minutes (the infrared light; also against its own usual
  dark-room picture), when its Pi is short of power or too hot, and when its clock is wrong.
* **Clocks put right**: the SSH relay corrects a floor camera's clock that's over 0.15 s out, line by
  line (a Pi with no clock battery could otherwise lose every touch until it reaches the internet).
* **Smudged or covered lenses** (care.LensWatch): both cameras' lens samples with nobody in the
  picture, against each camera's own usual picture in the same conditions over two weeks.
* **A nightly checkup** (checkup.py): the day's numbers (camera and picture speed, the floor camera,
  the two cameras agreeing, dot checks, heat and power, restarts), what's wrong whatever the usual and
  what's worse than the last week; a dot check is asked for first if none ran for six hours. From
  07:00, a note to the phone: quietly when all is well (`[care] morning`). `koi-pond checkup`,
  `checkup now`, `checkup relearn`; the phone page shows it.
* **A safety net for what it learns** (safety.py): every night the learned settings are kept, and if
  they changed and the two cameras did clearly worse, they go back to the last good day's (once).
  The phone page and `koi-pond checkup` show what it learned this week.
* **What the kids enjoy** (play.py): the most played scenes, from how much children play in each;
  after a long rest the pond wakes up to the favourite (`[play] favorites`), and a rotating playlist
  picks favourites more often.
* **Games at their level**: Stomp the moles, Find it! and Color pop get a step easier under 45% hits,
  a step harder over 80% (`[play] adapt`).
* **Its mistakes, for training**: the floor camera's evidence of the AI Camera's misses and phantoms
  is counted, and in a study with pictures kept with a picture now and then; `train.py` uses those
  the big detector agrees with as hard examples, and leaves out the rest.
* **Overnight updates** (`[update] overnight`, off by default): a timer at 03:30 updates when there's
  something new and nobody's playing, compares a minute of the camera's numbers before and after, and
  goes back if anything got worse.
* `floor_service.py noir` works without a map file (the pond learns it).
* Diagnostics: the new events, and suggestions for lenses, the floor camera and the safety net.

## 2.14.0: it sets itself up

* **`koi-pond walk`** (or "Set up the cameras" on the phone page): nine stars on the floor, a voice
  saying where next, about two minutes for a grown-up. The stars are exact spots, so the NoIR gets
  its map from them, the two cameras' tuner gets a lot of one person moving alone (and adjusts at
  the end), the pond learns how big a grown-up looks, and the report says how far off the AI
  Camera was at each star, any it couldn't see, where the NoIR saw legs, and what to change
  (which way to turn a camera, or to recalibrate). `koi-pond walk last` prints it again.
* **The NoIR maps itself** (noirmap.py). The helper sends where it sees each leg in its own
  picture (and the row where the foot meets the floor), with or without a map of its own; the pond
  learns the NoIR's map from those and the AI Camera's lone people, or the walk's stars, reusing
  the floor lidar's learning (RANSAC, keystone-aware, checked as it goes). `--setup` is optional.
* **The NoIR referees the AI Camera's threshold for people** (referee.py): legs with nobody counted
  on them push it down, people in its view without legs (moving, or a coat standing there unseen)
  push it up; one 0.02 step a minute towards the best (F1), 0.30 to 0.60, for bright and dim light
  separately. Pets and toys keep the config's. The camera takes it over a shared number, and sends
  everyone it saw with their scores.
* **Splashes timed to running feet**: the tracker's straight-line prediction gets a gain the tuner
  learns from where the NoIR then sees legs - about 1 for steady walking, down to 0.3 for toddlers
  who zig-zag.
* **It fixes itself when something moves** (fusion.Drift): when the two cameras keep disagreeing, or
  the NoIR's legs stop lining up with anyone, the AI Camera's alignment check runs when the floor is
  clear; if that's fine, the NoIR's map is learned again, used in place of the helper's.
* Diagnostics: `camera_thresholds`, `low_camera_maps`, the prediction `gain`, and the new events.
* `koi-pond fusion relearn` also forgets the tuned thresholds and the NoIR's own map.

## 2.13.0: the two cameras tune themselves

* **Self-tuning.** With `[sensors] tune = true` (the default) the AI Camera and NoIR learn four
  settings for the room while children play (koipond/fusion.py's Tuner), each from what the two
  cameras see, moved part of the way once a minute on enough evidence, inside fixed limits, and
  kept in `fusion.json`:
  * timing: how far the NoIR's frames are from the AI Camera's pictures (its pipeline, or the two
    Pis' clocks). Timings from -240 to +240 ms are tried on children moving on their own, the
    sideways gap to the middle of their legs measured between frames, and the best kept. In a
    simulated room it lands within 5 ms of the truth, from 80 ms early to 200 ms late;
  * match width: 3.5 times the AI Camera's usual (median) sideways gap, and never widened when the
    gaps look like noise rather than legs;
  * leg spacing: from how far apart one child's legs look;
  * hold time: from how long the AI Camera takes to find someone again, and longer when holds run
    out with the legs still seen.
* Metrics `fusion.tuned`, the `fusion_tuned` event, and `koi-pond diagnostics` (`fusion_settings`,
  `fusion_gap_pct`, and a clock check when the timing is 150 ms or more) show the settings in use.
* `koi-pond fusion relearn` forgets them (after moving the NoIR).
* The low camera's frames are kept for a second (was half), so other timings can be tried.

## 2.12.0: the AI Camera and the NoIR together

* **Two cameras, one floor.** The low NoIR (or a low Brio) sees exactly which way each leg is from
  it, and when a foot lands, but not how far away. The AI Camera sees everyone and how far, but puts
  feet a hand's width off sideways. With `[sensors] fuse = true` (the default) the pond uses both
  (koipond/fusion.py):
  * people the AI Camera sees near the NoIR's legs are moved sideways onto them, keeping the AI
    Camera's distance (in a simulated room the median error went from 20 to 7 px);
  * touches land under the person who made them, not out on the touch line (median 159 to 6 px);
  * someone the AI Camera loses in the dark stays while the NoIR still sees their legs, up to 6 s
    from the AI Camera's last sighting;
  * metrics (`fusion`) and `koi-pond diagnostics` (`fusion_gap`, `fusion_disagree`) show how far
    apart the two cameras put the same people, and suggest calibrating both when they disagree.
* The floor helper sends each leg on its strip and each touch as a line of sight (two floor
  points), working out which way its camera faces, so it can be mounted either way up. Older
  helpers still work: their touches stay on the touch line.
* docs/ROOM.md: how the two work together, a further-out touch line, an 850 nm infrared-pass
  filter so the NoIR ignores the moving picture, and mounting it low but out of a toddler's reach.

## 2.11.11: the NoIR, ready for the 3A+

* **Touches stopped for good after the room's light changed.** The Brio/NoIR helper paused touches
  when the light moved more than 35 grey levels from what it saw at start, and waited for that light
  to come back: a helper started in daylight gave no touches all evening, the time the NoIR and
  its infrared light are for. When the new light holds for 2-3 seconds, it now learns the floor
  again in it (a pose-only Brio just takes the new light as normal).
* docs/ROOM.md: fetching the two helpers onto the 3A+, the lighter Picamera2 install, and which
  camera cable fits it.

## 2.11.10: fixes from a fourth review

* **How camera processes end.** `koi-pond diagnostics` counts how they ended
  (`camera_exits_by_code`: stopped, killed, crashed, or "not stopped" - stuck in the camera
  driver, which only a restart of the Pi clears) and how long they ran
  (`camera_process_lived_s`). A camera process that won't stop now says so in the log.
* **The voice's phrase cache** was only trimmed when the pond started, so one left on for weeks
  kept every "That's B. Find the letter Q!" it ever made. It's trimmed as it goes now.
* **`koi-pond stats` stopped on a damaged timestamp** (a number too big for the clock, from a
  bad spot on the card) instead of leaving that one record's time out.

## 2.11.9: camera stalls explained, and fixes from a third review

* **Camera stalls say what stopped.** A stall now records whether pictures kept coming without
  results (the AI Camera's network stopped) or nothing came at all (`frames_without_results`).
  `koi-pond diagnostics` counts stalls per day (`camera_stalls_by_day`: every day, or one bad
  night?) and the network-only ones (`camera_network_stopped`), and suggests updating the Pi
  when it's the network. Those frames also count in the metrics' camera fps (which read 0
  before), so camera fps above 0 with `inference_hz` at 0 says the same thing.
* **A full card or a power cut while compressing yesterday's logs** left a cut-off part in the
  day's `.gz`; compressed again on the next start, the day read twice over or stopped at the
  break (hiding it from stats, diagnostics and the GPU analysis). The `.gz` is now built whole
  beside the old one and swapped in.
* **`koi-pond profile undo`** could restore a room saved by hand with a name starting
  "before-" instead of the last automatic backup.
* **Tests that changed the clock for every thread.** A few tests replaced `time.sleep` and
  `time.monotonic` for the whole program, so a background thread left by an earlier test could
  move their fake clock (the GPU-sharing test failed now and then). They now change only the
  module under test's clock.

## 2.11.8: more fixes from a review

* **A sure phantom right after the picture is learned.** The picture's usual label score was
  averaged from zero, so for its first minute it read about half what it really was, and a
  confident "cat" on it still got through. It's now a plain average from the start.
* **`koi-pond test-camera` says USED the way the pond does.** It went by the threshold alone; it
  now runs every frame through the pond's own choosing and marks KEPT (someone already seen, at a
  lower score) and PICT (a pet or toy on the picture itself, ignored).
* **Squaring up the picture with the arrow keys:** tapping an arrow quickly (a corner moves a little
  each press) could look like a toddler mashing and undo everything. Now only other keys, or a
  handful held down at once, undo it.
* **Calibration backups no longer pile up.** Every realignment, knocked camera and keystone change
  kept a copy of the old calibration in `profiles/`, for ever; now the latest 30.
* **The learning game's voice files are trimmed** at each start (the trimming was never called):
  "That's B. Find the letter Q!" alone has hundreds of versions.
* **The lidar's serial port is closed** when it fails during the handshake (unplugged), instead of
  leaking one every 5 s.
* The picture and keep filters ignore impossible numbers instead of failing on them.
* A test of the phone page failed 1 time in 64 (when the secret ended in "x").

## 2.11.7: fixes from a review

* **The learning game's "not that one" shake flashed red.** A wrong answer shook the target side to
  side about 5 times a second; on a saturated red target, its edge crossing back and forth counts
  as a red flash (photosensitive seizures). It now shakes twice a second.
* **The flash check counted a red flash that wasn't there.** A patch whose colour hardly changed,
  but whose share of red wavered around the "saturated" line, looked like a flash (the lava scene
  failed now and then). A red change now has to be big itself, with either end saturated, as the
  rule says. The test runs every scene with fixed visitors, so a failure happens every time.
* **One person, two boxes, two visitors.** The detector often puts two overlapping boxes round one
  person. Since 2.11.6 the weaker one could keep "someone" too, right beside them, and become a
  second visitor. Now a weak box only keeps someone when nothing else already counts there.
* **The picture is remembered through the alignment check.** Its black screen lasts about 15 s, and
  2.11.5 forgot what stays put after about 14: for a moment after each check, the picture could be
  a cat again. Now something learned is only forgotten after about 25 s away, and its usual label
  doesn't wear down while it's out of sight.
* **A new picture is learned even in a cluttered room.** With more places the detector keeps
  labelling than it remembers, a new one (the picture after a scene change) was dropped every frame
  and never learned. They're now ranked by how much of their life they've been there.
* **The phone page can't be flooded.** At most 16 requests at once, connections that send nothing
  are closed after 10 s, and the slow-down for wrong links only counts the last minute (a browser
  asking for a favicon no longer slows things down for ever).
* **Calibration says which dots it used.** The result screen showed dots it left out as green, and
  "12/12 dots" when some were left out; now they're red and it says "9 of 12 dots used". The
  calibration (and `koi-pond diagnostics`) keeps `dots_used`. The outline of the camera's view is
  kept on screen even when an edge of the view is near the horizon.

## 2.11.6: one person sitting still is one visitor

* **Someone sitting still kept "arriving".** Seen from above, the stock detector is rarely sure of
  people: someone sitting at the edge of the picture scored 0.2 to 0.38 for minutes and crossed
  the 0.4 threshold every couple of minutes. Each crossing made a new visitor for under a second,
  with a study picture of "someone arriving" each time. Now a detection still needs
  `camera.threshold` to start someone, but a weaker one (`camera.keep_threshold`, 0.25) of the
  same kind, close to where they were a moment ago, keeps them. In a replay of that sitting
  person's scores, ten minutes went from about 30 visitors to 1 or 2.
* A weak score never starts anyone, never keeps someone's place on something that stays put (a
  bag that reads as a bit of a person), and after 5 minutes without a clear sighting they must be
  seen clearly again. Detections that kept someone are logged with `keep: 1`. Set
  `keep_threshold` to the threshold to turn it off.

## 2.11.5: the picture isn't a cat

* **Phantom pets in the middle of the picture.** Looking down, the stock detector calls the bright
  projected picture a TV in nearly every frame, with one box round the whole picture, and now and
  then calls that box a cat. Each time, the pond had a cat-sized visitor in the middle of the
  floor: the glare shield blacked out a hole there, the study took a "someone arrived" picture of
  an empty room, and the alignment check gave up. The camera now learns what stays put (a box seen
  in the same place for most of the last half minute, mostly called something that isn't a
  visitor) and doesn't count a pet or toy on top of it unless it's much surer. People always
  count: an adult close to the camera fills its view much like the picture does, and the glare
  shield needs them. Logged detections it left out carry `"fx": 1`; each thing learned is logged
  once. `camera.ignore_fixtures = false` turns it off.

## 2.11.4

* `calibration-view.png` is saved when calibration stops early too ("Only saw N of 12 dots"),
  which is when it's most needed.

## 2.11.3: calibrating a camera that can't see the whole picture

* **"The camera's view folds over" when part of the picture is out of view.** A dot the camera
  couldn't see still got "found": its light on a wall, or a bright patch at the edge of the camera's
  view. Those false dots bent the whole mapping until it failed the sanity check. Now a dot touching
  the edge of the camera's picture doesn't count, a dot is its own bright blob (not the middle of
  it and its reflection), and calibration keeps the largest set of dots that agree on one floor,
  leaving out the rest. The log (and the message, if it still fails) says which side of the
  picture the camera can't see.
* Every calibration saves `calibration-view.png`: what the camera saw, each dot marked.
* The lens correction is only kept when it still makes a sensible floor.
* **Focus takes as long as you need**: up to 3 minutes, ended with Enter or a click, with a steadier
  score and a bar.

## 2.11.2

* Changing the play mode leaves the glare shield in place. Unknown heights get wider coverage.
* The updater restores the previous commit and service file and verifies startup after rollback.
* Reports strip private plug and alert settings from alternate TOML formats and older logs.
* Keystone changes follow floor inputs, lidar and mapped radar through previews and restarts.
* GPU comparisons respect the training batch and can resume from saved weights after a failure.

## 2.11.1

* Left click changes the scene again in every scene. Clicking through the scenes used to stop at
  Bubble wrap: the toddler scenes (and "Find it!") kept left click for playing, so once there, only
  the timer or holding the wheel moved on. Now, with `clicks next` (the default), left click moves
  on everywhere but the floor test, and right click plays. `koi-pond clicks play` still keeps left
  click for playing everywhere.

## 2.11.0: what the best systems do

* **Eye safety: the glare shield.** The bit of picture that would shine in someone's eyes is
  blacked out. The light that lands on a head would otherwise have lit the floor where that head's
  shadow falls, so the pond blacks out a short streak there for each person: from below the eyes to
  above the head, wider when they run. On the floor it's mostly inside their own shadow. It works
  out where the projector is from the calibration (`glare.projector_out_m` for a projector on an
  arm, or `projector_at`). The camera now measures how tall people are when it can see their whole
  height. The floor test shows the patches as red rings, to check them against your shadow.
* **Flash safety.** `tools/flashcheck.py` runs every scene with pretend visitors and key mashing,
  and counts flashes the way the web's accessibility rule (WCAG 2.3.1) does, red flashes
  included: no part of the floor may flash more than three times a second. All scenes pass, and a
  test keeps it that way.
* **Keeping up with runners.** The camera's picture is about a tenth of a second old by the time
  the projector shows it. Its age is now measured on every picture (the camera's own timestamps),
  the alignment check's dots time the projector, and people are drawn where they'll be when the
  light lands (`[predict]`). People standing still aren't moved.
* **Squaring up the picture (keystone).** A trapezoid from an angled projector can be squared up
  from the grown-up menu (K: 1-4 picks a corner, arrows move it) or the phone page. The camera's
  mapping moves with it: nothing to calibrate again. `koi-pond keystone reset` undoes it.
* **Lens correction.** Calibration also fits the lens's slight barrel bend when the dots show
  one, so the corners of the floor are as accurate as the middle.
* **Floor lidar.** RPLIDAR A1/A2/C1 and LDROBOT LD06/LD19 at ankle height (`[lidar]`): it learns
  the room, finds legs, and learns where the picture is from the camera while one person walks
  about. People are put exactly on their legs, the piano plays each foot, and the floor test shows
  the legs.
* **Calm mode.** Slower, dimmer, quieter, only the gentle scenes: `koi-pond calm on|off|auto`, the
  grown-up menu's C, the phone page, or every day at `calm.hours` (winding down before bed).
* **"Find it!" (`learn`).** A learning game with a voice (espeak-ng): colours, shapes, letters and
  numbers. It only talks when someone's there, and nothing is ever wrong.
* **The phone page.** `koi-pond phone on` prints a private link (and a QR code) for controls on a
  phone on your Wi-Fi: scenes, calm, kids/grown-ups, quiet, night hours, alignment, keystone.
* **Alerts.** Notes to your phone through the ntfy app (`koi-pond alerts`) when the camera stops,
  alignment keeps failing, the pond keeps restarting, power or heat is a problem, or an update was
  rolled back. At most every 6 hours each; the topic never goes into logs or reports.
* **Updates roll back.** `koi-pond update` waits for the new version to start properly and goes
  back to the one before if it doesn't.
* `koi-pond stats` shows the projector's lag, how far ahead people are drawn, the glare shield,
  calm mode hours and phone use. `koi-pond devices` shows the lidar. The installer adds espeak-ng
  and qrencode.

## 2.10.0

* Study expiry stops automatic study pictures in both camera modes. Visitor arrivals leave the
  five-minute sample schedule independent. Empty rooms require fewer camera copies.
* Five-point drift checks, orientation-aware AI maps, carpet brightness correction and a backup
  restore shortcut are available in the [room guide](docs/ROOM.md).
* The private dashboard shows live room and training readings. Volume, microphone sensitivity
  and left-click mode can change during play.
* Scene creation happens near the darkest part of a transition. Under load the pond reduces antialiasing before FPS.
* Person tracking keeps separate histories from toys. Optional Brio and NoIR services reconnect
  after a disconnect. Floor test mode measures touch and foot placement errors.
* The Linux auto timer reports GPU peak memory and validation results, reduces training batch
  sizes after CUDA memory failures and checks free space before training.

## 2.9.3: a full read-through

* **The shareable report kept the smart plug's password.** `koi-pond report` bundled config.toml
  as it is, and session logs from before 2.8.2 recorded the whole config. The report's copy of
  the config and its events logs now leave out the plug's password and address. The Pi's own
  files are unchanged.
* **Alignment checks wait for an empty room, not just an empty floor.** Someone using the mouse or
  keyboard in the last minute counts as someone there (a check would have blacked out the floor
  under them). So do hands and feet from the Brio/NoIR helpers and the radar. Checks also don't
  start over the floor test or a teaching lesson, and one under way stops if the pond goes dark.
* **"Checks keep failing" waits for someone to see it.** Checks only run on an empty floor, so the
  message (now "Tab, F1, End", the real key sequence) is shown when someone next comes along, at
  most every 10 minutes.
* While a check holds the camera's exposure, the brightness estimate and a study's timed pictures
  wait, so its black screen doesn't count as a dark floor or a picture of nobody.
* The camera's start-up tries share one 5-minute budget, inside setup's watchdog limit.
* `koi-pond stats` shows alignment checks, camera knocks and the AI Camera's network time, with
  tips when checks keep failing or the pond keeps realigning. `koi-pond diagnostics` counts them,
  notes GPU work giving way to another program, and says when the mapping was adjusted.
* docs/DATA.md lists the newer events (`setup`, `align_check`, `camera_moved`, `plug`, the camera
  log's `kpi`); config.example.toml has `light.bus`.

## 2.9.2: the GPU kit takes its turn

* **Gives way to the GPU's other users** (`tools/gpu/gpushare.py`). Before any GPU step, the
  nightly and `auto` timers check two things. First, Adstrip: nothing starts while
  `adstrip.service` is running or starting, or when its timer fires within 30 minutes. Second,
  the card itself: it's busy at 50% load or more, or under 3 GB free, in 2 of 3 readings (the
  same test Adstrip uses). The nightly run waits up to 2 hours, then leaves the analysis for the
  next night; the copy is kept either way. `auto` tries again a minute later. A wait is logged as
  `gpu_busy` in `gpu-health.log`, not as a failure.
* **The pond's PyTorch processes keep to 60% of the card's memory**, so whatever starts next still
  fits. Analysis halves its batches if it needs more.
* The timer's service runs at the lowest disk priority and Nice 15. The nightly default moves
  from 03:30 to 01:30, done before Adstrip's first run at 3am Pacific (run `install-timer.sh`
  again to move an existing one).
* Settings are `KOI_GPU_*` environment variables (`systemctl --user edit koi-pond-nightly.service`).
  docs/GPU.md: "Sharing the GPU".

## 2.9.1: feet from a camera on the wall, too

* **Feet are found for a camera at any angle.** 2.9.0 assumed a camera on the ceiling looking
  straight down. Beside a wall-mounted projector, its correction would have put people in the
  wrong place. Now the camera's position and tilt come from the calibration and the lens. Every
  standing person points at where straight down shows in the picture, so their feet are the end
  of their box nearest that point. That point is on the floor, so the calibration maps it
  exactly; the middle of the foot is a few centimetres further in. In a simulated room this lands
  within about 10 cm from the ceiling and from a wall at 30-45 degrees. The middle of the box was
  30-50 cm or more out. The camera's height (`camera.height_m`) now only sets the foot size, so a
  wrong value moves feet by a few centimetres, not tens.
* `camera.mount = "wall"` takes the bottom of each box. It's for a projector at a steep angle,
  where the calibration can't tell where the camera is. If the camera's position can't be worked
  out, the log says so and suggests it.
* Detections carry their box size (`koi-pond test-camera` uses the same feet as the pond).
* docs/ROOM.md: projector and camera on a wall (height, keystone, shadows, a second camera).

## 2.9.0: staying lined up, feet not heads, and a faster frame

* **Alignment checks.** When the floor has been empty for 90 seconds, at most every 30 minutes and
  about 2 minutes after start, the picture goes black for about 8 seconds and shows the 12
  calibration dots. If the camera or the projector has moved, the pond refits the mapping from
  them, saves it (the old one is kept in `profiles/`) and hands it to the camera. Someone stepping
  on stops the check at once. After three checks in a row that can't find the dots, the floor asks
  for setup. `koi-pond align` runs one once the floor is clear. Settings are in `[align]`.
* **A knocked camera is followed during play.** Every 5 seconds the camera matches textured patches
  of the room around the picture against how they looked. A turn or slide seen three times running
  updates the mapping straight away (a camera turning on its mount moves every pixel the same way,
  floor included), saves it, and asks for a dot check when the floor is clear.
  `camera.follow_moves`.
* **Feet, not heads.** Seen from the ceiling, a standing person's box leans out from the spot under
  the camera, 20-30 cm for a toddler near the edge. The spot under the camera is now worked out from
  the calibration and the lens, and feet are put back using each class's height against
  `camera.height_m` (default 2.4 m). Piano keys, moles and lava go off under the foot.
  `camera.feet_fix`, `camera.hfov`.
* **The AI Camera's own timing.** The IMX500's per-frame network and DSP times are averaged into
  the camera log once a minute (`kpi`).
* **Faster frames.** A ceiling mount mirrors every frame both ways. That's now one pass straight
  onto the screen instead of a new flipped picture plus a copy: about 40% less time presenting,
  in every scene. The piano draws its keys from cached images instead of eight full-height rounded
  rectangles a frame. Moles that are up reuse their turned sprites. Turned koi sprites are kept in
  the screen's pixel format. Piano and moles take about a quarter less time per frame.

## 2.8.2: a camera that sends no pictures can't freeze setup

* **Setup froze on the focus checkerboard.** The camera started, but every picture buffer was
  refused ("Device or resource busy") and no picture came. Calibration gave up after 10 seconds,
  but closing the camera then waited for ever. A capture that timed out stayed queued in
  Picamera2, and stop() queues up behind it. Timed-out captures are now cleared
  (`cancel_all_and_flush`), and closing the camera has a 10-second limit.
* **The camera is checked for pictures as soon as it starts.** If none come, it's closed and
  opened again, up to three times. Then setup says what's wrong on the floor: another program
  using the camera (by name, when the pond can see it), or the cable.
* **Every setup or calibration failure is shown on the projector** for a few seconds before the
  pond starts, with the reason.
* **A camera stuck inside the pond process** (it won't close): the pond restarts itself, which
  frees the camera, instead of hanging. Setup isn't offered again until asked.
* **Leftover camera processes.** The pond's camera process is now named `koi-camera` (it shows up
  in `ps` and `fuser`). One left over from an earlier pond, still holding the camera, is ended
  before the camera opens. One that ignores SIGTERM is now killed at shutdown.
* `koi-pond setup`, `calibrate`, `preview` and `test-camera` also pause the service while it's
  between restarts. Before, it could start again a few seconds later and fight over the camera.
* `koi-pond setup` and `koi-pond calibrate` report a failure in one line, not a traceback.

## 2.8.1: setup shows that it's working; left click leaves the piano

* **Setup and calibration looked stuck.** The projector went blank while the AI Camera loaded its
  model (minutes, the first time). Now the picture comes on first and shows "Starting the camera"
  with dots going round and the time so far. Calibration shows "Dot 5 of 12" and a progress bar
  between dots, and focus shows the time left. Each step is in `koi-pond logs`.
* **A camera that stops can't hang setup.** Calibration gives up after 10 seconds without a
  picture and says to check the cable. A camera that hasn't started after 5 minutes is let go, the
  pond starts, and setup waits to be asked again (Tab, F1, End or `koi-pond setup`) instead of
  holding up every restart.
* **Left click in the piano played a key instead of moving on.** It now moves to the next scene,
  like everywhere but the floor test and the toddler scenes. Right click, the keyboard and feet
  play the keys.

## 2.8.0: radar, light sensor and smart plug

All optional, each in its own thread (a missing or slow one never holds up the picture), and
explained in docs/ROOM.md. `koi-pond devices [--watch]` shows what each one says.

* **Radar (HLK-LD2450 on a USB serial adapter).** Someone in the room keeps the pond from resting
  and can wake it, even in the dark. Presence is held for a minute after the radar last saw
  someone (it's better with people moving than sitting still). With `radar.floor` (the radar's
  coordinates of the floor test's corners) only people on the floor count, and the floor test
  shows where the radar puts them.
* **Light sensor (BH1750 or TSL2591 on the I2C pins, found by itself).** The room's light in lux,
  logged; with `light.adapt` the picture eases down to 70% in a dark room and up to full in a
  bright one. It replaces the camera's rough photometric guess when on.
* **Shelly smart plug (Gen1, Gen2 and later, local network).** The projector's watts in the
  metrics; `koi-pond plug [status|on|off]`; with `plug.night_off` the projector is switched off
  two minutes after the pond goes dark for the night and back on in the morning, when the night is
  skipped, or when a key wakes it. A switch-off is remembered across restarts, and so is a key
  that woke the pond at night (the projector coming back on restarts the pond).
* The installer adds python3-serial and the dialout and i2c groups; diagnostics count each device
  being unavailable, the room's lux and the projector's watts (no positions).

Review of the improve-pond commits (late scene entry, false players, paint strokes, multi-person
touches, deferred sensor input, GPU retry reporting): they hold up. One fix on top:

* After a flash of light across the touch strip, feet already standing on it counted as new
  touches. They're now remembered through the flash.

## 2.7.1: the AI Camera, a Brio and a NoIR at once

* **The Brio helper could grab the AI Camera's port.** On the pond Pi `/dev/video0` is the Pi's own
  camera port, and `--camera 0` (the default) pointed there. The helper now refuses the Pi's camera
  port, and `--camera brio` finds the Brio by name.
* **The NoIR couldn't be set up on a Pi without a screen.** Setup needed a desktop window. Without
  one it now prints an address: open it on your phone, tap the floor test's corners on the camera's
  picture, Save.
* **The floor test's corners are numbered 1-4**, and setup maps them exactly (they sit a little in
  from the edge; the old setup treated them as the very corners).
* **Two cameras' hands took turns.** Each helper now names itself (`--name`, default brio / noir),
  and the pond adds up everyone's hands and feet from every camera. Health is kept per camera, so
  one going quiet can't hide behind the other; the diagnostics count them without naming them.
* `--line 0` turns off the touch strip for a camera mounted high (hands and feet only).
* docs/ROOM.md says where each camera goes: AI Camera on the ceiling, Brio high at the middle of a
  long side (hands and feet), NoIR low on the other side with an infrared light (touches in the dark).

## 2.7.0: seven toddler scenes

Big targets, nothing to read and nothing to lose (see "For toddlers" in the README):

* `bubblewrap`: the floor is bubble wrap; stomp to pop the cells (snap!). They puff back up, and a
  fresh wave refills a mostly flat sheet.
* `followme`: stand still and bubbles circle round you; move and they pop one after another.
* `colorpop`: pop the bubbles of the colour glowing round the floor's edge; five stars and it's
  confetti, then a new colour. Other colours still pop.
* `fireflies`: blinking fireflies gather round anyone standing still and blink together; running
  scatters them. Crickets.
* `paint`: walking leaves footprints in your own colour, standing makes a puddle; it all fades in
  about a minute. Hold the mouse button to draw.
* `lava`: hop onto stepping stones (they light up); lava cools to rock under your feet with a hiss.
  Stones never sink with someone on them.
* `moles`: moles pop up near you and turn to look; stomp one and it sees stars. They stay up long
  enough for small legs (grown-up mode: quicker).

Also:

* Generated sound effects for them (pop, snap, squeak, chime, sizzle, twinkle, splat, cheer...),
  crickets for the fireflies and a low rumble for the lava. All quiet, none clips.
* Left click plays in these scenes (pop, bonk, paint) rather than changing scene.
* The grown-up menu picks the first ten scenes with 1-9 and 0; N goes through all of them.

## 2.6.1: fixes from a second review

* **`koi-pond scene` and `koi-pond snapshot` could kill the camera on a Pi 4.** They signal the
  pond with `systemctl kill`, which reaches every process in the service, and the camera process
  died of the signal (tracking dropped out until it was restarted). Older bug, since 2.0. The
  signal now goes to the main process only, and the camera process ignores it anyway.
* **The guided setup could still be killed by the watchdog** while the camera started (the
  IMX500 can take minutes to load its model the first time) or while calibration ran. The
  watchdog is now fed from a thread for up to 10 minutes of setup, so a real hang is still caught.
* **GPU training ran while the analysis was waiting out its failures.** After two failed analyses
  the third check skipped the analysis but went straight on to training. Training now waits until
  an analysis of the current pictures has worked.
* **A ball, a toy, the cat, or someone past the edge of the projection played the piano.** Only
  people (kids and grown-ups included) on the keys play it now, and hands and feet off the
  projection don't count.
* **A setup screen nobody answered came back at every restart**, holding the pond up for a
  minute each time. Passed by (or tried and failed), it no longer offers itself; Tab, F1, End or
  `koi-pond setup` still run it.
* **`koi-pond scene` could say "Switched" before the pond had dealt with it.** The pond now
  answers each request ("ok" or "refused"), and the command reports that, or says the pond hasn't
  confirmed yet (starting up, in setup, waiting for the projector).
* **Photometric dimming took a full picture every frame while the AI Camera had no results yet**
  (loading its model). It measures once every 2 s whatever the detector is doing.

## 2.6.0: room setup, sound, new scenes, carpet floors (improve-pond branch)

New on this branch: guided first-run setup (`koi-pond setup`, or Tab, F1, End), calibration
profiles and backups (`koi-pond profile`), camera focus and colour checks, the `space` and
`piano` scenes, generated sound and optional microphone, optional sensors, scene fades with a
15-second lock and left click for the next scene, toy spotlights, diagnostics JSON, adult
controls page, carpet as the default floor, the upside-down ceiling mount as the default
orientation, and the automatic one-minute GPU cycle.

Fixes from the review:

* **First start after installing or updating could never get going.** Guided setup ran on every
  pond without a setup marker, including ponds calibrated before it existed. Without a camera it
  crashed the service; waiting for a key it fed no watchdog, so systemd killed it after two
  minutes; a failed calibration crashed it too. Each restart went straight back into setup. Now
  it runs on a fresh install or when asked, waits a minute for a key, keeps the watchdog fed, and
  starts the pond whatever happens.
* **Tab, F1, End only restarted the pond.** It now really restarts into the setup. A child
  mashing the keyboard can no longer set it off (the three keys must come alone, in order).
* **The colour correction cost a big slice of every frame.** It used a full-screen
  `fill(BLEND_RGB_MULT)` (7.5 ms a frame at 720p on a PC, several times that on a Pi), and ran
  even when calibration found nothing to correct. It's now a multiply blit (0.3 ms) and skipped
  when neutral. The carpet edge fade blends only the border.
* **Photometric dimming never ran.** The camera looked for the setting in the logging settings,
  and in AI mode it had no picture to measure. It's now passed to the camera, measured every 2 s
  and smoothed.
* **Left click left the piano and the floor test.** Clicking a piano key or checking a click in
  the floor test now does that; elsewhere left click still moves to the next scene.
* **The piano only listened to hands**, which the stock camera never reports. Anyone standing on
  a key now plays it, once on arrival, without repeats from detections jittering between keys.
* **The scene's name was hidden** behind the old scene's fading picture. Toasts, the pointer and
  the grown-up menu are now drawn over the fade.
* **Text got about 1.5 times bigger everywhere** and spilled out of the weather badge. The
  built-in font is back; `font_bold` uses DejaVu Sans Bold at the same size (or the built-in
  font where DejaVu isn't installed).
* **`koi-pond ssh HOST status '; anything'` ran "anything" on the remote host**, and a host
  starting with `-` was an ssh option. Every word is now quoted for the remote shell.
* **`koi-pond scene` said "Switched" when the 15-second lock had turned it down.** It now says so.
* Calibration still saves if the backup copy of the old one can't be made.
* Koi that sound brings in are dressed for the floor like the rest (rims, brightness, size).
* The music fades out while the pond rests (nobody around for 10 minutes).
* The automatic GPU cycle retries a failed step once, then waits 30 minutes between tries, and
  starts afresh if its state file is damaged. `reviewed.py` skips blank lines;
  `install-timer.sh` says why it rejects a host name.
* Tests updated for carpet as the default; regression tests for all of the above.

## 2.5.4: more study and GPU fixes

* **Night-time pictures skewed the GPU check.** A study takes a picture every 5 minutes, night
  included. A dark room's grainy pictures make both detectors guess, and the pond isn't playing
  then anyway. Pictures from dark hours (night hours, projector off) are now left out of the
  check and of training, using the pond's own rest records, and the summary says how many.
* **A model trained on the PC used the stock model's kid/grown-up line.** The two models draw
  their boxes differently, so the sizes taught with one don't fit the other. A trained model
  (`camera.yolo = true`) now keeps its own sizes. Teach it once after switching; `export.sh`
  and the guide say so. `koi-pond teach` lists the sizes per model.
* **Two analyses of the same folder at once could garble the cache.** The nightly run plus one
  started by hand would write the same files together. Now the second waits for the first.
* **`install-timer.sh` now finds problems before the first night does.** It checks rsync on the
  Pi, and that it can read the pond's logs as that user (is the pond installed, is it the right
  user?), as well as the SSH key.
* `koi-pond study off` with no study running no longer restarts the pond for nothing.
* The PC-side files are read and written as UTF-8 whatever the PC's language settings.

## 2.5.3: study mode and GPU setup, round three

* **Study pictures could be wiped the day after a study.** The higher picture limit (20,000) only
  lasted while the study ran; afterwards the usual 300 applied, so the next snapshot (even a
  `koi-pond snapshot`) would prune the study's pictures before they were copied or reported. The
  limit now stays up for the same 30 days as the extra log space.
* **The GPU check now follows "the model the camera runs now"** (the last start-up), not the
  model of the newest picture. Right after switching models it says there are no pictures from
  the new one yet, and still shows the old model's line to compare against. Training compares
  against the same model.
* **A Pi given by its IP address got a data folder called "192"**, the same for every address. The
  whole address is the folder name now (shared by `pull.sh`, `nightly.sh` and `install-timer.sh`).
* **`nightly.sh` didn't pass on a custom `KOI_VENV`**, so the check downloaded the big detector a
  second time into `~/koi-gpu`.
* **The nightly timer referred to the system's network target**, which a user timer can't see
  (a warning in the journal every night). It's gone; the timer runs at 03:30 anyway.
* `koi-pond study` warns when nothing would be recorded (logging or the camera switched off),
  or when a fixed `datalog.max_mb` will squeeze the study.
* `analyze.py --model mine.pt` finds a model file given relative to where you are, `--since`
  checks its date, and the summary says so plainly when the big detector saw nobody.
* An unreadable picture on its own is tried once a night, not twice. A picture being written is
  never pruned. `install-timer.sh` takes `4:30` as well as `04:30`, and works without `$USER`.
* New: the whole GPU kit runs end to end in the tests (the real detector code, `analyze.py` and
  `train.py` from the command line, and `nightly.sh` copying from a pretend Pi), with a
  stand-in for Ultralytics.

## 2.5.2: more fixes

* **The GPU check mixed camera models into one table.** After switching the AI Camera to a model
  trained with `train.py`, the old model's pictures were scored together with the new one's,
  so the numbers described neither. Each session's model is now read from its start-up record:
  the check covers the model the camera runs now, and gives each earlier model one line with
  its picture count, best F1 and threshold, which is the comparison the guide promises. The kid/grown-up split uses the current model's visitors too.
* **The check used the config file's threshold**, which can be stale or missing (the default
  was assumed). It now uses the threshold the pond actually ran with, from its start-up record.
* **A study could be skipped after a reboot.** A Pi that restarted soon after a study began
  could wake with a clock from before the start (fake-hwclock), and the study was then off for
  that whole run. Only the end time matters now. A study is also 1 to 60 days, as the message
  always said.
* **Training data:** boxes poking out of the picture are cut to fit (YOLO throws away a whole
  picture over one), and a study whose pictures all fall in one hour still gets pictures held
  back for the check. The teacher model is freed from the GPU before training starts.
* **A child walking in could make the picture stutter during a study.** The full-size JPEG of
  the projected frame took long enough on a Pi to drop a frame at exactly that moment. Those
  pictures are now saved at half size.
* `koi-pond stats` and `koi-pond report` run at low priority: a study's weeks of logs take a
  while to read, and the pond shouldn't stutter meanwhile.
* The installer's closing tips mention `koi-pond study`.

Also checked, no problems: a chaos test of the whole program (random keys, mouse, scene / mode /
night-skip / teach requests, snapshots, the projector going off and on, night hours, studies) over
thousands of frames, odd arguments to every new command, a fresh install and an update, and
fuzzing of the GPU check, settings, stats and scenes.

## 2.5.1: fixes from a bug hunt

GPU check (tools/gpu):

* **A failed nightly copy was reported as a success.** Bash ignores `set -e` inside a function
  called with `||`, so a copy that failed (Pi off, SSH key refused) went on to the analysis and
  the night counted as fine. Each step is now checked, and the log says FAILED.
* **One unreadable picture stopped the whole analysis, every night.** A picture cut short (or
  corrupt on the Pi) made the detector throw. Bad pictures are now skipped, listed, and tried
  again the next night. Pictures are also written on the Pi under a temporary name and renamed
  when complete, and the copy keeps unfinished transfers out of sight.
* **The kid/grown-up line was never found.** The check read `people.json` as if it held one
  number, but it holds one per detector. It now uses the line the pond actually ran with (from
  its start-up record), else what teaching learned for the right detector. Sizes from the AI and
  motion detectors are no longer mixed.
* **"Already the best" was printed for a threshold not on the table** (any setting other than a
  multiple of 0.05). The current setting is now always a row of its own.
* **Motion-detector pictures all counted as misses** (its detections are class -1). They're now
  compared as people, with a note that their scores mean little.
* **Boxes the big detector is unsure of counted against the camera.** The camera finding one of
  those was "made up"; now they count neither way.
* **Thresholds below what was logged were judged**, when logs from before a study (weak
  detections only down to 0.15) were mixed in. The highest floor in the data now applies.
* **Damaged log lines or settings could crash the analysis** (found by fuzzing). Every value is
  now checked as it's read.
* "On a timer" pictures are labelled `timer` on the Pi, so the check doesn't mix them up with
  the ones taken because someone was seen (which flatter the camera).
* `setup.sh` falls back to the PyTorch build that suits older cards if it can't tell the card's
  generation.

On the Pi:

* **A study never really ended while the pond kept running.** Its logging was set at start-up,
  so without a restart it carried on: 10 detection records a second and a picture every 5
  minutes, for good. When a study ends, the pond now restarts at the next quiet moment (resting
  or dark, or after 6 hours at the latest) with normal logging.
* Reports skip a picture that's still being written.

## 2.5.0: check the camera on your own GPU

* **`tools/gpu/`** for a Linux PC with an NVIDIA card ([docs/GPU.md](docs/GPU.md)):
  * `setup.sh` makes a Python environment with the PyTorch build the card can run. GTX 10-series
    cards need the CUDA 12.6 build, 2.14 or older. It also installs Ultralytics without letting it
    swap PyTorch, checks the GPU really runs, and downloads YOLO11x.
  * `install-timer.sh pi@koipond.local` copies new logs and pictures every night over SSH, then
    runs the check. It uses a systemd user timer, catches up if the PC was off, and needs no login.
  * `pull.sh` copies with rsync: only what's new, never deleting on the PC, at the lowest priority
    on the Pi, one copy at a time.
  * `analyze.py` runs the big detector over the camera pictures (each picture only once) and
    compares it with what the camera detected in the same frame. It writes `summary.txt` with
    found / missed / made-up people at every threshold, a suggested threshold, misses by size,
    where made-up people cluster, and the kid/grown-up size split. Also `review/` (disagreements
    drawn on the pictures) and `heatmap.png`.
  * `train.py` + `export.sh` (optional, **not yet tried on a real AI Camera**): fine-tune YOLO11n
    on your floor with the big model as teacher, score it against the camera on held-back
    pictures, and convert it to the IMX500 format.
* **The pond can run such a model:** `camera.yolo = true` (and `camera.labels`) read a YOLO
  export's boxes and labels.
* **Studies with `--pictures` take one every 5 minutes even with nobody seen**, so a check can
  count the people the camera missed outright, not just the ones it half-saw.
* The installer adds rsync on the Pi (for the nightly copy).

## 2.4.0: study mode - lots of logs to tune it from

* **`koi-pond study 14`** turns the logging right up for two weeks (1-60 days):
  * camera detections 10 times a second, down to weak ones it ignores (score 0.10)
  * metrics every 5 seconds
  * each visitor's path across the floor
  * `--pictures`: a grey camera picture and the projected frame when someone arrives (at most every
    2 minutes) and every 5 minutes while someone's there. They stay on the Pi.
  * It may use 10% of the SD card (about 12 GB of a 128 GB card), kept for 30 days afterwards. It
    switches itself off at the end.
* **`koi-pond report` fits a chat upload.** It covers the whole study (or 14 days), stays under
  25 MB (`--max-mb`) by thinning detections and pictures evenly, keeps each camera picture with
  the projected frame from the same moment, and explains itself in `README.txt`.
* **Always logged now:** the room's light once a minute (from the camera), the whole Pi's CPU (the
  camera process wasn't counted before), SD card writes, the Wi-Fi signal, and keyboards and mice
  coming and going. `koi-pond stats` shows them, with tips for a bright time of day, weak Wi-Fi,
  and a mouse that keeps dropping out.

Bugs found and fixed:

* **`koi-pond stats` could run out of memory on detection logs.** It kept every detection score
  in a list: a month of normal logs is a few hundred MB, and a study's worth would have needed
  gigabytes. Scores are now counted in bins.
* Detection records now hold the 12 best boxes, and with nobody really there (only weak guesses)
  at most one record a second, so an empty room can't fill the card during a study.
* **Two pictures in the same second overwrote each other** (names only had seconds).

## 2.3.2: "not tonight", and the console while waiting

* **No night hours tonight.** For a late night: in the grown-up menu (hold Esc 3 s) press **L**,
  or run `koi-pond night skip`. Night hours come back on by themselves the next morning, or with
  L again / `koi-pond night resume`. It survives a restart (switching the projector off and on
  restarts the pond). `koi-pond rest` shows when it's skipped.

Bugs found and fixed:

* **Keys typed while it waited for the projector went to the login prompt.** The console
  keyboard was only switched off once the picture was up, so with the projector off (now
  possibly for a whole evening, since the pond waits for it) a child's mashing went to the text
  console behind it, or to a shell if the Pi is set to log in by itself. It's now switched off
  while waiting too, and given back when the pond stops.
* **Scene hours in `koi-pond stats` included the dark hours**, so the koi pond seemed to be
  "showing" all night. They now count only the time something was on the floor.
* Docs: most projectors still glow a little on black. For a truly dark room at night, switch the
  projector off too (or use a timer plug): the pond handles that.

Checked and fine: log space for 6 months (about 1 MB a day typically, 6 MB a day at worst with
someone in view around the clock, so 200 MB to 1.1 GB of the 2.5 GB allowed); night hours across
both daylight-saving changes; static analysis (pylint) of the whole program.

## 2.3.1: night hours 7pm-7am by default

* **Night hours are now on by default, 7pm to 7am.** `koi-pond night off` turns them off, and
  `koi-pond night 8pm-6:30am` changes them. Friendlier times work too: `7pm-7am`, `7p to 7a`,
  `19-7`, `19:00-07:00`.
* **A dark floor says why.** When night hours start, or when the projector is switched on at
  night, a note on the floor says "Night hours until 07:00 - press a key or move the mouse"
  for a few seconds. Switched on at night, it starts dark straight away instead of showing the
  pond for 20 seconds and then fading out.
* **`koi-pond demo` and `preview` ignore night hours**, so checking the projector at 9pm doesn't
  show a black floor.
* **The installer shows the Pi's time zone**, and warns if it looks like the factory default
  (UTC or London), because night hours go by it.

Bugs found and fixed:

* **A time zone change needed a restart.** Changing it with `raspi-config` while the pond ran
  left night hours on the old zone (the C library only reads the zone at start-up). The pond now
  notices within a few seconds.
* **The run time was under-counted at night.** While dark the pond ticks 4 times a second, but its
  clock only moved 0.1 s per tick, so a night counted as 40% of its length in `koi-pond stats`
  (and timeouts kept by that clock, like the mouse pointer going idle, ran slow). Found by running the real loop against the real
  clock, with a fake systemd listening for watchdog pings (they arrive every 5 s, dark or not).
* **People walking through in the dark skewed the visitor stats** (the koi can't come to anyone
  when nothing is drawn, so "koi came to X% of visitors" dropped every night). They're now
  counted apart: "Visitors 40 (12/day; 9 more while it was dark)".
* Metrics no longer list states that lasted 0 seconds.

## 2.3.0: resting, night hours, log space for a big SD card

* **Resting when nobody's around.** After 10 minutes with nobody seen and no key or mouse touched,
  the picture slowly dims to 30% and drops to 10 frames a second, so the Pi isn't running flat out
  for an empty room. It wakes in about a third of a second when the camera sees someone, a key is
  pressed or the mouse moves. `koi-pond rest 20` / `koi-pond rest off` change it.
  * A single twitch of a mouse on a shiny floor doesn't wake it; a hand moving it does.
  * A "person" who hasn't moved at all for the whole rest time (usually a coat on a chair) doesn't
    keep it awake.
  * The floor test pattern and `koi-pond teach` never rest, and `koi-pond scene/mode/teach` wake it.
  * The dimming is slow on purpose: a sudden change of the whole picture could look like movement
    to the camera's motion fallback and wake it straight back up.
* **Night hours** (off unless you set them): `koi-pond night 21:30-07:00`. The projector shows
  black; a grown-up can still wake it with the keyboard or mouse. People walking past don't, unless
  `rest.night_wakes = true`. Night hours wait until the Pi has set its clock from the internet.
* **Log space sized to the SD card.** Logs now keep 6 months in up to 2% of the card (about 2.5 GB
  on a 128 GB card, between 200 MB and 4 GB), instead of 200 MB / 30 days. They also give way if
  the card ever gets within 1 GB of full. Updating changes configs that still have the old
  200 MB / 30 day lines (a copy of the old file is kept as `config.toml.before-2.3`) and adds the
  new `[rest]` section with its notes. `koi-pond doctor` shows the log space, the clock and time zone.
* `koi-pond stats` shows the hours spent awake, resting, in night hours and with the projector off.
  Resting frames no longer count towards the frame-rate figures, so they don't look like the Pi
  struggling.

Bugs found and fixed:

* **Projector off at boot: a restart every 5 seconds, all night.** With no display the pond
  exited, systemd started it again 5 seconds later, and each try wrote to the journal on the SD
  card. It now waits quietly for the projector (still checking in with the watchdog) and starts
  3 seconds after it's switched on.
* **Projector switched off while running.** The pond kept drawing at full speed into nothing. It
  now notices within about 4 seconds (two readings in a row, so a projector blinking while it
  changes inputs doesn't count), stops drawing, and when the projector comes back restarts itself
  so the projector gets a fresh video mode. Before, some projectors stayed on "no signal".
* **Losing the screen mid-run crashed with a traceback.** It's now handled like any "no display".
* **A list where a word belongs crashed the config loader.** `surface = ["hardwood"]` or
  `profile = ["pi4"]` stopped the pond from starting at all (a restart loop). Now it's reported
  and the default is used, like any other mistake. Found by fuzzing the config with the new settings.
* `koi-pond config` listed each mistake twice.

## 2.2.3: long-running reliability

The focus this time was what goes wrong after days on its own. I simulated:
* a full, read-only or cleared SD card
* a camera that hangs instead of crashing
* clocks that jump
* two hours of every scene with visitors standing on tracks and lanes
* the preview/calibrate/uninstall commands and the installer run repeatedly against fake system tools

* **Logging could stop for good.** One unexpected error (a file vanishing during clean-up, an odd
  record) killed the log writer thread, and from then on every record was quietly dropped. The
  writer now survives anything, skips just the bad record, and reopens its files if the logs
  folder is cleared while it runs. Before, writes went into deleted files.
* **A stuck SD card could freeze the pond.** Snapshots and housekeeping put work on the writer's
  queue with a blocking call. They now never wait, and shutdown no longer hangs on a stuck writer.
* **A hung camera stayed hung for ever.** libcamera can hang rather than crash: the process stays
  alive but sends nothing, so the people-tracking silently stopped.
  * Pi 4/5: the camera process is now restarted after 30 s of silence (3 minutes before the
    first result, for the AI Camera's first firmware upload).
  * Pi 3 (camera thread): the pond restarts itself after 90 s.
  * Both are logged as `camera_stall` and reported by `koi-pond stats`.
* **A frozen picture stayed frozen.** The service now has a systemd watchdog: the main loop
  checks in every 5 s, and if it ever freezes (a stuck display driver, say), systemd restarts it.
  The stack trace of where it was stuck goes into the journal. `systemctl status koi-pond` now
  shows the scene, frame rate and mode.
* **One typo in the config reset every setting**, including a ceiling projector's flips (so the
  picture would come out upside down). The pond now keeps the last settings that worked and
  logs the mistake. `koi-pond config` checks the file after you save. On a mistake it offers to edit again and doesn't restart.
  It also lists settings that were ignored. The new `python3 -m koipond check-config` is also in
  `koi-pond doctor`.
* **`koi-pond stats` needed about 340 MB for a week of logs and 1.4 GB for a month**, more than a
  Pi 3 has. It now uses 22 MB and 40 MB.
* **Installer:** `KOI_HDMI` is checked before anything is changed (a typo used to go straight into
  cmdline.txt, which the Pi needs to boot), and `KOI_HDMI=auto` removes a forced mode. `koi-pond
  uninstall` now also removes it and restores the SysRq setting right away.
* Weather: a report fetched while the clock was wrong no longer counts as fresh for ever, and the
  hourly error message isn't silenced by a clock jump.
* Checked and fine: bowling, race and trains never got stuck in 2+ simulated hours. They only
  pause while someone stands on the track or among the pins, as intended. `preview`, `demo`
  and `calibrate` restart the service even when they fail or the SSH session drops.

## 2.2.2: more bug fixes

Found with new methods: bowling scores checked against a reference scorer over 20,000 random
games (all correct), the config loader and `stats` fed thousands of damaged or wrong-typed
inputs, every scene run at the edges of every setting and size, the whole app started with
random extreme settings plus signals and input, and the shell commands run against fake system
tools.

* **`koi-pond scene` / `mode` / `teach` / `snapshot` right after a (re)start could kill the pond.**
  Those send SIGUSR1/2, which terminate a program by default, and the handlers were only set up
  after the slow start-up (camera, scene, fonts). They're now set up first. A stop request during
  start-up now ends the run cleanly.
* **Motion detection lost people who stood still**, so with `detector = "motion"` the koi never
  came. A motion-detected person who stops away from the edges is now kept until they move again
  (up to `camera.motion_hold_seconds`, 20 s).
* **The Pi 4's 1280x720 picture made people 25% "smaller" to the pond.** The tracker's matching and
  stillness, the scare radius, footstep spacing and koi rings were in raw pixels tuned at 960x540.
  The same physical sway counted as more movement, so it was harder to be "still" and call the
  koi. They now scale with the picture, like everything else.
* **Calibration could save a broken mapping**, replacing a good one. A few dots in a line fit any
  mapping exactly, so the error looked fine. New calibrations are now checked (convex, no horizon
  in view, sensible size) and the old one is kept if the check fails. Damaged or nonsensical
  calibration files fall back to the rough guess instead of crashing. The file is written
  atomically.
* **Config:** `inf`/`nan` (valid TOML) crashed the pond at start-up, and are now rejected per
  setting. `datalog.snapshot_minutes` below 1 became 0.
* **`koi-pond stats`** crashed on a damaged `.gz` (power cut during the nightly compress) or one
  odd record. Records are now checked field by field, and broken files are skipped.
* Race: a very small picture crashed the track drawing.
* A stale `koi-pond teach` request (from before a restart) no longer starts a lesson later out of
  the blue.
* Weather: a place given as "latitude, longitude" in the US now gets °F/mph with `units = "auto"`,
  and swapped or out-of-range coordinates get a clear message.
* `koi-pond weather` / `stats` / `report` no longer print INFO log lines over their answer.

## 2.2.1: bug fixes

Found by long soak runs (16,000-frame runs per scene with random mouse, mashing, kids and grown-ups),
a run on Python 3.11 with pygame 2.1 (the Pi's versions), and a code review.

* **Console keyboard was never muted on the Pi.** SDL reports its driver as `KMSDRM` (upper case),
  and the check compared it to `kmsdrm`, so mashed keys still reached the login prompt. Fixed and
  tested.
* **Mouse moved the wrong way with `display.flip_x`/`flip_y`**, which no `mouse_rotate` could fix.
  In CPU-scaled mode it also couldn't reach the whole floor. The pointer is now mapped back
  through the scaling and flips.
* **Lost key-ups wedged the keyboard.** A Bluetooth keyboard that drops its link mid-mash left keys
  "held" for ever: they stopped working, every press counted as mashing, and a stuck Esc could open
  the grown-up menu by itself. Held keys are now forgotten after 8 s.
* **Lost mouse button-ups.** If the mouse slept mid-click, the pointer never went idle and a
  right-click bubble stayed stuck to it. Buttons are let go after `idle_seconds` without events.
* Holding the wheel to change scene has a 5 s cooldown, and `input.mouse_next_scene = false` turns
  it off.
* Bowling: right-click started a fresh rack mid-frame, so a frame could score 17. It now starts a new game.
* Traffic cones are picked up again after 90 s, so a forgotten roadblock can't stop the race for good.
* Bubbles: clicking for a long time (and bursting big bubbles) could fill the floor with hundreds
  of bubbles. They're now capped like the other ways of making bubbles.
* The camera's motion detector now ignores our own pointer, messages and menu (they're projected
  movement, not people).
* The mouse no longer counts as a person in the `people_avg/max` metrics. A per-mouse list that
  was never emptied is gone.
* `koi-pond teach` saves under the detector actually in use: the camera can fall back from AI to
  motion detection during a lesson.
* The weather badge hides the clock until the Pi has set its time from the internet (it has no
  clock battery). Weather errors now say what Open-Meteo answered.
* `koi-pond stats` no longer gives kid/grown-up tips when the mode is forced to kid or adult.
* `--demo` visitors take turns being a kid and a grown-up, so the demo shows big koi and the badge.
* `koi-pond update` re-runs the installer from the new code. Service-file changes (like 2.2.0's) and
  kid-proofing now apply, and the installer skips apt when nothing is missing. `KOI_KIDPROOF=0` is
  remembered. `pair-mouse` and `doctor` use bluetoothctl options that also work on older BlueZ.

## 2.2.0: mouse, kid-proof keyboard, kids and grown-ups

* **Mouse.** The pointer joins in like a person on the floor, and its buttons and wheel do
  something in every scene:
  * koi: food, a splash, whirlpools
  * bubbles: pop, blow a growing bubble, gusts
  * race: turbo, traffic cones, speed
  * trains: horn, call a train, speed
  * bowling: pick up, drag and bowl, steer, re-rack
  Hold the wheel down for the next scene. `koi-pond pair-mouse` pairs a Bluetooth mouse, and
  `input.mouse_rotate` / `mouse_speed` set how it moves.
* **Kid-proof keyboard.** Every key is a toy that splashes where it sits on the keyboard. Mashing
  sets off rain, fountains, turbo for everyone or horns. Effects are rate-limited, and no key can
  switch scenes or quit. Grown-ups hold Esc alone for 3 s for a menu, and mashing closes it.
* **Kid-proof Pi.** The pond mutes the text console's keyboard while it runs: no typing into the
  login prompt, no Ctrl+Alt+Del, no Alt+F-key console switches. The installer also turns off
  SysRq, the Ctrl+Alt+Del burst reboot and the keyboard power/sleep keys. `KOI_KIDPROOF=0` skips it,
  and uninstall reverts it.
* **Kids and grown-ups.** Each person is classed from how big they look to the ceiling camera,
  with hysteresis. `koi-pond teach adult|kid` measures your room, and `koi-pond mode
  auto|kid|adult` overrides it.
  * Grown-ups get bigger koi (1.5×, per fish, smoothly) and a floating **weather badge**: a circle
    with the temperature in the middle, turned to face them, and the forecast going round the rim.
    The weather comes from Open-Meteo with the location from your IP or a place name, is cached, and
    falls back to a clock offline. `koi-pond weather` checks it.
  * Kids get koi that come after 1.2 s instead of 2.5 s, and rainbow footprints.
* `koi-pond scene test` labels each person KID/ADULT with their size, and marks every click, key
  and wheel turn.
* **Data:**
  * detections log `sz`, and visitors log `kind` and size percentiles
  * new events: `mouse`, `mash`, `mode`, `teach`, `weather`, `admin_menu`
  * metrics include input counts, adults/kids and the mode
  * `koi-pond stats` finds the kid and grown-up size groups and suggests a better split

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
