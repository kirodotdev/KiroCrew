"""The hold a session start takes for the MCP servers of apps that are still starting.

An app's HTTP MCP server on its own backend is written to the agent config once that
backend answers, so it is absent while the app starts (``apps.boot_start``). Most
harnesses read the config once, when a session starts: a session started in those
seconds would run without the app's tools until it ended. So a session start, and the MCP
probe the gateway makes at boot, wait here first.

Kept apart from ``boot_start``, which loads the app manager: the CLI starts sessions too,
in a process that starts no app, and there :func:`wait_for_starting_app_servers` returns
at once.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable

#: How often a held start looks again.
_POLL_SECS = 0.05


def _none_pending() -> bool:
    return False


#: Whether a starting app's server is still to be written or given up on. It answers from
#: memory and turns False within its own time bound, which is therefore the hold's.
_pending: Callable[[], bool] = _none_pending


def hold_while(pending: Callable[[], bool]) -> None:
    """Hold session starts for as long as *pending* answers True."""
    global _pending
    _pending = pending


def release() -> None:
    """Hold nothing."""
    hold_while(_none_pending)


async def wait_for_starting_app_servers() -> None:
    """Return once no starting app's MCP server is pending. At once outside a boot.

    Polled, because sessions start on more than one event loop and what is waited for
    happens on the app backends' own threads.
    """
    while _pending():
        await asyncio.sleep(_POLL_SECS)
