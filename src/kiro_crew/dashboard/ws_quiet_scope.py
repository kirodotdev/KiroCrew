"""A dispatched worker's per-turn frames reach only the tabs that have shown it.

A conductor can run a thousand workers that no person opens. Each one's turn sends
messages, tool calls, phases, projections and a ``chat_done``, and every open tab
received all of them: the tab's traffic and the gateway's send work grew with the
number of workers, and every ``chat_done`` made every tab badge the row, notify
and re-read that worker's transcript.

For a socket that declared ``chunk_scope.1`` (so it says, in ``chunk_watch``,
which slots it renders), the frames in
:data:`QUIET_DETAIL_FRAMES` of a slot bound to a work item
(``DashboardState._work_bound_slots``) are not sent until that socket has watched
the slot once. What such a tab still gets for the worker is what its session list
draws: the coalesced ``slots`` / ``slots_diff`` and ``slot_patch`` frames, whose
rate is bounded however many workers run. When the tab first opens the worker,
its ``chunk_watch`` adds the slot, the tab reads the transcript (a running turn is
named under the ack's ``catchup``), and from then on it gets every frame as
before. Unlike the chunk scope this holds from the socket's first frame, before its
first ``chunk_watch``: a tab opening onto a worker names it within the same
connect, and the ack's ``catchup`` covers a turn already running. A capable socket
that never sends a ``chunk_watch`` (a second socket one tab keeps open) gets no
bound worker's turn at all. Loaded only with the Runtime Fabric on
(``websocket_hub``'s seams). A person's own chats are never bound, and a socket
without the capability (an older bundle, an app token) gets every frame as before.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.dashboard import ws_chunk_scope as chunk_scope

#: A slot's per-turn frames: its transcript, stream, status line and turn end.
QUIET_DETAIL_FRAMES = frozenset(
    {
        "activity_event",
        "chat_chunk",
        "chat_done",
        "chat_message",
        "chat_message_update",
        "chat_phase",
        "chat_segment",
        "chat_status",
        "chat_thinking",
        "context_usage",
        "mcp_report_update",
        "session_projection",
        "tool_call",
        "tool_result",
        "tool_status",
    }
)

#: Rows that ask the person to act. Unresolved, they reach every tab: a crew
#: member's approval always alerts the person. Their
#: resolution travels as ``approval_resolved`` / ``elicitation_resolved``, which
#: this filter never holds.
ASK_ROLES = frozenset({"permission", "elicitation"})

#: Socket attribute holding every slot the socket has ever watched.
SEEN_WS_KEY = "_quiet_seen"


def _asks_the_person(msg_type: str, data: dict) -> bool:
    if msg_type != "chat_message" or data.get("role") not in ASK_ROLES:
        return False
    meta = data.get("meta")
    return not (isinstance(meta, dict) and "resolved" in meta)


def note_watch(ws: Any, watched: frozenset[str]) -> None:
    """Add *watched* to the slots *ws* has shown; never removed while it is open."""
    seen = ws.get(SEEN_WS_KEY) or frozenset()
    ws[SEEN_WS_KEY] = seen | watched


def quiet_slot(owner: Any, msg_type: str, data: object) -> str | None:
    """The bound worker slot a :data:`QUIET_DETAIL_FRAMES` frame belongs to, else None."""
    if msg_type not in QUIET_DETAIL_FRAMES or not isinstance(data, dict):
        return None
    if _asks_the_person(msg_type, data):
        return None
    bound = getattr(owner, "_work_bound_slots", None)
    if not bound:
        return None
    slot = data.get("slot")
    if not isinstance(slot, str) or not slot:
        return None
    # A crew-log frame names the slot scope-qualified.
    slot = slot.removeprefix("dashboard:")
    return slot if slot in bound else None


def holds_back(ws: Any, slot: str) -> bool:
    """Whether *ws* names what it shows (``chunk_scope.1``) and has never shown *slot*."""
    if not ws.get(chunk_scope.CHUNK_SCOPE_WS_FLAG, False):
        return False
    return slot not in (ws.get(SEEN_WS_KEY) or ())


def send_quiet_owners(hub: Any, msg: str, slot: str) -> None:
    """Send a bound worker's frame to the owner sockets of *hub* (a ``WebSocketHub``)
    that have shown *slot*."""
    dead: list[Any] = []
    spawn = hub._owner_method("_spawn_ws_send", hub._spawn_ws_send)
    remove = hub._owner_method("_remove_ws", hub._remove_ws)
    for ws in list(hub._owner._owner_ws_clients):
        if ws.closed:
            dead.append(ws)
            continue
        if holds_back(ws, slot):
            continue
        try:
            spawn(ws, msg)
        except Exception:
            dead.append(ws)
    for ws in dead:
        remove(ws)
