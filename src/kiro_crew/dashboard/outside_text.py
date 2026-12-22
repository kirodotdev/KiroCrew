"""Text the owner's crew did not write, followed to the turns that come from it.

``deny_override.opener_is_outside`` decides, when a turn starts, whether its text takes the
chat's Trust or YOLO. Two things make another turn of the same text later, and each must get
the same answer:

* A Continue or a Regenerate runs a saved request again. The run writes its answer on the
  request's row (:func:`note_row`), and the second run reads it (:func:`request_is_outside`).
* An agent sends text to another session (``session_send``, a broadcast, a create's first
  message, a sandboxed agent's own send). The text is no more the crew's than the turn that
  sends it (:func:`sender_is_outside`).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from kiro_crew.dashboard.deny_override import OUTSIDE_TEXT_META_KEY, opener_is_outside
from kiro_crew.history_schema import CHANNEL_ORIGIN_META_KEY

if TYPE_CHECKING:
    from kiro_crew.history import ConversationLog


def row_is_outside(row: Any) -> bool:
    """Whether the last run of transcript *row* took no chat mode: it says so
    (:func:`note_row`), or a messaging channel's own mark on it does."""
    meta = row.get("meta") if isinstance(row, dict) else None
    return isinstance(meta, dict) and (
        meta.get(OUTSIDE_TEXT_META_KEY) is True or meta.get(CHANNEL_ORIGIN_META_KEY) is True
    )


def note_row(turn: Any, row: Any) -> None:
    """Record on *row*, the text *turn* runs, whether this run takes no chat mode."""
    if not isinstance(row, dict):
        return
    held = row.get("meta")
    meta: dict[str, Any] = held if isinstance(held, dict) else {}
    if opener_is_outside(turn):
        if meta.get(OUTSIDE_TEXT_META_KEY) is True:
            return
        row["meta"] = meta
        meta[OUTSIDE_TEXT_META_KEY] = True
    elif meta.pop(OUTSIDE_TEXT_META_KEY, None) is None:
        return
    turn.slot._dirty = True


def request_is_outside(rows: list[dict[str, Any]]) -> bool:
    """Whether a Continue of the chat whose window is *rows* continues a turn that took no
    chat mode.

    True when the newest user row says so (:func:`row_is_outside`), or a row after it does:
    an app's message, or a steer that ended the running turn's mode.
    """
    for row in reversed(rows):
        if row_is_outside(row):
            return True
        if row.get("role") == "user":
            return False
    return False


def older_request_is_outside(conv_log: ConversationLog, key: str, before: int) -> bool:
    """:func:`request_is_outside` for a window a long turn has pushed its request out of:
    the newest request among *key*'s saved rows ``[0, before)``. BLOCKING."""
    from kiro_crew.dashboard.prompt_above import (
        PROMPT_ABOVE_SCAN_ROWS,
        newest_durable_prompt_before,
    )

    found = newest_durable_prompt_before(conv_log, key, before, budget=PROMPT_ABOVE_SCAN_ROWS)
    return found is not None and row_is_outside(found[1])


def asked_by_owner(request: Any) -> bool | None:
    """Whether the machine's owner sent *request*, which adds no text of its own.

    ``None`` for the gateway's internal caller with no app behind it (``kirocrew resume``):
    it names no person, so the request it runs again keeps the answer it had.
    """
    from kiro_crew.dashboard.handlers.source_providers import is_host_owner_dashboard_request

    if request.get("internal_auth") is True and not request.get("app"):
        return None
    return is_host_owner_dashboard_request(request)


def note_queued(slot: Any, queue_id: str) -> None:
    """Record that the owner's crew did not write *slot*'s queued entry *queue_id*."""
    entry = next((item for item in slot._queue if item.get("id") == queue_id), None)
    if entry is not None:
        if not isinstance(entry.get("meta"), dict):
            entry["meta"] = {}
        entry["meta"][OUTSIDE_TEXT_META_KEY] = True


def note_queue_edit(slot: Any, queue_id: str, *, by_app: bool) -> None:
    """Drop what the queued entry *queue_id* says of its old words, once an edit replaced them.

    A person's edit leaves their own origin marks on the entry, which then judge it; an
    app's leaves none, so the entry says it.
    """
    if by_app:
        note_queued(slot, queue_id)
        return
    for item in slot._queue:
        if item.get("id") == queue_id and isinstance(item.get("meta"), dict):
            item["meta"].pop(OUTSIDE_TEXT_META_KEY, None)


def sender_is_outside(state: Any, session_key: str) -> bool:
    """Whether text the session *session_key* sends another one now is not the crew's.

    It is as much the crew's as the turn that sends it: text from a turn that takes no chat
    mode (a card's, an app's, a channel's, another person's, or one such text was steered
    into) takes none in the target either. A sub-agent or a workflow's step sends as the
    session it follows does. A scheduled job is the crew's, and so is a chat with no turn
    running, unless it is a messaging channel's conversation.

    Read it as soon as the sender is known: a turn that ends while the send waits cannot
    then lend the next turn's answer.
    """
    from kiro_crew.dashboard import answering_mode
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key
    from kiro_crew.dashboard.deny_override import (
        _crew_is_owners_alone,
        live_run_on,
        slot_is_apps,
        turn_follows_chat_mode,
    )
    from kiro_crew.dashboard.session_control_parts.caller_access import caller_slot_key
    from kiro_crew.dashboard.workflow_step_mode import step_launch
    from kiro_crew.messaging.link import is_channel_session_key

    launch = step_launch(session_key, state)
    if launch is not None:
        return launch.lender is None
    if session_key.startswith("subagent:"):
        run = live_run_on(state, session_key)
        if run is None:
            return False
        root = answering_mode.followed_session(run, state)
        return is_channel_session_key(root or "") or not answering_mode.run_takes_mode(run, root)
    sender = state._slots.get(caller_slot_key(state, session_key))
    if sender is None or not sender.running:
        return is_channel_session_key(effective_session_key(sender) if sender else session_key)
    if slot_is_apps(sender) or getattr(sender, "_turn_run_from_channel", False) is True:
        return True
    if turn_follows_chat_mode(sender):
        return False
    if any(
        getattr(sender, name, False) is True
        for name in ("_turn_channel_origin", "_turn_channel_narrowed", "_turn_foreign_steered")
    ):
        return True
    # Under the Shared Crew preview the crew's own background turns do not follow either:
    # there who sent the text decides for the target (``background_tasks.creator_vouches``).
    return _crew_is_owners_alone()


__all__ = [
    "asked_by_owner",
    "note_queue_edit",
    "note_queued",
    "note_row",
    "older_request_is_outside",
    "request_is_outside",
    "row_is_outside",
    "sender_is_outside",
]
