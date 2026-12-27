"""Tell the owner once when a server the gateway owns keeps failing.

The daemon restarts an owned server's backend as it does any pooled one, and each row
goes on from the cursor the Event service stored, so a single crash needs no one: the
next request respawns the backend, and the holder may never see the crash at all. So the
deaths are counted where they are seen, in the daemon (``owned_targets.note_death``), and
read from its ``stats`` reply (``owned_deaths``) every :data:`POLL_SECS` while a holder of
an owned server is up. After :data:`FAILURES` deaths within :data:`WINDOW_SECS`, one bell
note on ``system.monitor`` names the server. It is not repeated until the server has gone
:data:`WINDOW_SECS` with no death.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

FAILURES = 3
WINDOW_SECS = 600.0
POLL_SECS = 60.0
CHANNEL = "system.monitor"
#: One stored note per owned server.
KEY_PREFIX = "mcp-owned-server-failing:"


class OwnedServerHealth:
    """Counts an owned server's deaths and pushes the one note."""

    def __init__(self, state: Callable[[], Any], *, clock: Callable[[], float] = time.time) -> None:
        self._state = state
        self._clock = clock
        self._deaths: dict[str, set[float]] = {}
        #: When the note was pushed, per server, until a quiet window re-arms it.
        self._told: dict[str, float] = {}

    def observe(self, deaths: Mapping[str, Iterable[float]]) -> list[str]:
        """Take the daemon's recent deaths; the servers this observation told about."""
        now = self._clock()
        told: list[str] = []
        for server, times in deaths.items():
            seen = self._deaths.setdefault(server, set())
            seen.update(t for t in times if isinstance(t, (int, float)))
        for server, seen in self._deaths.items():
            recent = {t for t in seen if now - t <= WINDOW_SECS}
            self._deaths[server] = recent
            last = max(recent, default=None)
            if server in self._told and (last is None or last <= self._told[server]):
                if last is None or now - last >= WINDOW_SECS:
                    del self._told[server]  # Quiet for a whole window: a new run is news.
                continue
            if server in self._told or len(recent) < FAILURES:
                continue
            self._told[server] = now
            if self._push(server):
                told.append(server)
        return told

    def _push(self, server: str) -> bool:
        state = self._state()
        bus = getattr(state, "notification_bus", None) if state is not None else None
        if bus is None:
            logger.warning("owned MCP server %s keeps failing; no bell to tell", server)
            return False
        from kiro_crew.notifications.bus import NotificationPayload

        try:
            bus.push(
                NotificationPayload(
                    source="system",
                    channel=CHANNEL,
                    priority="default",
                    title=f"{server} keeps failing",
                    body=(
                        f"{server} stopped {FAILURES} times in {int(WINDOW_SECS // 60)} "
                        "minutes. Kiro Crew starts it again each time, and each watch goes "
                        "on from where it stopped. The MCP gateway log says why it stopped."
                    ),
                    url="/mcp",
                    key=KEY_PREFIX + server,
                )
            )
        except Exception:  # noqa: BLE001 - a note that cannot be pushed stops nothing
            logger.warning("owned MCP server %s: the failure note was not pushed", server)
            return False
        return True


async def read_owned_deaths(socket_path: Path) -> dict[str, list[float]]:
    """The daemon's ``owned_deaths``, from one cheap ``stats`` request (no backend walk)."""
    from kiro_crew.mcp_gateway.resource_holder import (
        REQUEST_TIMEOUT_SECS,
        _close,
        _connect,
        _read_answer,
        _send_line,
    )

    reader, writer = await _connect(socket_path)
    try:
        await _send_line(writer, {"type": "stats", "backends": False, "fallbacks": False})
        reply = await _read_answer(reader, REQUEST_TIMEOUT_SECS)
    finally:
        await _close(writer)
    deaths = reply.get("owned_deaths") if isinstance(reply, dict) else None
    if not isinstance(deaths, dict):
        return {}
    return {
        str(server): [t for t in times if isinstance(t, (int, float))]
        for server, times in deaths.items()
        if isinstance(times, list)
    }


def _holds_owned(holders: Any, owned: frozenset[str]) -> bool:
    """Whether any holder of an owned server is up (an unknown registry counts as yes)."""
    held = getattr(holders, "_holders", None)
    if not isinstance(held, dict):
        return True
    return any(isinstance(key, tuple) and key[-1] in owned for key in held)


async def watch_owned_servers(
    health: OwnedServerHealth,
    socket_path: Callable[[], Optional[Path]],
    holders: Any,
    owned: frozenset[str],
    *,
    poll_secs: float = POLL_SECS,
) -> None:
    """Read the owned servers' deaths every *poll_secs* while one of them is held."""
    while True:
        await asyncio.sleep(poll_secs)
        path = socket_path()
        if path is None or not _holds_owned(holders, owned):
            continue
        try:
            deaths = await read_owned_deaths(path)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - the next round asks again
            logger.debug("owned MCP servers: the daemon's stats were not read", exc_info=True)
            continue
        health.observe({s: t for s, t in deaths.items() if s in owned})
