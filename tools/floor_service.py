"""Opt-in per-user camera helpers. The AI Camera service stays independent."""
import argparse
from pathlib import Path
import re
import shlex
import subprocess
import sys


def unit(kind, mapping, pose=None, host=None, line=None, width=0):
    helper = Path(__file__).resolve().with_name("floor_input.py")
    cmd = [sys.executable, "-u", str(helper), "--map", str(mapping.resolve()), "--touch-width", str(width)]
    if kind == "brio":
        cmd += ["--camera", "brio"]
        if pose:
            cmd += ["--pose", str(pose.resolve())]
        if line is None:
            line = 0 if pose else .9
        if not pose and not line:
            raise ValueError("Choose a touch strip or supply a pose model.")
    else:
        if not host or not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.@:-]*", host):
            raise ValueError("Provide a pond SSH destination with --host user@hostname.")
        cmd += ["--noir", "--pipe"]
        line = .9 if line is None else line
        if not line:
            raise ValueError("Choose a non-zero NoIR strip height.")
    if not 0 <= line <= 1 or not 0 <= width <= 64:
        raise ValueError("Line must be 0..1 and width 0..64.")
    cmd += ["--line", str(line)]
    script = shlex.join(cmd)
    if kind == "noir":
        script += " | " + shlex.join(["ssh", "-T", "-oBatchMode=yes", "-oConnectTimeout=10",
                                     "-oServerAliveInterval=10", "-oServerAliveCountMax=3", "--", host,
                                     "cd /opt/koi-pond && python3 -m koipond.sensors"])
    if any(c in script for c in "\r\n"):
        raise ValueError("Invalid path")
    # systemd quoting and specifiers are separate from the shell's argument quoting.
    quoted = script.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", "$$")
    return f"""[Unit]
Description=Koi Pond {kind} floor input
After=network-online.target
StartLimitIntervalSec=0

[Service]
ExecStart=/bin/bash -o pipefail -c "{quoted}"
Restart=always
RestartSec=8
TimeoutStopSec=8
Nice=10
NoNewPrivileges=yes

[Install]
WantedBy=default.target
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kind", choices=["brio", "noir"])
    parser.add_argument("--map", type=Path)
    parser.add_argument("--pose", type=Path)
    parser.add_argument("--host")
    parser.add_argument("--line", type=float)
    parser.add_argument("--touch-width", type=int, default=0)
    parser.add_argument("--boot", action="store_true", help="enable this user's services before login")
    parser.add_argument("--remove", action="store_true")
    args = parser.parse_args()
    name = f"koi-{args.kind}.service"
    path = Path.home()/".config/systemd/user"/name

    def ctl(*cmd):
        subprocess.run(["systemctl", "--user", *cmd], check=True)

    if args.remove:
        ctl("disable", "--now", name)
        path.unlink(missing_ok=True)
        ctl("daemon-reload")
        return
    # (a NoIR needs no map of its own: the pond learns where the floor is from its AI Camera)
    if not args.map or (args.kind == "brio" and not args.map.is_file()) or (args.pose and not args.pose.is_file()):
        parser.error("Set up the map first (--map; a NoIR's file may not exist yet) and check the pose model path.")
    if (args.kind == "brio" and args.host) or (args.kind == "noir" and args.pose):
        parser.error("--host is for NoIR and --pose is for Brio.")
    try:
        content = unit(args.kind, args.map, args.pose, args.host, args.line, args.touch_width)
    except ValueError as exc:
        parser.error(str(exc))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    ctl("daemon-reload")
    ctl("enable", name)
    ctl("restart", name)
    print(f"Check with systemctl --user status {name}")
    if args.boot:
        subprocess.run(["loginctl", "enable-linger"], check=True)
    else:
        print("For startup before login enable lingering for this user with loginctl enable-linger.")


if __name__ == "__main__":
    main()
