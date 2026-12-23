"""Review redundant training checkpoints. Never remove best weights, labels or pictures."""
import argparse
from pathlib import Path


def redundant(data, keep):
    root = data / "candidates"
    if root.is_symlink() or not root.is_dir() or keep < 1:
        return []
    complete = []
    for run in root.iterdir():
        if (not run.name.isdecimal() or run.is_symlink() or not run.is_dir()
                or not (run/"result.json").is_file() or (run/"run").is_symlink()):
            continue
        weights = run/"run"/"weights"
        best = weights/"best.pt"
        if weights.is_symlink() or best.is_symlink() or not best.is_file() or best.stat().st_size == 0:
            continue
        complete.append(run)
    paths = []
    for run in sorted(complete, key=lambda p: int(p.name), reverse=True)[keep:]:
        last = run/"run"/"weights"/"last.pt"
        if last.is_file() and not last.is_symlink() and not (run/"KEEP").exists():
            paths.append(last)
    return paths


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    parser.add_argument("--keep", type=int, default=3, help="keep all checkpoints of the newest N runs")
    parser.add_argument("--apply", action="store_true", help="delete listed last.pt files")
    args = parser.parse_args()
    if args.keep < 1:
        parser.error("Keep at least one run.")
    paths = redundant(args.data, args.keep)
    print(f"{len(paths)} older resume checkpoints, {sum(p.stat().st_size for p in paths)/2**20:.0f} MiB")
    for path in paths:
        print(path)
        if args.apply:
            path.unlink()
