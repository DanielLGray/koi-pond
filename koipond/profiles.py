"""Version room calibrations and correct small uniform errors in canvas pixels."""
import argparse
import json
import re

import numpy as np

from .config import state_dir, load
from .geometry import Mapper, homography_problem, reprojection_errors


def read(path):
    data = json.loads(path.read_text())
    h = np.asarray(data["homography"], dtype=float)
    if h.shape != (3, 3) or not np.isfinite(h).all():
        raise ValueError("Invalid calibration")
    why = homography_problem(h, data["camera_size"], data["pond_size"], strict=False)
    if why:
        raise ValueError(why)
    return data


def drift(old, new):
    w, h = new["camera_size"]
    pts = [(x*w, y*h) for x in (.1, .5, .9) for y in (.1, .5, .9)]
    scale = np.asarray(old["camera_size"]) / (w, h)
    pond = np.asarray(new["pond_size"]) / old["pond_size"]
    mapper = Mapper(old["camera_size"], old["pond_size"], old["homography"])
    targets = [pond * mapper.to_pond(*(p * scale)) for p in pts]
    return max(reprojection_errors(new["homography"], pts, targets))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["save", "restore", "compare", "list", "shift", "tag", "undo"])
    parser.add_argument("args", nargs="*")
    a = parser.parse_args()
    root = state_dir()
    active = root / "calibration.json"
    folder = root / "profiles"
    folder.mkdir(exist_ok=True)
    if a.action == "list":
        print(*(p.stem for p in sorted(folder.glob("*.json"))), sep="\n")
        return
    dc = load()["display"]
    flip = [dc["flip_x"], dc["flip_y"]]
    if a.action == "tag":
        if not active.exists():
            return
        data = read(active)
        if "flip" in data:
            return
        data["flip"] = flip
    elif a.action == "undo":
        # (the automatic ones: a room saved by hand as "before-party" isn't one)
        backups = sorted(p for p in folder.glob("before-*.json") if p.stem[7:].isdigit())
        if not backups:
            parser.error("No previous calibration to restore.")
        data = read(backups[-1])
    elif a.action == "shift":
        dx, dy = map(int, a.args)
        data = read(active)
        if max(abs(dx), abs(dy)) > min(data["pond_size"]) / 5:
            parser.error("Large shift. Run koi-pond calibrate instead.")
        old = data.setdefault("flip", flip)
        dx, dy = [(-d if old[i] != flip[i] else d) for i, d in enumerate((dx, dy))]
        data["homography"] = [[1, 0, dx], [0, 1, dy], [0, 0, 1]] @ np.array(data["homography"])
        data.pop("rms_error_px", None)
    else:
        if len(a.args) != 1 or not re.fullmatch(r"[\w-]+", a.args[0]):
            parser.error("Give one room name with letters, numbers, underscores or dashes")
        profile = folder / (a.args[0] + ".json")
        if a.action == "save":
            read(active)
            with profile.open("xb") as out:
                out.write(active.read_bytes())
            return
        data = read(profile)
        if a.action == "compare":
            error = drift(data, read(active))
            print(f"Maximum mapping change {error:.1f} px", "CHECK ALIGNMENT" if error > 12 else "")
            return
    mapper = Mapper(data.pop("camera_size"), data.pop("pond_size"), data.pop("homography"))
    data.pop("created", None)
    mapper.save(active, data)


if __name__ == "__main__":
    try:
        main()
    except (OSError, KeyError, ValueError) as exc:
        raise SystemExit(str(exc))
