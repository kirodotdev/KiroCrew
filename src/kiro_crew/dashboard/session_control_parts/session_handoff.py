"""``session_handoff``: give a session to another session to manage.

The ownership fence admits an agent caller to the sessions it CREATED. A lead that
opens a conductor and its workers cannot put the workers under that conductor, because
the conductor created none of them. A handoff names the conductor as the workers'
manager (:mod:`kiro_crew.dashboard.session_managers`), and the verbs that run a session
read the manager from then on (``HANDOFF_WIDENED_OPERATIONS``). ``_created_by`` is never
rewritten, so create, fork and the memory a session runs against still follow the
creator.

The reach MOVES rather than being shared: the giver is refused afterwards unless the
manager chain switch is on and the giver manages the new manager.

With ``bind=true`` the handoff also moves the right to bind the session to work-ledger
items, which only the session holding it may pass on; the caller's own open item for
that session is then closed as abandoned on its own board, unless it waits on a person.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from kiro_crew.dashboard import session_managers
from kiro_crew.dashboard.session_control_parts.caller_access import (
    MAX_MANAGER_CHAIN,
    SessionControlError,
    _audit,
    _audit_denials,
    _outside_reach,
    caller_slot_key,
    manager_chain_enabled,
    prewarm_enabled_check,
)
from kiro_crew.dashboard.session_control_parts.session_tree import (
    _live_sid_of,
    _note_in_transcript,
    _note_pending_edge,
    _reaches_through_pending,
    _recorded_sid_of,
    _slot_tree_parent,
    _tree_append_landed,
    _tree_append_waiter,
    _tree_mutation_lock,
)
from kiro_crew.dashboard.session_control_parts.target_authorization import authorize_target
from kiro_crew.dashboard.state import creator_slot_cap_refusal
from kiro_crew.edition_locks import runtime_fabric_on

if TYPE_CHECKING:  # pragma: no cover - typing only
    from contextlib import AbstractContextManager

    from kiro_crew.dashboard.state import DashboardState, _ChatSlot

logger = logging.getLogger("kiro_crew.dashboard.session_control")

#: Held by :func:`handoff_target` from its first read of the records through its write,
#: and by :func:`hand_back_on_close`, so each one decides on the records the one before
#: it saved. Without it, A to B and B to A at the same time both pass the loop check,
#: and a recipient that closes during the write is never handed back.
_HANDOFF_LOCK = session_managers.HANDOFF_LOCK


def _refuse_over_cap_for(
    state: "DashboardState",
    receiver: "_ChatSlot",
    slot: "_ChatSlot",
    arrive: "AbstractContextManager[None]",
) -> None:
    """The receiver's cap judged for the backend *slot* runs on: shared engines lift it for
    the sessions they carry, not for one that runs on its own (*arrive*: that backend)."""
    if receiver.key in (getattr(slot, "_revived_by", ""), getattr(slot, "_created_by", "")):
        return
    with arrive:
        cap_reason = creator_slot_cap_refusal(state, receiver.key)
    if cap_reason is not None:
        raise SessionControlError(cap_reason, code="creator_slot_cap_reached", status=409)


def _manages_up_the_line(state: "DashboardState", start: "_ChatSlot", target_key: str) -> bool:
    """Whether *target_key* is *start*'s manager, or its manager's manager, and so on."""
    slot: Any = start
    for _ in range(MAX_MANAGER_CHAIN):
        holder = session_managers.holder(slot)
        if not holder:
            return False
        if holder == target_key:
            return True
        slot = state.get_slot(holder)
        if slot is None:
            return False
    return False


async def _move_tree_edge(state: "DashboardState", slot: "_ChatSlot", parent: str) -> bool:
    """Hang *slot* under *parent* in the session tree. Best-effort; ``True`` when moved.

    The same ``session/adopted`` entry ``session_adopt`` writes, so the sidebar shows the
    session under the manager it was handed to. Skipped, with the handoff still standing,
    when the tree is not recorded or not readable, when the edge is already there, or
    when the move would make a loop.
    """
    from kiro_crew.crew_log import emit as crew_log_emit

    target_sid = _live_sid_of(state, slot.key)
    if not crew_log_emit.enabled() or not target_sid:
        return False
    async with _tree_mutation_lock():
        if runtime_fabric_on():  # the receiver's chain must be held too
            from kiro_crew import fabric_session_create as fab

            known, previous_parent, nodes = fab.slot_tree_parent(slot.key, parent)
        else:
            known, previous_parent, nodes = _slot_tree_parent(slot.key)
        if not known or previous_parent == parent:
            return False
        if _reaches_through_pending(slot.key, parent, nodes):
            return False
        parent_sid = await _recorded_sid_of(state, parent)
        previous_sid = await _recorded_sid_of(state, previous_parent) if previous_parent else ""
        settled, landed = _tree_append_waiter(state, slot.key)
        _note_pending_edge(slot.key, parent, landed)
        crew_log_emit.on_session_adopted(
            target_sid,
            slot=slot.key,
            parent_slot=parent,
            parent_sid=parent_sid,
            previous_parent_slot=previous_parent,
            previous_parent_sid=previous_sid,
            on_settled=settled,
        )
        try:
            await _tree_append_landed(landed, operation="handoff", target=slot.key)
        except SessionControlError as exc:
            logger.warning("session_handoff: tree edge for %s not moved: %s", slot.key, exc)
            return False
    return True


async def handoff_target(
    state: "DashboardState",
    *,
    caller_session_key: str,
    target: str,
    to: str,
    caller_fenced: bool | None = None,
    bind: bool = False,
) -> "dict[str, Any]":
    """Make *to* the manager of *target*.

    Both sessions are authorized through :func:`authorize_target` with the ``handoff``
    operation, and then held to the manager rule for EVERY caller, fenced or not: the
    caller must manage the target (only the current manager can hand it on) and the
    recipient, or be the recipient. Without that second check an unfenced agent in one
    of the person's own tabs could hand another of the person's tabs, which has no
    manager, to a fenced session. Refused when the recipient is the target, already
    manages it, or is managed by it (a loop in the manager line).

    The new manager is written to disk before anything else changes. The tree edge and
    the transcript row follow, and neither can undo the handoff.

    *bind* also moves the right to bind *target* to work-ledger items. Refused
    ``not_bind_holder`` unless the caller holds that right now, and ``depth_exceeded``
    when *target* conducts a ledger the recipient's own is not above.
    """
    async with _HANDOFF_LOCK:
        await asyncio.to_thread(session_managers.load)
        await prewarm_enabled_check()
        slot = authorize_target(
            state,
            caller_session_key=caller_session_key,
            target=target,
            operation="handoff",
            precomputed_ownership_fenced=caller_fenced,
        )
        receiver = authorize_target(
            state,
            caller_session_key=caller_session_key,
            target=to,
            operation="handoff",
            precomputed_ownership_fenced=caller_fenced,
            allow_self=True,
        )
        with _audit_denials(
            caller_session_key=caller_session_key, operation="handoff", slot_key=slot.key
        ):
            caller_key = caller_slot_key(state, caller_session_key)
            for held in (slot, receiver):
                if held.key != caller_key and _outside_reach(state, held, caller_key, "handoff"):
                    raise SessionControlError(
                        f"{held.key!r} is not a session this one manages, so it cannot be "
                        "handed over or handed to",
                        status=403,
                        code="not_manager",
                    )
            if receiver.key == slot.key:
                raise SessionControlError(
                    "a session cannot be handed to itself", status=409, code="self_manager"
                )
            previous = session_managers.holder(slot)
            if receiver.key == previous:
                raise SessionControlError(
                    f"{receiver.key!r} already manages {slot.key!r}",
                    status=409,
                    code="already_manager",
                )
            if _manages_up_the_line(state, receiver, slot.key):
                raise SessionControlError(
                    f"{slot.key!r} manages {receiver.key!r}, so handing it over would make a loop",
                    status=409,
                    code="would_cycle",
                )
            # The cap charges the manager as well as the creator
            # (``creator_slot_count``), so the receiver takes on this slot's charge
            # and must have room for it unless it is charged for it already.
            if (
                getattr(slot, "_revived_by", "") != receiver.key
                and getattr(slot, "_created_by", "") != receiver.key
                and (cap_reason := creator_slot_cap_refusal(state, receiver.key)) is not None
            ):
                raise SessionControlError(cap_reason, code="creator_slot_cap_reached", status=409)
            if runtime_fabric_on():
                from kiro_crew.worker_mcp_selection import arriving_as  # noqa: PLC0415

                arrive = arriving_as(slot.key, slot.backend)
                _refuse_over_cap_for(state, receiver, slot, arrive)
            if bind:
                await _check_bind_move(slot, receiver, caller_key)
            tab = str(getattr(slot, "_tab_id", "") or "")
            # ``authorize_target`` found the receiver open; a close that lands during
            # the write pops the receiver, then waits here in ``hand_back_on_close`` and
            # hands back what this saved.
            try:
                await asyncio.to_thread(
                    session_managers.write, {slot.key: (receiver.key, tab, bind)}
                )
            except OSError as exc:
                raise SessionControlError(
                    f"the handoff of {slot.key!r} could not be saved, so nothing changed",
                    status=500,
                    code="handoff_write_failed",
                ) from exc
        released_item, release_note = "", ""
        if bind and receiver.key != caller_key:
            from kiro_crew.dashboard.handlers import work_ledger as work_ledger_routes

            released_item, release_note = await work_ledger_routes.release_on_handoff(
                state, caller_session_key, slot.key, receiver.key
            )
    _audit(
        caller_session_key=caller_session_key,
        operation="handoff",
        slot_key=slot.key,
        outcome="allowed",
        detail={"manager": receiver.key, "previous_manager": previous or "none", "bind": bind},
    )
    tree_moved = await _move_tree_edge(state, slot, receiver.key)
    note = f"This session was handed over: {receiver.key} manages it now"
    note += f", in place of {previous}." if previous else "."
    await _note_in_transcript(state, slot, note)
    return {
        "target": slot.key,
        "manager": receiver.key,
        "previous_manager": previous,
        "tree_moved": tree_moved,
        "bind": bind,
        "released_item": released_item,
        "release_note": release_note,
    }


async def _check_bind_move(slot: "_ChatSlot", receiver: "_ChatSlot", caller_key: str) -> None:
    """Refuse a ``bind=true`` handoff the caller may not make. Nothing is written.

    Only the session that may bind *slot* now (:func:`session_managers.bind_holder`)
    may pass that right on, and a *slot* that conducts its own ledger moves only under
    a recipient whose ledger sits above it, since its depth never changes.
    """
    from kiro_crew import session_ledger
    from kiro_crew.dashboard.handlers import work_ledger as work_ledger_routes

    holder = session_ledger.ledger_key(session_managers.bind_holder(slot))
    if not holder or holder != session_ledger.ledger_key(caller_key):
        raise SessionControlError(
            f"this session does not hold the right to bind {slot.key!r}, so it cannot "
            "pass that right on",
            status=403,
            code="not_bind_holder",
        )
    try:
        too_deep = await asyncio.to_thread(
            work_ledger_routes.nests_too_deep, receiver.key, slot.key
        )
    except OSError as exc:
        raise SessionControlError(
            f"the work ledger of {slot.key!r} or {receiver.key!r} could not be read, so "
            "the right to bind was not moved",
            status=409,
            code="depth_exceeded",
        ) from exc
    if too_deep:
        raise SessionControlError(
            f"{slot.key!r} conducts a ledger that {receiver.key!r}'s own ledger is not "
            "above, so its workers would nest past the cap",
            status=409,
            code="depth_exceeded",
        )


def hand_back_changes(
    slots: "list[_ChatSlot]", departed: "_ChatSlot", records: "dict[str, Any]"
) -> "dict[str, tuple[str, str] | None] | None":
    """The manager-record writes :func:`hand_back_on_close` makes for *departed*.

    ``None`` when *departed* managed nothing. Otherwise each key maps to its new
    ``(manager, tab)``, or to ``None`` when its record is dropped and it falls back
    to its creator. Pure: *records* is :func:`session_managers.load`'s read, and the
    conductor-close preview runs the same computation without writing it.
    """
    reports = session_managers.managed_by(departed.key)
    for slot in slots:
        if slot.key not in records and getattr(slot, "_created_by", "") == departed.key:
            reports[slot.key] = str(getattr(slot, "_tab_id", "") or "")
    if not reports:
        return None
    up = session_managers.holder(departed)
    changes: dict[str, tuple[str, str] | None] = {
        key: ((up, tab) if up and up != key else None) for key, tab in reports.items()
    }
    # A session with no record already falls back to its creator.
    return {k: v for k, v in changes.items() if v is not None or k in records}


async def hand_back_on_close(state: "DashboardState", departed: "_ChatSlot") -> "list[str]":
    """Move the sessions *departed* managed to *departed*'s own manager, chain switch on.

    Called once a close has committed. The sessions it managed are the ones handed to
    it and the open ones it created that nobody handed elsewhere. With the switch off
    nothing moves: they keep naming a manager that is gone, so only the person reaches
    them, which is the cost of leaving the switch off. With it on, each goes to the
    manager above, or back to its creator when *departed* had none. Never raises.
    """
    try:
        if not await asyncio.to_thread(manager_chain_enabled):
            return []
        async with _HANDOFF_LOCK:
            records = await asyncio.to_thread(session_managers.load)
            changes = hand_back_changes(list(state._slots.values()), departed, records)
            if changes is None:
                return []
            await asyncio.to_thread(session_managers.write, changes)
    except Exception as exc:
        logger.warning("session_handoff: hand-back from %s failed: %s", departed.key, exc)
        return []
    logger.info("session_handoff: %s closed; %d session(s) handed up", departed.key, len(changes))
    # Imported here: a module-level name would be served by the session_control facade.
    from kiro_crew.tracing import workers as trace_workers

    for key, held in changes.items():
        # Removing an override returns management to the open slot's creator.
        manager = (
            held[0]
            if held is not None
            else str(getattr(state._slots.get(key), "_created_by", "") or "")
        )
        # No turn made this move (a close did), so each is a span of its own.
        trace_workers.manager_changed(
            None, "", trace_workers.OP_HAND_BACK, key, departed.key, manager
        )
    return sorted(changes)
