"""A safety net for what the pond learns by itself.

The two cameras' settings (fusion.json), the AI Camera's thresholds for people (referee.json) and
the floor camera's own map (noir-*.json) all change as children play. Each change is made on
evidence and inside limits, but a week of odd evidence (the dog, a party, a moved rug) could still
take them somewhere worse. So every night, at the checkup (checkup.py):

  * today is scored by how well the two cameras agreed: the share of lone children the AI Camera
    saw whose legs the floor camera saw too (match), and how far apart the two put them (gap);
  * if the settings changed today and the score is clearly worse than the last three good days
    (match down by 0.12, or the gap half as big again), the files go back to the newest good
    day's copy, and today counts as a bad day. Only once: if it's still worse after that, with no
    good day since, something in the room changed, and the checkup says so instead;
  * then tonight's files are kept (learned/<date>/, two weeks of them).

summary() says what changed over the last week, for the phone page and `koi-pond checkup`.
"""
from __future__ import annotations

import json
import logging
import math
import os
from pathlib import Path
import shutil
import statistics
import time

log = logging.getLogger("koipond.safety")

FOLDER = "learned"


def _num(v, lo=-1e12, hi=1e12):
    return type(v) in (int, float) and math.isfinite(v) and lo <= v <= hi


def _content(path):
    """A learned file's settings, without when it was saved."""
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None
    if isinstance(data, dict):
        data.pop("saved", None)
    return data


class Safety:
    KEEP = 14
    WORSE_MATCH = 0.12
    WORSE_GAP = 1.5
    MIN_LONE = 300

    def __init__(self, state):
        self.state = Path(state)
        self.folder = self.state / FOLDER

    def files(self):
        return sorted([p for p in (self.state / "fusion.json", self.state / "referee.json") if p.is_file()]
                      + sorted(self.state.glob("noir-*.json")))

    def days(self):
        """[(date, folder, score)] oldest first."""
        out = []
        if not self.folder.is_dir():
            return out
        for d in sorted(self.folder.iterdir()):
            if not d.is_dir() or len(d.name) != 10:
                continue
            try:
                score = json.loads((d / "score.json").read_text())
            except (OSError, ValueError):
                score = {}
            out.append((d.name, d, score if isinstance(score, dict) else {}))
        return out

    def changed_since(self, folder):
        now = {p.name: _content(p) for p in self.files()}
        then = {p.name: _content(p) for p in folder.iterdir() if p.name != "score.json" and p.suffix == ".json"}
        return now != then

    @staticmethod
    def _enough(score):
        return _num(score.get("lone"), 0) and score["lone"] >= Safety.MIN_LONE and _num(score.get("match"), 0, 1)

    def nightly(self, date, numbers, wall=None):
        """Judge today, perhaps go back, then keep tonight's settings. Returns what happened
        ({"rolled_back": date} / {"still_worse": True} / {"kept": date}) or None."""
        wall = time.time() if wall is None else wall
        today = {"match": numbers.get("match_share"), "gap": numbers.get("gap"), "lone": numbers.get("lone", 0),
                 "t": round(wall)}
        days = [d for d in self.days() if d[0] < date]
        result = None
        good = [d for d in days if not d[2].get("bad") and self._enough(d[2])][-3:]
        # (gone back once since the last good day, and still worse: going back again won't help)
        since_good = days[days.index(good[-1]) + 1:] if good else days
        recent_rollback = any(d[2].get("rolled_back") for d in since_good)
        if days and self._enough(today) and good:
            usual_match = statistics.median(d[2]["match"] for d in good)
            gaps = [d[2]["gap"] for d in good if _num(d[2].get("gap"), 0, 1)]
            usual_gap = statistics.median(gaps) if gaps else None
            bad = today["match"] < usual_match - self.WORSE_MATCH or (
                usual_gap is not None and _num(today["gap"], 0, 1) and today["gap"] > self.WORSE_GAP * usual_gap
                and today["gap"] > 0.03)
            if bad:
                today["bad"] = True          # (not a day to go back to, whatever the reason)
            changed = self.changed_since(days[-1][1])
            if not bad or not changed:
                pass                         # (a bad day with the same settings: the room, not the learning)
            elif recent_rollback:
                today["bad"] = True
                result = {"still_worse": True}
                log.warning("The two cameras still agree less than they used to after going back: something "
                            "in the room changed")
            elif bad:
                back = good[-1]
                self.restore(back[1])
                today.update(bad=True, rolled_back=back[0])
                result = {"rolled_back": back[0], "match": today["match"], "usual_match": round(usual_match, 3)}
                log.warning("The two cameras agreed less today (%.0f%%, usually %.0f%%) after their settings "
                            "changed: going back to %s's", 100 * today["match"], 100 * usual_match, back[0])
        self.keep(date, today)
        return result or {"kept": date}

    def restore(self, folder):
        for p in self.files():
            p.unlink(missing_ok=True)
        for p in folder.iterdir():
            if p.suffix == ".json" and p.name != "score.json":
                tmp = self.state / (p.name + ".tmp")
                shutil.copyfile(p, tmp)
                os.replace(tmp, self.state / p.name)

    def keep(self, date, score):
        d = self.folder / date
        try:
            if d.exists():
                shutil.rmtree(d)
            d.mkdir(parents=True)
            for p in self.files():
                shutil.copyfile(p, d / p.name)
            (d / "score.json").write_text(json.dumps(score))
        except OSError as e:
            log.warning("Couldn't keep tonight's learned settings (%s)", e)
            return
        for old in self.days()[:-self.KEEP]:
            shutil.rmtree(old[1], ignore_errors=True)

    # -- what it learned ---------------------------------------------------------------------
    def summary(self, wall=None):
        """Lines: each learned setting now, and a week ago (the copy nearest seven days back)."""
        wall = time.time() if wall is None else wall
        then_dir = None
        for date, d, score in self.days():
            t = score.get("t") if _num(score.get("t")) else None
            if t is not None and t <= wall - 6 * 86400:
                then_dir = d
        now = self._settings(self.state)
        then = self._settings(then_dir) if then_dir is not None else {}
        lines = []
        for key, label, fmt in (
                ("offset_ms", "Timing between the two cameras", lambda v: f"{v:+.0f} ms"),
                ("side", "How far off sideways it allows", lambda v: f"{100 * v:.0f}% of the floor"),
                ("hold_s", "Keeps a child it lost for", lambda v: f"{v:.1f} s"),
                ("gain", "Guessing ahead for running children", lambda v: f"{v:.2f}"),
                ("bright", "Counts people from a score of (daylight)", lambda v: f"{v:.2f}"),
                ("dim", "Counts people from a score of (dim)", lambda v: f"{v:.2f}")):
            if key in now:
                was = f" (a week ago {fmt(then[key])})" if key in then and then[key] != now[key] else ""
                lines.append(f"{label}: {fmt(now[key])}{was}")
        maps = now.get("maps")
        if maps:
            lines.append("The floor camera's own map: " + ", ".join(sorted(maps)))
        return lines

    @staticmethod
    def _settings(folder):
        out = {}
        if folder is None:
            return out
        f = _content(Path(folder) / "fusion.json") or {}
        for k, lo, hi in (("offset_ms", -1000, 1000), ("side", 0, 1), ("hold_s", 0, 60), ("gain", 0, 2)):
            if _num(f.get(k), lo, hi):
                out[k] = f[k]
        r = _content(Path(folder) / "referee.json") or {}
        for k in ("bright", "dim"):
            if _num(r.get(k), 0, 1):
                out[k] = r[k]
        maps = set()
        for p in Path(folder).glob("noir-*.json"):
            m = _content(p) or {}
            how = m.get("how") if isinstance(m, dict) else None
            maps.add({"walk": "from the setup walk", "people": "learned from people"}.get(how, "set up"))
        if maps:
            out["maps"] = maps
        return out
