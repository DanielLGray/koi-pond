# Koi Pond

[Room setup, controls and live GPU training](docs/ROOM.md), including extra cameras (Brio, NoIR), a radar, a light sensor and a smart plug for the projector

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
| `space` | Orbiting planets and meteoroids with shooting stars, a synthesized soundtrack and optional microphone reactivity. |
| `piano` | Eight big keys. Step on one (or click it) to play it. |
| `test` | A floor test pattern for setting up the projector (not in the rotation). |
| `bowling` | A bowling lane with the ten pin-spot dots. **Game mode:** stand on the approach and a ball appears at your feet; walk toward the pins and it rolls at your pace (or wait at the foul line and it bowls itself). Kicking pins, or rolling a real ball the camera can see, counts too. Full 10-frame scoring is kept. **Spots mode** (`bowling.mode = "spots"`): just the lane and numbered pin rings, for standing real toy pins on. |

| ![bubbles](docs/scene-bubbles.png) | ![race](docs/scene-race.png) |
|---|---|
| ![trains](docs/scene-trains.png) | ![bowling](docs/scene-bowling.png) |

### For toddlers

Big targets, nothing to read and nothing to lose: whatever a small child does, something fun happens.

| | |
|---|---|
| `bubblewrap` | The floor is a sheet of bubble wrap. Stomp to pop the cells, snap! They puff back up after half a minute, and when most of the sheet is flat a fresh wave fills it again. |
| `followme` | Stand still and the bubbles float over and circle round you, glowing. Move, and they pop one after another. |
| `colorpop` | Big bubbles in red, yellow, blue and green. The glowing frame round the floor shows the colour to find, and those bubbles sparkle. Each one popped lights a star; five stars and everything bursts into confetti, then a new colour. Other colours still pop. |
| `fireflies` | A dark meadow of blinking fireflies. Stand still and they gather round you and start blinking together. Run and they scatter. Crickets chirp. |
| `paint` | Walking leaves colourful footprints, a colour each; standing still makes a puddle of paint. It fades away over a minute or so. With a mouse, hold the button to draw. |
| `lava` | The floor is lava, with big stepping stones. Hop onto a stone and it lights up with a chime. Step on the lava and it cools to black rock under your feet with a hiss. Stones sink and rise now and then, but never with someone on them. |
| `moles` | Moles pop up out of holes and turn to look at you. Stomp one and it squeaks and sees stars. They stay up a good while and come up near whoever's playing. |
| `learn` | **Find it!** A voice asks for a colour, a shape, a letter or a number ("Find the triangle!"). Stand on it (or click it) and it bursts into stars: "Yes! That's the triangle!" Stand on another and the voice says what that one is and asks again. A hint glows if nobody finds it for a while. It only talks while someone's there. Topics and the voice are in `[learn]`. |

![The toddler scenes](docs/scene-toddlers.png)

Every scene is checked for flashing (photosensitive seizures): nothing on the floor may flash more
than three times a second, the web's accessibility rule (`python3 tools/flashcheck.py`, and a test).
And the bit of picture that would shine in a child's eyes is blacked out (the
[glare shield](docs/ROOM.md#eye-safety-the-glare-shield)).

Switch scenes with `koi-pond scene trains` (or `koi-pond scene next`). The picture fades through black. Changes are limited to one every 15 seconds. A shrinking bar shows the wait. The choice is
remembered after a reboot. To rotate automatically, set `scene.playlist` and `scene.rotate_minutes`.
With a mouse, hold the wheel down for a second to move to the next scene.

## Mouse and keyboard

A Bluetooth (or USB) mouse joins in like a person on the floor. A ring follows it. Leave it still
and the koi come to it, cars steer round it, it pops bubbles, and it can pick up the bowling ball.

| | left click | right click | wheel |
|---|---|---|---|
| `koi` | sprinkle food: the koi race over to eat it | a big splash | stir a whirlpool; koi and lily pads swirl round it |
| `bubbles` | pop a bubble (or blow a new one) | hold to blow a bubble that grows until you let go | a gust: blow bubbles away, or pull them in |
| `race` | turbo for the nearest car, with sparks | put down a traffic cone (click it again to pick it up) | race speed |
| `trains` | the nearest train sounds its horn | call a train down the nearest line | train speed |
| `bowling` | pick up the ball; drag toward the pins and let go to bowl | a fresh rack of pins | steer a rolling ball |

A left click also moves on to the next scene, in every scene, at most once every 15 seconds (a
shrinking bar shows the wait). While that bar is showing, left click does what the table says. In
`piano`, the toddler scenes and `learn`, right click plays: the key, the pop, the bonk, the paint,
the thing to find. Only the floor test keeps left click for itself (it marks the spot).

Use `koi-pond clicks play` to reserve left click for playing, or `koi-pond clicks next` to restore
the default. Hold the **wheel button** for 1.2 seconds to advance the playlist. The same 15-second
limit applies to all controls. Set `input.mouse_next_scene = false` to disable wheel switching. Pair a Bluetooth mouse with
`koi-pond pair-mouse` (put it in pairing mode first). If moving the mouse "up" goes the wrong way on
the floor, set `input.mouse_rotate` to 90, 180 or 270. Check it with `koi-pond scene test`, where each
click shows where it lands.

**The keyboard is for mashing.** Every key is a toy, and the keyboard is mapped onto the floor:
Q splashes at the top left, M near the bottom, and the space bar along the bottom edge. Mash lots of
keys at once and something bigger happens: rain on the pond, a bubble fountain, every car on turbo,
every train's horn. However long it goes on, splashes are capped at 10 a second, and no key can
switch scenes, quit, or open anything.

The Pi itself is kid-proofed too. With a keyboard on the console, key combinations can reboot it
(Ctrl+Alt+Del, Alt+SysRq) or switch the screen to a text console (Alt+F1…F12). The pond switches the
console's keyboard off while it runs, and the installer turns off the reboot combinations and the
keyboard's power and sleep keys. Install with `KOI_KIDPROOF=0` to skip that; the choice is remembered
when you update.

**Grown-ups:** hold **Esc on its own for 3 seconds** for a menu:

* 1–9 and 0: pick one of the first ten scenes (N for the rest)
* T: floor test
* N: next scene
* M: mode
* L: lights: no night hours tonight (press again to undo)
* C: calm mode on / off
* K: square up the picture (1-4 picks a corner, the arrow keys move it, R puts them back, Enter
  keeps it, Esc undoes it)
* D: debug
* S: snapshot
* Q: quit

Mashing closes the menu again.

## Kids and grown-ups

The camera looks straight down, so a grown-up's head and shoulders are much nearer to it than a
child's. From the ceiling, an adult looks two to three times as big. The pond uses that:

* **Grown-ups** get **bigger koi**: the fish nearest an adult grow to 1.5× (`people.adult_fish_size`)
  and shrink back when they swim off. They also get the **weather badge**: a circle floating beside
  them with today's temperature in the middle and the forecast turning slowly round the rim. The rim
  turns, so every word passes the side nearest you the right way up. The middle turns to face you.
  It fades a couple of seconds after you leave.
* **Kids** get koi that come **sooner** (after 1.2 s of standing still instead of 2.5 s; kids can't
  stand still for long) and footsteps that leave **rainbow ripples**. Mashing still works for them.

![Grown-up mode: big koi and the weather badge](docs/grown-ups.png)

The split between kid and grown-up depends on your ceiling height and the camera, so teach it:

```bash
koi-pond teach adult    # a grown-up walks slowly around under the camera for 20 seconds
koi-pond teach kid      # then a child does
koi-pond teach show     # what it learned
```

To decide it yourself, run `koi-pond mode kid` or `koi-pond mode adult`, or pick M in the grown-up
menu. In adult mode the badge floats around the floor even without a camera. `koi-pond mode auto`
goes back to the camera deciding. `koi-pond scene test` labels everyone it sees KID or ADULT, with
their size. `koi-pond stats` shows the sizes it has seen and suggests a better split if the two
groups don't line up with it.

The weather comes from [Open-Meteo](https://open-meteo.com) (free, no account). Your town is
worked out from your internet address, or you can set `weather.place = "Portland, Oregon"` (or
`"45.52, -122.68"`). Temperatures are °F in the US and °C elsewhere (`weather.units`). Check it with
`koi-pond weather`. Without internet, the badge shows the time and date. Only your location is sent,
nothing about the floor or the people on it.

It's built for a **Raspberry Pi 4 (4 GB)** running **Raspberry Pi OS Lite** (headless, no desktop).
The **Raspberry Pi AI Camera** (Sony IMX500) and a **HAPPRUN H1** projector both hang from the
ceiling, pointing down. The camera runs person detection on the sensor itself, and projected fish
never get mistaken for people.

On a Pi 4 the scenes are drawn at 1280×720 with smooth (antialiased) edges, aiming for 60 frames a
second. The camera runs in its own process on a separate CPU core. If the camera crashes, it's
restarted and the scene carries on. The software detects which Pi it's on, so a Pi 3A+ still works
with lighter settings (960×540, 30 fps).

## Resting and night hours

When nobody has been seen and no key or mouse has been touched for 10 minutes, the pond rests.
The picture slowly dims to 30% over about 15 seconds and drops to 10 frames a second. The fish
keep swimming, so it never looks frozen. That keeps a Pi 4 from running hot all day for an empty
room. It wakes in about a third of a second when the camera sees someone (or a pet it's looking
for), a key is pressed, or the mouse is moved. A twitch of a mouse on a shiny floor doesn't count.
Neither does a "person" who hasn't moved at all for the whole 10 minutes, which is usually a coat
on a chair.

```
koi-pond rest            # what it's set to, and what it's doing now
koi-pond rest 20         # rest after 20 minutes instead
koi-pond rest off        # never rest
```

**Night hours** are 7pm to 7am unless you change them. During them the projector shows black.
Most projectors still glow a little on black, so for a truly dark room switch the projector off
too (or put it on a timer plug): the pond notices and carries on when it's back. At 7pm the picture fades out even if someone is playing, with a note on
the floor saying how to wake it. A grown-up can wake it with the keyboard or mouse, for as long as
the rest time (10 minutes, longer if they keep playing). People walking past don't wake it, unless
you set `rest.night_wakes = true`. `koi-pond demo` and `preview` ignore night hours.

```
koi-pond night 8pm-6:30am     # also: 20:00-06:30, "8p to 6:30a"
koi-pond night off
koi-pond night skip           # the kids are up late: no night hours tonight (or menu key L)
koi-pond night resume
```

Night hours use the Pi's clock and time zone. The Pi has no battery clock, so until it has been on
the internet after a boot it doesn't know the time, and night hours wait until it does. Set the time
zone with `sudo raspi-config` (Localisation Options). The installer and `koi-pond doctor` show it,
and the pond picks up a change without a restart.

**Switching the projector off** while the pond runs is fine. It notices within a few seconds, stops
drawing and waits. When the projector comes back, the pond restarts by itself (about 10 seconds) so
the projector gets a fresh picture. If the projector is off when the Pi boots, the pond waits for
it quietly instead of restarting over and over.

## Hardware

| Part | Notes |
|---|---|
| Raspberry Pi 4 Model B, 4 GB | 2 GB is enough too. A Pi 400 or CM4 also works. |
| Official Raspberry Pi 15 W USB-C supply (5.1 V 3 A) | A weaker phone charger causes under-voltage and slowdowns. `koi-pond stats` will tell you. |
| Heatsink or fan case | The Pi sits in a warm spot next to the projector. It slows itself down at 80 °C, which drops the frame rate. |
| Raspberry Pi AI Camera (IMX500) | Use the **standard 15-pin** ribbon cable from the box (the 22-pin one is for a Pi 5). It goes in the port marked CAMERA, between the micro-HDMI ports and the audio jack. The silver contacts face the HDMI ports and the blue side faces the USB ports. |
| HAPPRUN H1 projector | Native 1920×1080 over HDMI. The Pi draws at 1280×720 and its GPU scales up to 1080p. |
| **Micro-HDMI to HDMI cable** | The Pi 4 has two micro-HDMI ports. Use **HDMI 0**, the one next to the USB-C power socket. |
| Ceiling mounts | |

### Mounting

* Point both straight down, with the camera right beside the projector lens. The camera's field of
  view (about 66°×52°) is wider than the projector's image, so from there it sees the whole pond.
* The AI Camera's focus is manual: turn the lens until the floor is sharp.
* Leave the projector's keystone at 0. The default assumes a ceiling projector mounted upside down,
  so both `flip_x` and `flip_y` start enabled. Use `koi-pond orientation normal` for a normal mount.
  Calibration still determines how the camera and projection line up.
* The H1 is a tabletop projector, so keep its vents clear when it points down. If it runs hot, mount it level
  and bounce the image off a 45° mirror. Calibration copes with that too.
* Dim room light makes the pond look best and helps calibration.
* Leave room for air around the Pi. If it's in a box on the ceiling, give the box vents or use a fan case.

## Projecting onto a wood floor

Hardwood is a hard surface for a projector. It's mid-brown, so it soaks up most blue light and a
lot of green. Whites come out tan, blues and purples go dark, thin lines vanish into the grain, and
any projected "background" only makes the wood look greyer. `floor.surface = "hardwood"` is set
up for this (the default, `"carpet"`, does the same and also softens the picture's edges and uses
heavier text):

* **Black surround.** The floor shows through and only the moving things are lit.
* **Bold shapes.** Fish, cars, trains and balls get light rims, lines are twice as thick, and the koi
  are bigger and brighter.
* **Lit road and track bed** instead of dark asphalt and grass, so the track reads as a lighter band.
* **Bowling as markings only.** Your floor is the lane.

![Before and after on a wood floor](docs/floor-hardwood.png)

What helps most, in order:

1. **A darker room.** Room light washes out a projector far more than anything else.
   `koi-pond calibrate` now measures the contrast on your floor and tells you if the room is too bright.
2. **A smaller picture.** The same light spread over a smaller area is brighter: half the width is
   about four times as bright. Mount the projector lower, or zoom in if it can.
3. **A mat where people play.** A light grey or white *matte* rug, vinyl mat or foam play mat is two
   to three times brighter than wood. If you use one, set `floor.surface = "white"` (or `"light"`).
   Matte beats glossy: a shiny finish bounces the light straight back up at the projector, not
   toward you.
4. **Projector settings.**
   * Use the brightest picture mode, turn brightness up full, and switch eco mode off.
   * Choose a cool colour temperature to offset the warm wood.
   * Set keystone to 0, because digital keystone costs brightness and sharpness.
5. **`koi-pond scene test`.** This projects a floor test pattern:
   * grey steps, to show which levels you can actually see on your floor
   * colour swatches
   * line widths
   * focus targets
   * a ring that follows you, to check the calibration

Keep a little light in the room. The AI Camera needs some light to see people. The projection
itself lights them, so a dim room is fine, but a pitch-black one isn't.

## Install

1. Flash **Raspberry Pi OS Lite (64-bit)** for the Raspberry Pi 4 with Raspberry Pi Imager. In the
   Imager settings, set a username, Wi-Fi and **enable SSH**.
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
   outline shows the area the camera can see. After that, the pond keeps itself lined up: it follows a
   knocked camera, and when the floor is empty it re-checks the dots now and then and realigns if
   the camera or projector has moved ([Staying lined up](docs/ROOM.md#staying-lined-up)).

To update, run the same `curl` line again or `koi-pond update`. Either one refreshes the service and
settings too, and only runs apt if a package is missing.
For automatic rollback, use `koi-pond update`. It saves the previous commit and service file,
then waits up to two minutes for a fresh health check. If installation or startup fails, it
restores both and checks the previous version again. A failed update returns an error even
when recovery succeeds. OS packages and settings are outside this rollback.

## Commands

| | |
|---|---|
| `koi-pond scene [name]` | Show or switch the scene: `koi`, `bubbles`, `race`, `trains`, `bowling`, or `next`. |
| `koi-pond mode [auto\|kid\|adult]` | Who's playing. `auto` lets the camera tell kids from grown-ups. |
| `koi-pond rest [minutes\|off]` | Dim and slow down after this long with nobody around (default 10 minutes). |
| `koi-pond night [7pm-7am\|off\|skip\|resume]` | Dark during these hours (default 7pm-7am); a key or the mouse still wakes it. `skip`: not tonight. |
| `koi-pond teach adult\|kid` | Measure how big a grown-up and a kid look from your ceiling (20 s each). |
| `koi-pond pair-mouse` | Pair a Bluetooth mouse. |
| `koi-pond speaker [pair NAME\|test\|off]` | A [Bluetooth speaker](docs/ROOM.md#a-bluetooth-speaker-a-google-home) (a Google Home...) for the background sounds and the voice; splashes and piano notes stay on the wired speaker. |
| `koi-pond speaker mode [KIND WHERE]` | Where background, voice and touch sounds play: `wired`, `speaker` or `both` (also on the phone page). |
| `koi-pond weather [place]` | Check the badge's weather, and where it thinks you are. |
| `koi-pond status` / `logs` | Is it running? Follow the log. |
| `koi-pond calibrate` | Line up the camera with the projection. |
| `koi-pond align` | Check 12 dots when the floor is clear and realign if needed. |
| `koi-pond verify` | Measure drift at five points without replacing the map. |
| `koi-pond walk [stop\|last]` | [Set the cameras up together](docs/ROOM.md#set-the-cameras-up-with-a-walk): a grown-up walks to nine stars on the floor (about 2 minutes), then it says what to change. |
| `koi-pond fusion relearn` | Forget what the AI Camera and NoIR learned for this room, and learn it again. |
| `koi-pond checkup [now\|relearn]` | [Last night's checkup](docs/ROOM.md#looking-after-itself) and what the pond has learned by itself. `now`: today so far. `relearn`: forget what's usual for the cameras. |
| `koi-pond realign` | Restart into geometry and color calibration. Clear the floor first. |
| `koi-pond profile undo` | Restore the previous automatic backup and restart a running pond. |
| `koi-pond live` | Current local dashboard readings, including training when available. |
| `koi-pond controls` | [Private dashboard over SSH](docs/ROOM.md#adult-controls-and-play). |
| `koi-pond volume 50` | Set playback volume to 50% during play. |
| `koi-pond sensitivity 80` | Set microphone sensitivity to 80% if enabled. |
| `koi-pond microphone [on\|auto\|off\|test]` | A [USB microphone](docs/ROOM.md#a-usb-microphone): used when it's plugged in; claps, shouts and singing make the scenes react, and a voice wakes the pond. Nothing is recorded. |
| `koi-pond calm [on\|off\|auto]` | [Calm mode](docs/ROOM.md#calm-mode): slower, dimmer, quieter, only the gentle scenes. `auto` follows `calm.enabled` and `calm.hours`. |
| `koi-pond phone [on\|off\|link\|new-link]` | [Pond controls on a phone](docs/ROOM.md#the-phone-page) on your home Wi-Fi. `on` shows the link and a QR code. |
| `koi-pond alerts [topic\|off\|test]` | [Notes to your phone](docs/ROOM.md#alerts-on-your-phone) (ntfy app) when the pond needs a grown-up. |
| `koi-pond keystone [reset]` | [Square up a trapezoid picture](docs/ROOM.md#squaring-up-the-picture). Adjust with the grown-up menu's K or the phone page. |
| `koi-pond lidar relearn` | Forget where the [floor lidar](docs/ROOM.md#floor-lidar) thinks the picture is, and learn it again. |
| `koi-pond preview` | Run in the foreground with detection circles and fps drawn on the floor. |
| `koi-pond demo [scene]` | Pretend visitors, no camera. Good for checking the projector. |
| `koi-pond test-camera` | Print detections in the terminal while you walk under the camera: USED (the koi react), KEPT (someone already seen, at a lower score), PICT (a pet or toy on the picture itself, ignored). |
| `koi-pond diagnostics` | [AI troubleshooting JSON](docs/DIAGNOSTICS.md) with aggregate measurements and suggested checks. |
| `koi-pond stats` | Summary of the data logs (frame rate, temperature, visitors, detections), with tuning suggestions. |
| `koi-pond study [days\|off] [--pictures]` | Log much more for a while (default 14 days), to share with `koi-pond report`. |
| `koi-pond snapshot` | Save what the projector shows and what the camera sees, right now. |
| `koi-pond report` | Bundle logs and system info into one file to share when asking for help. |
| `koi-pond config` | Edit settings, then restart. A mistake in the file is shown straight away; the pond keeps the last settings that worked until it's fixed. |
| `koi-pond doctor` | Check the camera, display, packages and permissions. |
| `koi-pond update` / `uninstall` | `update` goes back to the version before by itself if the new one doesn't start properly. With `[update] overnight = true` it [updates itself at night](docs/ROOM.md#updates-that-go-wrong), and goes back if anything got worse. |

Installer options are environment variables: `KOI_USER`, `KOI_REPO`, `KOI_BRANCH`, `KOI_NO_START=1`,
`KOI_KIDPROOF=0` (leave the keyboard combinations alone), and `KOI_HDMI=1920x1080@60`. That last one forces the HDMI mode at boot (`KOI_HDMI=auto` removes it again), so the pond still appears if the
projector is switched on after the Pi.

## Settings

All settings are in `/etc/koi-pond/config.toml` (see [`config.example.toml`](config.example.toml)).
These are the ones you're most likely to change:

* `floor.surface`: `carpet` (the default), `hardwood`, `dark`, `light` or `white`. It sets the backdrop, rims,
  line thickness and colours for what you project onto (see above).
* `input.*`: `kid_proof`, `mouse_rotate`, `mouse_speed`, `effects_per_second` (see Mouse and keyboard).
* `rest.*`: `after_minutes`, `brightness`, `fps`, `night` and `night_wakes` (see Resting and night hours).
* `people.*` and `weather.*`: the kid/grown-up split, how big the grown-ups' koi get, and the
  weather badge's place, units and size.
* `display.profile`: `auto` picks settings for your Pi. A Pi 4 gets 1280×720, up to 60 fps,
  antialiasing, and the camera in its own process at 30 fps. A Pi 3 gets 960×540, 30 fps and a
  camera thread at 15 fps. Any of those can be overridden in the config file.
* `pond.background_brightness` (default 0.55) and `pond.fish_brightness` (default 1.2): dark water
  and bright koi read best from a projector. Raise or lower them to suit your floor and room light.
* `pond.style = "dark"` gives a black background, so the fish appear to swim on your actual floor.
* `pond.fish`, `pond.fish_size`, `pond.lily_pads`
* `camera.threshold`: person detection is trained mostly on side-on photos, so from straight overhead
  it's less confident. Try `0.25`–`0.3` if people aren't picked up. Once someone has been seen, a
  weaker score keeps them, close to where they were (`camera.keep_threshold`, 0.25), so someone
  sitting still stays one visitor instead of arriving again every time the score wobbles.
* `camera.detector = "motion"` is the fallback: CPU motion detection, which works from any angle. The
  pond ignores motion where it is drawing fish or ripples, so it doesn't chase its own projection.
  Motion detection can't see someone who stops moving. It assumes they're still there (for up
  to `camera.motion_hold_seconds`, 20 s) until it sees them move again, so the koi still come.
* `camera.classes`: the scenes react to people, cats, dogs and balls by default.
* Koi flocking:
  * `behaviour.calm_seconds` (2.5): how long you stand still before the boldest koi come.
  * `behaviour.flock_seconds` (6): how much longer until every koi has joined them.
  * `behaviour.curiosity` (0.5): the share of koi that come straight away.
* Each scene has its own section, `[bubbles]`, `[race]`, `[trains]` and `[bowling]`, for counts,
  speeds and modes.

## Logs and data

The pond keeps logs in `/var/lib/koi-pond/logs`. The optional GPU workflow copies them to your Linux PC.

* **Events:** sessions (with version, config and calibration), each visitor (how long they stayed,
  whether they stood still, how many koi came to them, kid or grown-up and how big they looked),
  mouse sessions, keyboard mashing (how long, how many keys), mode changes, lessons, weather
  fetches, camera status changes, and every warning and error with its traceback.
* **Metrics every 15 s:** frame rate and frame-time percentiles, CPU temperature, under-voltage and
  throttling flags, memory, CPU use, camera and detection rates, keys, clicks and wheel turns, and
  how long it spent awake, resting, in night hours and with the projector off.
* **Detections:** raw camera detections, including ones just below the threshold, so the threshold
  can be tuned from real data.

The logs rotate daily and are gzipped. They're kept for 6 months (`datalog.keep_days = 180`), in at
most 2% of the SD card: about 2.5 GB on a 128 GB card, 650 MB on a 32 GB card, never less than
200 MB or more than 4 GB (`datalog.max_mb = 0` means "size it to the card"; set a number of MB to
choose yourself). The oldest go first when the space is used up, and the logs also give way if the
card ever gets within 1 GB of full. `koi-pond doctor` shows how much they use. Camera images are off
unless you turn on `datalog.snapshots` or run `koi-pond snapshot`. Run `koi-pond stats` for a summary
with suggestions. For AI troubleshooting, use [the diagnostics summary](docs/DIAGNOSTICS.md).
The fuller `koi-pond report` archive can include private activity records and device details.
[docs/DATA.md](docs/DATA.md) lists every field.

Always logged as well: the room's light as the camera measures it (once a minute), the whole Pi's
CPU use (the camera's process included), how much is written to the SD card, the Wi-Fi signal,
and keyboards and mice coming and going (a Bluetooth mouse dropping out).

### Study mode: lots of logs for a while, to tune it

For the first couple of weeks, turn the logging right up and share the result:

```
koi-pond study 14              # two weeks of detailed logs
koi-pond study 14 --pictures   # ...with small grey camera pictures too (see below)
koi-pond study                 # is it on, and how much is logged so far
koi-pond study off             # stop early
koi-pond report                # then: one file to attach to a chat (kept under 25 MB)
koi-pond report --with-images  # ...including the pictures
```

While it's on, the pond logs camera detections 10 times a second (instead of 2), including weak
ones it ignores, so the "how sure before it's a person" setting can be tuned. It also logs
performance every 5 seconds and each visitor's path across the floor. With `--pictures` it saves a
camera picture and the projected frame when someone arrives (at most every 2 minutes), and one
every 5 minutes whether or not it sees anyone (that's how a check finds people it missed). Pictures are the most useful thing for tuning detection, but
they show your room and whoever is in it. The GPU workflow copies them to the PC. The report archive includes them only with
`--with-images`.

At expiry the camera stops study captures immediately. The service restarts to return to ordinary
logging. Explicit snapshots and independently configured periodic capture remain separate settings.
A study may use up to 10% of the SD card (about 12 GB on a
128 GB card). That room stays reserved for 30 days afterwards, so the data is still there when
you make the report. The report covers the whole study. If that's more than 25 MB, detections
and pictures are thinned out evenly to fit, and `README.txt` inside says so. `--max-mb` changes
the limit and `--days` the period.

### Checking the camera on your own GPU

A Linux PC with an NVIDIA card can copy the study from the Pi every night over SSH, run a much
bigger detector over the pictures, and write a one-page summary of numbers: the best
`camera.threshold`, who gets missed, and where made-up people appear. It can also train a model
on your own floor for the AI Camera. Pictures never leave your two machines. See
[docs/GPU.md](docs/GPU.md) and `tools/gpu/`.

## How it works

```
IMX500 sensor ──boxes──▶ camera process ──pipe──▶ homography ──▶ tracker ──▶ pond sim ──▶ pygame ──▶ KMS/DRM ──▶ HDMI ──▶ H1
 (MobileNet-SSD on-chip)   (picamera2)   (calibration)  (who's still,  (koi, ripples,  (no X/Wayland
                                                         who's moving)   lily pads)      needed)
```

* `koipond/scenes/`: the other scenes. `common.py` has the shared parts: the base class, smooth
  spline paths for the tracks, and particles.
* `koipond/koi.py`: each koi is a chain of spine points that follows its head, with a travelling
  wave for the tail beat. It has nine varieties (kohaku, sanke, showa, tancho, ogon and more).
* `koipond/pond.py`: the pre-rendered pond floor, ripples, drifting lily pads, and the reactions to people.
* `koipond/camera.py`: IMX500 detection (or motion detection), mapped into pond pixels. It runs in
  its own process on a Pi 4 (`CameraProcess`) or as a thread on a Pi 3 (`CameraWorker`).
* `koipond/hardware.py`: Pi model detection and the per-model defaults.
* `koipond/calibrate.py` + `geometry.py`: the projected-dot calibration and the homography.
* `koipond/display.py`: full-screen output on the Lite console through SDL's `kmsdrm` driver, scaled by the GPU.
* `koipond/inputs.py` + `console.py`: the mouse as a visitor, the kid-proof keyboard, the grown-up menu,
  and muting the text console's keyboard.
* `koipond/people.py`: kid or grown-up from apparent size, the modes, and `teach`.
* `koipond/weather.py` + `badge.py`: Open-Meteo in a background thread, and the floating badge.
* `koipond/datalog.py`, `stats.py`, `report.py`: the data logs, the summary, and the shareable bundle.
* `koipond/aligncheck.py`: the alignment check, which also times the projector. `lag.py` and the
  tracker's `predict` draw people where they'll be when the light lands.
* `koipond/glare.py`: the glare shield. `keystone.py`: squaring up the picture.
* `koipond/lidar.py`: the floor lidar (RPLIDAR and LD06 streams, legs, learning the floor).
* `koipond/calm.py`, `voice.py`, `scenes/learn.py`: calm mode, the voice and the "Find it!" game.
* `koipond/phone.py`, `alerts.py`: the phone page and phone alerts.
* `tools/flashcheck.py`: every scene's flashing, against the photosensitive-seizure rule.

## Troubleshooting

* **Nothing on the projector.** Check `koi-pond logs`. "No connected projector - waiting" means the
  projector is off or unplugged; the pond starts as soon as it's on. If it's dark only at certain
  times, check `koi-pond night`. On a Pi 4, `koi-pond doctor` lists both micro-HDMI
  ports and which one is connected. The app finds the right one by itself. If the picture still never
  appears, reinstall with `KOI_HDMI=1920x1080@60` (add `KOI_HDMI_PORT=HDMI-A-2` if you're on the
  second port) and reboot.
* **Camera not found.** Run `koi-pond doctor`. Re-seat the ribbon cable (silver contacts facing the
  HDMI port) and reboot. The first start after boot can take a minute or two while the neural network
  firmware uploads to the camera.
* **Fish don't react.** Run `koi-pond test-camera` and walk under the camera. If nothing is printed,
  lower `camera.threshold` or switch to `detector = "motion"`. If detections show up in the wrong place, run
  `koi-pond align` (or `koi-pond calibrate`). If they're off toward the edges, set `camera.height_m`
  (a projector and camera on a wall: see [ROOM.md](docs/ROOM.md#projector-and-camera-on-a-wall)).
* **Mouse does nothing.** `koi-pond doctor` lists the input devices and Bluetooth mice. A trusted
  mouse reconnects by itself after a reboot; if it was paired while the pond was running and the
  ring doesn't appear, `koi-pond restart`. Mice go to sleep: click to wake them.
* **Everyone counts as a kid (or a grown-up).** Run `koi-pond teach adult` and `koi-pond teach kid`,
  then `koi-pond scene test` to see the labels.
* **No weather badge.** It only shows beside grown-ups (or in `koi-pond mode adult`). Run
  `koi-pond weather` to check the internet and the place.
* **Choppy.** The frame rate drops by itself (60 → 30 → 20) when the Pi can't keep up, then tries
  60 again later. Each change is logged, and `koi-pond stats` shows how often it happened and in
  which scene. If it keeps happening, check the temperature and power supply under `Health` in
  `koi-pond stats`, or set `display.fps = 30`. On a Pi 3A+, lower `pond.fish` or set the canvas to 800×450.

## Develop on a laptop

```bash
pip install pygame numpy pytest pillow opencv-python
python3 -m koipond run --windowed --demo      # the mouse and keys work as on the Pi
python3 -m koipond run --windowed --scene race   # hold Esc 3 s for the menu (or set input.kid_proof = false)
python3 -m pytest tests                       # includes an end-to-end calibration with a simulated camera
python3 tools/screenshots.py /tmp pond.fish_brightness=1.4   # re-render the README images with other settings
```

MIT licensed.
