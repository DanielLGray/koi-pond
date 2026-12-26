"""What's plugged in (koipond/detect.py): found by itself, used, and a restart when it changes."""
import json
import os
import sys
import time
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from koipond import config, detect  # noqa: E402
from test_devices import frame  # noqa: E402
from test_lidar import ld_bytes, room_scan, rp_bytes  # noqa: E402


class Device:
    """A stand-in USB serial adapter: a radar (talks at 256000), an LD06 (230400), an RPLIDAR
    (115200, only once asked to scan), or nothing."""

    def __init__(self, kind):
        self.kind = kind


def fake_serial(devices):
    opened = []

    class Serial:
        def __init__(self, port, baud, timeout=0.1):
            dev = devices.get(port)
            if dev is None:
                raise OSError("no such port")
            self.dev, self.baud, self.buf = dev, baud, bytearray()
            self.dtr = True
            opened.append((port, baud))
            if dev.kind == "radar" and baud == 256000:
                self.buf += frame((100, 2000, 0)) * 4
            elif dev.kind == "ld06" and baud == 230400:
                self.buf += ld_bytes(room_scan())[:600]

        def write(self, data):
            if self.dev.kind == "rplidar" and self.baud == 115200 and data[:2] == bytes([0xA5, 0x20]):
                self.buf += rp_bytes(room_scan())[:400]
            return len(data)

        def reset_input_buffer(self):
            self.buf.clear()

        def read(self, n):
            if not self.buf:
                time.sleep(0.005)
                return b""
            out = bytes(self.buf[:n])
            del self.buf[:n]
            return out

        def close(self):
            pass
    return types.SimpleNamespace(Serial=Serial), opened


def test_each_serial_adapter_is_recognised_by_how_it_talks():
    devs = {"/dev/ttyUSB0": Device("radar"), "/dev/ttyUSB1": Device("ld06"), "/dev/ttyUSB2": Device("rplidar"),
            "/dev/ttyUSB3": Device("something else")}
    mod, _ = fake_serial(devs)
    assert detect.probe_serial("/dev/ttyUSB0", mod, 0.3) == "radar"
    assert detect.probe_serial("/dev/ttyUSB1", mod, 0.3) == "ld06"
    assert detect.probe_serial("/dev/ttyUSB2", mod, 0.3) == "rplidar"
    assert detect.probe_serial("/dev/ttyUSB3", mod, 0.3) is None
    assert detect.probe_serial("/dev/gone", mod, 0.3) is None


def test_a_scan_finds_a_radar_and_a_lidar_at_once_and_remembers_them(tmp_path, monkeypatch):
    by_id = {"/dev/serial/by-id/usb-1a86_USB_Serial-if00-port0": Device("ld06"),
             "/dev/serial/by-id/usb-Silicon_Labs_CP2102-if00-port0": Device("radar")}
    mod, opened = fake_serial(by_id)
    cfg = config.load("/nonexistent.toml")
    monkeypatch.setattr(detect, "light_sensor", lambda bus=1: "bh1750")
    cards = ("card 1: Headphones [bcm2835 Headphones], device 0: bcm2835 Headphones [bcm2835 Headphones]\n"
             "card 2: Device [USB PnP Sound Device], device 0: USB Audio [USB Audio]\n")
    run = lambda cmd, **k: types.SimpleNamespace(stdout=cards)       # noqa: E731
    found = detect.scan(cfg, tmp_path, mod, run, ports=sorted(by_id))
    assert found["radar"] == "/dev/serial/by-id/usb-Silicon_Labs_CP2102-if00-port0"
    assert found["lidar"] == ("/dev/serial/by-id/usb-1a86_USB_Serial-if00-port0", "ld06")
    assert found["light"] == "bh1750"
    assert found["microphone"] == found["output"] == "plughw:CARD=Device,DEV=0"
    saved = json.loads((tmp_path / "plugged.json").read_text())
    assert saved["serial"]["/dev/serial/by-id/usb-Silicon_Labs_CP2102-if00-port0"] == "radar"
    opened.clear()
    again = detect.scan(cfg, tmp_path, mod, run, ports=sorted(by_id))
    assert again == found                                             # (remembered: each asked as what it was first)
    assert sorted(opened) == sorted([("/dev/serial/by-id/usb-Silicon_Labs_CP2102-if00-port0", 256000),
                                     ("/dev/serial/by-id/usb-1a86_USB_Serial-if00-port0", 230400)])
    # Moved: the lidar on the adapter the radar was on, and the other way round
    by_id["/dev/serial/by-id/usb-1a86_USB_Serial-if00-port0"].kind = "radar"
    by_id["/dev/serial/by-id/usb-Silicon_Labs_CP2102-if00-port0"].kind = "ld06"
    moved = detect.scan(cfg, tmp_path, mod, run, ports=sorted(by_id))
    assert moved["radar"] == "/dev/serial/by-id/usb-1a86_USB_Serial-if00-port0"
    assert moved["lidar"] == ("/dev/serial/by-id/usb-Silicon_Labs_CP2102-if00-port0", "ld06")
    by_id["/dev/serial/by-id/usb-1a86_USB_Serial-if00-port0"].kind = "ld06"
    by_id["/dev/serial/by-id/usb-Silicon_Labs_CP2102-if00-port0"].kind = "radar"
    # Switched off in the config: not looked for
    cfg["radar"]["enabled"] = False
    cfg["lidar"]["enabled"] = True
    cfg["audio"]["microphone"] = False
    cfg["audio"]["output"] = "default"
    found = detect.scan(cfg, None, mod, run, ports=sorted(by_id))
    assert "radar" not in found and "lidar" not in found and "microphone" not in found and "output" not in found
    assert detect.wants("auto") == "auto" and detect.wants(True) is True and detect.wants(False) is False


def test_the_config_takes_auto_true_or_false_for_a_device(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text('[radar]\nenabled = true\n[light]\nenabled = false\n[lidar]\nenabled = "maybe"\n'
                 '[audio]\nmicrophone = "auto"\noutput = "plughw:CARD=X,DEV=0"\n')
    cfg = config.load(str(p))
    assert cfg["radar"]["enabled"] is True and cfg["light"]["enabled"] is False
    assert cfg["lidar"]["enabled"] == "auto"                       # (not a choice: the default)
    assert cfg["audio"]["microphone"] == "auto" and cfg["audio"]["output"] == "plughw:CARD=X,DEV=0"
    assert cfg["sensors"]["enabled"] is True and cfg["devices"]["auto"] is True


def test_something_plugged_in_or_out_is_noticed():
    state = {"fp": ("a",)}
    w = detect.Watch(0.0, finger=lambda: state["fp"])
    assert not w.poll(10.0)
    state["fp"] = ("a", "b")
    assert not w.poll(20.0)                 # (looked at every 30 s)
    assert w.poll(31.0) and w.poll(32.0)    # (and stays noticed until the restart)
    assert detect.fingerprint() == detect.fingerprint()


def test_the_running_pond_restarts_quietly_when_something_is_plugged_in(tmp_path, monkeypatch):
    import test_fusion
    from koipond import app
    calls = {"n": 0}

    def finger():
        calls["n"] += 1
        return ("before",) if calls["n"] == 1 else ("after",)
    monkeypatch.setattr(detect, "fingerprint", finger)
    monkeypatch.setattr(detect.Watch, "EVERY", 1.0)
    monkeypatch.setattr(detect.Watch.__init__, "__defaults__", (finger,))
    _, _, _, events, _ = test_fusion._run_pond(tmp_path, monkeypatch, seconds=8.0, present=lambda t: False)
    ends = [e for e in events if e.get("type") == "session_end"]
    assert [e for e in events if e.get("type") == "devices_changed"]
    assert ends and ends[-1]["reason"] == "devices_changed"
    assert float((tmp_path / "devices-restart").read_text()) > time.time() - 60
    assert app                                                     # (and not again within 10 minutes:)
    calls["n"] = 0
    _, _, _, events, _ = test_fusion._run_pond(tmp_path, monkeypatch, seconds=4.0, present=lambda t: False)
    assert len([e for e in events if e.get("type") == "devices_changed"]) == 1


def test_koi_pond_devices_shows_what_was_found(tmp_path, monkeypatch, capsys):
    from koipond import devicestatus
    (tmp_path / "plugged.json").write_text(json.dumps({"found": {"radar": "/dev/ttyUSB0",
                                                                 "lidar": ["/dev/ttyUSB1", "ld06"]}}))
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    assert devicestatus.main([]) == 0
    out = capsys.readouterr().out
    assert "radar: /dev/ttyUSB0" in out and "floor lidar: /dev/ttyUSB1 ld06" in out
    assert devicestatus.plugged({}) == ["Plugged in: nothing optional found at the last start."]


def test_a_microphones_headphone_socket_isnt_taken_for_a_speaker():
    cards = ("card 0: Headphones [bcm2835 Headphones], device 0: bcm2835 Headphones [bcm2835 Headphones]\n"
             "card 1: Microphones [Yeti Stereo Microphone], device 0: USB Audio [USB Audio]\n"
             "card 2: BRIO [Logitech BRIO], device 0: USB Audio [USB Audio]\n")
    run = lambda cmd, **k: types.SimpleNamespace(stdout=cards)       # noqa: E731
    assert detect.usb_card("playback", run) is None
    assert detect.usb_card("capture", run) == "plughw:CARD=Microphones,DEV=0"
    cards += "card 3: Device [USB PnP Sound Device], device 0: USB Audio [USB Audio]\n"
    assert detect.usb_card("playback", run) == "plughw:CARD=Device,DEV=0"


def test_an_adapter_that_errors_doesnt_stop_the_others_being_found(tmp_path, monkeypatch):
    by_id = {"/dev/ttyACM0": Device("broken"), "/dev/ttyUSB0": Device("radar")}
    mod, opened = fake_serial(by_id)
    real = mod.Serial

    class Serial(real):
        def read(self, n):
            if self.dev.kind == "broken":
                raise OSError("device reports readiness to read but returned no data")
            return super().read(n)
    mod.Serial = Serial
    monkeypatch.setattr(detect, "light_sensor", lambda bus=1: None)
    cards = "card 2: Device [USB PnP Sound Device], device 0: USB Audio [USB Audio]\n"
    run = lambda cmd, **k: types.SimpleNamespace(stdout=cards)       # noqa: E731
    found = detect.scan(config.load("/nonexistent.toml"), tmp_path, mod, run, ports=sorted(by_id))
    assert found["radar"] == "/dev/ttyUSB0" and found["microphone"] == "plughw:CARD=Device,DEV=0"
    # "auto" with a port of its own: used when that port is there (not probed)
    cfg = config.load("/nonexistent.toml")
    cfg["lidar"]["port"] = str(tmp_path / "ttyLIDAR")
    cfg["radar"]["port"] = str(tmp_path / "ttyGONE")
    (tmp_path / "ttyLIDAR").write_text("")
    found = detect.scan(cfg, None, mod, run, ports=[])
    assert found["lidar"] == (str(tmp_path / "ttyLIDAR"), "auto") and "radar" not in found


@pytest.mark.parametrize("found_output", [True, False])
def test_the_wired_sound_goes_to_a_usb_speaker_when_theres_one(tmp_path, monkeypatch, found_output):
    import test_fusion
    monkeypatch.delenv("AUDIODEV", raising=False)
    monkeypatch.delenv("SDL_AUDIODRIVER", raising=False)
    monkeypatch.setattr(detect, "scan", lambda cfg, state: {"output": "plughw:CARD=Spk,DEV=0"} if found_output else {})
    seen = {}
    from koipond import sound

    real_init = sound.Sound.__init__

    def init(self, config):
        seen.setdefault("dev", os.environ.get("AUDIODEV"))
        real_init(self, config)
    monkeypatch.setattr(sound.Sound, "__init__", init)
    test_fusion._run_pond(tmp_path, monkeypatch, seconds=1.5)
    assert seen["dev"] == ("plughw:CARD=Spk,DEV=0" if found_output else None)
    os.environ.pop("AUDIODEV", None)
    os.environ.pop("SDL_AUDIODRIVER", None)


def test_update_turns_untouched_device_lines_to_auto_once(tmp_path):
    import shutil
    import subprocess
    awk = shutil.which("mawk") or shutil.which("awk")
    if not awk:
        pytest.skip("no awk")
    s = (Path(__file__).parent.parent / "install.sh").read_text()
    start = s.index("$SUDO awk '") + len("$SUDO awk '")
    prog = s[start:s.index("' \"$CONF_DIR/config.toml\" > \"$tmp\"")]
    old = ('[audio]\nenabled = true\n'
           'microphone = false     # a USB microphone: claps, shouts and singing (koi-pond microphone on). Nothing is recorded\n'
           '[sensors]\nsmoothing = 0.55\nenabled = false  # loopback sensor events (see docs/ROOM.md)\n'
           '[radar]               # HLK-LD2450 on a USB serial adapter\nenabled = false\nport = "auto"\n'
           '[light]\nenabled = true\n'
           '[plug]\nenabled = false\nhost = ""\n'
           '[lidar]\nenabled = false\n'
           '[calm]\nenabled = false\n')
    (tmp_path / "old.toml").write_text(old)
    new = subprocess.run([awk, prog, str(tmp_path / "old.toml")], capture_output=True, text=True, check=True).stdout
    (tmp_path / "new.toml").write_text(new)
    cfg = config.load(str(tmp_path / "new.toml"))
    assert cfg["radar"]["enabled"] == cfg["lidar"]["enabled"] == cfg["audio"]["microphone"] == "auto"
    assert cfg["light"]["enabled"] is True                  # set by hand: kept
    assert cfg["plug"]["enabled"] is False and cfg["calm"]["enabled"] is False
    assert cfg["sensors"]["enabled"] is True and cfg["devices"]["auto"] is True
    assert "\n[devices]\n" in new                         # (the installer's done-once mark)
