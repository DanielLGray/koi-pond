"""Tell systemd we're alive (sd_notify), without needing libsystemd.

The service has WatchdogSec=: if the main loop ever freezes (a stuck display driver, say),
systemd stops getting "WATCHDOG=1", kills the pond (faulthandler prints where it was stuck into
the journal) and starts it again - instead of a frozen picture until someone notices. Outside
systemd (no $NOTIFY_SOCKET) every call does nothing.
"""
from __future__ import annotations

import os
import socket


class Notifier:
    def __init__(self):
        self.sock = None
        addr = os.environ.get("NOTIFY_SOCKET")
        if not addr:
            return
        if addr.startswith("@"):     # an abstract socket
            addr = "\0" + addr[1:]
        try:
            self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM | socket.SOCK_CLOEXEC)
            self.sock.connect(addr)
        except OSError:
            self.sock = None

    def send(self, *lines):
        if self.sock is None:
            return
        try:
            self.sock.send("\n".join(lines).encode("utf-8", "replace"))
        except OSError:
            pass

    def close(self):
        if self.sock is not None:
            self.sock.close()
            self.sock = None
