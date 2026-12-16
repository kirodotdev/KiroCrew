"""A session snooze as a stored value, and the keep a snoozed tab shares with a pinned one.

A snoozed slot holds ``snoozed_until`` (epoch seconds) in memory and on its
metadata line until the wake (``session_snooze.wake_due_sessions``) clears it
and records ``snooze_woke_at``. The line is a file the agent's own tools can
write, so every read of either key goes through :func:`snooze_epoch`.

A snoozed tab is idle by design, and the automatic filters that drop an idle
tab (the restore budget, the restore window, the channel reconciler's age
cutoff, the idle sweep and a folder's Chat expiry time) would otherwise drop it
before its wake. Each of them asks :func:`kept_like_pinned`. The idle filters
keep a snoozed tab exactly as they keep a pinned tab. The restore drivers and
channel reconciler give that keep only while the live count is under
``MAX_LIVE_SLOTS``. No close reads it.

The route (``chat_folders.api_chat_slot_snooze``) and the wake both read the
time through :func:`clock`, so a test replaces that one function instead of
sleeping.

Standard library only: the restore drivers, the channel reconciler and the
retention sweep all import it.
"""

from __future__ import annotations

import math
import time
from typing import Final

#: The nearest a snooze may end: a shorter one is a mis-click, not a reminder.
MIN_LEAD_SECS: Final = 60.0
#: The furthest a snooze may end, so a typo cannot hide a session for years.
MAX_LEAD_SECS: Final = 366 * 86400.0


def clock() -> float:
    """The wall clock in epoch seconds. Tests replace it on this module."""
    return time.time()


class InvalidUntil:
    """The type of :data:`INVALID`."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "<invalid snooze>"


#: What :func:`parse_until` returns for a value the route refuses.
INVALID: Final = InvalidUntil()


def parse_until(raw: object, *, now: float) -> float | None | InvalidUntil:
    """The instant a request body names, ``None`` to wake early, or :data:`INVALID`.

    *raw* must be ``None`` or a finite int or float from ``now + MIN_LEAD_SECS``
    to ``now + MAX_LEAD_SECS`` inclusive. A bool is refused although Python
    counts it as an int, and so is an integer too large for a float. The JSON
    parser accepts ``NaN`` and ``Infinity``, so the finite check is what refuses them.
    """
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return INVALID
    try:
        value = float(raw)
    except OverflowError:
        return INVALID
    if not math.isfinite(value) or not now + MIN_LEAD_SECS <= value <= now + MAX_LEAD_SECS:
        return INVALID
    return value


def snooze_epoch(raw: object) -> float | None:
    """*raw* as positive finite epoch seconds, or ``None``.

    A bool, a non-number, an integer too large for a float, NaN, infinity and
    a value of 0 or less all read as unset, so a forged line value never
    reaches the wake check or a keep.
    """
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    try:
        value = float(raw)
    except OverflowError:
        return None
    return value if math.isfinite(value) and value > 0 else None


def line_pair(meta: dict | None) -> tuple[float | None, float | None]:
    """The validated snooze pair from a metadata line, or the unset pair."""
    line = meta or {}
    return snooze_epoch(line.get("snoozed_until")), snooze_epoch(line.get("snooze_woke_at"))


def wake_activity(meta: dict | None) -> float:
    """The validated wake time as restore activity, or 0 for unset or future values."""
    woke_at = line_pair(meta)[1]
    return woke_at if woke_at is not None and woke_at <= clock() else 0.0


def kept_like_pinned(pinned: object, snoozed_until: object, *, snooze_room: bool = True) -> bool:
    """Whether a tab gets the keep a pinned tab gets: it is pinned, or it is snoozed.

    *pinned* and *snoozed_until* are the slot's values or the metadata line's.
    *snooze_room* False withholds the keep from a tab that is snoozed and not
    pinned. Three callers pass it: ``_kept_past_budget`` (``room=``, the open-tab
    restore past its budget), ``recent_candidates.recent_session_wanted`` (the
    recent-sessions restore's one-hop judge and its per-chat read) and
    ``eligible_channel_sessions`` (both ``snooze_room=``). Those reads only filter.
    Each builder asks ``channel_slot_eligibility.snooze_room`` again before it
    builds a tab that only its snooze keeps. The channel reconciler does not
    default-file such a tab, so its final room read has no await before the slot
    insert.
    """
    return bool(pinned) or (snooze_room and snooze_epoch(snoozed_until) is not None)
