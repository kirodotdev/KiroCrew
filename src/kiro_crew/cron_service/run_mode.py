"""Whether a cron run that is going now is on Trust, by its session key.

A tool that asks on a card of its own (the browser's ``js``, ``cdp``, ``http_get`` and
``upload``) sees only the session that called it. For a cron run that session has no
chat, so the run's own mode is what says whether the card is needed: the job's
``auto``, or the Trust its Bot's Profile lends it (``owner_grant.fire_approval_mode``).
A job an app made is read like any other.

The run hands over how to read that mode while it runs, so a job switched off Trust
mid-run asks at the next call, as its own tool calls do.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from kiro_crew.cron_service import approval_modes

logger = logging.getLogger("kiro_crew.cron")

#: session key -> how to read the mode of the run going on it.
_RUNS: dict[str, Callable[[], str]] = {}


def begin(session_key: str, mode: Callable[[], str]) -> None:
    """Let :func:`trusts` read *mode* for the run on *session_key* until :func:`end`."""
    _RUNS[session_key] = mode


def end(session_key: str, mode: Callable[[], str]) -> None:
    """The run that began with *mode* on *session_key* is over; a later run's stays."""
    if _RUNS.get(session_key) is mode:
        del _RUNS[session_key]


def trusts(session_key: str) -> bool:
    """Whether the cron run going on *session_key* is on Trust now. From memory; a mode
    that cannot be read grants nothing."""
    mode = _RUNS.get(session_key)
    if mode is None:
        return False
    try:
        return mode() == approval_modes.TRUST
    except Exception:  # noqa: BLE001 -- an unreadable job grants nothing
        logger.debug("Could not read a cron run's mode", exc_info=True)
        return False
