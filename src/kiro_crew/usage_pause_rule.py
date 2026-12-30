"""The usage pause: Kiro Crew's own agent work waits once a usage window reaches a share the user picks.

``agent.usage_pause_enabled`` arms the rule and ``agent.usage_pause_percent`` (1 to 100) is
the share used it pauses at: 85 pauses with 15% of a window left. While it is armed and a
window of the newest GetUsageLimits reading is at or past that share with its reset ahead,
the pause lasts until that reset; with several such windows, until the last of them resets.

It holds background passes before dispatch (``docs/system-specs/common/error-handling.md``,
"Usage pause at a chosen percent") through
:func:`kiro_crew.usage_limit_pause.hold_until`, and every scheduled agent job that runs
again through ``cron_service.model.limit_hold_ends``. A person's chat and its terminal-run
continuations keep going, as do its sub-agents, command and script jobs, reminders,
one-shot jobs and a person's Run now. Like a spent limit's hold, the pause is not split by
harness: eligible unattended work on another harness waits too.

The pause is judged on every read and written nowhere. Turning the rule off, a higher share,
or a reset that passes ends it on that check. A proven sign-out of the credential that owns
usage, or a sign-in to another account, ends it at the next identity read or usage read,
whichever comes first. With no open page, that takes about 10 minutes at most. A reading
with no windows (a monthly credit plan) names no reset to wait for, so the rule never pauses.
The rule is read from the config watcher's snapshot (``config.live``), so a process with no
watcher (the CLI or an MCP tool server) reads it as off. Only the gateway holds readings.
"""

from __future__ import annotations

import time
from collections.abc import Iterable
from typing import Any

from kiro_crew.usage_limit_contract import UsageWindowReading


def _agent_config() -> Any:
    from kiro_crew.config import live  # lazy: the MCP tool servers import the cron model

    snap = live.snapshot()
    return getattr(snap, "agent", None)


def _percent(agent: Any) -> int:
    # The key owns its bounds, and the config imports nothing from this module.
    from kiro_crew.config.sections_agent import (
        USAGE_PAUSE_DEFAULT_PERCENT,
        USAGE_PAUSE_MAX_PERCENT,
        USAGE_PAUSE_MIN_PERCENT,
    )

    percent = getattr(agent, "usage_pause_percent", USAGE_PAUSE_DEFAULT_PERCENT)
    if isinstance(percent, bool) or not isinstance(percent, int):
        return USAGE_PAUSE_DEFAULT_PERCENT
    return min(max(percent, USAGE_PAUSE_MIN_PERCENT), USAGE_PAUSE_MAX_PERCENT)


def _armed(agent: Any) -> bool:
    return getattr(agent, "usage_pause_enabled", False) is True


def armed_percent() -> int | None:
    """The share used the rule pauses at while it is armed, else ``None``."""
    agent = _agent_config()
    return _percent(agent) if _armed(agent) else None


def reached(
    windows: Iterable[UsageWindowReading], percent: float, now: float
) -> UsageWindowReading | None:
    """The window at or past *percent* whose reset comes last, among those still ahead of *now*.

    ``None`` when no window has reached *percent*. A window with no reset is not running
    (it reads 0%), so it pauses nothing.
    """
    over = [
        w for w in windows if w.percent >= percent and w.reset_at is not None and w.reset_at > now
    ]
    return max(over, key=lambda w: w.reset_at or 0.0) if over else None


def _paused_window(agent: Any, now: float) -> UsageWindowReading | None:
    if not _armed(agent):
        return None
    from kiro_crew.usage_limit_pause import reading_windows  # lazy: it reads this module

    return reached(reading_windows(), _percent(agent), now)


def paused_until(now: float | None = None) -> float | None:
    """Epoch seconds the pause ends at, or ``None`` while the rule holds nothing."""
    window = _paused_window(_agent_config(), time.time() if now is None else now)
    return None if window is None else window.reset_at


def status(now: float | None = None) -> dict[str, object]:
    """The rule for the account view: whether it is armed, its share, and the pause in force.

    ``paused_until`` (epoch seconds) and ``window`` (the window it waits for) are present
    only while it pauses work.
    """
    agent = _agent_config()
    out: dict[str, object] = {"enabled": _armed(agent), "percent": _percent(agent)}
    window = _paused_window(agent, time.time() if now is None else now)
    if window is not None:
        out["paused_until"] = window.reset_at
        out["window"] = window.name
    return out


__all__ = [
    "armed_percent",
    "paused_until",
    "reached",
    "status",
]
