"""A dispatched worker's per-turn frames reach only the tabs that have shown it.

A conductor can run a thousand workers that no person opens. Each one's turn sends
messages, tool calls, phases, projections and a ``chat_done``, and every open tab
received all of them: the tab's traffic and the gateway's send work grew with the
number of workers, and every ``chat_done`` made every tab badge the row, notify
and re-read that worker's transcript.

For a dashboard tab, a socket that declared ``slot_patch`` (its session list applies
row changes) and ``chunk_scope.1`` (so it says, in ``chunk_watch``, which slots it
renders), the frames in
:data:`QUIET_DETAIL_FRAMES` of a slot bound to a work item
(``DashboardState._work_bound_slots``) are not sent until that socket has watched
the slot once. What such a tab still gets for the worker is what its session list
draws: the coalesced ``slots`` / ``slots_diff`` and ``slot_patch`` frames, whose
rate is bounded however many workers run. When the tab first opens the worker,
its ``chunk_watch`` adds the slot, the tab reads the transcript (a running turn is
named under the ack's ``catchup``), and from then on it gets every frame as
before. Unlike the chunk scope this holds from the socket's first frame, before its
first ``chunk_watch``: a tab opening onto a worker names it within the same
connect, and the ack's ``catchup`` covers a turn already running. A tab that never
sends a ``chunk_watch`` gets no bound worker's turn at all. Loaded only with the
Runtime Fabric on (``websocket_hub``'s seams). A person's own chats are never bound,
and any other socket gets every frame as before: an older bundle, an app token, and
the Crew Companion and Mochi panels, which declare ``chunk_scope.1`` alone and read a
turn's start, failure and end from ``chat_status``, ``chat_message`` and ``chat_done``.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.dashboard import ws_chunk_scope as chunk_scope
from kiro_crew.dashboard.chat_utils_injected_rows import TRANSIENT_RETRY_KIND
from kiro_crew.dashboard.websocket_hub import SLOT_PATCH_WS_FLAG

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

#: Attribute of the hub's owner: the bound workers whose turn put a terminal error row on
#: the wire, until the ``chat_done`` that ends it, which the alert needs too.
_ERRORED = "_quiet_errored_slots"

#: Socket attribute holding every open slot the socket has watched.
SEEN_WS_KEY = "_quiet_seen"


def _alerts_the_person(owner: Any, msg_type: str, data: dict) -> bool:
    """A frame every tab needs for its alerts and cards, though it never showed the worker:
    a sign-in the Connections card draws from its row and that row's updates, a terminal
    error with the turn end that sounds it, and a turn that ends on a question."""
    raw = data.get("meta")
    meta: dict = raw if isinstance(raw, dict) else {}
    if msg_type in ("chat_message", "chat_message_update") and meta.get("card_owned") is True:
        return True
    errored = getattr(owner, _ERRORED, None)
    if msg_type == "chat_done":
        if isinstance(errored, set) and data.get("slot") in errored:
            errored.discard(data.get("slot"))
            return True
        return data.get("needs_input") is True
    if msg_type != "chat_message" or data.get("role") != "error":
        return False
    if TRANSIENT_RETRY_KIND in (data.get("kind"), meta.get("kind")):
        return False  # its turn is queued again: nothing has stopped
    if not isinstance(errored, set):
        errored = set()
        setattr(owner, _ERRORED, errored)
    errored.add(data.get("slot"))
    return True


def _asks_the_person(msg_type: str, data: dict) -> bool:
    if msg_type != "chat_message" or data.get("role") not in ASK_ROLES:
        return False
    meta = data.get("meta")
    return not (isinstance(meta, dict) and "resolved" in meta)


def note_watch(owner: Any, ws: Any, watched: frozenset[str]) -> None:
    """Add *watched* to the slots *ws* has shown; one leaves once its chat has closed."""
    live = getattr(owner, "_slots", None) or {}
    seen = ws.get(SEEN_WS_KEY) or frozenset()
    ws[SEEN_WS_KEY] = watched.union(slot for slot in seen if slot in live)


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
    if slot not in bound or _alerts_the_person(owner, msg_type, data):
        return None
    return slot


def holds_back(ws: Any, slot: str) -> bool:
    """Whether *ws* is a dashboard tab that names what it shows and has never shown *slot*.

    A tab declares ``slot_patch`` beside ``chunk_scope.1``: it follows a worker through
    its session list.
    """
    if not (ws.get(chunk_scope.CHUNK_SCOPE_WS_FLAG, False) and ws.get(SLOT_PATCH_WS_FLAG, False)):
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
