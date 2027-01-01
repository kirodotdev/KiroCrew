"""Move a chat that runs MCP stubs to the loopback front, once, before one of its turns.

Fabric-only. A chat that started while gatewayd was down, or with a server its grant left
on a stub (``mcp_gateway.http_front_probes._startable``), runs one stub process per such
server for its whole life (``mcp_gateway.http_session.kept_stubs``). At
the start of a later turn gatewayd is asked whether it would serve those servers now. If
so the provider is marked and main's re-injection, which the caller runs next, closes the
session and loads the same id with the servers on the front, replaying its history. That
load is sent only when it carries another set, so a backend that went down meanwhile
costs nothing. A set that cannot be composed is given up and the turn runs on the stubs
(:func:`given_up`): main refuses such a turn because a config change may have taken access
away, and here no config changed. A change that lands while the move is being decided
ends the move and is owed like any other.

That close ends every MCP server of the session: its stubs, what a stub ran itself while
gatewayd was down, and the servers the engine started. A config change ends them too, but
there the change asks for it; here nobody did. So a chat whose session has called a server
that is not Kiro Crew's own is never moved (:func:`note_call`): that server may hold an
open page, a login or a cursor, which nothing brings back and nobody would be told about.
It runs on its stubs, as on main, until its session ends. Kiro Crew's own servers keep
theirs on disk (``session_hibernate.holds_tool_state``), and one no call reached holds
nothing of the chat's.

The load connects every server of the chat again and the engine rebuilds the chat's tool
list at each (``engine_start_load_fabric``), while the person waits. So a chat with more
than :data:`SERVERS_AT_A_TURN` is never moved: it keeps its stubs, as every chat on main.

Once per chat, and never where it could cost work: not for a session whose start recorded
no set to compare, which main closes before it composes the new one; not for one the
re-injection would take off its shared engine; not at a turn that follows no answered one,
which a person already waited on: the first after a start, or one sent again after a
throttle; not with a sub-agent, a background command, a loop or a completion event of the
chat live; not on a surface that does not run a turn again whose
session was lost, a Slack or Discord chat among them (``engine_native_leave._must_stay``).
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any, Final

from kiro_crew.acp._dispatch import _kiro_mcp_server_name
from kiro_crew.acp.engine_native_leave import _must_stay, lacks_a_web_place
from kiro_crew.acp.types import STOP_REASON_STALE_RECOVER
from kiro_crew.engine_start_load_fabric import SERVERS_AHEAD
from kiro_crew.fabric_session_verdict import Tri, read_engine_native
from kiro_crew.mcp_cleanup import KIROCREW_BIN_MCP_SERVERS
from kiro_crew.mcp_gateway import http_session
from kiro_crew.mcp_utils import mcp_server_alias
from kiro_crew.validation import MAX_ACP_SESSION_ID_LEN

if TYPE_CHECKING:
    from kiro_crew.acp.session_provider import AcpSessionProvider

logger = logging.getLogger("kiro_crew.acp.session_provider")

#: The most MCP servers a chat may connect again at a turn: a third of what a start may
#: wait behind, so under 2 s of the engine's thread.
SERVERS_AT_A_TURN: Final = SERVERS_AHEAD // 3

#: The chats already moved, or marked to be, oldest first, each with the stub token of the
#: session it left.
_MOVED: dict[str, str] = {}
_MOVED_MAX = 4096
_CREW_SERVERS = frozenset(mcp_server_alias(name) for name in KIROCREW_BIN_MCP_SERVERS)
#: The runtime attribute mapping a workflow step's session to its chat's (:func:`note_step`).
_STEP_CHATS = "_workflow_step_chats"
_STEP_CHATS_MAX = 1024
_CALL_UPDATES = ("tool_call", "tool_call_update")


def _called_server(update: dict[str, Any]) -> str:
    """The MCP server the call *update* reports went to, or ``""`` for any other call.

    Named by the engine, or, for a call through its ``tool_call`` tool that it left
    unnamed, by the tool id the model wrote.
    """
    server = _kiro_mcp_server_name(update)
    if server:
        return server
    raw = update.get("rawInput")
    tool_id = raw.get("tool_id") if isinstance(raw, dict) else None
    # ``server::tool``, and ``tool::server::tool`` on a newer engine.
    parts = tool_id.split("::") if isinstance(tool_id, str) else []
    return parts[-2] if len(parts) > 1 else ""


def note_step(runtime: Any, params: Any) -> None:
    """Remember which chat runs the workflow step a run's frame names, for :func:`note_call`.

    The workflow sink takes the frame, so the reader records no announced child for it."""
    step, chat = (
        (params.get("sessionId"), params.get("parentSessionId"))
        if isinstance(params, dict)
        else (None, None)
    )
    if not isinstance(step, str) or not isinstance(chat, str) or len(step) > MAX_ACP_SESSION_ID_LEN:
        return
    if chat not in runtime._session_queues or step in runtime._session_queues:
        return
    steps = runtime.__dict__.setdefault(_STEP_CHATS, {})
    steps.setdefault(step, chat)
    while len(steps) > _STEP_CHATS_MAX:
        # Its later calls are attributed to no chat, so the chat keeps its stubs from here on.
        for kept in http_session.kept_stubs_called(runtime, steps.pop(next(iter(steps)))):
            kept.called = True


def note_call(runtime: Any, session_id: str, params: Any) -> None:
    """Note on a session's kept stubs that it called a server which may now hold state.

    The runtime's reader calls it for each notification, in a turn or between two. A
    session with no kept stub, nearly every one, costs a lookup. A workflow step's call
    counts for the chat that runs it, and so does the call of a sub-agent that uses the
    chat's own copies of its servers. The turns a load replays are read before the session
    has stubs to look up, so an earlier process's calls never count.
    """
    owner = getattr(runtime, "_announced_children", {}).get(session_id, session_id)
    owner = getattr(runtime, "__dict__", {}).get(_STEP_CHATS, {}).get(owner, owner)
    update = params.get("update") if isinstance(params, dict) else None
    if not isinstance(update, dict) or update.get("sessionUpdate") not in _CALL_UPDATES:
        return
    held = [k for k in http_session.kept_stubs_called(runtime, owner) if not k.called]
    server = _called_server(update) if held else ""
    if not server or mcp_server_alias(server) in _CREW_SERVERS:
        return
    for kept in held:
        kept.called = True
        logger.info(
            "session %s: called %r, which may hold state; it keeps its %d stub(s)",
            owner,
            server[:128],
            len(kept.servers),
        )


async def upgrade_at_turn(self: AcpSessionProvider) -> None:
    """Mark *self*'s session for a re-send when its stubs could leave now. Never raises."""
    try:
        await _upgrade(self)
    except Exception:  # noqa: BLE001 - the turn runs on the stubs, as on main
        logger.warning("whether a chat's stubs can leave is unreadable; they stay", exc_info=True)


async def _upgrade(self: AcpSessionProvider) -> None:
    key = getattr(self, "_session_key", "") or ""
    token = getattr(getattr(self, "_handle", None), "stub_session_token", "") or ""
    kept = http_session.kept_stubs(token) if token else None
    if kept is None or not key:
        return
    kept.moving = False
    if _MOVED.get(key, token) != token:
        return
    if getattr(self._handle, "_last_stop_reason", "") in ("", STOP_REASON_STALE_RECOVER):
        return  # its last prompt got no answer, so this turn is that one again, or the first
    declared = getattr(getattr(self._handle, "_mcp_report", None), "declared", ())
    if max(len(declared), len(kept.servers)) > SERVERS_AT_A_TURN:
        return
    if kept.called or getattr(self, "_mcp_reinject_pending", False):
        return  # a pending re-send asks for a grant of its own
    if not getattr(self._handle, "mcp_projection_fingerprint", ""):
        return
    # Still the session a move was marked on: the set composed for it was the running one,
    # so nothing was sent and the chat has its one move left. It is tried again only once
    # gatewayd would serve another set (``KeptStubs.tried``).
    _MOVED.pop(key, None)
    ready = frozenset(await http_session.ready_on_front(kept))
    if not ready or ready == kept.tried or await _engine_native(self, key):
        return
    # Live work is asked last, as the close follows it. The other two are read again for
    # what came while the answers were awaited: a call, or a config change, which is applied
    # or refused as main does it and is never taken for a move. Nothing is awaited from here
    # to the mark, so none can come in between.
    if await _must_stay(key) or kept.called or getattr(self, "_mcp_reinject_pending", False):
        return
    kept.tried, kept.moving = ready, True
    _MOVED[key] = token
    if len(_MOVED) > _MOVED_MAX:
        del _MOVED[next(iter(_MOVED))]
    logger.info(
        "session %s: gatewayd serves %s now; moving it off %d stub(s) before this turn",
        self._handle.session_id,
        ", ".join(sorted(ready)),
        len(kept.servers),
    )
    self.mark_mcp_config_changed()


async def _engine_native(self: AcpSessionProvider, key: str) -> bool:
    """Whether the re-injection would take the chat off its shared engine, or could not tell.

    It asks that of every session it re-sends (``engine_native_leave.settle_engine_native``)
    and closes one whose agent has the engine start servers itself, or whose servers find no
    connection left there.
    """
    if getattr(self, "_shared_runtime", False) is not True:
        return False
    old, runtime = self._handle, self._runtime
    agent = old.active_agent or runtime._agent or ""
    native = await asyncio.to_thread(
        read_engine_native,
        key,
        runtime.acp_backend,
        agent,
        old._bound_cwd or getattr(runtime, "_work_dir", None),
    )
    return native is not Tri.NO or await lacks_a_web_place(self, agent)


def given_up(old: Any, exc: BaseException) -> bool:
    """Whether the re-send that failed, with *old*'s session still open, was a move.

    The chat then runs on its stubs, and the move is not tried again until gatewayd would
    serve another set: a failure that lasts costs one turn its compose and no later one.
    A cancel says nothing about the set, so the next turn tries again.
    """
    kept = http_session.kept_stubs(getattr(old, "stub_session_token", "") or "")
    if kept is None or not kept.moving:
        return False
    if isinstance(exc, Exception):
        logger.warning(
            "session %s: its new MCP set could not be composed (%s); it stays on its stubs",
            old.session_id,
            type(exc).__name__,
            exc_info=exc,
        )
    else:
        kept.tried = frozenset()
    return True


__all__ = ["given_up", "note_call", "note_step", "upgrade_at_turn"]
