"""The GPU kit gives way to the card's other users (Adstrip's runs, games)."""
import os
import subprocess
import sys
import time
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools" / "gpu"))
import gpushare  # noqa: E402

QUIET = {"yield_to": [], "lead_s": 0, "busy_percent": 50, "min_free_mib": 3000, "index": 0}


@pytest.fixture
def stubs(tmp_path, monkeypatch):
    """nvidia-smi and systemctl stand-ins: each prints the next line of its file (or the last)."""
    bin_ = tmp_path / "bin"
    bin_.mkdir()

    def make(name, lines):
        (tmp_path / f"{name}.out").write_text("\n".join(lines) + "\n")
        (tmp_path / f"{name}.n").write_text("0")
        script = bin_ / name
        script.write_text(f'''#!/bin/bash
n=$(cat "{tmp_path}/{name}.n"); echo $((n+1)) > "{tmp_path}/{name}.n"
echo "$*" >> "{tmp_path}/{name}.args"
mapfile -t L < "{tmp_path}/{name}.out"
i=$(( n < ${{#L[@]}} ? n : ${{#L[@]}} - 1 ))
echo "${{L[$i]}}"
''')
        script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_}:/usr/bin:/bin")
    make.dir = tmp_path
    return make


def test_a_busy_card_needs_two_busy_readings_of_three(stubs):
    stubs("nvidia-smi", ["80, 6000", "85, 6000", "5, 7000"])
    assert "85% load" in gpushare.card_busy(QUIET, pause=0)
    stubs("nvidia-smi", ["80, 6000", "5, 7000", "6, 7000"])
    assert gpushare.card_busy(QUIET, pause=0) is None, "one blip isn't busy"
    stubs("nvidia-smi", ["3, 1500"])
    assert "1500 MiB free" in gpushare.card_busy(QUIET, pause=0), "too little memory left"
    stubs("nvidia-smi", ["3, 7500"])
    assert gpushare.card_busy(QUIET, pause=0) is None


def test_no_nvidia_smi_means_go_ahead(stubs, monkeypatch):
    monkeypatch.setenv("PATH", "/nonexistent")
    assert gpushare.card_busy(QUIET, pause=0) is None
    assert gpushare.neighbour(["adstrip.service"], 1800) is None


def test_gives_way_to_adstrip_running_or_about_to(stubs):
    now = time.time()
    stubs("systemctl", ["activating"])            # starting: Adstrip's own GPU check is waiting
    assert gpushare.neighbour(["adstrip.service"], 1800, now) == "adstrip.service is running"
    stubs("systemctl", ["inactive", "inactive", f"@{now + 600:.0f}", ""])
    assert gpushare.neighbour(["adstrip.service"], 1800, now) == "adstrip.timer starts in 10 min"
    args = (stubs.dir / "systemctl.args").read_text()
    assert "show adstrip.timer -p NextElapseUSecRealtime --value --timestamp=unix" in args
    stubs("systemctl", ["inactive", "inactive", f"@{now + 7200:.0f}", ""])
    assert gpushare.neighbour(["adstrip.service"], 1800, now) is None
    stubs("systemctl", ["inactive", "inactive", "n/a", ""])
    assert gpushare.neighbour(["adstrip.service"], 1800, now) is None


def test_settings_from_the_environment(monkeypatch):
    monkeypatch.setenv("KOI_GPU_YIELD_TO", "adstrip.service game.service")
    monkeypatch.setenv("KOI_GPU_BUSY_PERCENT", "70")
    monkeypatch.setenv("KOI_GPU_MIN_FREE_MIB", "nonsense")
    s = gpushare.settings()
    assert s["yield_to"] == ["adstrip.service", "game.service"] and s["busy_percent"] == 70
    assert s["min_free_mib"] == 3000 and s["lead_s"] == 1800
    monkeypatch.setenv("KOI_GPU_YIELD_TO", "")
    assert gpushare.settings()["yield_to"] == []


def test_command_line_exit_codes(stubs, monkeypatch):
    monkeypatch.setenv("KOI_GPU_YIELD_TO", "")
    stubs("nvidia-smi", ["90, 500"])
    # (the module's own clock: patching the time module itself would change it for every thread)
    monkeypatch.setattr(gpushare, "time", types.SimpleNamespace(time=time.time, monotonic=time.monotonic,
                                                                 sleep=lambda s: None))
    assert gpushare.main([]) == gpushare.BUSY
    stubs("nvidia-smi", ["2, 7900"])
    assert gpushare.main([]) == 0


def test_waiting_for_the_card(stubs, monkeypatch):
    monkeypatch.setenv("KOI_GPU_YIELD_TO", "")
    clock = [0.0]
    monkeypatch.setattr(gpushare, "time", types.SimpleNamespace(
        time=time.time, monotonic=lambda: clock[0], sleep=lambda s: clock.__setitem__(0, clock[0] + s)))
    said = []
    # busy for a while (3 readings per look), then free
    stubs("nvidia-smi", ["90, 500"] * 9 + ["2, 7900"])
    assert gpushare.wait_until_free(10, log=said.append, every=60)
    assert len(said) == 1 and "Waiting for the GPU" in said[0], "said once, not every minute"
    stubs("nvidia-smi", ["90, 500"])
    said.clear()
    assert not gpushare.wait_until_free(3, log=said.append, every=60)
    assert "skipping" in said[-1]


def test_pond_processes_cap_their_gpu_memory(monkeypatch):
    calls = []
    cuda = types.SimpleNamespace(is_available=lambda: True,
                                 set_per_process_memory_fraction=lambda f, i: calls.append((f, i)))
    monkeypatch.setitem(sys.modules, "torch", types.SimpleNamespace(cuda=cuda))
    gpushare.limit_memory("0")
    gpushare.limit_memory("cpu")
    monkeypatch.setenv("KOI_GPU_MEMORY_FRACTION", "0.4")
    gpushare.limit_memory(None)
    monkeypatch.setenv("KOI_GPU_MEMORY_FRACTION", "1")      # 1 = no cap
    gpushare.limit_memory("0")
    assert calls == [(0.6, 0), (0.4, 0)]


def test_auto_mode_waits_its_turn(tmp_path, monkeypatch):
    import analyze
    import auto
    monkeypatch.setattr(analyze, "camera_pictures", lambda logs: [({"ts": i}, Path(str(i))) for i in range(210)])
    ran = []
    monkeypatch.setattr(subprocess, "run", lambda cmd, check: ran.append(Path(cmd[1]).name))
    monkeypatch.setattr(gpushare, "busy_reason", lambda: "adstrip.service is running")
    auto.cycle(tmp_path)
    assert ran == [], "nothing on the GPU while Adstrip runs"
    health = (tmp_path / "gpu-health.log").read_text()
    assert "analysis gpu_busy" in health and "failed" not in health
    monkeypatch.setattr(gpushare, "busy_reason", lambda: None)
    auto.cycle(tmp_path)
    assert ran == ["analyze.py", "train.py"]


def test_nightly_leaves_the_analysis_for_tomorrow_when_the_gpu_stays_busy(tmp_path):
    """nightly.sh with a busy card: the copy happens, the analysis waits for the next night."""
    pi = tmp_path / "pi" / "state" / "logs"
    pi.mkdir(parents=True)
    (pi / "events-2026-12-22.jsonl").write_text("{}\n")
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "ssh").write_text('#!/bin/bash\nwhile [ $# -gt 0 ]; do case "$1" in -o) shift 2;; -*) shift;; *) break;; '
                              'esac; done\nshift\nexec sh -c "$*"\n')
    (bin_ / "rsync").write_text('#!/bin/bash\nsrc=${@: -2:1}; dst=${@: -1}; src=${src#*:}\n'
                                'if [ -d "$src" ]; then mkdir -p "$dst"; cp -a "$src". "$dst"; '
                                'else [ -e "$src" ] || exit 23; cp -a "$src" "$dst"; fi\n')
    (bin_ / "nvidia-smi").write_text('#!/bin/bash\necho "95, 400"\n')
    venv = tmp_path / "venv" / "bin"
    venv.mkdir(parents=True)
    (venv / "python").write_text(f'#!/bin/bash\nexec "{sys.executable}" "$@"\n')
    for f in (*bin_.iterdir(), venv / "python"):
        f.chmod(0o755)
    env = dict(os.environ, PATH=f"{bin_}:{os.environ['PATH']}", KOI_PI_STATE=str(tmp_path / "pi" / "state"),
               KOI_DATA=str(tmp_path / "data"), KOI_VENV=str(tmp_path / "venv"),
               KOI_GPU_WAIT_MINUTES="0.01", KOI_GPU_YIELD_TO="")
    r = subprocess.run([str(ROOT / "tools" / "gpu" / "nightly.sh"), "pi@koipond.local"], env=env,
                       capture_output=True, text=True, timeout=120)
    log = (tmp_path / "data" / "nightly.log").read_text()
    assert r.returncode == 0, log
    assert "analysis left for the next run" in log and "FAILED" not in log
    health = (tmp_path / "data" / "gpu-health.log").read_text()
    assert "pull ok" in health and "analysis gpu_busy" in health and "cycle ok" in health
