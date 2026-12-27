"""The usage read a Kiro 402 waits for (``usage_limit_pause.resolve_reset``).

A Kiro 402 names no reset, so a cron run, a sub-agent, a step, a workflow call
and the chat's error card ask for one usage reading before they decide. That
read is the dashboard's own refresh, under the same gates the usage poll runs it
behind: a sign-in that is not Crew's own is read only while kiro-cli is verified
signed in (a signed-out ``kiro-cli`` spawn opens a browser login) and while some
session runs on it at all. Bound to the dashboard state when the dashboard
starts (:func:`bind`; the usage poll binds it again), so a process with no
dashboard reads nothing.

The usage pause (``usage_pause_rule``) pauses only on a reading, and the usage poll
reads only while a page is open, so while the pause is armed the same read runs on
the poll's own interval with no page open (:func:`read_while_armed`). Its first attempt
starts at once. Until it finishes, threshold-governed work takes the bounded boot hold in
``usage_limit_pause``; gateway readiness and exempt jobs do not wait.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Final

logger = logging.getLogger(__name__)

#: How often a read looks whether the usage refresh already running has ended.
_IN_FLIGHT_POLL_SECS: Final[float] = 0.1
#: How often :func:`read_while_armed` looks whether the armed pause's reading is due.
_ARMED_CHECK_SECS: Final[float] = 60.0
_pause = asyncio.sleep
_FORCE_READ = object()


async def _read(state: Any, *, only_if_cache_is: object = _FORCE_READ) -> None:
    """Read usage after readiness gates.

    A spent-limit caller uses the default and forces a read after an in-flight refresh.
    The armed timer passes the cache object it observed. If another refresh replaces that
    object while readiness or the in-flight wait yields, the timer has no work left.
    """
    # Call-time imports: the session handlers import the chat package.
    from kiro_crew.dashboard.handlers import sessions
    from kiro_crew.dashboard.kiro_readiness import _POLL_GATE_MAX_AGE_SECS, kiro_verified_ready

    vault_owned = await sessions._vault_owns_usage()
    if not vault_owned:
        if await asyncio.to_thread(sessions._whoami_skip_allowed):
            return
        service = getattr(state, "kiro_prerequisite_service", None)
        if not await kiro_verified_ready(service, max_age_secs=_POLL_GATE_MAX_AGE_SECS):
            return
    # A refresh already running (the timer's, a click's, or the one the poll starts for
    # this same 402) makes a second one return at once with nothing read. A spent-limit
    # caller follows it with a forced read because the first reading may predate the 402.
    while sessions._usage_fetching:
        await _pause(_IN_FLIGHT_POLL_SECS)
    if only_if_cache_is is not _FORCE_READ:
        if sessions._usage_cache is not only_if_cache_is:
            return
        await sessions._fetch_usage_then_alert(state, vault_owned=vault_owned)
        return
    await sessions._fetch_usage_bg(vault_owned=vault_owned)


def bind(state: Any) -> None:
    """Bind *state*'s usage refresh and observed account generation (idempotent)."""
    from kiro_crew.usage_limit_pause import (
        set_account_generation_reader,
        set_usage_refresher,
    )

    set_usage_refresher(lambda: _read(state))
    service = getattr(state, "kiro_prerequisite_service", None)
    generation = getattr(service, "identity_account_generation", None)
    set_account_generation_reader(
        (lambda: int(getattr(service, "identity_account_generation")))
        if isinstance(generation, int) and not isinstance(generation, bool)
        else None
    )


def _armed_read_due(now: float) -> bool:
    """Whether the armed usage pause needs a reading: one older than the poll's interval."""
    # Call-time imports, as in _read: the session handlers import the chat package.
    from kiro_crew.dashboard.handlers import sessions
    from kiro_crew.usage_pause_rule import armed_percent

    if armed_percent() is None:
        return False
    return now - sessions._usage_cache_ts >= sessions._USAGE_REFRESH_SECS


async def read_while_armed(state: Any) -> None:
    """Keep an armed pause's reading no older than the account poll interval.

    The first attempt starts at once and is bounded by
    :data:`usage_limit_pause.INITIAL_READ_MAX_SECS`. The boot admission hold ends
    after that attempt, whether it reads, fails or times out. Later checks run once
    per :data:`_ARMED_CHECK_SECS` until cancellation.
    """
    # Call-time imports, as in _read: the session handlers import the chat package.
    from kiro_crew import usage_limit_pause
    from kiro_crew.dashboard.handlers import sessions

    initial = True
    while True:
        try:
            cache = sessions._usage_cache
            if _armed_read_due(time.time()):
                read = _read(state, only_if_cache_is=cache)
                if initial:
                    await asyncio.wait_for(read, timeout=usage_limit_pause.INITIAL_READ_MAX_SECS)
                else:
                    await read
        except Exception:  # noqa: BLE001 - the next check tries again
            logger.debug("Usage read for the usage pause failed", exc_info=True)
        finally:
            if initial:
                usage_limit_pause.finish_initial_read()
                initial = False
        await _pause(_ARMED_CHECK_SECS)


def start_reads_while_armed(state: Any) -> None:
    """Start :func:`read_while_armed` for *state* once, on the running loop."""
    if getattr(state, "_usage_pause_reads", None) is not None:
        return
    from kiro_crew import usage_limit_pause

    # Synchronous with startup: a cron timer cannot observe an empty reading
    # between this call and the reader task's first event-loop step.
    usage_limit_pause.begin_initial_read()
    state._usage_pause_reads = asyncio.get_running_loop().create_task(read_while_armed(state))
