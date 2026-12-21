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
    dark = analyze.dark_at([e for e, _ in pictures], list(analyze.read_events(logs)))
    names = sorted({p.name for (_, p), off in zip(pictures, dark) if not off})
    state = data / "auto.json"
    done = json.loads(state.read_text()) if state.exists() else {}
    tmp = state.with_suffix(".tmp")

    def run(script, *args):
        subprocess.run([sys.executable, str(Path(__file__).with_name(script)), str(data),
                        "--device", "0", *args], check=True)
        done[script] = names
        tmp.write_text(json.dumps(done))
        tmp.replace(state)

    if names and names != done.get("analyze.py"):
        run("analyze.py", "--quiet")
    fresh = len(set(names).difference(done.get("train.py", [])))
    print(f"{len(names)} lit pictures, {fresh} new since training", flush=True)
    if len(names) >= 200 and fresh >= 50:
        output = data / "candidates" / str(time.time_ns())
        run("train.py", "--epochs", "10", "--batch", "4", "--output", str(output))


if __name__ == "__main__":
    cycle(Path(sys.argv[1]).resolve())
