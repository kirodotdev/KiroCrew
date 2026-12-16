"""The assumed wire shape of a usage limit that names its window.

Kiro's usage limits are moving from one monthly allowance to several windows
(a rolling 5-hour window, a weekly one, the monthly one). The service has not
fixed how it reports them, so every field name and value Kiro Crew assumes about
that report lives here and nowhere else: when the real shape is known, the edit is
in this file. Two readers consume it:

- a spent limit: the JSON-RPC error frame the Kiro engine sends for an HTTP 402
  (``data.errorType`` plus the assumed :data:`LIMIT_REASON_KEY` and
  :data:`LIMIT_RESET_KEY` fields beside it);
- the usage answer: GetUsageLimits, with the assumed per-window list under
  :data:`USAGE_WINDOWS_KEY`.

Everything a reader gets back is Kiro Crew's own normalized form: a
:class:`UsageWindow` and a :class:`LimitWindow`. Nothing past the gateway sees a
wire name.

Each user-visible use of a window is behind the ``usage_limit_windows`` Feature
Preview (:func:`usage_limit_windows_on`), default off. With it off, or when a
report carries none of the assumed fields, behaviour is what it was before this
module existed.

At import time this module loads only the standard library and
``kiro_crew.limit_reset`` (itself stdlib-only), so the usage client, which avoids
boot-time imports, can import it.
"""

from __future__ import annotations

import enum
import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

# The furthest reset a spent limit's reset may name: the same bound as the parser
# for a limit sentence's "resets ..." clause (itself stdlib-only), a week and a day.
from kiro_crew.limit_reset import MAX_RESET_AHEAD_SECS

#: The furthest reset a GetUsageLimits window or pack may name. The longest window
#: is a month; 35 days covers a monthly reset read just after it opened.
USAGE_RESET_MAX_AHEAD_SECS: Final[int] = 35 * 24 * 3600


class UsageWindow(str, enum.Enum):
    """Which allowance a usage reading or a spent limit belongs to."""

    FIVE_HOUR = "five_hour"
    WEEKLY = "weekly"
    MONTHLY = "monthly"
    #: A limit that names no window this module knows, or none at all.
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class LimitWindow:
    """One window's state: how much of it is used and when it opens again.

    ``percent`` is the share used, 0 to 100 or more (an overage reads past 100),
    ``None`` when the report gives none. ``reset_at`` is epoch seconds, ``None``
    when the report gives no reset this module reads.
    """

    window: UsageWindow
    percent: float | None = None
    reset_at: float | None = None


# --- Spent limit: the Kiro engine's 402 error frame --------------------------

#: The ``data.errorType`` values that mean a usage limit is spent. Known, not
#: assumed: ``UsageLimitReachedError`` is the Kiro engine's (KAS) type for an HTTP
#: 402; ``MonthlyLimitError`` is the older Kiro CLI's.
LIMIT_ERROR_TYPES: Final[frozenset[str]] = frozenset(
    {"UsageLimitReachedError", "MonthlyLimitError"}
)

#: ASSUMED: the ``data`` key that names which limit was hit. Today the engine reads
#: the service's reason and drops it, so no frame carries this key yet.
LIMIT_REASON_KEY: Final[str] = "reason"

#: ASSUMED: the ``data`` key that says when the spent limit opens again. Read by
#: :func:`reset_at_from_wire`: epoch seconds, epoch milliseconds or an ISO 8601
#: instant.
LIMIT_RESET_KEY: Final[str] = "resetAt"

#: ASSUMED: reason values and window names, upper-cased, mapped to a window. The
#: service's monthly reason (``MONTHLY_REQUEST_COUNT``) is known; the 5-hour and
#: weekly ones are guesses. The service's ``HOURLY_REQUEST_COUNT`` is left out on
#: purpose: an hour is not a 5-hour window, so it reads as :attr:`UsageWindow.UNKNOWN`
#: until the contract says otherwise.
WIRE_WINDOWS: Final[Mapping[str, UsageWindow]] = {
    "FIVE_HOUR": UsageWindow.FIVE_HOUR,
    "FIVE_HOUR_REQUEST_COUNT": UsageWindow.FIVE_HOUR,
    "FIVE_HOUR_USAGE": UsageWindow.FIVE_HOUR,
    "WEEKLY": UsageWindow.WEEKLY,
    "WEEKLY_REQUEST_COUNT": UsageWindow.WEEKLY,
    "WEEKLY_USAGE": UsageWindow.WEEKLY,
    "MONTHLY": UsageWindow.MONTHLY,
    "MONTHLY_REQUEST_COUNT": UsageWindow.MONTHLY,
    "MONTHLY_USAGE": UsageWindow.MONTHLY,
}


# --- Usage answer: GetUsageLimits ---------------------------------------------

#: ASSUMED: the top-level GetUsageLimits key holding one entry per window.
USAGE_WINDOWS_KEY: Final[str] = "limitWindows"
#: ASSUMED: an entry's window name, read through :data:`WIRE_WINDOWS`.
USAGE_WINDOW_TYPE_KEY: Final[str] = "windowType"
#: ASSUMED: an entry's share used, 0 to 100.
USAGE_WINDOW_PERCENT_KEY: Final[str] = "percentUsed"
#: ASSUMED: an entry's reset, read by :func:`reset_at_from_wire`.
USAGE_WINDOW_RESET_KEY: Final[str] = "resetAt"
#: ASSUMED: the top-level key of an add-on credit pack the user bought, if any.
USAGE_PACK_KEY: Final[str] = "addOnCredits"


# --- The switch ----------------------------------------------------------------

#: The Feature Preview, under ``dashboard.feature_previews``, that turns on every
#: user-visible use of a window: the spent-limit card naming its window and the
#: usage readout showing more than one window. Default off.
USAGE_LIMIT_WINDOWS_PREVIEW: Final[str] = "usage_limit_windows"


def usage_limit_windows_on(cfg: Any = None) -> bool:
    """Whether the ``usage_limit_windows`` preview is on. Off when unreadable; never raises.

    *cfg* is a loaded configuration, ``None`` for the live one
    (``edition_locks.preview_on``), so an LTS build reads it off.
    """
    from kiro_crew.edition_locks import preview_on  # lazy: this module is stdlib-only

    return preview_on(USAGE_LIMIT_WINDOWS_PREVIEW, cfg)


# --- Readers -------------------------------------------------------------------


def window_from_wire(value: object) -> UsageWindow:
    """The window a wire reason or window name means; ``UNKNOWN`` for anything else.

    Case and the ``-`` / ``_`` / space spelling are ignored, and Kiro Crew's own
    names (``five_hour``) read too.
    """
    if not isinstance(value, str):
        return UsageWindow.UNKNOWN
    key = value.strip().upper().replace("-", "_").replace(" ", "_")
    return WIRE_WINDOWS.get(key, UsageWindow.UNKNOWN)


def reset_at_from_wire(
    value: object, now: float, *, max_ahead: float = MAX_RESET_AHEAD_SECS
) -> float | None:
    """Epoch seconds a wire reset names, or ``None``.

    A number is epoch seconds, or epoch milliseconds when it is too large to be
    seconds; a string is an ISO 8601 instant with a zone (a ``Z`` suffix reads as
    UTC). *now* is epoch seconds. ``None`` for any other type, a naive instant, an
    instant not ahead of *now*, or one more than *max_ahead* seconds out: by default
    :data:`MAX_RESET_AHEAD_SECS`, the bound for a spent limit; a usage entry passes
    :data:`USAGE_RESET_MAX_AHEAD_SECS`. Never raises.
    """
    at: float | None = None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        at = float(value)
        # Epoch milliseconds: any value past year 5000 in seconds is milliseconds.
        if at > 1e11:
            at /= 1000.0
    elif isinstance(value, str):
        text = value.strip()
        if text.endswith(("Z", "z")):
            text = text[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            return None
        if parsed.tzinfo is None:
            return None
        at = parsed.timestamp()
    if at is None or not math.isfinite(at):
        return None
    if not 0 < at - now <= max_ahead:
        return None
    return at


def _percent(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) and number >= 0 else None


def limit_window_from_usage_entry(entry: object, now: float) -> LimitWindow | None:
    """One :data:`USAGE_WINDOWS_KEY` entry as a :class:`LimitWindow`, or ``None``.

    ``None`` when *entry* is not a mapping or names no window this module knows, so
    a reader skips an entry it cannot place rather than showing an unnamed bar.
    """
    if not isinstance(entry, Mapping):
        return None
    window = window_from_wire(entry.get(USAGE_WINDOW_TYPE_KEY))
    if window is UsageWindow.UNKNOWN:
        return None
    return LimitWindow(
        window=window,
        percent=_percent(entry.get(USAGE_WINDOW_PERCENT_KEY)),
        reset_at=reset_at_from_wire(
            entry.get(USAGE_WINDOW_RESET_KEY), now, max_ahead=USAGE_RESET_MAX_AHEAD_SECS
        ),
    )


__all__ = [
    "LIMIT_ERROR_TYPES",
    "LIMIT_REASON_KEY",
    "LIMIT_RESET_KEY",
    "LimitWindow",
    "MAX_RESET_AHEAD_SECS",
    "USAGE_LIMIT_WINDOWS_PREVIEW",
    "USAGE_PACK_KEY",
    "USAGE_RESET_MAX_AHEAD_SECS",
    "USAGE_WINDOWS_KEY",
    "USAGE_WINDOW_PERCENT_KEY",
    "USAGE_WINDOW_RESET_KEY",
    "USAGE_WINDOW_TYPE_KEY",
    "UsageWindow",
    "WIRE_WINDOWS",
    "limit_window_from_usage_entry",
    "reset_at_from_wire",
    "usage_limit_windows_on",
    "window_from_wire",
]
