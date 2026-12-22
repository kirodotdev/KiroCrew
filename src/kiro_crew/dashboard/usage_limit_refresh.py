"""The usage read a Kiro 402 waits for (``usage_limit_pause.resolve_reset``).

A Kiro 402 names no reset, so a cron run, a sub-agent, a step, a workflow call
and the chat's error card ask for one usage reading before they decide. That
read is the dashboard's own refresh, under the same gates the usage poll runs it
behind: a sign-in that is not Crew's own is read only while kiro-cli is verified
signed in (a signed-out ``kiro-cli`` spawn opens a browser login) and while some
session runs on it at all. Bound to the dashboard state when the dashboard
starts (:func:`bind`; the usage poll binds it again), so a process with no
dashboard reads nothing.
"""

from __future__ import annotations

import asyncio
from typing import Any, Final

#: How often a read looks whether the usage refresh already running has ended.
_IN_FLIGHT_POLL_SECS: Final[float] = 0.1
_pause = asyncio.sleep


async def _read(state: Any) -> None:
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
    # this same 402) makes a second one return at once with nothing read, and its own
    # reading may be from before the limit: let it end, then read. The caller's
    # timeout bounds the wait.
    while sessions._usage_fetching:
        await _pause(_IN_FLIGHT_POLL_SECS)
    await sessions._fetch_usage_bg(vault_owned=vault_owned)


def bind(state: Any) -> None:
    """Make *state*'s usage refresh the read a Kiro 402 waits for (idempotent)."""
    from kiro_crew.usage_limit_pause import set_usage_refresher

    set_usage_refresher(lambda: _read(state))
