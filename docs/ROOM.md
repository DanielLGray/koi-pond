# Koi Pond room setup

## Guided setup

On a fresh install the pond starts with a setup screen: clear the floor and press any key (or click). It
focuses the camera (turn the focus ring slowly for the highest score, then press Enter or click; it
waits up to 3 minutes), lines the camera up with the projection and checks the projector's colour. If nobody presses a key within a minute, or there's
no camera, or calibration fails, the pond starts anyway, and setup doesn't offer itself again at
every restart.

Every calibration saves what the camera saw, with each dot marked, as `calibration-view.png` in
the state folder (green: used, red: left out). To look at it on the PC:
`scp bflatdan@192.168.0.22:/var/lib/koi-pond/calibration-view.png .` (your Pi's login). Dots the
camera can't see, or that don't line up with the rest (a dot's light on a wall), are left out, and
the log says which side of the picture they were on: point the camera toward the middle of the
picture so it sees all of it.

Run setup any time with `koi-pond setup`, or press **Tab, F1, End** one after another on
the keyboard (nothing else in between): the pond restarts into the setup. A pond that was already
calibrated before updating doesn't run it by itself.

## Staying lined up

Ceiling mounts get knocked, a projector gets nudged, and both shift a little as the house warms up.
Three things keep the camera and the picture lined up after calibration:

* **The camera notices being knocked.** Every few seconds it compares the room around the picture
  (furniture, floorboards, the skirting) with how it looked before. If the camera has turned or
  slid on its mount, it keeps mapping the floor correctly straight away, even with kids playing.
  The new mapping is saved, and an alignment check runs once the floor is clear. This needs some
  room visible around the picture, which a ceiling camera next to the projector usually has.
  Turn it off with `camera.follow_moves = false`.
* **The picture isn't a cat.** Looking down, the camera's detector calls the bright picture a TV
  in nearly every frame, and now and then, for a moment, a cat. The pond learns what stays put
  (the picture, a bag left on the floor) and doesn't count a pet or toy on top of it. People
  always count, still or moving. The log says what it learned ("Ignoring visitors on something
  that stays put"). Turn it off with `camera.ignore_fixtures = false`.
* **Alignment checks.** When nobody has been on the floor for 90 seconds, at most every 30 minutes
  (and about 2 minutes after the pond starts), the picture goes black for about 8 seconds and shows
  the 12 calibration dots. If the camera or the projector has moved, the pond realigns from them
  by itself and saves the result. Anyone stepping on stops the check, and the picture comes
  straight back. After three checks in a row that can't find the dots, a message on the floor asks
  for setup (Tab, F1, End). Run one now with `koi-pond align`. Settings are in `[align]`.
* **Feet, not heads.** The camera sees a box round each person, and the middle of that box isn't
  where they stand. From the ceiling their head leans out from the spot under the camera; from a
  wall the box reaches far up past them. Either way it can be 30-50 cm out. The pond works out
  where the camera is from the calibration, then takes the end of each box nearest the floor
  under the camera: the feet. Set `camera.height_m` to the camera's height above the floor
  (2.4 m for a camera on an 8 ft ceiling; on a wall, its height there). A wrong height only
  nudges the result by a few centimetres.

### Projector and camera on a wall

The pond works with the projector and the AI Camera mounted on a wall, looking down at the floor
at an angle, or on a TV arm out from the wall pointing (almost) straight down. The arm is like a
low ceiling mount: the same settings apply.

* Set `camera.height_m` to the AI Camera's height (5 ft 6 in is 1.68 m). Leave `camera.mount` on
  `"auto"`. `"wall"` (feet at the bottom of each box) is only for a projector at a steep angle,
  whose picture is a clear trapezoid, if feet come out wrong with `"auto"`. In `koi-pond scene
  test`, the ring should sit under your feet, not under your chest.
* A picture that's slightly wider at the far end is fine: calibration lines up where people
  stand with what's drawn, whatever its shape. If the shapes look stretched, square it up from
  the grown-up menu or the phone page ([below](#squaring-up-the-picture)): the camera's mapping
  moves with it, so there's nothing to calibrate again.
* Set `glare.projector_out_m` to how much further out from the wall the projector is than the
  camera (18 in = 0.46), so the [glare shield](#eye-safety-the-glare-shield) knows where the lens is.
* Shadows. Anyone standing in the beam of a low projector throws a long shadow, pointing away
  from the spot under the projector: a 1 m toddler standing 1 m from that spot, with the projector
  1.68 m up, hides about 1.5 m of floor beyond them (from a 2.4 m ceiling it's about 0.7 m). Near
  the spot under the projector there's hardly any shadow. The higher the projector, the shorter
  the shadows.
* A camera 1.68 m up looking straight down sees about 2.2 x 1.65 m of floor. The whole picture has
  to fit inside that, with a little to spare. Kids' heads go out of view near the edges, which
  the pond allows for. If kids get missed, try `camera.threshold = 0.25`.
* A camera beside the projector can't see into those shadows either, so a child standing right
  behind another can be missed. A second camera from a side wall (the Brio, for example) sees
  them from another angle.
* The camera's people detector was trained on photos taken from the side, so it usually finds
  people more reliably from a wall than from straight above.

Each check is logged (`align_check` and `camera_moved` in the events log, "Alignment check" in
`koi-pond logs`). The mapping before each change is kept in `profiles/`, so
`koi-pond profile restore before-...` can undo one.

## Eye safety: the glare shield

A projector 1.7 m up shines down past everyone on the floor, and a toddler looking up looks
straight into the lens. Commercial floor projectors black out the part of the picture that would
land on someone's face; the pond does the same, on by default (`[glare]`).

The light that reaches someone's head is the light that would have lit the floor where their
head's shadow falls: further out from the projector than they're standing, the more so the closer
their head is to the lens. So for each person the pond blacks out a short streak there, from below
their eyes to above their head, a little wider than a head (wider when they run). On the floor
that's mostly inside their own shadow, so it's hardly noticed.

It needs to know where the projector is:

* Its height: `glare.projector_height_m` (0 = the same as `camera.height_m`).
* The spot on the floor under the lens. By default that's the spot under the camera (the
  calibration knows it), which is right when they're mounted together. If the projector sticks out
  further than the camera (an arm), set `projector_out_m` to the difference. Or set it outright:
  `projector_at = [0.5, -0.1]` (fractions of the picture: a little beyond the middle of the top
  edge).
* The camera estimates height when it sees the whole person. Otherwise the shield uses
  0.7–1.4 m for a child detection, 1.35–1.95 m for an adult detection and the full 0.7–1.95 m
  range for an unknown person. Changing the play mode leaves this mask alone.

To check it, show the floor test (`koi-pond scene test`): the patches are drawn as red rings
instead of black. Stand in the picture and look at your head's shadow: it should be inside the
rings. If the rings are off to one side, adjust `projector_out_m` or `projector_at`.
The shield depends on tracking and calibration. Keep the lens out of reach and avoid looking
into the beam even when the shield is on.

## Keeping up with runners

The camera's picture is a moment old by the time the pond has drawn it and the projector shows
it: about a tenth of a second, in which a running child covers 20 cm. So the pond draws everyone
where they'll be when the light reaches the floor (`[predict]`). People standing still aren't
moved at all.

Each part of the delay is measured: the camera's own timestamps give its part, the pond times its
drawing every frame, and the alignment check's dots time the projector (from handing it a frame
to the camera seeing the dot light up; `koi-pond stats` shows it). If effects still trail a
runner, add a little with `predict.extra_ms`; if they run ahead, take some off.

## Squaring up the picture

A projector at an angle throws a trapezoid. Its own keystone setting may only fix one direction,
and blurs the picture. The pond can square it up itself instead: it draws its picture into a
slightly smaller, reshaped area of the projector's frame.

From the grown-up menu (hold Esc 3 s, then K): a grid and four numbered corners appear. Press 1-4
to pick a corner and the arrow keys to move it, until the grid looks square and the circle round
on your floor. Enter keeps it, Esc undoes it, R puts all four corners back. The phone page has the
same buttons ("Square up the picture"), which is handier: you can stand on the floor and watch.
`koi-pond keystone reset` undoes it from the terminal. After `koi-pond orientation`, square it
up again (the corners belong to the old orientation).

The AI Camera, Brio, NoIR, lidar and configured radar positions follow the picture. Start each
floor helper with its saved map before changing corners. The first time the pond sees a map,
it associates it with the last saved picture. If you calibrate again, save the picture first
and restart the helper with the new map. Update `tools/floor_input.py` on a separate camera Pi
too, so it can identify a replacement map. Older helpers keep using their original alignment.
After an upgrade, check the floor test once and recalibrate any helper that was already off.
Corners can come in by up to a third of the picture. On a Pi 4 the correction costs a few
milliseconds a frame (smoother with `python3-opencv` installed).

The calibration also straightens the camera lens's slight barrel bend, when the twelve dots show
one clearly (`lens_k1` in calibration.json; the log says "Lens correction"). That keeps the
corners of the floor accurate, not just the middle.

## Calm mode

A slower, dimmer, quieter pond with only the gentle scenes (koi, bubbles, space, fireflies,
follow-me, paint), for a child who's overwhelmed by a lot going on, or winding down before bed.
Everything moves at 60% speed, the picture dims to 75% and the sound to half (`[calm]`).

* By hand: `koi-pond calm on` / `off` / `auto`, the grown-up menu's C, or the phone page.
* Every day at set times: `calm.hours = "6pm-7pm"`. Always: `calm.enabled = true`.

By hand wins until it's set back to `auto`. In calm mode the scene rotation and "next scene" keep
to `calm.scenes`; a grown-up can still pick any scene by name.

## Start with the Pi AI Camera

Install the same revision on the Pi and the Linux PC. The main pond works without a NoIR, Brio, phone or GPU. The examples use the Pi login `pi@koipond.local`. Substitute the service account and hostname from your installation.

1. The default is upside down for a ceiling-mounted projector. With nobody on the floor, choose `koi-pond orientation normal` for a normal mount or `koi-pond orientation inverted` to restore the upside-down default. For just one axis use `display.flip_x` or `flip_y` in the config.
2. If you have a working map, save it first with `koi-pond profile save lounge-day`. Use a new name for each snapshot.
3. Run `koi-pond calibrate --focus --color` with the projector on. Focus the projector first. While the checkerboard shows (up to 3 minutes), gently turn the IMX500 focus ring with its lens tool. Watch the score and bar on the floor, or over SSH with `koi-pond logs`. Return to the sharpest position, clear the view and press Enter or click. The camera measures 12 dots. The optional color step measures a neutral patch through the camera and reduces strong projector channels by at most 25%. This is approximate white balance. A plain calibration clears the correction.
4. Run `koi-pond scene test`. Verify the ring at the center and four corners. For a constant error only, `koi-pond profile shift 8 -4` moves detections eight logical pixels right and four up at the saved resolution. This example is not a measurement of your room. If errors vary with position, recalibrate. People's feet are worked out from their box seen from above (see "Staying lined up"): set `camera.height_m` for that to be right.
5. After a bump the pond realigns by itself (see "Staying lined up"), or run `koi-pond align` once the floor is clear. `koi-pond profile compare lounge-day` compares nine sample positions against a saved profile and flags changes above 12 pixels. Use `koi-pond profile list` and `koi-pond profile restore lounge-day` to roll back. Changes restart a running service. Automatic backups start with `before-`.

Use `koi-pond projector` for an SSH shell or `koi-pond projector uptime` for one command. SSH, hostname resolution and a login must already work from the pond Pi. Set `KOI_PROJECTOR=pi@projector.local` if needed. No accounts or keys are created.

### Check the floor without replacing the map

Clear the floor and run `koi-pond verify`. Keep the camera unobstructed while the projector shows
five dots. Run `koi-pond live` or open the dashboard. The error grid shows the top left, top right,
center, bottom left and bottom right in logical pixels. Over 12 px triggers a drift warning.
A missing dot makes the check incomplete. The check uses the AI Camera and discards its samples
in memory. It needs a calibrated, running camera. Checks pause during studies and night hours.
Movement, a scene change or a camera outage interrupts a check. Wait for any visitor or mouse ring
to clear before trying again.

The five-point check is manual by default. The regular 12-dot check still runs on its
`[align]` schedule. For an additional five-point check every six hours while resting,
enable alignment and set `verify_idle_minutes = 360` under `[display]`. Both checks require
a minute without keyboard or mouse activity. Run verification outside the floor test.
A uniformly displaced ring in the floor test can be corrected with the dashboard arrows.
Each step moves the AI map four saved pixels and restarts the running service.
For uneven errors use **Realign now** or `koi-pond realign`, which restarts into calibration
without waiting for the keyboard. For manual focus use `koi-pond setup` or Tab, F1, End.
Color calibration also samples a 4 × 3 grid of projected light. On carpet, brighter regions are
dimmed by up to 15% with smooth transitions. The regular camera brightness adaptation still runs.

New calibrations store their orientation. Use the orientation command or dashboard to change it
so the previous orientation is recorded even on an existing installation. Always verify afterwards.
For older untagged snapshots or a different physical mount, realign. Recheck Brio, NoIR and radar
maps separately. Use **Undo** or `koi-pond profile undo` to restore the latest automatic backup.
Save a named profile before major changes.

## Automatic NVIDIA workflow

On the Linux PC follow [GPU steps 1–3](GPU.md) for drivers, environment and key-based SSH. Confirm your GPU with `nvidia-smi`. If you have permission from everyone involved, opt in to a picture study on the Pi with `koi-pond study 7 --pictures`. Stop with `koi-pond study off`. The original grayscale camera images may identify people. This workflow copies all existing logs and snapshots, including earlier captures, and retains them on the PC. Use a private account, review existing files before enabling the timer and remove unwanted data on both machines. No study starts automatically.

On the PC run

```sh
cd ~/koi-pond
tools/gpu/install-timer.sh pi@koipond.local auto
tail -f ~/koi-pond-data/koipond/nightly.log
```

This replaces the nightly schedule. It starts after about two seconds, then checks again a minute after each completed cycle. Before any GPU step it gives way to Adstrip and to anything else busy on the card ([Sharing the GPU](GPU.md#sharing-the-gpu)). It uses the existing SSH/rsync pull and a per-folder lock. For an immediate check run `systemctl --user start koi-pond-nightly.service`. Disable future checks with `tools/gpu/install-timer.sh --remove`. To interrupt an active job use `systemctl --user stop koi-pond-nightly.service`.

New lit picture names trigger cached YOLO11x analysis on GPU 0. The first run after upgrading rebuilds the cache for the expanded toy classes. At 200 lit images and at least 50 fresh since the last successful run, the PC tries ten epochs of YOLO11n with batch size four. It trains from pretrained weights on the full eligible set. It requires confident person labels in training and validation. A failed analysis or training run is tried again at the next check; after two failures in a row, every 30 minutes. If either split lacks confident person labels, the timer waits for changed picture names before trying again. Collect examples across multiple hours. The timer cannot make inference, training or conversion instantaneous.

Inspect `analysis/summary.txt`, `analysis/review/` and `candidates/<timestamp>/result.json` under the PC data folder. Compare validation F1 and manually check misses, shadows and toys. The comparison uses only held-out pictures from the current model. Check `pictures_compared` before interpreting a score. If there is no overlap, collect more pictures with that model. Each candidate keeps its own dataset links and weights. Monitor disk space and remove obsolete candidates. The teacher can be wrong and the validation split can change across runs. Use [the export and installation instructions](GPU.md) with that candidate's weights and YAML for IMX500 8-bit conversion. The timer never changes the live model.

### Training progress and storage on the Linux PC

Update both machines. Run the auto timer installation command again to enable dashboard updates.
The service sends fixed progress fields over SSH to `koi-pond gpu-status` using the pond service
account. No new port is needed. The dashboard clears stale reports after 15 minutes.
The PC also keeps `gpu-progress.json` next to `gpu-health.log`. For an on-demand local run
use `tools/gpu/nightly.sh pi@koipond.local auto`. Set `KOI_STATUS_HOST=pi@koipond.local`
for that command if you want it to update the dashboard.

During a candidate run, watch epoch, estimated time remaining and peak allocated and reserved
PyTorch memory. These peaks cover the training process and differ from total card usage in
`nvidia-smi`. A CUDA memory error during automatic student training retries in fresh processes
with batches 4, 2 and 1. Other failures follow the normal retry delay. The training split
can repeat up to 20% extra examples where the teacher and camera disagree about a person.
The validation split stays untouched. Check the compared frame count and F1 scores before
exporting any model. Manually reviewed five-class training remains a separate workflow.

After each pull, automatic processing pauses below 1 GiB free. Copying and candidate retention
can still fill the disk. Review older resume checkpoints with

```sh
python3 tools/gpu/storage.py ~/koi-pond-data/koipond --keep 3
```

Add `--apply` to delete only the listed older `last.pt` files. It preserves the newest three complete
runs, folders containing a `KEEP` file, best weights, images and labels. Nothing is pruned automatically.

## The phone page

Pond controls on your phone, over your home Wi-Fi: what's on, pick a scene, calm mode, kids or
grown-ups, quiet, no night hours tonight, check the alignment, and square up the picture.

```
koi-pond phone on        # turns it on, prints the link and shows a QR code to scan
koi-pond phone link      # the link again
koi-pond phone new-link  # a new secret: the old link stops working at once
koi-pond phone off
```

It also shows the last [nightly checkup](#looking-after-itself) and what the pond has learned by
itself this week.

The link has a long secret in it: anyone with the link on your Wi-Fi can use the page, nobody
without it. Bookmark it, and don't share it outside the house. The page can't change settings,
see the camera or run commands. It's plain HTTP on your local network only (port 8780,
`phone.port`); the pond's router doesn't need any ports opening.

## Alerts on your phone

The pond can send a short note to your phone when it needs a grown-up, through the free ntfy app
(no account): the camera stopped or got stuck, the alignment check keeps failing, the pond keeps
restarting, the Pi is short of power or too hot, or an update was rolled back; the floor camera
went quiet, can't see, or its Pi has a power or clock problem; a lens looks smudged or covered; and
each morning, the night's checkup ([Looking after itself](#looking-after-itself)).

1. Install ntfy on your phone and subscribe to a topic name nobody would guess. `koi-pond alerts`
   suggests one.
2. `koi-pond alerts <that-topic>`. It sends a test note.

Each kind of note comes at most every 6 hours (`alerts.every_minutes`), and the checkup once a day,
quietly (no sound) when all is well. The notes are fixed words:
no pictures, nothing about who was there. The topic is the only key, so it's kept out of logs and
`koi-pond report`. `koi-pond alerts off` stops them.

## Updates that go wrong

`koi-pond update` waits up to two minutes for the new version to come up properly. If it doesn't
(it crashes at start, say), it goes back to the version that was there before, shows the last
log lines, and sends an alert if they're set up. The next update tries again as usual.

**Updates overnight.** With `overnight = true` under `[update]`, a timer runs `koi-pond update
--overnight` at about 03:30. It does nothing unless there's a newer version and the pond is
resting or dark (nobody playing). Then it asks the running pond for a minute of numbers (the
camera's frame rate, how often it detects, whether the floor camera is sending), updates, asks the
new version for the same, and goes back to the version before if the camera stopped, ran at under
70% of the speed, or the floor camera stopped sending. It sends an alert when it goes back, and the
morning's checkup note says what happened either way.

## Looking after itself

The pond keeps an eye on its own cameras, checks itself every night, and keeps what it learns by
itself in check. With [alerts](#alerts-on-your-phone) set up, it tells your phone.

**The floor camera** (koipond/care.py). The NoIR's helper sends its Pi's own health every few
seconds: temperature, power and heat flags, whether its clock is synced, its frame rate, and now
and then a lens sample. The pond tells you when:

* it has gone quiet for 10 minutes while the pond is awake or resting (its Pi is off, unplugged,
  or off the Wi-Fi). Not at night, so a floor camera on the projector's smart plug is fine. After
  three days quiet it stops expecting it (or run `koi-pond checkup relearn` after taking it away);
* its picture is too dark to see feet for five minutes: the infrared light is off or unplugged, or
  something covers the camera. In a dark room it also compares with its own usual dark-room picture,
  so a dying light shows up before it's black;
* its Pi is short of power or too hot (an infrared light on the same power supply can do that);
* its clock is wrong. A Pi with no clock battery starts from the last time it saved until it reaches
  the internet; the pond drops anything over 0.4 s old, so it would lose every touch. The SSH relay
  on the pond Pi now corrects a clock that's over 0.15 s out, line by line, but that Pi should still
  get the time (`sudo timedatectl set-ntp true`).

**Smudged or covered lenses.** Both cameras send a lens sample now and then with nobody in the
picture: how much fine detail there is, and the contrast. Each is compared with that camera's own
usual picture in the same conditions over two weeks (for the AI Camera: the scene, resting or not,
dim or bright; for the NoIR: lit by its infrared light or by daylight). Fine detail down to under
65% of usual is a smudge (or a projector out of focus, for the camera on the projector), contrast
under 35% is something covering it. It needs a couple of days to learn what usual is.

**The nightly checkup** (koipond/checkup.py). All day the pond notes how fast the AI Camera and the
picture ran, whether the floor camera was heard from, how well the two cameras agreed, the Pi's heat
and power, and restarts. The alignment check adds where its dots landed, how bright they looked in a
dim room, and how late the projector showed them; an hour before the checkup, if none has run for
six hours, it asks for one. As night hours begin (or at 21:00 without them; `[care] checkup`), it
puts the day together:

* things that are wrong whatever is usual: the camera can't find the picture, the picture or camera
  keeps moving, the floor camera was quiet for hours, a smudged lens, power or heat, restarts;
* things worse than usual, against the last week's checkups: the projector dimmer (a dusty lens, an
  ageing lamp), slower to show the picture (it left its game mode), the AI Camera or the picture
  running slower, the two cameras agreeing less.

From 07:00, once night hours are over, a short note goes to your phone: quietly when all is well
("All good last night: the picture lined up, the projector showed it 48 ms late, both cameras looked
fine"), or with what to look at. `[care] morning = "problems"` sends only those; `"off"` none.
`koi-pond checkup` shows the last one and what the pond has learned; `koi-pond checkup now` one of
today so far. The phone page shows both too.

**A safety net for what it learns** (koipond/safety.py). The two cameras' settings, the thresholds
the NoIR tunes and the NoIR's own map change as children play. Every night, after the checkup, the
day is scored by how well the two cameras agreed (the share of lone children the AI Camera saw whose
legs the floor camera saw too, and how far apart they put them). If the settings changed that day
and the score is clearly worse than the last three good days, they go back to the newest good day's
copy, and the morning note says so. Only once: if it's still worse after that, something in the
room changed, and the note suggests `koi-pond walk`. Two weeks of nightly copies are kept in
`learned/`.

**What the kids enjoy** (koipond/play.py). While a child is on the floor, each scene collects how
long they were there and how much of that they were playing (moving about, or making the scene do
something). Older time counts for less (it halves every two weeks). When the pond wakes for someone
after resting 20 minutes or more, it changes to the most played scene if that's clearly more played
than the one showing, unless a grown-up picked a scene in the last two hours (`[play] favorites`).
A rotating playlist picks favourites more often.

**Games at their level.** Stomp the moles, Find it! and Color pop keep a child's hits and misses.
Every 12 tries, over 80% hits makes the game a step harder, under 45% a step easier (`[play]
adapt`): moles stay up longer or shorter, fewer or more things to choose from (2 to 6), more or fewer
bubbles of the colour asked for. Grown-ups get the games' own grown-up pace.

**Its mistakes, for training.** When the floor camera catches the AI Camera out (legs it counted
nobody on, or someone it counted where there are no legs), the pond counts it, and during a study
with pictures (`koi-pond study --pictures`) keeps a picture now and then (at most one every 2 minutes,
100 a day) with where the floor camera says the mistake was. On the PC, `train.py` checks each against
the big detector: where they agree, it's a hard example the model learns twice over; where they
don't, the picture is left out.

## Adult controls and play

Run `ssh -L 8765:127.0.0.1:8765 pi@koipond.local 'koi-pond controls'` from the adult computer. Open the private URL printed in the terminal. Stop with Ctrl+C. Commands use the existing service permissions and require noninteractive sudo on the Pi for privileged changes. Keep the SSH tunnel private. Audio off mutes playback only. To disable the microphone set `microphone = false` in `[audio]` and restart.

The dashboard runs on loopback and refreshes every two seconds. Use the same Pi account as the
pond service. `koi-pond live` shows the same local readings. Top detection shows the highest
confidence among accepted boxes. An empty reading can mean no accepted boxes. The privacy
indicator reports automatic picture settings. **Stop study** ends study collection. If you enabled
independent periodic snapshots in the configuration, disable those separately.

Playback controls apply within about one second. Try `koi-pond volume 35`, `koi-pond audio off`
or `koi-pond audio on`. A volume of zero stays silent after unmuting. With microphone input
enabled, `koi-pond sensitivity 80` sets the response to 80% of the default. The range is 10–300%.
`koi-pond clicks play` reserves left click for play. Restore scene changes with `koi-pond clicks next`.
With `next` (the default), left click changes the scene in every scene but the floor test, and right
click plays (pops, bonks, paints...). With `play`, left click plays everywhere and the wheel changes scenes.

Hold the mouse wheel for 1.2 seconds, or left click, to change scenes (in the piano, the toddler scenes and "Find it!", right click plays; in the floor test, left click marks the spot instead). The shrinking bar shows the 15-second lock. Earlier requests are ignored, and `koi-pond scene` says so. Try `koi-pond scene space` and `koi-pond scene piano`. For toy spotlights add `"frisbee"`, `"sports ball"` and `"teddy bear"` to existing `camera.classes`. Recognition depends on the loaded model. Non-person detections show a label or class number.

For a microphone, see [A USB microphone](#a-usb-microphone).

## Optional sensors: three cameras at once

The AI Camera stays the pond's own camera. A Brio and a NoIR can add to it at the same time, each
doing a different job from a different spot:

| Camera | Plugged into | Where | Job |
|---|---|---|---|
| AI Camera | the pond Pi 4's camera port | ceiling, beside the projector lens, looking straight down | tracks everyone, in every scene |
| Brio | the pond Pi 4's blue USB 3 port | a shelf or wall at the middle of one **long** side of the picture, about 1.2-1.5 m up and 1-2 m back, tilted down until the whole picture and everyone's feet are in view | hands and feet (piano, floor test) |
| NoIR | its own Pi (the 3A+): a Pi 4 has one camera port, and the AI Camera has it | low on a side (long or short), 10-20 cm off the floor, looking across it, with an infrared light lighting its view | foot touches, and exactly which way each leg is from it, even with the room dark |

Keep both out of the walking area with the cables taped down, and don't point either at a window or
at the projector lens. Seen from the middle of a long side, the piano's keys run left to right, so a
hand's position along them stays accurate even though it's above the floor.

On the pond Pi there's nothing to switch on: the pond always listens for these helpers, on this Pi
only (UDP port 8766; `[sensors] enabled = false` stops it). Keep the clocks synchronized (both Pis do this by
themselves when online).

**Brio, on the pond Pi.** Install OpenCV (`sudo apt install python3-opencv`) and, for hands and feet,
MediaPipe and its `pose_landmarker_lite.task` model. Show the floor test (`koi-pond scene test`): its
corners are numbered 1 to 4. Then:

```sh
cd /opt/koi-pond
python3 tools/floor_input.py --camera brio --map ~/brio.npy --setup
nice -n 10 python3 tools/floor_input.py --camera brio --map ~/brio.npy --line 0 --pose ~/pose_landmarker_lite.task
```

Setup asks you to tap corners 1, 2, 3 and 4. Without a screen on the Pi it prints a temporary address.
Open it on your phone over trusted Wi-Fi. Anyone with the address on the network can see the camera
picture during setup. Tap the corners and press Save. If saving fails, the old map stays in place.
Check disk space and write permissions, then retry on the same page. New picture clears the taps.
`--camera brio` finds the Brio by name. The helper refuses the camera port used by the AI Camera.
`--line 0` turns off the touch strip, which suits a camera this high.

**NoIR, on its own Pi.** Install Picamera2 and OpenCV (`sudo apt install --no-install-recommends
python3-picamera2 python3-opencv`; leaving out the recommended desktop packages saves the 3A+'s
memory), fetch the two helpers, and give that Pi an SSH key for the pond Pi:

```sh
curl -fsSLO https://raw.githubusercontent.com/DanielLGray/koi-pond/main/tools/floor_input.py
curl -fsSLO https://raw.githubusercontent.com/DanielLGray/koi-pond/main/tools/floor_service.py
ssh-keygen -t ed25519 && ssh-copy-id pi@koipond.local
```

The 3A+ takes the standard (wide, 15-pin) camera cable that comes with the camera, not the
narrow Pi 5 one. Start it sending to the pond:

```sh
python3 floor_input.py --noir --map noir.npy --pipe | ssh pi@koipond.local 'cd /opt/koi-pond && python3 -m koipond.sensors'
```

It doesn't need a map of its own: with no `noir.npy` it sends where it sees legs in its own picture,
and the pond works out where the floor is from them (see "The NoIR maps itself" below). The
quickest way is `koi-pond walk` on the pond Pi. To tap the corners instead, run the same command
with `--setup` first, with the floor test showing (take an infrared-pass filter off for that: it
hides the projection). A camera mounted upside down with no map needs `--upside-down`.

The touch strip is the line at `--line` (default 0.9 of the way down the picture). Run
`koi-pond scene test` and step across it. Look for a TOUCH ring under each foot. Two separated
feet should produce two rings. Test it against shadows and the moving projection. A change
of over 35 grey levels in the room's light pauses touches. If the new light lasts (2-3 seconds,
like a lamp switched off at dusk), the helper learns the floor again in it. Keep the floor clear
for those 60 frames. It also reports the Pi's thermal throttling.

### The AI Camera and the NoIR together

With `fuse = true` under `[sensors]` (the default), the pond uses the two cameras as one
(koipond/fusion.py). Each is good at what the other is bad at:

* The AI Camera sees everyone, but works out where feet are from a box around each person: often
  a hand's width off sideways. The NoIR can't tell how far away a leg is, but it gets the direction
  almost exactly, and it sees a foot land.
* **People move onto their legs.** Where the NoIR sees legs, the AI Camera's person there is moved
  sideways onto them. Their distance stays the AI Camera's. The koi, splashes and glare shield all
  follow the corrected spot.
* **Touches land under the foot.** The NoIR only knows a foot landed somewhere along its line of
  sight. The pond puts the touch where the AI Camera has someone on that line, not out on the touch
  line. With nobody the AI Camera sees there (a crawling toddler it missed), it stays on the line.
* **Nobody vanishes in the dark.** When the AI Camera loses someone, which happens with small
  children in a dim room, they stay on the floor while the NoIR still sees their legs where they
  were. This lasts up to 6 s from the AI Camera's last sighting, so something left standing on the
  floor can't keep a ghost there.
* **A cross-check.** `koi-pond diagnostics` reports how far apart the two cameras put the same
  people (`fusion_gap`). If they keep disagreeing, it suggests calibrating both again.

**It tunes itself.** With `tune = true` under `[sensors]` (the default), the pond learns four
settings for your room while children play. Each moves only on plenty of evidence, part of the way
at a time, inside fixed limits:

| Setting | What it is | How it's learned |
|---|---|---|
| timing (`offset_ms`) | how far apart the two Pis' clocks and frames are | tries timings from -240 to +240 ms on children running about on their own, and keeps the one where their legs line up best with the AI Camera |
| match width (`side`) | how far out sideways the AI Camera usually is | 3.5 times its usual (median) gap for one child on their own: wide enough to catch them, narrow enough not to grab the next child. Gaps that look like noise (a NoIR without its filter seeing the moving picture) never widen it |
| leg spacing (`pair`) | how far apart one child's two legs look | from the same children, so two side by side aren't taken for one |
| hold time (`hold_s`) | how long to keep someone the AI Camera has lost | from how long it takes to find them again; longer when holds keep running out with the legs still there |
| prediction (`gain`) | how much of a straight-line guess to use for where a running child will be when the picture reaches the floor | tries 0 to 1.4 of it, checked against where the NoIR then sees their legs: about 1 for steady walking, less for toddlers who zig-zag (between 0.3 and 1.3) |

It starts from the defaults (0 ms, 0.10, 0.07, 6 s, 1.0), adjusts once a minute, and keeps what it
learned in `fusion.json` through restarts. `koi-pond diagnostics` shows the settings in use
(`fusion_settings`), and suggests checking the clocks if the timing comes out at 150 ms or more.

**The NoIR maps itself.** The helper always sends where it sees each leg in its own picture: the
column, and the row where the foot meets the floor. The pond pairs those with where the AI Camera
puts someone on their own (one child, one pair of legs), or with the stars of `koi-pond walk`
(exact), and works out the NoIR's map from them, the way the floor lidar does (`noir-<name>.json`).
It's used when the helper has no map, when it came from a walk, or once the NoIR has moved. While a
map is learned from people, new pairs keep checking it, and it starts again if they stop agreeing.

**The NoIR referees the AI Camera's threshold.** Where it can see, the NoIR knows when someone is
really there. Legs with nobody the AI Camera counted on them mean the threshold for people is too
high. Someone the AI Camera counts in the NoIR's view with no legs there, or standing a while
without the NoIR ever seeing their legs (a coat on a chair), means it's too low. Once a minute it
moves the threshold for people one step (0.02) towards the one that gets most of both right,
between 0.30 and 0.60, separately for bright and dim light (the camera's own light reading), and
keeps it in `referee.json`. Pets and toys keep `camera.threshold`. Changing `camera.threshold` in
the config starts it again from there.

**It notices when something moved.** If the two cameras keep putting the same people in different
places, or the NoIR's legs stop lining up with anyone for three metrics windows, the pond checks the
AI Camera's alignment the next time the floor is clear (it can put itself right). If that's fine,
it was the NoIR: its own map is learned again, used in place of the helper's from then on
(`low_camera_relearn` in the log; `koi-pond walk` sets it straight away). At most once every half hour.

`koi-pond fusion relearn` forgets all of it (the settings, the thresholds and the NoIR's own map)
and starts again.

### Set the cameras up with a walk

`koi-pond walk` on the pond Pi (or "Set up the cameras" on the phone page) shows nine stars on the
floor, one at a time, and a voice says where next. A grown-up walks to each and stands on it until
it turns green: about two minutes. From that one walk:

* the NoIR gets its map from exact positions (the stars), even with no map of its own;
* the two cameras' tuner gets plenty of one person moving about alone (adjusted at the end);
* the pond learns how big a grown-up looks (as `koi-pond teach adult` does);
* the report says how far off the AI Camera put you at each star, any it couldn't see, which
  stars the NoIR saw your legs at, and what to change: which way to turn a camera, or to
  recalibrate.

`koi-pond walk` waits for it and prints the report; `koi-pond walk last` prints it again (it's in
`walk.json`), and `koi-pond walk stop` ends a walk early. A star nobody reaches in 25 seconds is
skipped, and the walk stops if nobody is seen for a minute. Do one after mounting or moving either
camera.

Since the AI Camera now works out how far along each line of sight someone is, the NoIR's touch line
can sit further out and cover more of the floor: try `--line 0.7` instead of 0.9. The lower the
number, the further out the line (stay below the far wall).

Two things make the NoIR much more reliable:

* **An infrared-pass filter** (850 nm) over its lens. The projected picture moving on the floor is
  visible light, so with the filter the NoIR sees only what the infrared light lights: legs, not
  koi. Without one, the busier scenes can make false touches.
* **Lighting from above.** The infrared light doesn't need to sit beside the camera. Up on the wall
  and aimed down at the NoIR's view, it lights legs well and stays out of a small child's reach and
  eyes. The same goes for the 3A+: only the small camera board has to be low. Put it in a small case
  screwed to the baseboard, or under a heavy piece of furniture, and run a longer camera ribbon
  (1 m is common; test a long one before mounting) up to the Pi in a cord cover.

The two Pis' clocks should agree (they do by themselves when online): the pond pairs the NoIR's legs
with the AI Camera picture taken at the same moment. The tuner learns up to a quarter of a second
of difference, and the SSH relay corrects more than that (see [Looking after itself](#looking-after-itself)).

### Keep optional cameras running

First complete the map and test each helper in the foreground. Stop the foreground process.
On the Pi 4, use the same Python interpreter that can import MediaPipe and OpenCV.

```sh
cd /opt/koi-pond
python3 tools/floor_service.py brio --map ~/brio.npy --pose ~/pose_landmarker_lite.task --boot
systemctl --user status koi-brio.service
```

For a low Brio dedicated to strip touches, replace the pose option with `--line 0.9`.
For the NoIR, keep `floor_service.py` and `floor_input.py` in the same directory on the 3A+,
set up its map and confirm its SSH key works. Run on the 3A+ only

```sh
python3 floor_service.py noir --map ~/noir.npy --host pi@koipond.local --boot
systemctl --user status koi-noir.service
```

The helpers retry eight seconds after an exit or lost connection. The optional `--boot` flag
enables lingering for this user, so their user services start before login. Omit it to start
at login. Use `python3 tools/floor_service.py brio --remove` or `python3 floor_service.py noir --remove`
on the respective machine to remove the helper. Lingering remains enabled.

Keep the floor clear for the first 60 frames. Strip mode learns a minimum width from background
noise, ignoring pixels marked as shadows by OpenCV. Override with `--touch-width 8`, for example.
Increase it if narrow reflections trigger touches. Set `smoothing` and `lead_ms` in `[sensors]`
on the main Pi to adjust pose tracking. Start with 0.55 and 25. Set lead to zero to test overshoot.

In `koi-pond scene test`, left click a spot on the actual touch strip, then step there within
15 seconds. Right click to check a tracked foot instead. Stand on the mark within three seconds.
The first available foot reading after that delay is compared with the mark. Repeat near both ends
and the center. The displayed error includes how accurately the foot was placed.

Use a different `--name` for each helper (1 to 24 characters, default brio or noir). Raw metrics
include those names. Shared diagnostics omit them and flag a sensor type when any camera sending it
falls silent for over three seconds. Camera input can wake a resting floor. During night hours it
only wakes the floor if `rest.night_wakes` is on.

The floor test prompts for hands and feet every five seconds and rings each
one it gets. These show where things are on the floor; a hand held up high lands a little further
away than it is. Measurements use software timestamps through display presentation, excluding
exposure before capture returns and projector processing.

* **iPhone SE** On the Pi run `python3 tools/phone.py HOST CERT.pem KEY.pem` with a LAN hostname and matching TLS certificate trusted by Safari. Restrict TCP 8767 to your LAN. Open the temporary URL, tap Enable motion and allow access. Keep the page awake. A shake sends a timestamped splash. The phone sends no raw motion history. Stop the server after use.
* **Capture** Add `--capture /private/folder` to the camera helper to opt in to up to 100 coarse silhouettes and floor masks per run. No RGB frame or speech is saved by this helper. Treat silhouettes as private. This is separate from the original picture study.

## Floor lidar

A small spinning laser scanner lying on the floor at the edge of the play area, at ankle height,
sees legs themselves to a centimetre or two, ten times a second. The camera has to work out where
feet are from above; the lidar knows. Commercial interactive floors use the same idea.

* Supported: Slamtec RPLIDAR A1, A2 and C1, and LDROBOT LD06/LD19 (and the boards built on them),
  on their USB serial adapters.
* Put it on the floor at one edge of the picture, or a little outside it, so it can see across the
  whole floor. Nothing in front of it should sit in the beam (chair legs are fine: it learns the room).
* Plug it in: the pond finds it (which adapter, and which kind) and uses it
  ([Plugged in, found](#plugged-in-found)).
* It learns where the picture is from the camera: while one person walks about alone, where the
  camera puts them and where the lidar sees them are paired up, and after enough pairs from all
  over the floor (a minute or two of walking around) the mapping is fitted, saved and improved.
  `koi-pond devices --watch` shows how far it has got. Or set it outright, like the radar: show the
  floor test, stand on corner 1 and note the leg positions in `koi-pond devices --watch`, then 2, 3
  and 4, and put them in `floor = [[x1, y1], ...]`.
* Then: the camera's people are put on the legs the lidar sees (`snap`), the piano plays each foot,
  anyone the lidar sees keeps the pond awake, and the floor test shows each leg as a green ring.
* If it's moved, it notices (it stops lining up with the camera) and learns again. `koi-pond lidar
  relearn` starts again by hand.

## Plugged in, found

The optional devices "just work": with `[devices] auto = true` (the default), each one set to
`"auto"` (the default) is used when it's plugged in, and left alone when it isn't.

| Device | How it's found |
|---|---|
| Radar (LD2450), floor lidar (LD06/LD19, RPLIDAR) | each USB serial adapter is listened to at each one's speed until one answers, so both can be plugged in at once (and what each adapter was is remembered) |
| Light sensor (BH1750, TSL2591) | it answers on I2C (I2C has to be on) |
| USB microphone | `arecord -l` lists a USB sound card that records ([A USB microphone](#a-usb-microphone)) |
| USB speaker | `aplay -l` lists a USB sound card that plays (not a microphone's or webcam's headphone socket): the wired sound goes there. If it picks the wrong one, `[audio] output = "default"` keeps the Pi's own output |
| The floor camera (NoIR on its 3A+) | nothing to find: the pond always listens for it |

While it runs, it checks what's plugged in every 30 seconds. When something is plugged in or out, it
restarts at the next quiet moment (nobody about for a minute, or resting) to use it - at most every
10 minutes, so a loose plug can't keep it restarting. A device's `enabled = true` uses it whatever
(it keeps trying), `enabled = false` (or `koi-pond microphone off`) never does. `koi-pond devices`
shows what was found.

## Radar, light sensor and smart plug

Each is optional and works on its own. The radar and the light sensor are found and used when
they're plugged in ([Plugged in, found](#plugged-in-found)); the smart plug needs its address.
`koi-pond devices` shows what each one says right now (`--watch` keeps it on screen).

**Radar (HLK-LD2450).** Knows someone is in the room when the camera can't tell: a dark room, a
child behind the light. It keeps the pond from resting while someone's there, and can wake it.

* Wiring: the radar to a USB serial adapter (3.3 V logic: CP2102 or CH340), adapter into the Pi:
  radar 5V to the adapter's 5V, GND to GND, radar TX to adapter RX, radar RX to adapter TX.
* Mount it on a wall about 1.5 m up, facing the floor, no more than 6 m from the far side.
* Plug it in: the pond finds it, even with a lidar on another adapter.
* It tracks people moving much better than people sitting perfectly still, so someone counts as
  there for `hold_seconds` (60) after it last saw them.
* Optional, so a grown-up on the sofa doesn't keep it awake: show the floor test, run
  `koi-pond devices --watch`, stand on corner 1 and note x and y, then 2, 3 and 4. Put them in
  `floor = [[x1, y1], [x2, y2], [x3, y3], [x4, y4]]`. Then only people on the floor count, and the floor
  test shows a blue RADAR ring where it puts you.

**Light sensor (BH1750 or TSL2591).** Measures the room's light, which the camera can't (it
adjusts its own exposure). The pond logs it and, with `adapt = true`, dims the picture to 70% in
a dark room (less glare) rising to full brightness in a bright one, slowly (over about 20 s).

* Turn on the Pi's I2C first: `sudo raspi-config nonint do_i2c 0`, then `koi-pond update` (it adds
  the pond to the i2c group) and reboot.
* Wiring to the Pi's pins: VIN to 3.3 V (pin 1), GND to pin 6, SDA to pin 3, SCL to pin 5.
* Point it away from the picture (at the ceiling, or out into the room). If it sees the projection,
  dimming the picture darkens its reading, which dims the picture more.
* Wire it up and reboot: the pond finds it and which sensor it is.
  If readings stop, the pond falls back to camera compensation when enabled.

**Smart plug (Shelly).** The projector's power through a Shelly plug on your Wi-Fi, used locally (no
cloud account). The pond logs the projector's watts.

* Set the plug up with the Shelly app, give it a fixed address on your router (or use its
  `shelly...local` name), and leave its login off (Gen2 and later; a Gen1 plug can use `password`).
* `[plug] enabled = true` and `host = "192.168.1.50"`. Check with `koi-pond plug` (also `plug on`,
  `plug off`).
* Enable `night_off = true` only if the projector manufacturer supports cutting power without a
  cool-down cycle and the projector restarts automatically when power returns. Otherwise leave it off.
  The default delay is two minutes. The pond restores power after night hours, a night skip or a
  permitted wake. It leaves a plug that was already off alone.
* After an overnight Pi restart, the pond checks the saved switch-off record before waiting for HDMI.
  If the Pi is waiting for clock sync, `koi-pond night skip` can wake it. Demo and preview runs
  leave the relay alone.
* When the projector comes back on, the pond restarts to set the picture up afresh (as it does
  whenever the projector is switched back on). A key that woke it is remembered across that restart.

## Reviewed labels and hard negatives

Automatic training covers people, cats, dogs, sports balls, frisbees and teddy bears. The default kid/adult estimate uses apparent size. Teach it with `koi-pond teach adult` and `koi-pond teach kid`. For a custom five-class detector, review complete frames and append one JSON object per line to `reviews.jsonl` in the PC data folder. Example records follow.

```json
{"file":"camera-20261219-120000-001.jpg","reviewed":true,"reason":"adult tagged as kid","split":"train","boxes":[["adult",20,30,250,460],["hand",35,90,75,160]]}
{"file":"camera-20261219-130000-002.jpg","reviewed":true,"reason":"empty spotlight","split":"val","boxes":[]}
```

Use pixel corners x1,y1,x2,y2 in 640×480 frames. Label all visible targets. Only confirmed empty frames get empty boxes. Use kid, adult, hand, foot and toy with all five represented in both splits. Hold out different hours and preferably different sessions. The last reviewed record for each file wins. Run `~/koi-gpu/bin/python tools/gpu/reviewed.py ~/koi-pond-data/koipond`. Review per-class validation and export manually. Keep the exported labels file with the model and enable camera.yolo. This supervised option requires your annotations. No trained custom weights are included.

## A Bluetooth speaker (a Google Home)

A Bluetooth speaker plays its sound a fifth to a third of a second late: too late for a splash under
a foot or a piano note, fine for the rest. So with one set up, each scene's background sound (the
koi pond's water, the fireflies' crickets, the space chord, the lava's rumble) and the voice ("Find
the red one!", the setup walk) play on it, and every sound that answers a touch stays on the wired
speaker. While it isn't connected, everything plays on the wired speaker as before.

```
koi-pond speaker pair office   # pairs the speaker whose Bluetooth name has "office" in it
koi-pond speaker test          # says hello on it
koi-pond speaker               # is it connected?
koi-pond speaker off           # everything back on the wired speaker
```

For a Google Home or Nest speaker, put it in pairing mode first: in the Google Home app, touch and
hold the speaker, then Settings > Audio > Paired Bluetooth devices > Enable pairing mode. Its
Bluetooth name is the name it has in the app. `koi-pond speaker pair` with no name lists every
speaker it finds.

The first time, it installs BlueALSA (`bluez-alsa-utils`: Bluetooth audio for ALSA, without a
desktop sound server) and sets it to play to speakers only. It needs Raspberry Pi OS Lite: a desktop
sound server (PipeWire, PulseAudio) can't share Bluetooth audio with it. The pond plays to the
speaker while it's awake or has something to say, and lets go of it while it rests, so the Google
Home is free for anything else then. If it goes away, the pond tries again every 30 seconds (every 5
minutes after ten tries). `speaker_volume` under `[audio]` makes it louder or quieter than the wired
speaker.

Keep it within a few metres of the Pi. The Pi 4's Bluetooth shares its radio with 2.4 GHz Wi-Fi (and
a Bluetooth mouse): Ethernet or 5 GHz Wi-Fi on the pond Pi keeps the sound and the floor camera's
messages smooth.

**Where each kind of sound plays.** Three kinds, each on the wired speaker, the Bluetooth one or both:
the phone page's Sound buttons, `koi-pond speaker mode KIND WHERE`, or `[audio]` background / voice /
touch in the config (the phone's choice wins, kept in `audio-routes.json`).

| Kind | What | Usually |
|---|---|---|
| background | each scene's background sound (water, crickets, the space chord, the lava's rumble) | Bluetooth |
| voice | "Find the red one!", the setup walk, `koi-pond speaker test` | Bluetooth |
| touch | splashes, stomps, pops, chimes, piano notes | wired |

Touch sounds on the Bluetooth speaker come a quarter of a second or so after the foot. With "both",
the background plays on both at once (a slight offset just sounds roomy), and the wired voice waits
for the Bluetooth one, so they speak together: by 0.25 s, or by what `koi-pond speaker test`
measured with the microphone (see below). Whatever is set, everything plays on the wired speaker
while the Bluetooth one isn't connected.

## A USB microphone

Plug it in: within a minute or so (at a quiet moment) the pond restarts and starts listening.

```
koi-pond microphone test   # 15 seconds of what it hears: loudness, claps, shouts, singing
koi-pond microphone off    # never listen, even with one plugged in (auto: back to listening when it is)
```

What it listens for (koipond/hearing.py), 16 ms at a time, against the room's own background noise
(it follows a quieter room at once and a louder one slowly, so a fan or the pond's own background
sound fade into it):

* **A clap, a stomp or a bang**: a sudden, sharp jump with plenty of high frequencies, over again
  within a tenth of a second (a fan or a vacuum cleaner starting isn't). It does what mashing the
  keyboard does: a rain shower on the koi pond, a bubble fountain, every mole up, every firefly
  flashing, the trains hooting and coming along. At most every 1.2 seconds, and not in calm mode.
* **A shout**: a loud voice for a third of a second (a vacuum cleaner is loud, but not a voice):
  the same.
* **Singing or humming**: the note. On the koi pond it makes coloured ripples (the note picks the
  colour and where), in Bubbles it blows bubbles in from the edge, it lights up fireflies (low notes
  on the left, high on the right), sends shooting stars in Space (high notes high), and on the piano
  the key of the note you sang lights up (silently: the piano listens, it doesn't answer back). A
  note that never wavers is a machine (a fridge, mains hum, the space chord) and is ignored.
* **Loudness**, for the scenes that already liked it (more bubbles, planets and shooting stars, the
  sparkles round children).
* **Someone's there**: any of these wakes a resting pond (`mic_wakes`; at night only with
  `night_wakes`).

**Nothing is recorded.** No sound is kept or sent anywhere, and it doesn't listen for words: only
loudness, claps, shouts and the pitch of a note leave the microphone's thread, in memory; the logs
count them (`hearing` in the metrics). While the pond makes a sound itself (a splash, the voice; on
the Bluetooth speaker allowing for its delay) it ignores what it hears, so it never hears itself.

It reads the microphone with `arecord` (alsa-utils), from the first USB microphone `arecord -l`
lists; `[audio] microphone_device` picks another by part of its name. A webcam's microphone counts
too. Unplugged, it looks again every 30 seconds; the nightly checkup says so if it wasn't working
much of the day. `[audio] sensitivity`
(10 to 300%) makes it keener or deafer: 200% hears a clap half as loud.

**It times the Bluetooth speaker.** With the microphone on, `koi-pond speaker test` first beeps on
the wired speaker and then on the Bluetooth one, three times, and the microphone hears when each
arrives: the difference is how much later the Bluetooth speaker plays. It's kept (`speaker.json`),
and the voice on both speakers lines up by it.

## Optional audio example

With consent, run `python3 tools/level_clip.py dim-room.wav` once on a host with sounddevice and a microphone. It takes five seconds of loudness readings and writes a noise clip following the envelope at 100 ms intervals. This preserves changes in volume for testing reactive effects while discarding speech content. It does not preserve pitch or support speech training.
