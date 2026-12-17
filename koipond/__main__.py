"""python3 -m koipond {run,calibrate,test-camera,stats,report}"""
from __future__ import annotations

import argparse
import faulthandler
import logging
import os
import sys

from . import __version__

# journald understands a "<N>" prefix as the syslog priority, so `journalctl -p warning` works.
_PRIORITY = {logging.DEBUG: 7, logging.INFO: 6, logging.WARNING: 4, logging.ERROR: 3, logging.CRITICAL: 2}


class _JournalPrefix(logging.Filter):
    def filter(self, record):
        record.prio = _PRIORITY.get(record.levelno, 6)
        return True


def _setup_logging(verbose):
    level = logging.DEBUG if verbose else logging.INFO
    if os.environ.get("JOURNAL_STREAM"):  # running under systemd
        h = logging.StreamHandler(sys.stdout)
        h.addFilter(_JournalPrefix())
        h.setFormatter(logging.Formatter("<%(prio)d>%(levelname)s %(name)s: %(message)s"))
        logging.basicConfig(level=level, handlers=[h])
    else:
        logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                            datefmt="%H:%M:%S")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="koipond", description="Interactive projected koi pond")
    ap.add_argument("--config", help="config file (default /etc/koi-pond/config.toml)")
    ap.add_argument("-v", "--verbose", action="store_true")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd")

    r = sub.add_parser("run", help="run the pond (default)")
    r.add_argument("--windowed", action="store_true", help="run in a window (desktop testing; click = splash)")
    r.add_argument("--no-camera", action="store_true", help="don't use the camera")
    r.add_argument("--demo", action="store_true", help="simulated visitors instead of the camera")
    r.add_argument("--debug", action="store_true", help="draw detections and fps")
    r.add_argument("--scene", help="koi, bubbles, race, trains or bowling (default: last chosen / config)")
    r.add_argument("--no-log", action="store_true", help="don't write data logs")
    r.add_argument("--fps", type=int)
    r.add_argument("--frames", type=int, default=0, help="render N frames off-screen then exit (testing)")
    r.add_argument("--screenshot", help="save the last frame to this PNG")

    c = sub.add_parser("calibrate", help="line up the camera with the projection")
    c.add_argument("--windowed", action="store_true")

    t = sub.add_parser("test-camera", help="print detections in the terminal")
    t.add_argument("--seconds", type=int, default=30)

    s = sub.add_parser("stats", help="summarise the data logs")
    s.add_argument("--days", type=int, default=7)
    s.add_argument("--json", action="store_true", help="machine-readable output")
    s.add_argument("--logs", help="log folder (default: the state folder's logs/)")

    rp = sub.add_parser("report", help="bundle logs + system info into a .tar.gz to share")
    rp.add_argument("--days", type=int, default=14)
    rp.add_argument("--with-images", action="store_true", help="include camera/pond snapshots")
    rp.add_argument("--out", help="output file (default ~/koi-pond-report-<host>-<time>.tar.gz)")

    args = ap.parse_args(argv)
    if args.cmd is None:
        args = ap.parse_args(list(argv if argv is not None else sys.argv[1:]) + ["run"])
    _setup_logging(args.verbose)
    faulthandler.enable()  # C-level crashes (SDL, drivers) still leave a Python stack in the journal

    from . import app
    from .display import DisplayError

    try:
        if args.cmd == "calibrate":
            return app.calibrate(args)
        if args.cmd == "test-camera":
            return app.test_camera(args)
        if args.cmd == "stats":
            from . import stats
            return stats.main(args)
        if args.cmd == "report":
            from . import report
            return report.main(args)
        return app.run(args)
    except DisplayError as e:
        logging.getLogger("koipond").error("%s", e)
        return 2
    except ImportError as e:
        logging.getLogger("koipond").error("Missing package: %s (run 'koi-pond doctor')", e)
        return 3


if __name__ == "__main__":
    sys.exit(main())
