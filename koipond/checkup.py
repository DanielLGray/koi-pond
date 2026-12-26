"""The nightly checkup: how the pond did since last night, against how it usually does.

All day, every metrics window, the pond notes a few numbers (Day): how fast the AI Camera and the
picture ran, whether the floor camera was heard from, how well the two cameras agreed, the Pi's
heat and power, restarts. The alignment check (aligncheck.py: twelve dots on an empty floor, every
half hour or so) adds where the dots landed, how bright they looked and how late the projector
showed them. An hour before the checkup, if no dot check has run for six hours, one is asked for.

Then, once a day (as night hours begin, or at 21:00 without them; [care] checkup), it puts it
together (checkup.json):

  * problems: things wrong whatever the usual (the camera can't find the picture, the floor camera
    was quiet for hours, a smudged lens, a Pi short of power, restarts)
  * worse than usual: against the median of the last week's checkups (at least three): the
    projector dimmer (the dots in a dim room), slower to show a frame, the AI Camera or the picture
    running slower, the two cameras agreeing less

and the learned settings' safety net (safety.py) runs. In the morning (from 07:00, once night hours
are over) the result goes to the phone (alerts.ntfy): quietly when all is well ([care] morning =
"always"), or only when there's something to look at ("problems").

`koi-pond checkup` shows the last one; `koi-pond checkup now` makes one straight away.
"""
from __future__ import annotations

import json
import logging
import math
import os
import statistics
import time

log = logging.getLogger("koipond.checkup")

KEEP = 30                 # checkups kept
CAP = 1500                # readings of each kind kept for a day (every other one dropped beyond)


def _num(v, lo=-1e12, hi=1e12):
    return type(v) in (int, float) and math.isfinite(v) and lo <= v <= hi


def _median(values):
    values = [v for v in values if _num(v)]
    return statistics.median(values) if values else None


def parse_time(text):
    """"21:00" -> minutes after midnight; ValueError if it isn't a time."""
    h, _, m = str(text).strip().partition(":")
    h, m = int(h), int(m or 0)
    if not (0 <= h <= 23 and 0 <= m <= 59):
        raise ValueError(f"not a time of day: {text!r}")
    return h * 60 + m


class Day:
    """The numbers since the last checkup (saved now and then: a restart keeps them)."""
    LISTS = ("cam_fps", "inference_hz", "render_fps", "side_med")

    def __init__(self, data=None):
        d = data if isinstance(data, dict) else {}
        self.since = float(d["since"]) if _num(d.get("since"), 0) else time.time()
        self.lists = {k: [float(v) for v in d.get(k, []) if _num(v)][-CAP:] for k in self.LISTS}
        n = d.get("counts") if isinstance(d.get("counts"), dict) else {}
        self.counts = {k: float(v) for k, v in n.items() if isinstance(k, str) and _num(v, 0)}
        self.temp_max = float(d["temp_max"]) if _num(d.get("temp_max"), 0, 150) else None
        self.floor_problems = sorted({p for p in d.get("floor_problems", []) if isinstance(p, str)})
        self.lens = {k: v for k, v in (d.get("lens") or {}).items()
                     if k in ("ai", "floor") and v in ("clean", "smudged", "blocked")}
        self.align = [a for a in d.get("align", []) if isinstance(a, dict)][-60:]

    def count(self, key, n=1):
        self.counts[key] = self.counts.get(key, 0.0) + n

    def add(self, key, value):
        if _num(value):
            lst = self.lists[key]
            lst.append(float(value))
            if len(lst) > CAP:
                del lst[::2]

    def window(self, *, span, awake, camera_expected, camera_ok, cam_fps, inference_hz, render_fps, temp_c,
               power_bad, floor_expected, floor_heard, floor_problems, fusion, lens, mic=None):
        """One metrics window (span seconds). fusion: fusion.Fusion.health() (or None)."""
        self.count("windows")
        if awake:
            self.count("awake")
        if camera_expected:
            self.count("camera_expected")
            if camera_ok:
                self.add("cam_fps", cam_fps)
                self.add("inference_hz", inference_hz)
            else:
                self.count("camera_down")
        if awake:
            self.add("render_fps", render_fps)
        if _num(temp_c, 0, 150):
            self.temp_max = max(self.temp_max or 0.0, float(temp_c))
        if power_bad:
            self.count("power_bad")
        if floor_expected and awake:
            self.count("floor_expected")
            if floor_heard:
                self.count("floor_heard")
            elif _num(span, 0, 86400):
                self.count("floor_quiet_s", span)
        if floor_problems:
            self.floor_problems = sorted(set(self.floor_problems) | set(floor_problems))
        if isinstance(fusion, dict):
            for k in ("lone", "unmatched", "pairs"):
                if _num(fusion.get(k), 0):
                    self.count(k, fusion[k])
            if _num(fusion.get("pairs"), 0) and fusion["pairs"] >= 5:
                self.add("side_med", fusion.get("side_med"))
        for cam, verdict in (lens or {}).items():
            if cam in ("ai", "floor") and verdict in ("clean", "smudged", "blocked"):
                self.lens[cam] = verdict
        if mic is not None:            # (the microphone: listening, or not)
            self.count("mic_expected")
            if not mic:
                self.count("mic_down")

    def aligned(self, res, lux):
        """An alignment check's result (aligncheck.AlignCheck), and the room's light then."""
        if res.get("aborted"):
            return
        peaks = [p for p in res.get("peaks", []) if _num(p, 0, 1000) and p > 0]
        self.align.append({
            "ok": bool(res.get("ok")), "moved": bool(res.get("moved")),
            "error_px": res.get("error_px") if _num(res.get("error_px"), 0, 10000) else None,
            "peak": statistics.median(peaks) if len(peaks) >= 6 else None,
            "lag_ms": res.get("display_lag_ms") if _num(res.get("display_lag_ms"), 0, 1000) else None,
            "dim": _num(lux) and lux < 15.0, "t": round(time.time())})
        del self.align[:-60]

    def to_json(self):
        return {"since": self.since, **self.lists, "counts": self.counts, "temp_max": self.temp_max,
                "floor_problems": self.floor_problems, "lens": self.lens, "align": self.align}

    def numbers(self):
        c = self.counts
        n = {"hours": round((time.time() - self.since) / 3600.0, 1)}
        for key in ("cam_fps", "inference_hz", "render_fps"):
            m = _median(self.lists[key])
            if m is not None:
                n[key] = round(m, 1)
        if c.get("camera_expected", 0) >= 20:
            n["camera_down_share"] = round(c.get("camera_down", 0) / c["camera_expected"], 3)
        if self.temp_max is not None:
            n["temp_max"] = round(self.temp_max, 1)
        n["power_bad"] = int(c.get("power_bad", 0))
        if c.get("floor_expected", 0) >= 20:
            n["floor_heard_share"] = round(c.get("floor_heard", 0) / c["floor_expected"], 3)
            n["floor_quiet_h"] = round(c.get("floor_quiet_s", 0) / 3600, 1)
        n["floor_problems"] = list(self.floor_problems)
        n["lens"] = dict(self.lens)
        if c.get("lone", 0) >= 100:
            n["match_share"] = round(1.0 - c.get("unmatched", 0) / c["lone"], 3)
            n["lone"] = int(c["lone"])
        m = _median(self.lists["side_med"])
        if m is not None:
            n["gap"] = round(m, 4)
        checks = [a for a in self.align]
        n["aligned"] = sum(1 for a in checks if a["ok"] and not a["moved"])
        n["realigned"] = sum(1 for a in checks if a["moved"])
        n["align_failed"] = sum(1 for a in checks if not a["ok"])
        for key, src in (("align_error_px", "error_px"), ("lag_ms", "lag_ms")):
            m = _median(a[src] for a in checks if a.get(src) is not None)
            if m is not None:
                n[key] = round(m, 1)
        m = _median(a["peak"] for a in checks if a.get("peak") is not None and a.get("dim"))
        if m is not None:
            n["projector"] = round(m, 1)      # (how bright the dots looked, in a dim room)
        if c.get("mic_expected", 0) >= 20:
            n["mic_down_share"] = round(c.get("mic_down", 0) / c["mic_expected"], 3)
        n["starts"] = int(c.get("starts", 0))
        n["camera_restarts"] = int(c.get("camera_restarts", 0))
        n["mistakes"] = int(c.get("mistakes", 0))
        return n


# ------------------------------------------------------------------------------- the verdict
LENS_NAMES = {"ai": "the camera on the projector", "floor": "the floor camera"}
FLOOR_LINES = {
    "floor_dark": "The floor camera's picture was too dark to see feet (is the infrared light on?).",
    "floor_power": "The floor camera's Pi was short of power or too hot.",
    "floor_clock": "The floor camera's Pi doesn't have the right time (connect it to the internet).",
}


def problems(n):
    out = []
    if n.get("align_failed", 0) >= 3 and not n.get("aligned") and not n.get("realigned"):
        out.append(f"The camera couldn't find the picture in any of today's {n['align_failed']} dot checks. "
                   "Press Tab, F1, End on the pond's keyboard to set up again.")
    if n.get("realigned", 0) >= 2:
        out.append(f"The picture or the camera moved {n['realigned']} times and was lined up again each "
                   "time. Check the projector's and the camera's mounts are tight.")
    if n.get("floor_heard_share") is not None and n["floor_heard_share"] < 0.8:
        out.append(f"The floor camera was quiet for about {max(0.5, n.get('floor_quiet_h', 0)):g} hours "
                   "while the pond was on (is its small Pi plugged in and on the Wi-Fi?).")
    for p in n.get("floor_problems", []):
        if p in FLOOR_LINES:
            out.append(FLOOR_LINES[p])
    for cam, verdict in sorted(n.get("lens", {}).items()):
        if verdict == "smudged" and cam == "ai":
            out.append("The picture from the camera on the projector looked blurry: wipe its lens gently with a "
                       "soft cloth (and check the projector is still in focus).")
        elif verdict == "smudged":
            out.append(f"The lens of {LENS_NAMES[cam]} looks smudged: wipe it gently with a soft cloth.")
        elif verdict == "blocked":
            out.append(f"Something seems to be covering {LENS_NAMES[cam]}.")
    if n.get("power_bad", 0) >= 2 or (n.get("temp_max") or 0) >= 82:
        out.append("The pond's Pi was short of power or too hot (it needs the official 5.1 V 3 A supply, "
                   "and air around it).")
    if n.get("starts", 0) >= 3:
        out.append(f"The pond started {n['starts']} times (koi-pond logs shows why).")
    if n.get("camera_restarts", 0) >= 2:
        out.append(f"The AI Camera got stuck {n['camera_restarts']} times (the pond restarted it each time).")
    if (n.get("camera_down_share") or 0) > 0.2:
        out.append("The AI Camera wasn't working for part of the day.")
    if (n.get("mic_down_share") or 0) > 0.5:
        out.append("The microphone wasn't working for much of the day (unplugged? koi-pond microphone).")
    return out


def usual(history, key, need=3):
    values = [r["numbers"].get(key) for r in history[-7:] if isinstance(r.get("numbers"), dict)]
    values = [v for v in values if _num(v)]
    return statistics.median(values) if len(values) >= need else None


def worse(n, history):
    out = []
    u = usual(history, "projector")
    if u and _num(n.get("projector")) and n["projector"] < 0.75 * u:
        out.append(f"The projector looks about {round(100 * (1 - n['projector'] / u))}% dimmer than usual "
                   "(a dusty lens, or its lamp getting older).")
    u = usual(history, "lag_ms")
    if u and _num(n.get("lag_ms")) and n["lag_ms"] > max(1.3 * u, u + 25):
        out.append(f"The projector is slower to show the picture than usual ({n['lag_ms']:.0f} ms, usually "
                   f"{u:.0f}): check it's still in its game or low-latency mode.")
    u = usual(history, "cam_fps")
    if u and _num(n.get("cam_fps")) and n["cam_fps"] < 0.75 * u:
        out.append(f"The AI Camera ran slower than usual ({n['cam_fps']:g} pictures a second, usually {u:g}).")
    u = usual(history, "render_fps")
    if u and _num(n.get("render_fps")) and n["render_fps"] < 0.8 * u:
        out.append(f"The pond drew fewer frames than usual ({n['render_fps']:g} a second, usually {u:g}): "
                   "is the Pi hot?")
    u = usual(history, "match_share")
    if u is not None and _num(n.get("match_share")) and n["match_share"] < u - 0.12:
        out.append(f"The two cameras agreed less than usual ({100 * n['match_share']:.0f}% of the time, usually "
                   f"{100 * u:.0f}%): koi-pond walk sets them up again.")
    return out


class Checkup:
    PREP_S = 3600.0           # ask for a dot check this long before the checkup...
    STALE_S = 6 * 3600.0      # ...if the last one is older than this
    SAVE_EVERY = 600.0
    MORNING = 7 * 60          # the note goes out from 07:00...
    EVENING = 21 * 60         # ...until 21:00, and never during night hours

    def __init__(self, state, cfg=None, night=None):
        """cfg: [care]. night: rest.parse_window(...) of the night hours, or None."""
        cfg = cfg or {}
        self.state = state
        self.night = night
        self.morning_mode = cfg.get("morning", "always")
        at = str(cfg.get("checkup", "auto"))
        if at == "off":
            self.at = None
        elif at == "auto":
            self.at = night[0] if night else 21 * 60
        else:
            try:
                self.at = parse_time(at)
            except ValueError:
                log.warning("care.checkup should be auto, off or a time like 21:00, not %r - using auto", at)
                self.at = night[0] if night else 21 * 60
        self.history = []
        self.done = ""            # the last date a checkup was made for
        self.delivered = ""       # ...and whose note went out
        self.asked = ""           # the date a dot check was asked for
        self.last_align = 0.0     # wall time of the last dot check that ran to the end
        self.saved = -math.inf
        self._load()
        self.day = self._load_day()
        self.day.count("starts")

    # -- files -------------------------------------------------------------------------------
    def _load(self):
        try:
            data = json.loads((self.state / "checkup.json").read_text())
            self.history = [r for r in data.get("reports", []) if isinstance(r, dict)][-KEEP:]
            self.done = str(data.get("done", ""))
            self.delivered = str(data.get("delivered", ""))
            if _num(data.get("last_align"), 0):
                self.last_align = float(data["last_align"])
        except FileNotFoundError:
            pass
        except (OSError, ValueError, AttributeError, TypeError) as e:
            log.warning("Couldn't read the checkups (%s)", e)

    def _load_day(self):
        try:
            return Day(json.loads((self.state / "checkup-day.json").read_text()))
        except FileNotFoundError:
            return Day()
        except (OSError, ValueError, AttributeError, TypeError) as e:
            log.warning("Couldn't read today's numbers (%s)", e)
            return Day()

    def _write(self, name, data):
        try:
            tmp = self.state / (name + ".tmp")
            tmp.write_text(json.dumps(data, allow_nan=False))
            os.replace(tmp, self.state / name)
        except (OSError, ValueError) as e:
            log.warning("Couldn't save %s (%s)", name, e)

    def save(self, wall=None, force=False):
        wall = time.time() if wall is None else wall
        if not force and wall - self.saved < self.SAVE_EVERY:
            return
        self.saved = wall
        self._write("checkup-day.json", self.day.to_json())
        self._write("checkup.json", {"reports": self.history[-KEEP:], "done": self.done,
                                     "delivered": self.delivered, "last_align": self.last_align})

    # -- when --------------------------------------------------------------------------------
    @staticmethod
    def _local(wall):
        t = time.localtime(wall)
        return time.strftime("%Y-%m-%d", t), t.tm_hour * 60 + t.tm_min

    def _in_night(self, minute):
        if not self.night:
            return False
        a, b = self.night
        return a <= minute < b if a < b else minute >= a or minute < b

    def aligned(self, res, lux, wall=None):
        self.day.aligned(res, lux)
        if not res.get("aborted"):
            self.last_align = time.time() if wall is None else wall

    def tick(self, wall=None):
        """Call every metrics window. Returns "align" when a dot check should be asked for, "run"
        when the checkup is due, else None."""
        wall = time.time() if wall is None else wall
        if self.at is None:
            return None
        date, minute = self._local(wall)
        if self.done == date:
            return None
        if minute >= self.at:
            return "run"
        if minute >= self.at - self.PREP_S / 60 and self.asked != date and wall - self.last_align > self.STALE_S:
            self.asked = date
            return "align"
        return None

    # -- the checkup -------------------------------------------------------------------------
    def run(self, wall=None, extra=None, safety=None):
        """Put today's numbers together, compare, keep. safety: safety.Safety (the learned
        settings' net), run with today's numbers. Returns the report."""
        wall = time.time() if wall is None else wall
        date, _ = self._local(wall)
        n = self.day.numbers()
        rep = {"date": date, "t": round(wall), "numbers": n, "problems": problems(n),
               "worse": worse(n, self.history)}
        if extra:
            rep.update(extra)
        if safety is not None:
            try:
                net = safety.nightly(date, n, wall)
            except Exception as e:  # noqa: BLE001 - the checkup goes on without it
                log.warning("The learned settings' safety net didn't run (%s)", e)
                net = None
            if net:
                rep["learned"] = net
                if net.get("rolled_back"):
                    rep["worse"].append("The two cameras did worse after today's learning, so their settings "
                                        f"went back to {net['rolled_back']}'s.")
                elif net.get("still_worse"):
                    rep["worse"].append("Going back to earlier settings didn't help: something in the room "
                                        "changed. koi-pond walk sets the cameras up again.")
        rep["ok"] = not rep["problems"] and not rep["worse"]
        self.history = (self.history + [rep])[-KEEP:]
        self.done = date
        self.day = Day()
        self.save(wall, force=True)
        log.info("Checkup: %s", "all good" if rep["ok"] else f"{len(rep['problems']) + len(rep['worse'])} "
                 "things to look at")
        for line in rep["problems"] + rep["worse"]:
            log.info("Checkup: %s", line)
        return rep

    def preview(self, wall=None, extra=None):
        """A checkup of the numbers so far, not kept, nothing changed (koi-pond checkup now)."""
        wall = time.time() if wall is None else wall
        n = self.day.numbers()
        rep = {"date": self._local(wall)[0], "t": round(wall), "numbers": n, "problems": problems(n),
               "worse": worse(n, self.history), "now": True, **(extra or {})}
        rep["ok"] = not rep["problems"] and not rep["worse"]
        return rep

    def forget(self):
        """What the checkups usually look like: learn it again (koi-pond checkup relearn)."""
        self.history = []
        self.save(force=True)

    def last(self):
        return self.history[-1] if self.history else None

    def morning(self, wall=None, update=None):
        """The note for the phone, once, in the morning: (text, priority) or None. update: what an
        overnight update did (bin/koi-pond: update-overnight.json), if it was after the checkup."""
        wall = time.time() if wall is None else wall
        rep = self.last()
        if rep is None or self.delivered == rep["date"] or self.morning_mode == "off":
            return None
        date, minute = self._local(wall)
        if not (self.MORNING <= minute < self.EVENING) or self._in_night(minute) or wall - rep["t"] > 36 * 3600:
            return None
        if date == rep["date"] and self._local(rep["t"])[1] >= self.MORNING:
            return None       # (made this evening: it goes out tomorrow morning)
        self.delivered = rep["date"]
        self.save(wall, force=True)
        lines = rep["problems"] + rep["worse"]
        upd = []
        if isinstance(update, dict) and _num(update.get("t")) and update["t"] > rep["t"]:
            if update.get("kept"):
                upd.append(f"Updated overnight to {update.get('to', 'the latest version')}.")
            elif update.get("why"):
                upd.append(f"An update overnight went back to the version before: {update['why']}.")
        if not lines:
            if self.morning_mode == "problems" and not upd:
                return None
            n = rep["numbers"]
            bits = []
            if n.get("aligned") or n.get("realigned"):
                bits.append("the picture lined up")
            if _num(n.get("lag_ms")):
                bits.append(f"the projector showed it {n['lag_ms']:.0f} ms late")
            if n.get("floor_heard_share") is not None:
                bits.append("both cameras looked fine")
            text = "All good last night" + (": " + ", ".join(bits) + "." if bits else ".")
            return " ".join([text] + upd), "low"
        head = "One thing to look at:" if len(lines) == 1 else f"{len(lines)} things to look at:"
        return "\n".join([head] + ["- " + line for line in lines] + upd), "default"


# ----------------------------------------------------------------------------- koi-pond checkup
def describe(rep):
    """A checkup as lines of text."""
    when = time.strftime("%H:%M", time.localtime(rep.get("t", 0)))
    head = "Checkup so far today" if rep.get("now") else f"Checkup of {rep.get('date')} (made at {when})"
    lines = rep.get("problems", []) + rep.get("worse", [])
    out = [f"{head}: " + ("all good" if not lines else "one thing to look at" if len(lines) == 1
                          else f"{len(lines)} things to look at")]
    out += ["  - " + line for line in lines]
    n = rep.get("numbers", {})
    bits = []
    for key, fmt in (("cam_fps", "AI Camera {:g} pictures/s"), ("render_fps", "picture {:g} fps"),
                     ("lag_ms", "projector lag {:.0f} ms"), ("align_error_px", "dots off by {:g} px"),
                     ("match_share", "the two cameras agreed {:.0%}"), ("temp_max", "Pi up to {:g} C")):
        if _num(n.get(key)):
            bits.append(fmt.format(n[key]))
    if n.get("aligned") or n.get("realigned") or n.get("align_failed"):
        bits.append(f"dot checks: {n.get('aligned', 0)} fine, {n.get('realigned', 0)} realigned, "
                    f"{n.get('align_failed', 0)} failed")
    if bits:
        out.append("  (" + "; ".join(bits) + ")")
    return out


def main(argv=None):
    import argparse
    from pathlib import Path

    ap = argparse.ArgumentParser(prog="koi-pond checkup")
    ap.add_argument("what", nargs="?", default="last", choices=("last", "now"))
    a = ap.parse_args(argv)
    state = Path(os.environ.get("STATE_DIRECTORY") or "/var/lib/koi-pond")
    if a.what == "now":
        try:
            rep = json.loads((state / "checkup-now.json").read_text())
        except (OSError, ValueError):
            print("No checkup came back from the pond (is it running? koi-pond status)")
            return 1
    else:
        try:
            reports = json.loads((state / "checkup.json").read_text()).get("reports", [])
        except (OSError, ValueError, AttributeError):
            reports = []
        if not reports:
            print("No checkup yet: the first one is made this evening (or: koi-pond checkup now).")
            return 0
        rep = reports[-1]
    print("\n".join(describe(rep)))
    from .play import Play
    from .safety import Safety
    from .scenes import TITLES
    learned = Safety(state).summary() + Play(state / "play.json").summary(TITLES)
    if learned:
        print("\nWhat it has learned:")
        print("\n".join("  " + line for line in learned))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
