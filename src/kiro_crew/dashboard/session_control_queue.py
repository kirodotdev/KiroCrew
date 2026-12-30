"""``session_queue``: list or move what a sender queued on a session it manages.

Split out of :mod:`kiro_crew.dashboard.session_control`, whose line count is capped.
The gates (``authorize_target``, the manager fence, the audit row) stay there and
are reached through the module, so a test that patches one on
``session_control`` patches it for this verb too.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from kiro_crew.dashboard import decision_cards_kept
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard.chat_delivery import queue_entry_is_user_origin, sanitize_outbound
from kiro_crew.dashboard.chat_utils import _redact_for_display, _reorder_queued_rows
from kiro_crew.dashboard.slot_queue_repository import PUT_BACK_KEY
from kiro_crew.validation import QUEUE_ENTRY_ID_MAX_CHARS

if TYPE_CHECKING:  # pragma: no cover - typing only
    from kiro_crew.dashboard.state import DashboardState

logger = logging.getLogger(__name__)

# Bounds on a ``queue_target`` listing: how many entries it shows and how much of
# each entry's (redacted) text.
MAX_QUEUE_LIST_ENTRIES = 50
MAX_QUEUE_EXCERPT_CHARS = 200

QUEUE_ACTIONS = ("list", "move")

# Who queued an entry, as ``queue_target`` reports it.
QUEUE_FROM_CALLER = "yours"
QUEUE_FROM_PERSON = "person"
QUEUE_FROM_OTHER = "other"


def announce_queue_order(state: "DashboardState", slot: Any) -> None:
    """Seat *slot*'s queued rows in its queue order and send that order to every tab.

    Called after a run-now promotion moves an entry while a turn runs: a tab draws
    the order the last ``queue_reorder`` frame gave it, and its reorder arrows PUT
    that order back. ``queue_target``'s move runs the same steps inline.
    """
    order = [item["id"] for item in slot._queue]
    _reorder_queued_rows(slot.messages, order)
    slot.invalidate_source_links()
    decision_cards_kept.queue_changed(state, slot)
    state.broadcast_ws("queue_reorder", {"slot": slot.key, "order": order})
    try:
        state.push_slots_update()
    except Exception:  # pragma: no cover - sidebar refresh is best-effort
        logger.debug("queue order: push_slots_update failed", exc_info=True)


def _queue_entry_from(entry: dict[str, Any], caller_key: str, caller_tab: str) -> str:
    """Who queued *entry*, as ``queue_target`` reports it.

    ``yours`` needs the sender stamp ``send_to_target`` writes
    (:func:`send_origin_meta`) to name the caller's slot key AND its current tab
    identity. The key alone is not an identity: a closed slot's key can be handed
    to the next occupant, and that occupant must not inherit the old one's
    entries. A caller with no tab identity owns nothing, for the same reason
    :func:`send_origin_meta` stamps nothing for one.

    A person's own typed message is checked first so that no stamp, however it
    got there, can make one read as the caller's.

    Only a PLAIN entry can be the caller's: one with no producer ``kind`` and no
    consumption callback. A plan-stage delivery can inherit the sender stamp
    through its meta, yet it carries a kind the drain acts on and callbacks a
    waiter settles on, so reordering it here would strand that waiter.

    ``yours`` also needs :data:`SESSION_SEND_QUEUED_META`, which only the queue
    arms of ``session_send`` write. A steer that ``_requeue_unconsumed_steers``
    put back carries the send's stamp too, but the requeue builds its meta from
    the steer's admission, which never holds the marker. So a requeued steer
    reads as ``other`` whatever other meta the requeue gives it, and its steer
    row's promise that it runs as its own turn stays true.
    """
    if queue_entry_is_user_origin(entry):
        return QUEUE_FROM_PERSON
    if entry.get("kind") or "_on_consumed" in entry or "_on_irreversibly_consumed" in entry:
        return QUEUE_FROM_OTHER
    meta = entry.get("meta")
    if not (isinstance(meta, dict) and meta.get(sc.SESSION_SEND_QUEUED_META) is True):
        return QUEUE_FROM_OTHER
    if (
        caller_tab
        and sc.send_origin_slot(meta) == caller_key
        and sc.send_origin_tab(meta) == caller_tab
    ):
        return QUEUE_FROM_CALLER
    return QUEUE_FROM_OTHER


def _queue_excerpt(content: Any) -> str:
    """One entry's text for the listing: display-redacted, then cut.

    Redacted as ``queued_text_for_display(user_origin=False)`` does, whoever wrote
    it: the reader is an agent, not the session's own human, so a person's queued
    words get the redaction every non-human surface applies. The direct call is
    what lists this module as its own redaction sink in the security posture.
    """
    text = _redact_for_display(content if isinstance(content, str) else "")
    if len(text) <= MAX_QUEUE_EXCERPT_CHARS:
        return text
    return text[:MAX_QUEUE_EXCERPT_CHARS] + " …[truncated]"


def _queue_entry_id(item: dict[str, Any]) -> str:
    """An entry's id for the listing, bounded like every other listed field.

    Ids this process mints are 12 hex characters, but an entry restored from disk
    keeps whatever id its line carried (``sanitize_restored_queue`` bounds only the
    whole entry), and that file can be edited outside the gateway. So the id
    passes the same ``sanitize_outbound`` chain as every other outbound field
    before it is cut. An id that redaction or the cut changed could never be
    named back to move anyway, so nothing usable is lost.
    """
    raw = sanitize_outbound(str(item.get("id") or ""))
    if len(raw) <= QUEUE_ENTRY_ID_MAX_CHARS:
        return raw
    return raw[: QUEUE_ENTRY_ID_MAX_CHARS - 1] + "…"


def _keep_put_back_runs(
    order: list[dict[str, Any]], queue: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """*order* with each run of adjacent *queue* entries of one put-back group whole,
    in its old order, where the first of its members to come in *order* stands.

    The queue card's reorder (``responsive_chat.keep_put_back_groups``) joins every
    group by key, one a Run now split included. A move keeps such a group as its
    runs, because joining them would carry an entry past one the ``move_blocked``
    gate never checked.
    """
    runs: list[list[dict[str, Any]]] = []
    run_of: dict[int, int] = {}
    for item in queue:
        key = item.get(PUT_BACK_KEY)
        if not (key and runs and runs[-1][-1].get(PUT_BACK_KEY) == key):
            runs.append([])
        runs[-1].append(item)
        run_of[id(item)] = len(runs) - 1
    taken: set[int] = set()
    joined: list[dict[str, Any]] = []
    for item in order:
        run = run_of[id(item)]
        if run not in taken:
            taken.add(run)
            joined.extend(runs[run])
    return joined


async def queue_target(
    state: "DashboardState",
    *,
    caller_session_key: str,
    target: str,
    action: str = "list",
    entry: str = "",
    position: int | None = None,
    caller_fenced: bool | None = None,
) -> dict[str, Any]:
    """List or move entries in the queue of a session the caller manages.

    ``session_send`` to a busy target queues the message and answers
    ``started: False``; this is the sender's handle on it afterwards.

    Two gates, both before anything is read or changed:

    * The target passes :func:`authorize_target` and, on top of it, must be a
      session the caller MANAGES (:func:`_outside_reach`: its creator, until a
      handoff names another), whatever class of caller this is. The queue holds
      text the target's human typed, and the owner-level reach the other verbs
      allow an unfenced caller would put a person's own tabs' queued words in
      front of an agent. After a handoff the giver is refused, as it is for
      ``read`` and ``summary``. Archived sessions are not open, so
      they resolve to ``target_not_found`` like every other verb's.
    * ``move`` acts only on an entry the caller itself queued
      (:func:`_queue_entry_from`). A move to an EARLIER position may pass only
      the caller's own entries, so an agent never jumps ahead of a person's
      message or another session's; a move later only lets others run sooner,
      and is always allowed.

    Synchronous from the gate to the reply: nothing here suspends, so the entry
    that was checked is the entry that changes, and the listing is read from the
    queue the gates approved. The handler warms the config read before calling
    in, as ``read_summary``'s does.

    A move takes the queue card's own path (``PUT .../queue/order``): it keeps
    each run of a put-back group whole (:func:`_keep_put_back_runs`), changes
    memory, which is the queue's authority, broadcasts the same frame, and leaves
    the save to the periodic flush. It makes the same durability promise as the
    card, no more.
    """
    deny = sc._deny_factory(caller_session_key=caller_session_key, operation="queue", target=target)
    if action not in QUEUE_ACTIONS:
        raise deny(f"action must be one of {', '.join(QUEUE_ACTIONS)}", "bad_action", status=400)
    slot = sc.authorize_target(
        state,
        caller_session_key=caller_session_key,
        target=target,
        operation="queue",
        precomputed_ownership_fenced=caller_fenced,
    )
    caller_key = sc.caller_slot_key(state, caller_session_key)
    if sc._outside_reach(state, slot, caller_key, "queue"):
        raise deny("session_queue reaches only sessions this session manages", "not_creator")
    caller_tab = str(getattr(state._slots.get(caller_key), "_tab_id", "") or "")

    queue: list[dict[str, Any]] = slot._queue
    detail: dict[str, Any] = {"action": action}
    result: dict[str, Any] = {}

    if action == "move":
        if not entry:
            raise deny(f"entry is required for action={action}", "entry_required", status=400)
        index = next((i for i, item in enumerate(queue) if item.get("id") == entry), -1)
        if index < 0:
            raise deny(f"no queued entry {entry!r} on that session", "entry_not_found", status=404)
        if _queue_entry_from(queue[index], caller_key, caller_tab) != QUEUE_FROM_CALLER:
            raise deny(
                "that entry was not queued by this session; only the entries you "
                "queued with session_send can be moved",
                "not_your_entry",
            )
        detail["entry"] = entry
        frame: tuple[str, dict[str, Any]] | None = None
        if position is None:
            raise deny("position is required for action=move", "position_required", status=400)
        if position < 0:
            raise deny("position must be 0 or more", "bad_position", status=400)
        new_index = min(position, len(queue) - 1)
        if new_index < index:
            passed = queue[new_index:index]
            if any(
                _queue_entry_from(item, caller_key, caller_tab) != QUEUE_FROM_CALLER
                for item in passed
            ):
                raise deny(
                    "a move to an earlier position may pass only entries this "
                    "session queued; a person's message or another session's "
                    "stays ahead of yours",
                    "move_blocked",
                )
        if new_index != index:
            moved = queue[index]
            wanted = queue[:index] + queue[index + 1 :]
            wanted.insert(new_index, moved)
            # A put-back group drains as one turn under its one row only while it is
            # whole, so the move keeps it whole, and the reply names where the entry
            # landed.
            reordered = _keep_put_back_runs(wanted, queue)
            new_index = next(i for i, item in enumerate(reordered) if item is moved)
            if any(item is not was for item, was in zip(reordered, queue)):
                queue[:] = reordered
                order = [item["id"] for item in queue]
                _reorder_queued_rows(slot.messages, order)
                slot.invalidate_source_links()
                decision_cards_kept.queue_changed(state, slot)
                frame = ("queue_reorder", {"slot": slot.key, "order": order})
        detail["from"] = index
        detail["to"] = new_index
        result["moved"] = entry
        result["position"] = new_index

        if frame is not None:
            state.broadcast_ws(*frame)
            try:
                state.push_slots_update()
            except Exception:  # pragma: no cover - sidebar refresh is best-effort
                logger.debug("session_queue: push_slots_update failed", exc_info=True)

    entries: list[dict[str, Any]] = []
    for pos, item in enumerate(queue[:MAX_QUEUE_LIST_ENTRIES]):
        entries.append(
            {
                "id": _queue_entry_id(item),
                "position": pos,
                "from": _queue_entry_from(item, caller_key, caller_tab),
                "excerpt": _queue_excerpt(item.get("content")),
            }
        )
    detail["queued"] = len(queue)
    sc._audit(
        caller_session_key=caller_session_key,
        operation="queue",
        slot_key=slot.key,
        outcome="allowed",
        detail=detail,
    )
    return {
        "ok": True,
        "target": slot.key,
        "title": sc._bounded_status_title(slot.display_title),
        "running": bool(slot.running or getattr(slot, "_in_stage_execution", False)),
        "action": action,
        "count": len(queue),
        "omitted": max(0, len(queue) - MAX_QUEUE_LIST_ENTRIES),
        "entries": entries,
        **result,
    }
