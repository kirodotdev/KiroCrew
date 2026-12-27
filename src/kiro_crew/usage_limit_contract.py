"""The wire shape of Kiro's plan limits, as the client integration guide fixes it.

Kiro's usage limits are moving from one monthly allowance to time windows (a
5-hour window, a weekly one). Every field name Kiro Crew reads about them lives
here, so a change to the service's shape is an edit in this file. Two readers
consume it:

- a spent limit: the JSON-RPC error frame the Kiro engine sends when the service
  refuses a request with ``ServiceQuotaExceededException`` (HTTP 402 in its model).
  Its ``data.errorType`` is one of :data:`LIMIT_ERROR_TYPES`. The refusal names no
  window and no reset: the service's reason for a spent window is
  ``WINDOW_LIMIT_EXCEEDED``, and a client refreshes GetUsageLimits to learn which
  window is spent and when it resets;
- the usage answer: GetUsageLimits. Each ``usageBreakdownList`` entry may carry
  :data:`USAGE_WINDOWS_KEY`, a list of at most :data:`MAX_USAGE_WINDOWS` entries in
  display order, each with a :data:`WINDOW_NAME_KEY` to show, a
  :data:`WINDOW_PERCENT_KEY` from 0 to 100 and an optional
  :data:`WINDOW_RESET_KEY`. Its presence selects the window UI; its absence keeps
  today's monthly UI. Bonuses and add-on packs may carry money amounts
  (:data:`USED_AMOUNT_KEY`, :data:`LIMIT_AMOUNT_KEY`, the add-on totals) in the
  entry's :data:`CURRENCY_KEY`; their absence keeps credits.

Everything a reader gets back is Kiro Crew's own form, a :class:`UsageWindowReading`;
nothing past the gateway sees a wire name.

At import time this module loads only the standard library and
``kiro_crew.limit_reset`` (itself stdlib-only), so the usage client, which avoids
boot-time imports, can import it.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Final

# The furthest reset a spent limit's text clause may name: a week and a day.
from kiro_crew.limit_reset import MAX_RESET_AHEAD_SECS

#: The furthest reset a GetUsageLimits window may name. The longest window is a
#: week; 35 days also covers a monthly one read just after it opened.
USAGE_RESET_MAX_AHEAD_SECS: Final[int] = 35 * 24 * 3600


# --- Spent limit: the Kiro engine's 402 error frame --------------------------

#: The ``data.errorType`` values that mean a usage limit is spent.
#: ``UsageLimitReachedError`` is the Kiro engine's (KAS) type for a quota refusal
#: whose reason it knows; ``MonthlyLimitError`` is the older Kiro CLI's. An engine
#: that does not know ``WINDOW_LIMIT_EXCEEDED`` sends a spent window as a plain
#: internal error (``-32603``, the service's sentence in ``data.details``), which
#: only the text can tell from a fault.
LIMIT_ERROR_TYPES: Final[frozenset[str]] = frozenset(
    {"UsageLimitReachedError", "MonthlyLimitError"}
)


# --- Usage answer: GetUsageLimits ---------------------------------------------

#: A ``usageBreakdownList`` entry's list of time windows. Absent when none apply.
USAGE_WINDOWS_KEY: Final[str] = "usageWindows"
#: The most entries :data:`USAGE_WINDOWS_KEY` holds.
MAX_USAGE_WINDOWS: Final[int] = 5
#: A window's name to show ("5-hour limit"). Required. Never derived on the client.
WINDOW_NAME_KEY: Final[str] = "displayName"
#: A window's share used, 0 to 100. Required. 100 is the limit.
WINDOW_PERCENT_KEY: Final[str] = "percentUsed"
#: When a window resets, epoch seconds. Absent before the window has started.
WINDOW_RESET_KEY: Final[str] = "resetsAt"

#: The currency of every amount in a ``usageBreakdownList`` entry (only ``USD`` today).
CURRENCY_KEY: Final[str] = "currency"
#: Money used and granted, on a bonus (``bonuses[]``) and on a pack (``addOns[]``).
USED_AMOUNT_KEY: Final[str] = "usedAmount"
LIMIT_AMOUNT_KEY: Final[str] = "limitAmount"
#: A breakdown entry's add-on packs, and the totals the pack bar always uses.
ADD_ON_METADATA_KEY: Final[str] = "addOnMetadata"
#: The packs themselves, at most :data:`MAX_ADD_ONS`, oldest purchase first.
ADD_ONS_KEY: Final[str] = "addOns"
MAX_ADD_ONS: Final[int] = 5
ADD_ON_TOTAL_USED_KEY: Final[str] = "addOnTotalUsage"
ADD_ON_TOTAL_LIMIT_KEY: Final[str] = "addOnTotalLimit"
ADD_ON_TOTAL_USED_AMOUNT_KEY: Final[str] = "addOnTotalUsedAmount"
ADD_ON_TOTAL_LIMIT_AMOUNT_KEY: Final[str] = "addOnTotalLimitAmount"

#: What the plan allows, in ``subscriptionInfo``: a higher tier to move to, and buying
#: add-on credits (the wire still calls that one overage). Any other value means no.
SUBSCRIPTION_KEY: Final[str] = "subscriptionInfo"
UPGRADE_CAPABILITY_KEY: Final[str] = "upgradeCapability"
UPGRADE_CAPABLE: Final[str] = "UPGRADE_CAPABLE"
ADD_ON_CAPABILITY_KEY: Final[str] = "overageCapability"
ADD_ON_CAPABLE: Final[str] = "OVERAGE_CAPABLE"

#: The longest window name kept; the service's names are short labels.
_MAX_NAME_CHARS: Final[int] = 60


@dataclass(frozen=True)
class UsageWindowReading:
    """One window as Kiro Crew reads it.

    ``name`` is the service's label, shown as sent. ``percent`` is the share used,
    0 to 100. ``reset_at`` is epoch seconds, ``None`` when the window is not
    running (it has not started, or its reset has passed), and then ``percent`` is 0.
    """

    name: str
    percent: float
    reset_at: float | None = None

    @property
    def spent(self) -> bool:
        """Whether this window is at its limit."""
        return self.percent >= 100.0


# --- Readers -------------------------------------------------------------------


def reset_at_from_wire(
    value: object, now: float, *, max_ahead: float = USAGE_RESET_MAX_AHEAD_SECS
) -> float | None:
    """Epoch seconds a wire reset names, or ``None``.

    A number is epoch seconds (the service's timestamp form), or epoch milliseconds
    when it is too large to be seconds; a string is an ISO 8601 instant with a zone
    (a ``Z`` suffix reads as UTC). *now* is epoch seconds. ``None`` for any other
    type, a naive instant, an instant not ahead of *now*, or one more than
    *max_ahead* seconds out. Never raises.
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
    return min(number, 100.0) if math.isfinite(number) and number >= 0 else None


def _name(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()[:_MAX_NAME_CHARS]
    return text if text and text.isprintable() else None


def usage_window_from_entry(entry: object, now: float) -> UsageWindowReading | None:
    """One :data:`USAGE_WINDOWS_KEY` entry as a :class:`UsageWindowReading`, or ``None``.

    ``None`` when *entry* is not a mapping, has no name to show, or has no share
    used, so a reader skips an entry it cannot draw rather than drawing an unnamed
    bar. A window with no reset ahead of *now* is not running: it reads 0%.
    """
    if not isinstance(entry, Mapping):
        return None
    name = _name(entry.get(WINDOW_NAME_KEY))
    percent = _percent(entry.get(WINDOW_PERCENT_KEY))
    if name is None or percent is None:
        return None
    reset_at = reset_at_from_wire(entry.get(WINDOW_RESET_KEY), now)
    return UsageWindowReading(
        name=name, percent=0.0 if reset_at is None else percent, reset_at=reset_at
    )


def usage_windows_of(pool: object, now: float) -> list[UsageWindowReading] | None:
    """The windows a ``usageBreakdownList`` entry carries, in order; ``None`` when it carries none.

    ``None`` (not ``[]``) when the entry has no :data:`USAGE_WINDOWS_KEY` list or no
    entry in it can be drawn: the caller keeps today's monthly reading then.
    """
    entries = pool.get(USAGE_WINDOWS_KEY) if isinstance(pool, Mapping) else None
    if not isinstance(entries, list):
        return None
    windows = [w for w in (usage_window_from_entry(e, now) for e in entries) if w is not None]
    return windows[:MAX_USAGE_WINDOWS] or None


def spent_reset_at(windows: list[UsageWindowReading]) -> float | None:
    """When every spent window in *windows* has reset (the latest reset); ``None`` when none is spent."""
    resets = [w.reset_at for w in windows if w.spent and w.reset_at is not None]
    return max(resets) if resets else None


__all__ = [
    "ADD_ONS_KEY",
    "ADD_ON_CAPABILITY_KEY",
    "ADD_ON_CAPABLE",
    "ADD_ON_METADATA_KEY",
    "ADD_ON_TOTAL_LIMIT_AMOUNT_KEY",
    "ADD_ON_TOTAL_LIMIT_KEY",
    "ADD_ON_TOTAL_USED_AMOUNT_KEY",
    "ADD_ON_TOTAL_USED_KEY",
    "CURRENCY_KEY",
    "LIMIT_AMOUNT_KEY",
    "LIMIT_ERROR_TYPES",
    "MAX_ADD_ONS",
    "MAX_RESET_AHEAD_SECS",
    "MAX_USAGE_WINDOWS",
    "SUBSCRIPTION_KEY",
    "UPGRADE_CAPABILITY_KEY",
    "UPGRADE_CAPABLE",
    "USAGE_RESET_MAX_AHEAD_SECS",
    "USAGE_WINDOWS_KEY",
    "USED_AMOUNT_KEY",
    "UsageWindowReading",
    "WINDOW_NAME_KEY",
    "WINDOW_PERCENT_KEY",
    "WINDOW_RESET_KEY",
    "reset_at_from_wire",
    "spent_reset_at",
    "usage_window_from_entry",
    "usage_windows_of",
]
