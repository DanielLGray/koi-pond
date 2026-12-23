"""Run one incremental GPU cycle after a successful pull."""
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

import analyze
import gpushare
from progress import publish

RETRY_AFTER_S = 30 * 60   # between tries, once a step has failed twice in a row


def cycle(data):
    logs = data / "logs"
    pictures = analyze.camera_pictures(logs)
    dark = analyze.dark_at([e for e, _ in pictures], analyze.read_events(logs))
    names = sorted({p.name for (_, p), off in zip(pictures, dark) if not off})
    state = data / "auto.json"
    try:
        done = json.loads(state.read_text())
        done = done if isinstance(done, dict) else {}
    except (OSError, ValueError):   # missing, or cut short by a power cut: start again
        done = {}
    # Keep healthy checkpoints if just one list is damaged. In particular, set.difference
    # below cannot use null or a list containing objects as its training history.
    for key in ("analyze.py", "train.py", "waiting_for_labels"):
        history = done.get(key)
        if not isinstance(history, list) or not all(isinstance(name, str) for name in history):
            done.pop(key, None)
    tmp = state.with_suffix(".tmp")

    free = shutil.disk_usage(data).free // 2**20
    stats = dict(free_mib=free, candidates=sum(1 for _ in (data/"candidates").glob("*/result.json")),
                 eligible=len(names), fresh=len(set(names).difference(done.get("train.py", []))))

    def record(stage, status, duration=0):
        if status != "ok":
            publish(data, status, **stats)
        try:
            with (data / "gpu-health.log").open("a") as out:
                print(stage, status, duration, file=out)
        except OSError:
            pass  # diagnostics must not interrupt training

    def save():
        tmp.write_text(json.dumps(done))
        tmp.replace(state)

    def run(script, *args, candidate=None):
        stage = "training" if script == "train.py" else "analysis"
        # A failure is tried again at the next check, a minute later. Failing twice in a row looks
        # like it will keep happening (a driver problem, out of GPU memory): then wait half an hour
        # between tries, or the GPU would be kept busy failing all day
        failed = done.get("failed", {}) if isinstance(done.get("failed"), dict) else {}
        last = failed.get(script) if isinstance(failed.get(script), dict) else {}
        at, times = last.get("at"), last.get("times", 0)
        if isinstance(at, (int, float)) and isinstance(times, int) and times >= 2 \
                and 0 <= time.time() - at < RETRY_AFTER_S:
            print(f"{script} failed {times} times in a row: next try in "
                  f"{round((RETRY_AFTER_S - (time.time() - at)) / 60)} min", flush=True)
            record(stage, "retry_delayed")
            return "waiting"
        start = time.monotonic()
        try:
            while True:
                # Recheck before every fresh process. A game or another job may have
                # taken the GPU while the previous process was releasing its memory.
                why = gpushare.busy_reason()
                if why:
                    print(f"{script} waits: {why}", flush=True)
                    record(stage, "gpu_busy")
                    return "busy"
                cmd = [sys.executable, str(Path(__file__).with_name(script)), str(data), "--device", "0", *args]
                validating = False
                if candidate:
                    output = data / "candidates" / candidate["id"]
                    validating = (output / "pending-validation.json").is_file()
                    cmd.extend(["--batch", str(candidate["batch"]), "--output", str(output)])
                    cmd.extend(["--validate-only"] if validating else ["--epochs", "10", "--prioritize"])
                    done["candidate"] = candidate
                    save()
                publish(data, "validating" if validating else stage, **stats)
                try:
                    subprocess.run(cmd, check=True)
                    break
                except subprocess.CalledProcessError as exc:
                    if not candidate or exc.returncode != 42 or candidate["batch"] <= 1:
                        raise
                    candidate["batch"] //= 2
                    save()
                    print("Retrying in a fresh process with batch", candidate["batch"], flush=True)
        except (subprocess.CalledProcessError, OSError) as exc:
            if stage == "training" and isinstance(exc, subprocess.CalledProcessError) and exc.returncode == 3:
                failed.pop(script, None)   # waiting for data breaks the failure streak
                done.pop("candidate", None)
                done["waiting_for_labels"] = names
                save()
                record(stage, "waiting_for_labels")
                return "waiting"
            exhausted = stage == "training" and isinstance(exc, subprocess.CalledProcessError) and exc.returncode == 42
            record(stage, "out_of_memory" if exhausted else "failed", round(time.monotonic()-start))
            done["failed"] = {**failed, script: {"at": time.time(), "times": (times if isinstance(times, int) else 0) + 1}}
            save()
            raise
        record(stage, "ok", round(time.monotonic()-start))
        done[script] = candidate["names"] if candidate else names
        if candidate:
            done.pop("candidate", None)
        done.pop("waiting_for_labels", None)
        failed.pop(script, None)
        done["failed"] = failed
        save()
        return "ok"

    if free < 1024:
        record("training", "low_disk")
        print("Less than 1 GiB free. Review old candidates before training.", flush=True)
        return
    batch = 4
    candidate = done.get("candidate")
    if (isinstance(candidate, dict) and isinstance(candidate.get("id"), str)
            and candidate["id"].isdecimal() and len(candidate["id"]) <= 24
            and type(candidate.get("batch")) is int and candidate["batch"] in (1, 2, 4)
            and isinstance(candidate.get("names"), list)
            and all(isinstance(n, str) for n in candidate["names"])):
        output = data / "candidates" / candidate["id"]
        if (output / "result.json").is_file():
            # The worker finished, but the supervisor was interrupted before saving.
            done["train.py"] = candidate["names"]
            done.pop("candidate")
            done.pop("waiting_for_labels", None)
            if isinstance(done.get("failed"), dict):
                done["failed"].pop("train.py", None)
            save()
            return
        if (output / "pending-validation.json").is_file():
            # New pictures belong to the next cycle, never to this frozen comparison.
            run("train.py", candidate=candidate)
            return
        if candidate["names"] == names:
            # Interrupted before training finished, e.g. another job took the card
            # during a retry. Keep the smaller batch with a fresh output directory.
            batch = candidate["batch"]
    if names and names != done.get("analyze.py"):
        outcome = run("analyze.py", "--quiet")
        if outcome == "busy":
            return
        if outcome != "ok":
            # (analysis is waiting out its failures: training checks the same pictures with the
            # same GPU, so it waits too - until an analysis of the current pictures has worked)
            print("Training waits for the analysis to work again", flush=True)
            record("training", "waiting_for_analysis")
            return
    fresh = stats["fresh"]
    print(f"{len(names)} lit pictures, {fresh} new since training", flush=True)
    if names == done.get("waiting_for_labels"):
        record("training", "waiting_for_labels")
    elif len(names) >= 200 and fresh >= 50:
        run("train.py", candidate=dict(id=str(time.time_ns()), batch=batch, names=names))
    else:
        record("training", "waiting_for_dataset" if len(names) < 200 else "waiting_for_batch")


if __name__ == "__main__":
    cycle(Path(sys.argv[1]).resolve())
