"""Which session's call an engine many chats share is answering now (runtime fabric on).

Loaded only with the ``runtime_fabric`` preview on. A mid-session sign-in's link names a
server and no session (``kas_mcp_lazy_sign_in_fabric``). Each chat keeps a connection of
its own to such a server, so the link belongs to the chat whose call met the 401, and
another chat's card leaves that call held with nothing on its screen. The engine does say
who called: it announces each tool call on the calling session, with the server's name
(``_meta.kiro.serverName``), before it sends the call. An MCP App view's call is Crew's own
request and names both too. So the callers of a server are the sessions with such a call
still open.

The reader loop hands every session's tool-call frames here (:func:`note_frame`), and
``AppChannel`` a view's calls (:func:`note_view_call`). A call is dropped at its terminal
status, and counts for nothing once the prompt it ran under is answered or its session
left. A workflow step's call counts for the session that started the run.

Each function here whose first parameter is ``self`` takes an ``AcpRuntime``.

Instance fields read: ``_acp_backend``, ``_announced_children``, ``_prompt_request_ids``,
``_routed_requests``, ``_session_queues``.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Any, NamedTuple
from weakref import WeakKeyDictionary

from kiro_crew.acp._dispatch_parts.tool_call_identity import _kiro_mcp_server_name
from kiro_crew.acp._dispatch_parts.tool_call_provenance import liveness_key
from kiro_crew.agent_sdk.backends import ACP_BACKENDS_OPEN_EXTERNAL_URL
from kiro_crew.agent_sdk.drivers.acp_vocab import TERMINAL_TOOL_STATUSES

if TYPE_CHECKING:
    from kiro_crew.acp.runtime import AcpRuntime

logger = logging.getLogger("kiro_crew.acp.runtime")

#: Calls remembered per engine, oldest dropped first. 64 chats run a handful each.
_CALLS_CAP = 2048
#: How long after its call started a 401 may still turn into a link: discovery and client
#: registration at the authorization server. An older call that was shown none is running.
_LINK_SECS = 10.0

_clock = time.monotonic


class _Call(NamedTuple):
    session_id: str
    server_name: str
    #: The prompt the call runs under; a view's call runs under none.
    prompt_id: int | None
    #: When the engine said it runs, else when it was announced (it may wait for approval).
    since: float
    running: bool


_CALLS: WeakKeyDictionary[AcpRuntime, dict[tuple[str, str], _Call]] = WeakKeyDictionary()


def note_frame(self: AcpRuntime, session_id: str, params: Any) -> None:
    """Follow one tool-call frame of *session_id* (any other frame is ignored).

    Never raises: the reader serves every session on the runtime, and a frame is whatever
    the engine sent. One this cannot read is not followed.
    """
    try:
        _follow(self, session_id, params)
    except Exception:  # noqa: BLE001 - an unreadable frame never stops the shared reader
        logger.debug("Tool call of session %s not followed", session_id, exc_info=True)


def _follow(self: AcpRuntime, session_id: str, params: Any) -> None:
    update = params.get("update") if isinstance(params, dict) else None
    if not isinstance(update, dict):
        return
    if update.get("sessionUpdate") not in ("tool_call", "tool_call_update"):
        return
    call_id = liveness_key(update.get("toolCallId"))
    if not call_id or self._acp_backend not in ACP_BACKENDS_OPEN_EXTERNAL_URL:
        return
    calls = _CALLS.setdefault(self, {})
    key = (session_id, call_id)
    known, status = calls.get(key), update.get("status")
    if isinstance(status, str) and status in TERMINAL_TOOL_STATUSES:
        calls.pop(key, None)
        return
    server_name = _kiro_mcp_server_name(update) or (known.server_name if known else "")
    owner = self._announced_children.get(session_id, session_id)
    prompt_id = _prompt_of(self, owner)
    if not server_name or prompt_id is None:
        return
    running = status == "in_progress"
    if known is not None and (known.running or not running):
        return
    calls[key] = _Call(owner, server_name, prompt_id, _clock(), running)
    _trim(self, calls)


def note_view_call(
    self: AcpRuntime, session_id: str, server_name: str, answer: asyncio.Future[Any]
) -> None:
    """An MCP App view of *session_id* called *server_name*, until *answer* is there."""
    calls = _CALLS.setdefault(self, {})
    # The engine's own ids are strings without a NUL.
    key = (session_id, f"\0{id(answer)}")
    calls[key] = _Call(session_id, server_name, None, _clock(), True)
    answer.add_done_callback(lambda _done: calls.pop(key, None))
    _trim(self, calls)


def callers(self: AcpRuntime, server_name: str) -> list[str]:
    """The sessions with an open call to *server_name*, the likeliest to have met a 401 first.

    A link follows its call within seconds, so of the calls that may just have met one the
    first sent comes first (the engine opens its links in that order), and a call that has
    run for longer than that comes after them, the latest first. One that may still wait for
    its approval comes last.
    """
    now = _clock()

    def order(call: _Call) -> tuple[bool, bool, float]:
        old = now - call.since > _LINK_SECS
        return not call.running, old, -call.since if old else call.since

    found = [
        call
        for call in _CALLS.get(self, {}).values()
        if call.server_name == server_name and _open(self, call)
    ]
    return list(dict.fromkeys(call.session_id for call in sorted(found, key=order)))


def _prompt_of(self: AcpRuntime, session_id: str) -> int | None:
    """The newest prompt of *session_id* the engine has not answered, or None."""
    return max(
        (
            req_id
            for req_id in self._prompt_request_ids
            if self._routed_requests.get(req_id) == session_id
        ),
        default=None,
    )


def _open(self: AcpRuntime, call: _Call) -> bool:
    if call.session_id not in self._session_queues:
        return False
    return call.prompt_id is None or (
        call.prompt_id in self._prompt_request_ids
        and self._routed_requests.get(call.prompt_id) == call.session_id
    )


def _trim(self: AcpRuntime, calls: dict[tuple[str, str], _Call]) -> None:
    for key in [key for key, call in calls.items() if not _open(self, call)]:
        del calls[key]
    while len(calls) > _CALLS_CAP:
        del calls[next(iter(calls))]


__all__ = ["callers", "note_frame", "note_view_call"]
