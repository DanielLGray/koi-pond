"""Stop key presses reaching the Linux text console behind the projection.

The pond draws straight to the screen (KMS), but the keyboard still talks to the text console
underneath it too. A child mashing keys would be typing into the login prompt, and some
combinations do real things there: Ctrl+Alt+Del reboots, Alt+F1..F12 switch to another console
(the pond disappears). Turning the console's keyboard "off" (the KDSKBMODE ioctl, K_OFF) stops
all of that while the pond runs; the pond still reads the keys through evdev. It's switched back
when the pond stops (and by the service's ExecStopPost, in case it was killed).

Needs CAP_SYS_TTY_CONFIG and the tty group: the systemd service grants both. When run by hand
over SSH it just logs that it couldn't, and carries on.
"""
from __future__ import annotations

import array
import fcntl
import logging
import os

log = logging.getLogger("koipond.console")

KDGKBMODE = 0x4B44
KDSKBMODE = 0x4B45
K_UNICODE = 0x03
K_OFF = 0x04
SAVED = "console-kbmode"   # in the state folder: the mode to put back


class ConsoleKeyboard:
    def __init__(self, state, path="/dev/tty0"):
        self.state = state
        self.path = path
        self.fd = None
        self.old = None

    def mute(self):
        try:
            fd = os.open(self.path, os.O_WRONLY | os.O_NOCTTY)
        except OSError as e:
            log.info("Console keyboard left alone (%s: %s)", self.path, e.strerror)
            return False
        try:
            buf = array.array("i", [0])
            fcntl.ioctl(fd, KDGKBMODE, buf, True)
            old = buf[0]
            if old != K_OFF:
                fcntl.ioctl(fd, KDSKBMODE, K_OFF)
        except OSError as e:
            log.info("Console keyboard left alone (%s) - the service grants CAP_SYS_TTY_CONFIG for this",
                     e.strerror)
            os.close(fd)
            return False
        self.fd, self.old = fd, (old if old != K_OFF else K_UNICODE)
        try:
            (self.state / SAVED).write_text(str(self.old))
        except OSError:
            pass
        log.info("Console keyboard muted while the pond runs (keys can't reach the login prompt)")
        return True

    def restore(self):
        if self.fd is None:
            return
        try:
            fcntl.ioctl(self.fd, KDSKBMODE, self.old)
        except OSError as e:
            log.warning("Couldn't give the keyboard back to the console: %s", e)
        finally:
            os.close(self.fd)
            self.fd = None
        try:
            (self.state / SAVED).unlink()
        except OSError:
            pass


def restore_saved(state, path="/dev/tty0"):
    """`python3 -m koipond console-restore` (the service's ExecStopPost): undo a mute that was
    never undone because the pond was killed. A no-op if nothing was saved."""
    try:
        mode = int((state / SAVED).read_text().strip())
    except (OSError, ValueError):
        return 0
    try:
        fd = os.open(path, os.O_WRONLY | os.O_NOCTTY)
        try:
            fcntl.ioctl(fd, KDSKBMODE, mode)
        finally:
            os.close(fd)
        (state / SAVED).unlink()
    except OSError as e:
        log.warning("Couldn't restore the console keyboard: %s", e)
        return 1
    return 0
