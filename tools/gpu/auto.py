"""Run one incremental GPU cycle after a successful pull."""
import json
import subprocess
import sys
import time
from pathlib import Path

import analyze


def cycle(data):
    logs = data / "logs"
    pictures = analyze.camera_pictures(logs)
    dark = analyze.dark_at([e for e, _ in pictures], analyze.read_events(logs))
    names = sorted({p.name for (_, p), off in zip(pictures, dark) if not off})
    state = data / "auto.json"
    done = json.loads(state.read_text()) if state.exists() else {}
    tmp = state.with_suffix(".tmp")

    def record(stage, status, duration=0):
        try:
            with (data / "gpu-health.log").open("a") as out:
                print(stage, status, duration, file=out)
        except OSError:
            pass  # diagnostics must not interrupt training

    def save():
        tmp.write_text(json.dumps(done))
        tmp.replace(state)

    def run(script, *args):
        stage = "training" if script == "train.py" else "analysis"
        start = time.monotonic()
        try:
            subprocess.run([sys.executable, str(Path(__file__).with_name(script)), str(data),
                            "--device", "0", *args], check=True)
        except (subprocess.CalledProcessError, OSError) as exc:
            if stage == "training" and isinstance(exc, subprocess.CalledProcessError) and exc.returncode == 3:
                done["waiting_for_labels"] = names
                save()
                record(stage, "waiting_for_labels")
                return
            record(stage, "failed", round(time.monotonic()-start))
            raise
        record(stage, "ok", round(time.monotonic()-start))
        done[script] = names
        done.pop("waiting_for_labels", None)
        save()

    if names and names != done.get("analyze.py"):
        run("analyze.py", "--quiet")
    fresh = len(set(names).difference(done.get("train.py", [])))
    print(f"{len(names)} lit pictures, {fresh} new since training", flush=True)
    if names == done.get("waiting_for_labels"):
        record("training", "waiting_for_labels")
    elif len(names) >= 200 and fresh >= 50:
        output = data / "candidates" / str(time.time_ns())
        run("train.py", "--epochs", "10", "--batch", "4", "--output", str(output))
    else:
        record("training", "waiting_for_dataset" if len(names) < 200 else "waiting_for_batch")


if __name__ == "__main__":
    cycle(Path(sys.argv[1]).resolve())
