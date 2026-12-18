"""Logging setup shared by the app and the camera process."""
from __future__ import annotations

import logging
import os
import sys

# journald reads a "<N>" prefix as the syslog priority, so `journalctl -p warning` works.
_PRIORITY = {logging.DEBUG: 7, logging.INFO: 6, logging.WARNING: 4, logging.ERROR: 3, logging.CRITICAL: 2}


class _JournalPrefix(logging.Filter):
    def filter(self, record):
        record.prio = _PRIORITY.get(record.levelno, 6)
        return True


def setup(verbose=False, quiet=False):
    """quiet: one-off commands that print their own answer (weather, stats...) only show problems."""
    level = logging.DEBUG if verbose else logging.WARNING if quiet else logging.INFO
    if os.environ.get("JOURNAL_STREAM"):  # running under systemd
        h = logging.StreamHandler(sys.stdout)
        h.addFilter(_JournalPrefix())
        h.setFormatter(logging.Formatter("<%(prio)d>%(levelname)s %(processName)s %(name)s: %(message)s"))
        logging.basicConfig(level=level, handlers=[h], force=True)
    else:
        logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                            datefmt="%H:%M:%S", force=True)
