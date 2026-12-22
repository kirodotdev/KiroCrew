"""The line of explicit MCP sign-ins on an engine chats share (runtime fabric on).

Loaded only with the ``runtime_fabric`` preview on. An engine runs one explicit sign-in
at a time (``runtime_host_requests.begin_mcp_sign_in``: its link names neither the
session nor the server). Main refuses a second one, and the chat offers it again at its
next turn: with one engine per chat that is the chat's own second server. On, up to 64
chats share the engine, so one chat's sign-in would leave another chat's named server
with no card and nothing that says why.

So a sign-in asked for while another holds the slot (or while a re-attempt is
unanswered) takes the next place in line and starts by itself once the slot is free, in
the order asked. Its session is told that it waits, and which session holds the slot when
one does (:func:`set_waiting_hook`). A place is given up when its session left or its server no
longer waits for a sign-in. When the sign-in that ended was of the same server and did
not fail, the sessions in line for it are reconnected without a sign-in
(``begin_mcp_reattempt``): a second ``startOAuth`` reset drops the grant the first one
just got.

Each function here whose first parameter is ``self`` takes an ``AcpRuntime``.

Instance fields read: ``_dead``, ``_mcp_reattempts``, ``_mcp_reports``, ``_mcp_sign_in``,
``_session_queues``.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any
from weakref import WeakKeyDictionary

from kiro_crew.acp.mcp_session_report import NAME_CAP, sanitize_sink_text

if TYPE_CHECKING:
    from kiro_crew.acp.runtime import AcpRuntime

logger = logging.getLogger("kiro_crew.acp.runtime")

#: ``(session id, server name)``: one sign-in, as ``AcpRuntime._mcp_sign_in`` keys it.
SignIn = tuple[str, str]
#: Told ``(server, the session whose sign-in runs, that sign-in's server)``, the last two
#: ``""`` when a re-attempt is what it waits for.
WaitingHook = Callable[[str, str, str], None]

#: Each engine's line, first to start first, with the queue its session had when it asked:
#: a session that left, or a new one under its id, keeps no place. A session asks only for
#: servers it holds, so the line is bounded by the sessions the engine runs.
_LINES: WeakKeyDictionary[AcpRuntime, dict[SignIn, asyncio.Queue[Any]]] = WeakKeyDictionary()
_HOOKS: WeakKeyDictionary[AcpRuntime, dict[str, WaitingHook]] = WeakKeyDictionary()


def set_waiting_hook(self: AcpRuntime, session_id: str, hook: WaitingHook) -> None:
    """Have *hook* told when a sign-in of *session_id* takes a place behind another."""
    hooks = _HOOKS.setdefault(self, {})
    for gone in [sid for sid in hooks if sid not in self._session_queues]:
        del hooks[gone]
    hooks[session_id] = hook


def in_line(self: AcpRuntime, session_id: str, server_name: str) -> bool:
    """Whether this sign-in waits its turn."""
    return (session_id, server_name) in _LINES.get(self, {})


def wait_in_line(self: AcpRuntime, session_id: str, server_name: str) -> bool:
    """Give the sign-in the next place; False when it is refused as main refuses it.

    Asked by ``begin_mcp_sign_in`` while the slot is taken. Refused: a session that is
    not registered, and the sign-in that holds the slot now.
    """
    entry = (session_id, server_name)
    queue = self._session_queues.get(session_id)
    if queue is None or self._mcp_sign_in == entry:
        return False
    line = _LINES.setdefault(self, {})
    if entry in line:
        return True
    line[entry] = queue
    busy = self._mcp_sign_in
    logger.info(
        "MCP sign-in for %s of session %s waits for the one of session %s",
        sanitize_sink_text(server_name, NAME_CAP),
        session_id,
        busy[0] if busy is not None else "<a re-attempt>",
    )
    hook = _HOOKS.get(self, {}).get(session_id)
    if hook is not None:
        try:
            hook(server_name, *(busy or ("", "")))
        except Exception:  # noqa: BLE001 -- a display hook never breaks the runtime
            logger.warning("MCP sign-in waiting hook failed", exc_info=True)
    return True


def slot_freed(self: AcpRuntime, signed_in: str = "") -> None:
    """Start the first sign-in in line that is still wanted.

    *signed_in*: the server whose sign-in just left the slot without failing, or ``""``.
    """
    line = _LINES.get(self)
    if not line:
        return
    if self._dead:
        line.clear()
        return
    if signed_in:
        for entry in [e for e in line if e[1] == signed_in]:
            if self._session_queues.get(entry[0]) is line.pop(entry):
                if _waits_for_sign_in(self, *entry):
                    self.begin_mcp_reattempt(*entry)
    while line and self._mcp_sign_in is None and not self._mcp_reattempts:
        entry = next(iter(line))
        if self._session_queues.get(entry[0]) is line.pop(entry):
            if _waits_for_sign_in(self, *entry):
                self.begin_mcp_sign_in(*entry)


def _waits_for_sign_in(self: AcpRuntime, session_id: str, server_name: str) -> bool:
    report = self._mcp_reports().get(session_id)
    waiting = (report.payload() or {}).get("awaiting_auth") if report is not None else None
    return sanitize_sink_text(server_name, NAME_CAP) in (waiting or ())


__all__ = ["in_line", "set_waiting_hook", "slot_freed", "wait_in_line"]
