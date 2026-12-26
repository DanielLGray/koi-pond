"""A Bluetooth speaker for the background sounds and the voice (koipond/speaker.py)."""
import json
import os
import subprocess
import sys
import time
import wave
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")

from koipond import speaker as spk  # noqa: E402
from koipond.speaker import Speaker, read_wav, stereo  # noqa: E402

MAC = "AA:BB:CC:DD:EE:FF"


def tone(seconds, f=440.0, amp=0.5):
    t = np.arange(int(spk.RATE * seconds)) / spk.RATE
    return amp * np.sin(2 * np.pi * f * t)


def test_the_mix_fades_background_sounds_and_adds_the_voice():
    s = Speaker(MAC, level=lambda: 1.0, which=lambda n: "/usr/bin/" + n)
    assert not s.mix().any()
    s.set_music(np.full(1000, 0.4))
    first = s.mix()
    assert 0 < abs(first[-1, 0]) < 0.4                       # (fading in)
    for _ in range(25):
        out = s.mix()
    assert out[:, 0] == pytest.approx(0.4, abs=1e-5)         # (in, and looping a 1000-sample loop)
    s.set_music(np.full(1000, -0.2))                          # (a new scene: one out, the other in)
    mixed = [s.mix() for _ in range(25)]
    assert mixed[0][0, 0] == pytest.approx(0.4, abs=0.05) and mixed[-1][:, 0] == pytest.approx(-0.2, abs=1e-5)
    assert s.fading == []
    s.say(np.full(600, 0.3))
    assert s.speaking()
    out = s.mix()
    assert out[0, 0] == pytest.approx(0.1, abs=1e-5) and out[-1, 0] == pytest.approx(0.1, abs=1e-5)
    out = s.mix()
    assert out[87, 0] == pytest.approx(0.1, abs=1e-5) and out[88, 0] == pytest.approx(-0.2, abs=1e-5)
    assert not s.speaking()
    assert not s.say(np.zeros(10)) is False and s.say(np.zeros(10), interrupt=False) is False
    loud = Speaker(MAC, level=lambda: 0.5, which=lambda n: "/usr/bin/" + n)
    loud.say(np.full(600, 0.9))
    assert loud.mix()[0, 0] == pytest.approx(0.45)
    louder = Speaker(MAC, level=lambda: 2.0, which=lambda n: "/usr/bin/" + n)
    louder.say(np.full(600, 0.9))
    assert louder.mix()[0, 0] == 1.0                          # (clipped, never wrapped round)


def test_wav_phrases_become_speaker_samples(tmp_path):
    path = tmp_path / "p.wav"
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        t = np.arange(8000) / 16000
        w.writeframes((0.5 * np.sin(2 * np.pi * 440 * t) * 32767).astype("<i2").tobytes())
    s = read_wav(path)
    assert s.shape == (int(0.5 * spk.RATE), 2) and abs(s).max() == pytest.approx(0.5, abs=0.01)
    assert stereo(np.array([1000, -1000], dtype=np.int16)).shape == (2, 2)


def _bin(tmp_path, scripts):
    d = tmp_path / "bin"
    d.mkdir(exist_ok=True)
    for name, code in scripts.items():
        (d / name).write_text("#!/bin/bash\n" + code + "\n")
        (d / name).chmod(0o755)
    return d


# A stand-in aplay that takes the sound as fast as a real one plays it (22050 frames of 4 bytes a
# second), into a file; LIMIT bytes, then it stops (a speaker going away)
APLAY = """#!/usr/bin/env python3
import os, sys, time
out = open(os.environ["PLAYED"], "ab")
limit = int(os.environ.get("LIMIT", "0") or 0)
if os.environ.get("THERE") and not os.path.exists(os.environ["THERE"]):
    sys.stderr.write("Couldn't get BlueALSA PCM: PCM not found\\n"); sys.exit(1)
n, t0 = 0, time.monotonic()
while True:
    b = sys.stdin.buffer.read(2048)
    if not b:
        break
    out.write(b); out.flush(); n += len(b)
    if limit and n >= limit:
        sys.exit(1)
    time.sleep(max(0.0, t0 + n / 88200 - time.monotonic()))
"""


def _aplay(tmp_path, monkeypatch, **env):
    d = tmp_path / "bin"
    d.mkdir(exist_ok=True)
    (d / "aplay").write_text(APLAY)
    (d / "aplay").chmod(0o755)
    monkeypatch.setenv("PLAYED", str(tmp_path / "played"))
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    return d


def _wait(cond, seconds=8.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


def test_it_streams_while_awake_and_lets_the_speaker_go_when_resting(tmp_path, monkeypatch):
    d = _aplay(tmp_path, monkeypatch)
    _bin(tmp_path, {"bluetoothctl": f'echo "$@" >> {tmp_path}/bt\necho "Connection successful"'})
    popen = subprocess.Popen

    def record(cmd, **k):
        (tmp_path / "args").write_text(" ".join(cmd))
        return popen(cmd, **k)
    monkeypatch.setattr(spk, "IDLE_S", 0.3)
    s = Speaker(MAC, which=lambda n: str(d / n), popen=record).start()
    try:
        assert s.state == "connecting" and not s.up
        s.set_awake(True)
        assert _wait(lambda: s.up)
        args = (tmp_path / "args").read_text()
        assert f"bluealsa:DEV={MAC},PROFILE=a2dp" in args and "-r 22050" in args and "-c 2" in args
        assert f"connect {MAC}" in (tmp_path / "bt").read_text()
        start = (tmp_path / "played").stat().st_size
        s.set_music(tone(1.0))
        assert _wait(lambda: (tmp_path / "played").stat().st_size > start + 60000)
        data = np.frombuffer((tmp_path / "played").read_bytes()[start:], dtype="<i2")
        assert np.abs(data).max() > 1000                       # (the music got there, soon)
        assert start < 88200                                   # (and nothing ran ahead of the speaker)
        s.set_music(None)
        s.set_awake(False)
        assert _wait(lambda: s.state == "idle" and not s.up)    # (resting: the speaker is let go)
        s.say(tone(0.2))                                        # (something to say: back again)
        assert _wait(lambda: s.up)
        assert s.status()["connects"] == 2
    finally:
        s.close()


def test_a_speaker_that_isnt_there_is_tried_again_and_a_dropped_one_noticed(tmp_path, monkeypatch):
    flag = tmp_path / "there"
    d = _aplay(tmp_path, monkeypatch, THERE=str(flag), LIMIT="40000")
    _bin(tmp_path, {"bluetoothctl": 'echo "Failed to connect"; exit 1'})
    s = Speaker(MAC, which=lambda n: str(d / n), retry_s=0.5).start()
    try:
        s.set_awake(True)
        assert _wait(lambda: s.state == "not connected")
        assert not s.up
        flag.touch()                                           # (switched on)
        assert _wait(lambda: s.up)
        assert _wait(lambda: s.status()["drops"] >= 1)         # (aplay stopped after 20 kB: it dropped)
        assert _wait(lambda: s.up)                             # (and it came back)
    finally:
        s.close()
    assert Speaker("", which=lambda n: "/x").state == "off"
    assert Speaker(MAC, which=lambda n: None).state == "unavailable"


class FakeSpeaker:
    def __init__(self):
        self.up, self.awake, self.music, self.said = False, None, "unset", []

    def set_awake(self, v):
        self.awake = v

    def set_music(self, samples):
        self.music = samples

    def say(self, samples, interrupt=True):
        self.said.append(samples)
        return True

    def speaking(self):
        return bool(self.said)

    def level(self):
        return 1.0


def test_the_wired_speaker_hands_the_background_sound_over_and_takes_it_back():
    from koipond.sound import Sound
    s = Sound({"enabled": True, "microphone": False})
    if not s.music:
        pytest.skip("no audio here")
    try:
        fake = s.speaker = FakeSpeaker()
        s.update("koi")
        assert s.track is s.music["koi"] and fake.music is None and fake.awake is True
        fake.up = True
        s.update("koi")
        assert s.track is None and fake.music is s.raw["koi"]          # (on the Bluetooth speaker now)
        s.update("piano")
        assert fake.music is None                                      # (no background sound there)
        s.update(None)
        assert fake.awake is False
        fake.up = False
        s.update("space")
        assert s.track is s.music["space"] and fake.music is None      # (it went away: back on the wire)
    finally:
        s.close()


def test_the_voice_goes_to_the_bluetooth_speaker_when_its_up(tmp_path):
    from koipond import voice

    def fake_espeak(cmd, **k):
        out = Path(cmd[cmd.index("-w") + 1])
        with wave.open(str(out), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(22050)
            w.writeframes((tone(0.3) * 32767).astype("<i2").tobytes())
    v = voice.Voice(tmp_path / "v", run=fake_espeak, which=lambda n: "/usr/bin/espeak-ng")
    try:
        fake = v.speaker = FakeSpeaker()
        fake.up = True
        v._make("Find the red one!")
        assert v.say("Find the red one!") is True
        assert len(fake.said) == 1 and fake.said[0].shape == (int(0.3 * 22050), 2)
        assert v.busy()
    finally:
        v.close()


def test_the_config_takes_only_a_bluetooth_address(tmp_path):
    from koipond import config
    p = tmp_path / "c.toml"
    p.write_text('[audio]\nspeaker = "aa:bb:cc:dd:ee:ff"\nspeaker_volume = 5.0\n')
    cfg = config.load(str(p))
    assert cfg["audio"]["speaker"] == "aa:bb:cc:dd:ee:ff" and cfg["audio"]["speaker_volume"] == 2.0
    p.write_text('[audio]\nspeaker = "Office"\n')
    assert config.load(str(p))["audio"]["speaker"] == ""
    assert "speaker" in config.PRIVATE_SETTINGS["audio"]


# --------------------------------------------------------------------------- koi-pond speaker
def test_koi_pond_speaker_pair_finds_the_google_home_by_name(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    conf = tmp_path / "config.toml"
    conf.write_text("[audio]\nvolume = 80\n")
    d = _bin(tmp_path, {
        "sudo": 'exec "$@"',
        "sleep": "exit 0",
        "pgrep": "exit 1",
        "rfkill": "exit 0",
        "dpkg-query": 'echo -n "install ok installed"',
        "bluealsa": "exit 0",
        "install": "exit 0",
        "tee": f'cat > {tmp_path}/dropin',
        "systemctl": f'echo "$@" >> {tmp_path}/systemctl\nexit 0',
        "bluetoothctl": f'''
echo "$@" >> {tmp_path}/bt
case "$*" in
  devices) printf "Device 11:22:33:44:55:66 Kitchen display\\nDevice {MAC} Office speaker\\nDevice 99:88:77:66:55:44 Mouse\\n" ;;
  "info 99:88:77:66:55:44") echo "	Name: Mouse"; echo "	Icon: input-mouse" ;;
  "info 11:22:33:44:55:66") echo "	Name: Kitchen display"; echo "	Icon: audio-card" ;;
  "info {MAC}") echo "	Name: Office speaker"; echo "	Icon: audio-card"; [ -e {tmp_path}/paired ] && echo "	Paired: yes" ;;
  *pair*) touch {tmp_path}/paired ;;
esac
exit 0'''})
    script = (ROOT / "bin/koi-pond").read_text().replace("APP=/opt/koi-pond", f'APP="{ROOT}"').replace(
        "STATE=/var/lib/koi-pond", f'STATE="{state}"').replace(
        "CONFIG=/etc/koi-pond/config.toml", f'CONFIG="{conf}"').replace("RUN=/run/koi-pond", f'RUN="{tmp_path}"')
    (tmp_path / "cli").write_text(script)
    env = dict(os.environ, PATH=f"{d}:{os.environ['PATH']}")
    r = subprocess.run(["bash", str(tmp_path / "cli"), "speaker", "pair", "office"], env=env, capture_output=True,
                       text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "Pairing with Office speaker" in r.stdout and f"pair {MAC}" in (tmp_path / "bt").read_text()
    assert f"trust {MAC}" in (tmp_path / "bt").read_text()
    assert f'speaker = "{MAC}"' in conf.read_text() and "volume = 80" in conf.read_text()
    assert "-p a2dp-source" in (tmp_path / "dropin").read_text()
    calls = (tmp_path / "systemctl").read_text()
    assert "disable --now bluealsa-aplay.service" in calls and "restart bluealsa.service" in calls
    assert (state / "speaker-test").read_text().strip() == "1"
    (tmp_path / "live.json").write_text(json.dumps({"speaker": "playing"}))
    r = subprocess.run(["bash", str(tmp_path / "cli"), "speaker"], env=env, capture_output=True, text=True, timeout=30)
    assert "Office speaker" in r.stdout and "the pond: playing" in r.stdout
    r = subprocess.run(["bash", str(tmp_path / "cli"), "speaker", "off"], env=env, capture_output=True, text=True,
                       timeout=30)
    assert r.returncode == 0 and 'speaker = ""' in conf.read_text()
    r = subprocess.run(["bash", str(tmp_path / "cli"), "speaker", "pair", "garage"], env=env, capture_output=True,
                       text=True, timeout=60)
    assert r.returncode == 1 and 'No speaker called "garage"' in r.stdout


def test_the_running_pond_plays_its_background_sound_on_the_speaker(tmp_path, monkeypatch):
    """The whole loop, with a speaker set up: the koi pond's water goes to it while awake, and
    `koi-pond speaker test` says hello there once it's connected."""
    import signal
    import threading
    sys.path.insert(0, str(ROOT / "tests"))
    import test_fusion
    d = _aplay(tmp_path, monkeypatch)
    _bin(tmp_path, {"bluetoothctl": 'echo "Connection successful"'})
    monkeypatch.setenv("PATH", f"{d}:{os.environ['PATH']}")

    def ask():
        time.sleep(2.0)
        (tmp_path / "speaker-test").write_text("1\n")
        os.kill(os.getpid(), signal.SIGUSR2)
    threading.Thread(target=ask, daemon=True).start()
    _, _, rows, events, _ = test_fusion._run_pond(tmp_path, monkeypatch, seconds=5.0,
                                                  conf=f'[audio]\nspeaker = "{MAC}"\n')
    states = [e["state"] for e in events if e.get("type") == "speaker"]
    if not states:
        pytest.skip("no audio here (the pond made no sound at all)")
    assert states[:2] == ["connecting", "playing"]
    played = np.frombuffer((tmp_path / "played").read_bytes(), dtype="<i2")
    assert len(played) > 22050 and np.abs(played).max() > 300          # (the water, at least)
    logs = [str(e.get("msg")) for e in events if e.get("type") == "log"]
    assert not [m for m in logs if "speaker" in m.lower() and "Traceback" in m]
    assert any(r.get("speaker", {}).get("state") == "playing" for r in rows)


def test_the_speakers_address_stays_out_of_the_logs():
    from koipond import config, datalog
    cfg = config.load("/nonexistent.toml")
    cfg["audio"]["speaker"] = MAC
    info = datalog.session_info(cfg)
    assert MAC not in json.dumps(info) and cfg["audio"]["speaker"] == MAC
