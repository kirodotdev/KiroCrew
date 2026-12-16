"""Gateway-wide Do Not Disturb, timed or until it is turned off.

One setting for the whole gateway, stored in
``~/.kiro/crew/notification_dnd.json`` as ``{"dnd_until": <epoch seconds>}``
(timed), ``{"dnd_manual": true}`` (on until someone turns it off) or
``{"dnd_until": null}`` (off). While it is on, the delivery sink treats every
note that is not urgent like a muted channel's: it stays in history but is
stamped ``silenced`` and forced ``passive``, so no badge, sound, banner, Web
Push or chat bridge delivery is made for it. Nothing is held back to replay
later.

A timed Do Not Disturb ends on its own: :meth:`DoNotDisturb.until` compares the
stored end time with the clock on every read, so no timer runs and nothing is
written when it runs out. The manual choice has no end time and lasts, across
restarts, until it is set off.

A timed end more than :data:`MAX_DND_SECS` ahead is treated as off. The
dashboard never offers one that long, so such a value comes from a clock that
was moved back after Do Not Disturb started, or from a hand edit, and reading it
as off keeps a wrong clock from silencing notes. A file that cannot be read,
holds a ``dnd_until`` that is not a finite number, or a ``dnd_manual`` that is
not exactly ``true`` on its own is read as off too.
"""

from __future__ import annotations

import json
import logging
import math
import threading
import time
from collections.abc import Callable
from typing import Any

from kiro_crew.atomic_write import atomic_write
from kiro_crew.config.loader import config_dir
from kiro_crew.user_json import loads_user_json

logger = logging.getLogger(__name__)

_FILENAME = "notification_dnd.json"

#: Longest Do Not Disturb the gateway accepts or honours. The longest dashboard
#: choice, "until 8:00", is under 24 hours; one more hour covers a daylight
#: saving change inside that span.
MAX_DND_SECS = 25 * 3600


class DndError(ValueError):
    """An end time the gateway refuses (not a number, past, or too far ahead)."""


def _path():
    return config_dir() / _FILENAME


def active_until(raw: Any, now: float) -> float | None:
    """*raw* as a running end time at *now*, or ``None`` when it does not suppress."""
    if not _is_finite_number(raw):
        return None
    if raw <= now or raw > now + MAX_DND_SECS:
        return None
    return float(raw)


#: The in-memory value of the manual choice (on, with no end time). An object of
#: its own, so no value a file holds can be mistaken for it.
_MANUAL = object()


def _read() -> Any:
    """The stored value: an end time, ``_MANUAL``, or anything else (read as off)."""
    path = _path()
    if not path.exists():
        return None
    try:
        data = loads_user_json(path.read_text(encoding="utf-8"))
    except Exception:
        logger.warning("Failed to read %s; Do Not Disturb is off", path, exc_info=True)
        return None
    if not isinstance(data, dict):
        return None
    if "dnd_manual" in data:
        if data.get("dnd_manual") is True and "dnd_until" not in data:
            return _MANUAL
        logger.warning("%s holds a dnd_manual that is not a lone true; read as off", path)
        return None
    raw = data.get("dnd_until")
    if raw is not None and not _is_finite_number(raw):
        logger.warning("%s holds a dnd_until that is not a number (%r); read as off", path, raw)
    return raw


def _is_finite_number(raw: Any) -> bool:
    if not isinstance(raw, (int, float)) or isinstance(raw, bool):
        return False
    try:
        return math.isfinite(raw)
    except OverflowError:
        # An int too large for a float (JSON keeps every digit) is no end time.
        return False


class DoNotDisturb:
    """The gateway's one Do Not Disturb end time; owned by ``DashboardState``."""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._raw: Any = _read()

    def until(self) -> float | None:
        """The running end time of a timed Do Not Disturb, or ``None`` (off or manual)."""
        return active_until(self._raw, self._clock())

    def manual(self) -> bool:
        """Whether Do Not Disturb is on with no end time, until someone turns it off."""
        return self._raw is _MANUAL

    def suppresses(self) -> bool:
        """Whether a note that is not urgent is silenced now."""
        return self.manual() or self.until() is not None

    def view(self) -> dict[str, Any]:
        """``{"until", "manual"}`` as the API and the ``notification_dnd`` frame carry it."""
        return {"until": self.until(), "manual": self.manual()}

    def set(self, until: Any) -> dict[str, Any]:
        """Start a timed Do Not Disturb until *until* (epoch seconds), or end it with ``None``.

        Persists before memory changes, so a failed write leaves the old state.
        Raises :class:`DndError` for an end time that is not a finite number, is
        not in the future, or is more than :data:`MAX_DND_SECS` ahead. Returns
        :meth:`view`.
        """
        now = self._clock()
        if until is not None:
            if not _is_finite_number(until):
                raise DndError("until must be a number of epoch seconds or null")
            if until <= now:
                raise DndError("until must be in the future")
            if until > now + MAX_DND_SECS:
                raise DndError(f"until must be at most {MAX_DND_SECS // 3600} hours ahead")
            until = float(until)
        self._store({"dnd_until": until}, until)
        return self.view()

    def set_manual(self) -> dict[str, Any]:
        """Turn Do Not Disturb on with no end time; it lasts until :meth:`set` ``(None)``."""
        self._store({"dnd_manual": True}, _MANUAL)
        return self.view()

    def _store(self, document: dict[str, Any], raw: Any) -> None:
        with self._lock:
            atomic_write(_path(), json.dumps(document))
            self._raw = raw
