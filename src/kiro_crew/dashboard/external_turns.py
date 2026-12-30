"""Whether a session is running a turn that must leave nothing in memory.

A webhook message opens such a turn (``external_message_contract``): the slot carries
``_turn_out_of_memory`` from the turn's start to its end. Every row the turn writes takes the
row mark, so no later memory pass reads it, and the routes that write memory ask
:func:`external_turn_active` so the agent cannot save it by hand either.
"""

from __future__ import annotations

from typing import Any, TypeVar

from aiohttp import web

from kiro_crew.external_message_contract import (
    OUT_OF_MEMORY_META_KEY,
    is_out_of_memory,
    with_out_of_memory,
)

_Mode = TypeVar("_Mode", bound="str | None")

#: The refusal's code, and what the agent is told.
EXTERNAL_TURN_CODE = "external_message_turn"
EXTERNAL_TURN_ERROR = (
    "This turn was started by a message from outside Kiro Crew, and nothing from such a turn "
    "is saved to memory. The user can ask for it again in a message of their own, once this "
    "turn has ended."
)


def external_turn_active(state: Any, session_key: str) -> bool:
    """Whether *session_key*'s running turn may save nothing. Loop only: walks the slots."""
    from kiro_crew.dashboard.chat_utils import effective_session_key

    slots = getattr(state, "_slots", None)
    if not session_key or not isinstance(slots, dict):
        return False
    return any(
        getattr(slot, "_turn_out_of_memory", False) is True
        and effective_session_key(slot) == session_key
        for slot in slots.values()
    )


def external_turn_refusal() -> web.Response:
    return web.json_response({"error": EXTERNAL_TURN_ERROR, "code": EXTERNAL_TURN_CODE}, status=403)


def child_report_mark(info: Any) -> dict[str, Any]:
    """The meta that keeps the report of *info* out of memory, or ``{}``: *info* is a
    sub-agent, or the snapshot of a workflow run.

    A child started by an outside message's turn runs incognito
    (:func:`spawned_memory_mode`), and its report reopens the chat after that turn ended.
    """
    mode = (
        info.get("memory_mode", "persistent")
        if isinstance(info, dict)
        else getattr(info, "memory_mode", "persistent")
    )
    persistent = mode == "persistent"
    return {} if persistent else with_out_of_memory(None)


def after_unsaved_turn(rows: list[dict[str, Any]]) -> bool:
    """Whether what ran since the person last wrote was, in part, kept out of memory."""
    for row in reversed(rows):
        if row.get("role") == "queued":
            continue  # It waits: nothing has run on it yet.
        if is_out_of_memory(row):
            return True
        if row.get("role") == "user":
            return False
    return False


def free_waiting_rows(slot: Any, consumed: list[dict[str, Any]], opener: dict[str, Any]) -> None:
    """Take the mark off the rows that messages sent during a webhook's turn already have.

    A message that waited for its own turn may have its row from when it was sent, written
    while that turn still ran. The turn it now opens, from *opener*, is the person's.
    """
    if any(is_out_of_memory(item) for item in consumed):
        return
    for row in (opener, *(item.get("_responsive_row") for item in consumed)):
        if row is not None and is_out_of_memory(row):
            meta = {k: v for k, v in row["meta"].items() if k != OUT_OF_MEMORY_META_KEY}
            slot.update_message(str(row.get("ts") or ""), meta=meta, mid=meta.get("mid"))


def turn_saves_nothing(turn: Any) -> bool:
    """Whether *turn*, about to open, may save nothing: a webhook message opens it, or it
    goes on with a turn that one opened.

    A child's report and a late answer to an approval card carry the mark on their opening
    row, and a Resume goes on with the rows just before it. The agent's own turn after a
    background job or a Kiro Agent workflow ends does not say which turn started that work,
    so it saves nothing in a chat that still shows any marked row.
    """
    row, rows = turn._current_message, turn.slot.messages
    if row is None and turn._synthetic_payload and rows:
        # A turn started at once names no row of its own: its opener is the newest one.
        row = rows[-1]
    if is_out_of_memory(row):
        return True
    if turn._agent_started or turn._router_marker:
        return any(map(is_out_of_memory, rows))
    kind = ((row or {}).get("meta") or {}).get("injectKind")
    return kind == "recovery" and after_unsaved_turn(rows)


def spawned_memory_mode(state: Any, session_key: str, mode: _Mode) -> _Mode | str:
    """The memory mode a sub-agent, workflow or project that *session_key* starts runs in:
    *mode*, the chat's own (None when it has none), unless the turn that starts it may save
    nothing. The child outlives the turn, so it takes the stricter mode for good."""
    if mode == "persistent" and external_turn_active(state, session_key):
        return "incognito"
    return mode
