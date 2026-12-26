"""A USB microphone (koipond/hearing.py), and where each kind of sound plays (sound.py routes)."""
import json
import os
import subprocess
import sys
import time
import types
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")

from koipond import hearing  # noqa: E402
from koipond.hearing import RATE, Analyzer, SpeakerTimer, arrival, find_microphone  # noqa: E402

RNG = np.random.default_rng(3)


def noise(sec, db):
    return RNG.normal(0, 10 ** (db / 20), int(sec * RATE)).astype(np.float32)


def clap(db=-12):
    n = int(0.04 * RATE)
    t = np.arange(n) / RATE
    return (RNG.normal(0, 10 ** (db / 20), n) * np.exp(-t / 0.008)).astype(np.float32)


def voice(sec, f0, db, vib=0.03):
    t = np.arange(int(sec * RATE)) / RATE
    ph = 2 * np.pi * np.cumsum(f0 * (1 + vib * np.sin(2 * np.pi * 5 * t))) / RATE
    x = sum(np.sin(k * ph) / k for k in range(1, 6))
    return (x / np.sqrt(np.mean(x ** 2)) * 10 ** (db / 20)).astype(np.float32)


def listen(parts, a=None, t0=0.0):
    a = a or Analyzer()
    t, out = t0, []
    sig = np.concatenate(parts)
    for i in range(0, len(sig), 256):
        chunk = sig[i:i + 256]
        t += len(chunk) / RATE
        out += [(round(t, 3),) + e for e in a.feed(chunk, t)]
    return out, a


def kinds(events):
    out = {}
    for e in events:
        out[e[1]] = out.get(e[1], 0) + 1
    return out


def bg(sec):
    return noise(sec, -55)


def test_claps_but_not_a_fan_or_a_vacuum_cleaner():
    ev, _ = listen([bg(2)] + [np.concatenate([clap(), bg(0.4)]) for _ in range(4)] + [bg(1)])
    assert kinds(ev) == {"clap": 4}
    assert all(0 < e[2] <= 1 for e in ev)
    ev, _ = listen([bg(2), noise(3, -35), bg(1)])                 # a fan starts: no clap
    assert kinds(ev) == {}
    ev, _ = listen([bg(2), noise(1.0, -15), bg(1)])               # a vacuum cleaner: loud, but no voice
    assert kinds(ev) == {}


def test_singing_gives_its_note_and_a_shout_is_a_loud_voice():
    ev, _ = listen([bg(2), voice(1.5, 262, -28) + bg(1.5), bg(1)])
    notes = [e[2][0] for e in ev if e[1] == "voice"]
    assert kinds(ev) == {"voice": len(notes)} and len(notes) >= 8
    assert all(abs(n - 262) < 8 for n in notes)
    ev, _ = listen([bg(2), voice(1.5, 523, -28) + bg(1.5), bg(1)])
    assert all(abs(e[2][0] - 523) < 15 for e in ev if e[1] == "voice")
    ev, _ = listen([bg(2), voice(1.0, 300, -10) + bg(1.0), bg(1)])
    assert kinds(ev).get("shout") == 1 and kinds(ev).get("voice", 0) >= 4


def test_a_rumble_isnt_singing_and_the_piano_never_gets_a_bad_note():
    # Low noise - a truck going by, footsteps on the floor, the lava scene's own background - only
    # fades slowly: there's no note in it (it used to come out as singing at 1000 Hz, or below zero)
    for width in (60, 150, 400):
        x = np.convolve(RNG.normal(0, 1, 3 * RATE), np.ones(width) / width, mode="same")
        x = (x / np.std(x) * 10 ** (-24 / 20)).astype(np.float32)
        events, _ = listen([bg(1.0), x])
        assert not [e for e in events if e[1] in ("voice", "shout")], width
    brown = np.cumsum(RNG.normal(0, 1, 3 * RATE))
    brown = ((brown - np.convolve(brown, np.ones(2000) / 2000, mode="same")) / 400).astype(np.float32)
    events, _ = listen([bg(1.0), brown])
    assert not [e for e in events if e[1] == "voice"]
    # Every note it gives is a voice's, across the range
    for f0 in (95, 220, 523, 950):
        events, _ = listen([bg(1.0), voice(1.0, f0, -30, vib=0.01)])
        sung = [e[2][0] for e in events if e[1] == "voice"]
        assert sung and abs(float(np.median(sung)) / f0 - 1) < 0.02, f0
    from koipond import config
    from koipond.scenes import make_scene
    piano = make_scene("piano", (960, 540), config.load("/nonexistent.toml"), seed=1)
    piano.now = 5.0
    for bad in (-92.9, 0.0, float("nan"), float("inf")):
        piano.hear("voice", (bad, 0.5))                        # (nothing lights up, and never a crash)
    assert max(piano.lit) < 5.0


def test_an_odd_moment_doesnt_stop_it_listening(tmp_path, monkeypatch):
    raw = tmp_path / "mic.raw"
    clip = np.concatenate([bg(1.0)] + [np.concatenate([clap(), bg(0.4)]) for _ in range(4)] + [bg(0.5)])
    raw.write_bytes((clip * 32767).astype("<i2").tobytes())
    script = tmp_path / "arecord"
    script.write_text(f"#!/bin/bash\nif [ \"$1\" = -l ]; then echo 'card 2: Device [USB PnP Sound Device], "
                      f"device 0: USB Audio [USB Audio]'; exit 0; fi\nexec cat {raw}\n")
    script.chmod(0o755)
    ears = hearing.Ears("", which=lambda n: str(script))
    ears.RETRY_S = 0.3
    real, calls = ears.analyzer.feed, []

    def feed(x, t):
        calls.append(t)
        if len(calls) == 5:
            raise ZeroDivisionError("odd")
        return real(x, t)
    ears.analyzer.feed = feed
    ears.start()
    try:
        end, got = time.monotonic() + 10, []
        while time.monotonic() < end and [e[0] for e in got].count("clap") < 3:
            got += ears.take()
            time.sleep(0.05)
        assert [e[0] for e in got].count("clap") >= 3 and ears.thread.is_alive()
    finally:
        ears.close()


def test_a_hum_that_never_wavers_is_a_machine():
    t = np.arange(int(6 * RATE)) / RATE
    chord = sum(np.sin(2 * np.pi * f * t) for f in (110, 165, 220, 262, 330)).astype(np.float32)
    chord = chord / np.sqrt(np.mean(chord ** 2)) * 10 ** (-28 / 20)
    ev, _ = listen([bg(2), chord + bg(6), bg(1)])
    assert kinds(ev) == {}                                          # (the space scene's chord)
    hum = voice(6, 180, -28, vib=0.0)
    ev, _ = listen([bg(2), hum + bg(6), bg(1)])
    late = [e for e in ev if e[0] > 2 + 1.6]
    assert kinds(late) == {}                                        # (a fridge: quiet after 1.5 s)
    ev, a = listen([bg(2), hum + bg(6), voice(1.5, 300, -28) + bg(1.5)])
    assert any(e[1] == "voice" and abs(e[2][0] - 300) < 10 for e in ev if e[0] > 8)   # (a child, over it)


def test_the_ponds_own_sounds_are_not_heard_and_sensitivity_counts():
    a = Analyzer()
    a.pond_sound(2.0 + 1.0)
    ev, _ = listen([bg(2), clap(), bg(0.5), bg(1)], a)
    assert ev == []
    ev, _ = listen([bg(2), clap(-34), bg(0.5)])                     # (a quiet clap far away)
    assert ev == []
    ev, _ = listen([bg(2), clap(-34), bg(0.5)], Analyzer(sensitivity=3.0))
    assert kinds(ev) == {"clap": 1}


def test_the_loudness_for_the_scenes():
    _, a = listen([bg(1)])
    assert a.level < 0.05
    _, a = listen([bg(1), noise(0.5, -20)], a)
    assert a.level > 0.5


def test_finding_the_usb_microphone():
    out = ("**** List of CAPTURE Hardware Devices ****\n"
           "card 1: Headphones [bcm2835 Headphones], device 0: bcm2835 Headphones [bcm2835 Headphones]\n"
           "card 2: Device [USB PnP Sound Device], device 0: USB Audio [USB Audio]\n"
           "card 3: Mic [Blue Snowball], device 0: Snowball [Snowball]\n")
    run = lambda *a, **k: types.SimpleNamespace(stdout=out)          # noqa: E731
    assert find_microphone("", run) == "plughw:CARD=Device,DEV=0"
    assert find_microphone("snowball", run) == "plughw:CARD=Mic,DEV=0"
    assert find_microphone("nothing", run) is None
    assert find_microphone("", lambda *a, **k: types.SimpleNamespace(stdout="")) is None


def test_ears_read_a_microphone_and_look_again_when_its_unplugged(tmp_path):
    clip = np.concatenate([bg(1.5)] + [np.concatenate([clap(), bg(0.4)]) for _ in range(3)] + [bg(0.5)])
    raw = tmp_path / "mic.raw"
    raw.write_bytes((clip * 32767).astype("<i2").tobytes())
    script = tmp_path / "arecord"
    script.write_text(f"#!/bin/bash\nif [ \"$1\" = -l ]; then echo 'card 2: Device [USB PnP Sound Device], "
                      f"device 0: USB Audio [USB Audio]'; exit 0; fi\necho \"$@\" > {tmp_path}/args\n"
                      f"exec cat {raw}\n")
    script.chmod(0o755)
    ears = hearing.Ears("", which=lambda n: str(script))
    ears.RETRY_S = 0.3
    ears.start()
    try:
        end = time.monotonic() + 10
        got = []
        while time.monotonic() < end and len([e for e in got if e[0] == "clap"]) < 3:
            got += ears.take()
            time.sleep(0.05)
        assert [e[0] for e in got].count("clap") >= 3
        assert "plughw:CARD=Device,DEV=0" in (tmp_path / "args").read_text()
        assert "-r 16000" in (tmp_path / "args").read_text()
        end = time.monotonic() + 5
        while time.monotonic() < end and ears.errors == 0:
            time.sleep(0.05)
        assert ears.errors >= 1                                   # (the stream ended: looked for again)
        h = ears.health()
        assert h["clap"] >= 3 and ears.total["clap"] >= 3 and ears.last_event == "clap"
    finally:
        ears.close()
    assert hearing.Ears("", which=lambda n: None).state == "unavailable"


def test_the_bluetooth_speaker_is_timed_by_the_beeps_it_hears():
    """The wired beep arrives 30 ms after it's played, the Bluetooth one 300 ms: 270 ms later."""
    a = Analyzer()
    played = []
    timer = SpeakerTimer(a, lambda s: played.append(("wired", now[0])), lambda s: played.append(("bt", now[0])))
    now = [10.0]
    stream = []      # (when it reaches the microphone, samples)

    def tone(hz, at):
        t = np.arange(int(0.06 * RATE)) / RATE
        stream.append((at, (0.2 * np.sin(2 * np.pi * hz * t)).astype(np.float32)))
    result = None
    t_feed = now[0]
    while result is None and now[0] < 30:
        n_before = len(played)
        result = timer.step(now[0])
        for who, at in played[n_before:]:
            tone(2000.0 if who == "wired" else 3000.0, at + (0.03 if who == "wired" else 0.30))
        # the microphone: 16 ms at a time, background plus whatever beep is sounding
        while t_feed < now[0] + 0.016:
            x = noise(0.016, -55)
            for at, samples in stream:
                i = int(round((t_feed - at) * RATE))
                if -len(x) < i < len(samples):
                    lo, hi = max(0, i), min(len(samples), i + len(x))
                    x[lo - i:hi - i] += samples[lo:hi]
            t_feed += 0.016
            a.feed(x, t_feed)
        now[0] += 0.016
    assert result["rounds"] == 3 and result["wired_heard"] and result["speaker_heard"]
    assert abs(result["latency_ms"] - 270) <= 25
    assert arrival([(0.0, 1e-9), (0.1, 1e-9)], 0.0) is None


# ----------------------------------------------------------------------------- the scenes
def test_scenes_answer_claps_and_singing():
    from koipond import config
    from koipond.scenes import make_scene
    cfg = config.load("/nonexistent.toml")
    pond = make_scene("koi", (960, 540), cfg, seed=1)
    pond.hear("clap", 0.8)
    assert pond.rain > 0                                           # (a clap: a rain shower, like mashing)
    n = len(pond.ripples)
    pond.hear("voice", (262.0, 0.6))
    assert len(pond.ripples) == n + 1 and pond.counters["sung"] == 1
    piano = make_scene("piano", (960, 540), cfg, seed=1)
    for hz, key in ((261.6, 0), (329.6, 2), (392.0, 4), (440.0, 5), (523.3, 7), (277.0, 0)):
        piano.lit = [-1.0] * 8
        piano.now = 5.0
        piano.hear("voice", (hz, 0.5))
        assert piano.lit.index(max(piano.lit)) == key, hz
    flies = make_scene("fireflies", (960, 540), cfg, seed=1)
    for _ in range(20):
        flies.poke(480, 270)
    flies.hear("voice", (500.0, 1.0))
    assert sum(1 for f in flies.flies if f.boost > 0) >= 2
    bubbles = make_scene("bubbles", (960, 540), cfg, seed=1)
    before = len(bubbles.bubbles)
    for _ in range(10):
        bubbles.hear("voice", (300.0, 1.0))
    assert len(bubbles.bubbles) > before
    space = make_scene("space", (960, 540), cfg, seed=1)
    for _ in range(10):
        space.hear("voice", (300.0, 1.0))
    assert space.trails
    learn = make_scene("learn", (960, 540), cfg, seed=1)
    learn.hear("voice", (300.0, 1.0))                              # (the default: nothing)


# --------------------------------------------------------------------------- where sounds play
class FakeSpeaker:
    def __init__(self, up=True, latency=0.3):
        self.up, self.latency = up, latency
        self.played, self.said, self.music = [], [], "unset"

    def set_awake(self, v):
        pass

    def set_music(self, s):
        self.music = s

    def play(self, samples, volume=1.0):
        self.played.append(samples)

    def say(self, samples, interrupt=True):
        self.said.append(samples)
        return True

    def speaking(self):
        return False

    def level(self):
        return 1.0


def test_each_kind_of_sound_goes_where_its_told():
    from koipond.sound import Sound
    s = Sound({"enabled": True, "microphone": False, "touch": "both", "background": "wired"})
    if not s.effects:
        pytest.skip("no audio here")
    try:
        heard = []
        s.on_play = lambda seconds, outs: heard.append(outs)
        assert s.outputs("touch") == {"wired"}                     # (no Bluetooth speaker: all wired)
        fake = s.speaker = FakeSpeaker()
        assert s.outputs("touch") == {"wired", "speaker"} and s.outputs("background") == {"wired"}
        s.effect("pop")
        assert len(fake.played) == 1 and heard[-1] == {"wired", "speaker"}
        s.set_route("touch", "speaker")
        s.effect("pop")
        assert len(fake.played) == 2 and heard[-1] == {"speaker"}
        s.set_route("touch", "nonsense")
        assert s.routes["touch"] == "speaker"
        s.update("koi")
        assert s.track is s.music["koi"] and fake.music is None
        s.set_route("background", "both")
        s.update("koi")
        assert s.track is s.music["koi"] and fake.music is s.raw["koi"]
        fake.up = False
        assert s.outputs("background") == {"wired"}
        # A piano note follows the touch sounds
        from koipond import sound as sound_mod
        fake.up = True
        notes = []
        sound_mod.play_note(types.SimpleNamespace(play=lambda: notes.append(1)), np.zeros(10))
        assert notes == [] and len(fake.played) == 3              # (touch: speaker only)
    finally:
        s.close()


def test_the_voice_on_both_speakers_lines_up(tmp_path):
    import wave
    from koipond import voice

    def fake_espeak(cmd, **k):
        with wave.open(cmd[cmd.index("-w") + 1], "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(22050)
            w.writeframes(np.zeros(4410, dtype="<i2").tobytes())
    v = voice.Voice(tmp_path / "v", run=fake_espeak, which=lambda n: "/usr/bin/espeak-ng")
    try:
        fake = v.speaker = FakeSpeaker(latency=0.3)
        v.outputs = lambda: {"wired", "speaker"}
        wired = []
        v._wired = lambda text, interrupt: wired.append((text, time.monotonic())) or True
        v._make("Hello")
        t0 = time.monotonic()
        assert v.say("Hello") and len(fake.said) == 1 and wired == []
        assert v.busy()
        while not wired and time.monotonic() - t0 < 2:
            v.tick()
            time.sleep(0.01)
        assert wired and 0.28 <= wired[0][1] - t0 < 0.5           # (the wired copy waits for the Bluetooth one)
    finally:
        v.close()


def test_routes_from_the_phone_page_and_the_command_line(tmp_path):
    from koipond import phone, sound
    assert phone.valid("route", "voice:both") and not phone.valid("route", "voice:loud")
    sound.write_routes(tmp_path, {"voice": "both", "touch": "x", "other": "wired"})
    assert sound.read_routes(tmp_path) == {"voice": "both"}
    state = tmp_path / "state"
    state.mkdir()
    script = (ROOT / "bin/koi-pond").read_text().replace("STATE=/var/lib/koi-pond", f'STATE="{state}"')
    (tmp_path / "cli").write_text(script)
    d = tmp_path / "bin"
    d.mkdir()
    for name, code in {"systemctl": "exit 3", "sudo": 'exec "$@"'}.items():
        (d / name).write_text("#!/bin/bash\n" + code + "\n")
        (d / name).chmod(0o755)
    env = dict(os.environ, PATH=f"{d}:{os.environ['PATH']}")
    r = subprocess.run(["bash", str(tmp_path / "cli"), "speaker", "mode", "touch", "both"], env=env,
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0 and "touch sounds: both" in r.stdout
    r = subprocess.run(["bash", str(tmp_path / "cli"), "speaker", "mode", "voice", "wired"], env=env,
                       capture_output=True, text=True, timeout=30)
    assert json.loads((state / "audio-routes.json").read_text()) == {"touch": "both", "voice": "wired"}
    r = subprocess.run(["bash", str(tmp_path / "cli"), "speaker", "mode"], env=env, capture_output=True, text=True,
                       timeout=30)
    assert "touch: both" in r.stdout and "background: (as in the config)" in r.stdout
    r = subprocess.run(["bash", str(tmp_path / "cli"), "speaker", "mode", "touch", "loud"], env=env,
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 1


def test_the_running_pond_hears_claps_and_wakes_to_a_voice(tmp_path, monkeypatch):
    """The whole loop with a microphone: claps make the koi pond rain; nobody about, it rests, and a
    clap wakes it; the metrics count what was heard."""
    import test_fusion
    from koipond.pond import Pond
    clip = np.concatenate([bg(4.5)] + [np.concatenate([clap(), bg(0.6)]) for _ in range(4)] + [bg(2.0)])
    raw = tmp_path / "mic.raw"
    raw.write_bytes((clip * 32767).astype("<i2").tobytes())
    d = tmp_path / "bin"
    d.mkdir()
    (d / "arecord").write_text("#!/usr/bin/env python3\nimport sys, time\n"
                               "if sys.argv[1:2] == ['-l']:\n"
                               "    print('card 2: Device [USB PnP Sound Device], device 0: USB Audio [USB Audio]'); sys.exit()\n"
                               f"data = open({str(raw)!r}, 'rb').read()\n"
                               "for i in range(0, len(data), 512):\n"
                               "    sys.stdout.buffer.write(data[i:i + 512]); sys.stdout.flush(); time.sleep(0.016)\n"
                               "time.sleep(30)\n")
    (d / "arecord").chmod(0o755)
    monkeypatch.setenv("PATH", f"{d}:{os.environ['PATH']}")
    rains = []
    real = Pond.mash

    def mash(self):
        rains.append(1)
        return real(self)
    monkeypatch.setattr(Pond, "mash", mash)
    _, _, rows, events, _ = test_fusion._run_pond(tmp_path, monkeypatch, seconds=8.0,
                                                  conf="[audio]\nmicrophone = true\n",
                                                  rest="after_minutes = 0.03\n", present=lambda t: False)
    hearing_rows = [r["hearing"] for r in rows if "hearing" in r]
    if not hearing_rows:
        pytest.skip("no audio here (the pond made no sound at all)")
    assert sum(h.get("clap", 0) for h in hearing_rows) >= 3
    rests = [(e["previous"], e["state"]) for e in events if e.get("type") == "rest"]
    assert ("awake", "resting") in rests and ("resting", "awake") in rests      # (rested, then a clap woke it)
    assert rains                                                                  # (and it rained)


def test_the_running_pond_times_the_speaker_on_a_speaker_test(tmp_path, monkeypatch):
    """`koi-pond speaker test` with a microphone: three rounds of beeps, then the result in
    speaker.json (here the stand-in microphone hears nothing, so it says so), then the hello."""
    import signal
    import threading
    import test_fusion
    import test_speaker
    d = test_speaker._aplay(tmp_path, monkeypatch)
    (d / "bluetoothctl").write_text('#!/bin/bash\necho "Connection successful"\n')
    (d / "bluetoothctl").chmod(0o755)
    quiet = tmp_path / "quiet.raw"
    quiet.write_bytes((bg(20) * 32767).astype("<i2").tobytes())
    (d / "arecord").write_text("#!/usr/bin/env python3\nimport sys, time\n"
                               "if sys.argv[1:2] == ['-l']:\n"
                               "    print('card 2: Device [USB PnP Sound Device], device 0: USB Audio [USB Audio]'); sys.exit()\n"
                               f"data = open({str(quiet)!r}, 'rb').read()\n"
                               "for i in range(0, len(data), 512):\n"
                               "    sys.stdout.buffer.write(data[i:i + 512]); sys.stdout.flush(); time.sleep(0.016)\n")
    (d / "arecord").chmod(0o755)
    monkeypatch.setenv("PATH", f"{d}:{os.environ['PATH']}")

    def ask():
        time.sleep(1.5)
        (tmp_path / "speaker-test").write_text("1\n")
        os.kill(os.getpid(), signal.SIGUSR2)
    threading.Thread(target=ask, daemon=True).start()
    _, _, _, events, _ = test_fusion._run_pond(
        tmp_path, monkeypatch, seconds=12.0, conf=f'[audio]\nspeaker = "{test_speaker.MAC}"\nmicrophone = true\n')
    if not [e for e in events if e.get("type") == "speaker"]:
        pytest.skip("no audio here (the pond made no sound at all)")
    timed = [e for e in events if e.get("type") == "speaker_timed"]
    assert len(timed) == 1 and timed[0]["latency_ms"] is None and timed[0]["speaker_heard"] is False
    saved = json.loads((tmp_path / "speaker.json").read_text())
    assert saved["rounds"] == 0 and "t" in saved
    logs = [str(e.get("msg")) for e in events if e.get("type") == "log"]
    assert any("Couldn't time the Bluetooth speaker" in m for m in logs)
