"""How many WeCom group messages a Bot takes: per sender, and in total.

Each group message a Bot takes starts a turn, so a group's senders are capped: at
most :data:`PER_MINUTE` messages a minute and :data:`PER_DAY` a day from one
sender, and :data:`TOTAL_PER_DAY` a day from everyone in every group one server
serves. Each window rolls (the last 60 seconds, the last 24 hours), so no clock
reset lets a burst through. A message past a cap is dropped, not queued: the
sender sees no reply, and the server logs one line.

The counts are kept on disk (one file per server) so a restart does not reset
them. A file that cannot be read starts empty, and a write that fails keeps the
counts in memory: neither stops the server.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path
from typing import Any

from kiro_crew.atomic_write import atomic_write

logger = logging.getLogger(__name__)

PER_MINUTE = 6
PER_DAY = 50
TOTAL_PER_DAY = 300
MINUTE_SECS = 60.0
DAY_SECS = 86400.0
#: Why a message was dropped, as the host logs it.
SENDER_MINUTE = "sender_minute"
SENDER_DAY = "sender_day"
TOTAL_DAY = "total_day"


class GroupLimits:
    """The rolling counts of one server's group messages, by sender."""

    def __init__(self, path: Path, clock: Any = time.time) -> None:
        self._path = path
        self._clock = clock
        self._taken: dict[str, list[float]] = self._read()
        #: Groups' messages are taken on worker threads at once: one count at a time,
        #: so no older write lands after a newer one.
        self._lock = threading.Lock()

    def _read(self) -> dict[str, list[float]]:
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as exc:
            logger.warning("group limits %s unreadable, starting empty: %s", self._path, exc)
            return {}
        if not isinstance(raw, dict):
            return {}
        return {
            str(sender): [float(t) for t in stamps if isinstance(t, (int, float))]
            for sender, stamps in raw.items()
            if isinstance(stamps, list)
        }

    def take(self, sender: str) -> str | None:
        """Count one message from *sender*; the cap it is past instead, if any."""
        with self._lock:
            return self._take(sender)

    def _take(self, sender: str) -> str | None:
        now = float(self._clock())
        day_ago = now - DAY_SECS
        self._taken = {
            s: kept
            for s, stamps in self._taken.items()
            if (kept := [t for t in stamps if t > day_ago])
        }
        mine = self._taken.get(sender, [])
        if sum(len(stamps) for stamps in self._taken.values()) >= TOTAL_PER_DAY:
            return TOTAL_DAY
        if len(mine) >= PER_DAY:
            return SENDER_DAY
        if sum(1 for t in mine if t > now - MINUTE_SECS) >= PER_MINUTE:
            return SENDER_MINUTE
        self._taken[sender] = [*mine, now]
        self._write()
        return None

    def _write(self) -> None:
        try:
            atomic_write(self._path, json.dumps(self._taken))
        except OSError as exc:
            logger.warning("group limits %s not saved: %s", self._path, exc)
