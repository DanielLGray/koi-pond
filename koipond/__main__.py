"""python3 -m koipond {run,calibrate,test-camera}"""
from __future__ import annotations

import argparse
import logging
import sys

from . import __version__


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
    r.add_argument("--fps", type=int)
    r.add_argument("--frames", type=int, default=0, help="render N frames off-screen then exit (testing)")
    r.add_argument("--screenshot", help="save the last frame to this PNG")

    c = sub.add_parser("calibrate", help="line up the camera with the projection")
    c.add_argument("--windowed", action="store_true")

    t = sub.add_parser("test-camera", help="print detections in the terminal")
    t.add_argument("--seconds", type=int, default=30)

    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(levelname)s %(name)s: %(message)s")
    from . import app
    from .display import DisplayError

    if args.cmd is None:
        args = ap.parse_args(list(argv if argv is not None else sys.argv[1:]) + ["run"])
    try:
        if args.cmd == "calibrate":
            return app.calibrate(args)
        if args.cmd == "test-camera":
            return app.test_camera(args)
        return app.run(args)
    except DisplayError as e:
        logging.getLogger("koipond").error("%s", e)
        return 2


if __name__ == "__main__":
    sys.exit(main())
