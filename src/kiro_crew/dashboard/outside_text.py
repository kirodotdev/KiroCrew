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


def _said(row: Any) -> bool | None:
    """What *row* says of its last run: it took no chat mode (:func:`note_row`, or a
    messaging channel's own mark), it took one, or nothing."""
    meta = row.get("meta") if isinstance(row, dict) else None
    if not isinstance(meta, dict):
        return None
    if meta.get(CHANNEL_ORIGIN_META_KEY) is True:
        return True
    mark = meta.get(OUTSIDE_TEXT_META_KEY)
    return mark if isinstance(mark, bool) else None


def row_is_outside(row: Any) -> bool:
    """Whether the last run of transcript *row* took no chat mode."""
    return _said(row) is True


def note_row(turn: Any, row: Any) -> None:
    """Record on *row*, the text *turn* runs, whether this run takes no chat mode.

    A user row says it only when it takes none, or when a Shared Crew teammate wrote it
    in a session (``_turn_teammate_sent``), whose author a Continue would otherwise read
    as another person's; a later run of that row that takes a mode too (the owner's
    Regenerate) keeps that ``False``, and only an outside run turns it ``True``. A row
    the crew wrote (a loop's, a cron delivery's, a sub-agent's completion) says it either
    way, so a Continue of that turn does not read the user row above it.
    """
    if not isinstance(row, dict):
        return
    held = row.get("meta")
    meta: dict[str, Any] = held if isinstance(held, dict) else {}
    said = opener_is_outside(turn)
    teammates = getattr(getattr(turn, "slot", None), "_turn_teammate_sent", False) is True
    if said or row.get("role") != "user" or teammates:
        if meta.get(OUTSIDE_TEXT_META_KEY) is said:
            return
        row["meta"] = meta
        meta[OUTSIDE_TEXT_META_KEY] = said
    elif meta.get(OUTSIDE_TEXT_META_KEY) is False or meta.pop(OUTSIDE_TEXT_META_KEY, None) is None:
        # A ``False`` a teammate's run wrote stays: the row's author alone would read
        # as another person's to a Continue (``request_is_outside``).
        return
    turn.slot._dirty = True


def _another_persons_row(row: Any, owner_id: str) -> bool:
    """Whether the server stamped a person who is not the owner as *row*'s author. For a
    row with no mark: one saved before rows had it, or put back after a crash."""
    from kiro_crew.shared_crew.attribution import is_person, message_author
    from kiro_crew.shared_crew.owner import owner_principal_ids

    author = message_author(row.get("meta"))
    return is_person(author) and author.id not in owner_principal_ids(owner_id)


def request_is_outside(rows: list[dict[str, Any]], owner_id: str = "") -> bool:
    """Whether a Continue of the chat whose window is *rows* continues a turn that took no
    chat mode.

    The newest row that says so answers, else the newest user row's author. A steer is part
    of the turn above it, so it answers only when it ended that turn's mode.
    """
    for row in reversed(rows):
        said = _said(row)
        if said is not None:
            return said
        if row.get("role") == "user" and not (row.get("meta") or {}).get("steer"):
            return _another_persons_row(row, owner_id)
    return False


def older_request(conv_log: ConversationLog, key: str, before: int) -> dict[str, Any] | None:
    """The request of a window a long turn has pushed it out of: the newest request among
    *key*'s saved rows ``[0, before)``, a steer being part of the turn above it, or
    ``None``. BLOCKING."""
    from kiro_crew.dashboard.prompt_above import (
        PROMPT_ABOVE_SCAN_ROWS,
        newest_durable_prompt_before,
    )

    stop = max(0, before - PROMPT_ABOVE_SCAN_ROWS)
    while before > stop:
        found = newest_durable_prompt_before(conv_log, key, before, budget=before - stop)
        if found is None:
            return None
        index, row = found
        if not (row.get("meta") or {}).get("steer"):
            return row
        before = index
    return None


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


def _conversation_is_outside(session_key: str) -> bool:
    """Whether *session_key* is a messaging channel's conversation the owner's crew does not
    write in: every one but the owner's own turn in a direct message chat, on a channel whose
    transport vouches for the person (``OWNER_DM_CONDUCTOR_SURFACES``)."""
    from kiro_crew.dashboard.session_control_parts.target_authorization import (
        OWNER_DM_CONDUCTOR_SURFACES,
    )
    from kiro_crew.messaging import owner_grants
    from kiro_crew.messaging.link import channel_namespace_of, is_channel_session_key

    if not is_channel_session_key(session_key):
        return False
    return channel_namespace_of(session_key) not in OWNER_DM_CONDUCTOR_SURFACES or (
        owner_grants.turn_withheld(session_key)
    )


def sender_is_outside(state: Any, session_key: str) -> bool:
    """Whether text the session *session_key* sends another one now is not the crew's.

    It is as much the crew's as the turn that sends it: text from a turn that takes no chat
    mode (a card's, an app's, a channel's, another person's, or one such text was steered
    into) takes none in the target either. A sub-agent or a workflow's step sends as the
    session it follows does. So is a scheduled job's, but not what a Slack reply under its
    post sends, and what a chat with no turn running sends. An owner's own direct message
    chat sends as the crew, and no other messaging channel's conversation does.

    Read it as soon as the sender is known: a turn that ends while the send waits cannot
    then lend the next turn's answer.
    """
    from kiro_crew.cron_service import run_mode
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

    launch = step_launch(session_key, state)
    if launch is not None:
        return launch.lender is None
    if session_key.startswith("subagent:"):
        run = live_run_on(state, session_key)
        if run is None:
            return False
        root = answering_mode.followed_session(run, state)
        return _conversation_is_outside(root or "") or not answering_mode.run_takes_mode(run, root)
    sender = state._slots.get(caller_slot_key(state, session_key))
    if sender is None or not sender.running:
        key = effective_session_key(sender) if sender else session_key
        if key.startswith("cron:"):
            return not run_mode.own_turn(key)
        return _conversation_is_outside(key)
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
    "older_request",
    "request_is_outside",
    "row_is_outside",
    "sender_is_outside",
]
