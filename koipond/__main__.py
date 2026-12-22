"""python3 -m koipond {run,calibrate,test-camera,stats,report,weather,console-restore}"""
from __future__ import annotations

import argparse
import faulthandler
import logging
import sys

from . import __version__
from .logsetup import setup as _setup_logging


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
    r.add_argument("--scene", help="koi, bubbles, race, trains, bowling, space, piano, bubblewrap, followme, colorpop, "
                                   "fireflies, paint, lava or moles (default: last chosen / config)")
    r.add_argument("--no-log", action="store_true", help="don't write data logs")
    r.add_argument("--fps", type=int)
    r.add_argument("--frames", type=int, default=0, help="render N frames off-screen then exit (testing)")
    r.add_argument("--screenshot", help="save the last frame to this PNG")

    c = sub.add_parser("calibrate", help="line up the camera with the projection")
    c.add_argument("--windowed", action="store_true")
    c.add_argument("--focus", action="store_true")
    c.add_argument("--color", action="store_true")

    sub.add_parser("setup", help="run guided focus, calibration and color setup")

    t = sub.add_parser("test-camera", help="print detections in the terminal")
    t.add_argument("--seconds", type=int, default=30)

    sub.add_parser("console-restore", help="give the keyboard back to the text console (service stop)")
    sub.add_parser("check-config", help="check the config file for mistakes")
    diag = sub.add_parser("diagnostics", help="print aggregate hardware and performance JSON")
    diag.add_argument("--days", type=int, default=7)
    st = sub.add_parser("study", help="log much more for a while, to tune the pond (see study.py)")
    st.add_argument("what", nargs="?", default="status", help="days (1-60), off, or status")
    st.add_argument("--pictures", action="store_true", help="also save small grey camera pictures")
    rs = sub.add_parser("set-rest", help="change rest.after_minutes or rest.night in the config file")
    rs.add_argument("what", choices=("rest", "night"))
    rs.add_argument("value")
    w = sub.add_parser("weather", help="fetch the weather once and print what the badge would say")
    w.add_argument("--place", help="override weather.place")

    s = sub.add_parser("stats", help="summarise the data logs")
    s.add_argument("--days", type=int, default=7)
    s.add_argument("--json", action="store_true", help="machine-readable output")
    s.add_argument("--logs", help="log folder (default: the state folder's logs/)")

    rp = sub.add_parser("report", help="bundle logs + system info into a .tar.gz to share")
    rp.add_argument("--days", type=int, default=None, help="default: the whole study, or 14 days")
    rp.add_argument("--max-mb", type=float, default=25, help="keep the file under this size (default 25)")
    rp.add_argument("--with-images", action="store_true", help="include camera/pond snapshots")
    rp.add_argument("--out", help="output file (default ~/koi-pond-report-<host>-<time>.tar.gz)")

    args = ap.parse_args(argv)
    if args.cmd == "diagnostics":
        from . import config, diagnostics
        if not 1 <= args.days <= 30:
            ap.error("--days must be between 1 and 30")
        print(diagnostics.export(config.state_dir() / "logs", args.days))
        return 0
    if args.cmd is None:
        args = ap.parse_args(list(argv if argv is not None else sys.argv[1:]) + ["run"])
    _setup_logging(args.verbose, quiet=args.cmd in ("weather", "stats", "report", "console-restore", "check-config",
                                                         "set-rest", "study"))
    try:
        faulthandler.enable()  # C-level crashes (SDL, drivers) still leave a Python stack in the journal
    except (OSError, ValueError, AttributeError):  # stderr isn't a real file (e.g. under a test runner)
        pass

    from . import app
    from .display import DisplayError

    try:
        if args.cmd in ("calibrate", "setup"):
            from .calibrate import CalibrationError, CameraStuck
            try:
                return app.calibrate(args) if args.cmd == "calibrate" else app.setup(args)
            except CameraStuck as e:
                logging.getLogger("koipond").error("%s", e)
                app._hard_exit(1)     # (a normal exit would wait on the stuck camera)
            except CalibrationError as e:
                logging.getLogger("koipond").error("%s", e)
                return 1
        if args.cmd == "test-camera":
            return app.test_camera(args)
        if args.cmd == "stats":
            from . import stats
            return stats.main(args)
        if args.cmd == "report":
            from . import report
            return report.main(args)
        if args.cmd == "check-config":
            from . import config
            return config.check(args.config)
        if args.cmd == "study":
            from . import config, study

            state = config.state_dir()
            if args.what == "status":
                print(study.describe(study.read(state)))
                return 0
            if args.what == "off":
                print(study.describe(study.stop(state)))
                return 0
            try:
                st = study.start(state, float(args.what), args.pictures)
            except ValueError as e:
                print(f"Not started: {e}")
                return 1
            print(study.describe(st))
            cfg = config.load(args.config or config.DEFAULT_PATH)
            if not cfg["datalog"]["enabled"]:
                print("But logging is switched off (datalog.enabled = false): nothing will be recorded "
                      "until it's on again (koi-pond config).")
            if args.pictures and not cfg["camera"]["enabled"]:
                print("But the camera is switched off (camera.enabled = false): there will be no pictures.")
            mb = float(cfg["datalog"].get("max_mb") or 0)
            if 0 < mb < study.budget_mb(state / "logs"):
                print(f"Note: your config caps the logs at {mb:.0f} MB (datalog.max_mb), so the oldest logs will be "
                      "deleted to make room. Set max_mb = 0 to let a study use up to 10% of the SD card.")
            return 0
        if args.cmd == "set-rest":
            from . import config
            try:
                print(config.set_rest(args.config or config.DEFAULT_PATH, args.what, args.value))
            except (ValueError, OSError) as e:
                print(f"Not changed: {e}")
                return 1
            return 0
        if args.cmd == "console-restore":
            from . import config, console
            return console.restore_saved(config.state_dir())
        if args.cmd == "weather":
            return app.weather_check(args)
        return app.run(args)
    except DisplayError as e:
        logging.getLogger("koipond").error("%s", e)
        return 2
    except ImportError as e:
        logging.getLogger("koipond").error("Missing package: %s (run 'koi-pond doctor')", e)
        return 3


if __name__ == "__main__":
    sys.exit(main())
