"""Server-side default patrol for a conductor that dispatched work.

A conductor hands an item to a worker with ``work_ledger_record action=bind``.
Its prompt tells it to arm a ``monitor_start`` loop on itself afterwards, but
nothing enforced that: a conductor that forgot left its workers reporting to a
ledger nobody read. Two pieces close the gap:

* :func:`ensure_patrol` -- called by the bind route after a bind commits, and by
  the ``session_create``, ``session_revive`` and ``session_send`` routes after they
  open a session. When the conductor's slot has no ACTIVE loop, it arms a
  ``watch="work-ledger"`` patrol through the same chokepoint an agent's own ``monitor_start`` uses
  (``autonudge_authz.authorize_and_add_nudge``). A loop the system stopped
  counts as none and is replaced; an active loop is never displaced or
  stacked; a loop a person stopped is kept and the arm is refused with
  ``user-stopped``. A refusal is logged at WARNING and never fails the bind; the shutdown refusal a dispatch racing the gateway's teardown meets is logged at DEBUG instead.
  The loop is tagged ``default_patrol``: the conductor's own later
  ``monitor_start`` replaces it rather than meeting a 409.
* :func:`has_active_patrol` -- read by ``work_ledger_read`` to flag each open
  item ``unpatrolled`` while the conductor holds no active ``work-ledger`` watch,
  so the next turn sees it.

Provenance: the arm is EXTERNAL -- no ``initiator_slot_key``. The bind route
knows which session called it, not which turn: a cron injection, an app-driven
turn or a sub-agent sharing the slot sends the same ``X-Session-Key`` as the
session's own turn, and only the session-directive consumer can tell them apart.
So a crew conductor's slot refuses this arm as it refuses any outside arm; the
refusal is logged and the ``unpatrolled`` flag carries the signal.

A crewmate's (``member``) thread is the one exception, and only for this arm:
when the dispatch route ATTESTS its caller (:func:`attested_caller_slot`: the
transport vouches for the session key and the session's execution record is a
member's) and the slot is that caller's own thread, the authorizer admits this
fixed patrol and nothing else (``autonudge_authz.admits_member_default_patrol``).
A turn sharing the thread can still make the dispatch call, so the arm carries
no agent input: the message, the watch and the bounds are fixed text and numbers
authored here.
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

#: The one interval of every work-ledger patrol: this default patrol, and a loop the
#: conductor arms itself (``monitor_start`` forces it for ``watch="work-ledger"``).
#: No cycle cap: the patrol runs until every item is closed and the conductor's turn
#: is over (the gateway then ends it), or until the conductor or a person stops it. Its one bound is the runaway backstop
#: :func:`patrol_max_runtime_secs`, measured from the ledger's last activity
#: (``tick_bounds._extend_for_open_ledger``, ``rfc-permanent-patrol.md``).
PATROL_INTERVAL_SECS = 300
PATROL_MAX_CYCLES = 0


def patrol_max_runtime_secs() -> int:
    """The patrol's runtime: the operator's ``monitoring.max_runtime_secs`` ceiling.

    Read at arm time and at the member-thread admission check alike, so both agree
    whatever ceiling the operator configured (7 days as shipped).
    """
    from kiro_crew.monitoring.limits import runtime_ceiling_secs

    return runtime_ceiling_secs()


PATROL_WATCH = "work-ledger"

#: The ``caller`` this module arms under, and the only one a member slot admits
#: as an outside arm.
PATROL_CALLER = "conductor-patrol"

PATROL_MESSAGE = (
    "Conductor patrol (armed by the gateway when you dispatched work and had no "
    "active loop). Run work_ledger_read with compact=true, unless this wake names "
    "an item whose status is done. For done items call the accept_eval tool with no "
    "arguments: it reads each done item's bar from your ledger and returns the "
    "worker's report beside each verdict. Settle a pass with "
    "one write, work_ledger_record action=close state=accepted verdict=pass, "
    "except that a check item and the item it checks pass only once the check "
    "file's first line reads verdict: pass; "
    "record any other answer with "
    "work_ledger_record action=verdict. A done whose report says it "
    "finished a step and whose own acceptance is a later step is not a failed "
    "attempt: do not count it in fails or reject it; send it the next step with "
    "session_send with steer: true. "
    "When you close an item, check that the plan still holds, read the whole "
    "board with work_ledger_read, and open the plan's next independent line in "
    "this turn; when the board shows the plan is wrong, rewrite the plan first. "
    "Answer question and blocked "
    "items with session_send with steer: true. When a blocked item with no reason "
    "must wait for another item, hold it instead: record one work_ledger_record "
    "action=decide whose decision starts with '[hold] ' and names the wait, and "
    "send its worker nothing. A held worker raises no stall wake. Do not repeat the "
    "hold, remind the worker or extend its budget. When the wait ends, record a "
    "decide without that prefix and send the next step. An item whose reason is approval "
    "waits on a person, and so does one whose reason is needs_human unless your "
    "own rules let you decide it. Do not answer such an item yourself: load and "
    "call work_ask_record for it, then put the question to the user in your "
    "reply, not with ask_question, which would block this turn. Ignore "
    "progress. This loop has no cycle cap; its one "
    "bound is the runaway backstop: 7 days with no ledger activity. When you close "
    "the last item, send the "
    "user one final report (what landed, what is left, links) in that turn: once "
    "every item is closed and your turn is over, the gateway ends this loop, so "
    "open the next item in that same turn to keep it. If the user says stop "
    "while items are open, send that report, then, in a later step, call "
    "autonudge_stop."
)

#: Every text the gateway has armed a default patrol with. A persisted loop keeps
#: the text it was armed with, so the fire-time check accepts each one; the old
#: text names the evaluator script, which still runs (by shell) for its reader.
SHIPPED_PATROL_MESSAGES: frozenset[str] = frozenset(
    {
        PATROL_MESSAGE,
        "Conductor patrol (armed by the gateway when you dispatched work and had no "
        "active loop). Run work_ledger_read with compact=true, unless this wake names "
        "an item whose status is done. For done items call the accept_eval tool with no "
        "arguments: it reads each done item's bar from your ledger and returns the "
        "worker's report beside each verdict. Settle a pass with "
        "one write, work_ledger_record action=close state=accepted verdict=pass, "
        "except that a check item and the item it checks pass only once the check "
        "file's first line reads verdict: pass; "
        "record any other answer with "
        "work_ledger_record action=verdict. A done whose report says it "
        "finished a step and whose own acceptance is a later step is not a failed "
        "attempt: do not count it in fails or reject it; send it the next step with "
        "session_send with steer: true. "
        "When you close an item, check that the plan still holds, read the whole "
        "board with work_ledger_read, and open the plan's next independent line in "
        "this turn; when the board shows the plan is wrong, rewrite the plan first. "
        "Answer question and blocked "
        "items with session_send with steer: true. An item whose reason is approval "
        "waits on a person, and so does one whose reason is needs_human unless your "
        "own rules let you decide it. Do not answer such an item yourself: load and "
        "call work_ask_record for it, then put the question to the user in your "
        "reply, not with ask_question, which would block this turn. Ignore "
        "progress. This loop has no cycle cap; its one "
        "bound is the runaway backstop: 7 days with no ledger activity. When you close "
        "the last item, send the "
        "user one final report (what landed, what is left, links) in that turn: once "
        "every item is closed and your turn is over, the gateway ends this loop, so "
        "open the next item in that same turn to keep it. If the user says stop "
        "while items are open, send that report, then, in a later step, call "
        "autonudge_stop.",
        "Conductor patrol (armed by the gateway when you dispatched work and had no "
        "active loop). Run work_ledger_read with compact=true, unless this wake names "
        "an item whose status is done. For done items call the accept_eval tool with no "
        "arguments: it reads each done item's bar from your ledger and returns the "
        "worker's report beside each verdict. Settle a pass with "
        "one write, work_ledger_record action=close state=accepted verdict=pass; "
        "record any other answer with "
        "work_ledger_record action=verdict. A done whose report says it "
        "finished a step and whose own acceptance is a later step is not a failed "
        "attempt: do not count it in fails or reject it; send it the next step with "
        "session_send with steer: true. "
        "When you close an item, check that the plan still holds, read the whole "
        "board with work_ledger_read, and open the plan's next independent line in "
        "this turn; when the board shows the plan is wrong, rewrite the plan first. "
        "Answer question and blocked "
        "items with session_send with steer: true. An item whose reason is approval "
        "waits on a person, and so does one whose reason is needs_human unless your "
        "own rules let you decide it. Do not answer such an item yourself: load and "
        "call work_ask_record for it, then put the question to the user in your "
        "reply, not with ask_question, which would block this turn. Ignore "
        "progress. This loop has no cycle cap; its one "
        "bound is the runaway backstop: 7 days with no ledger activity. When you close "
        "the last item, send the "
        "user one final report (what landed, what is left, links) in that turn: once "
        "every item is closed and your turn is over, the gateway ends this loop, so "
        "open the next item in that same turn to keep it. If the user says stop "
        "while items are open, send that report, then, in a later step, call "
        "autonudge_stop.",
        "Conductor patrol (armed by the gateway when you dispatched work and had no "
        "active loop). Run work_ledger_read with compact=true, unless this wake names "
        "an item whose status is done. For done items call the accept_eval tool with no "
        "arguments: it reads each done item's bar from your ledger and returns the "
        "worker's report beside each verdict. Settle a pass with "
        "one write, work_ledger_record action=close state=accepted verdict=pass; "
        "record any other answer with "
        "work_ledger_record action=verdict. A done whose report says it "
        "finished a step and whose own acceptance is a later step is not a failed "
        "attempt: do not count it in fails or reject it; send it the next step with "
        "session_send with steer: true. "
        "Answer question and blocked "
        "items with session_send with steer: true. An item whose reason is approval "
        "waits on a person, and so does one whose reason is needs_human unless your "
        "own rules let you decide it. Do not answer such an item yourself: load and "
        "call work_ask_record for it, then put the question to the user in your "
        "reply, not with ask_question, which would block this turn. Ignore "
        "progress. This loop has no cycle cap; its one "
        "bound is the runaway backstop: 7 days with no ledger activity. When you close "
        "the last item, send the "
        "user one final report (what landed, what is left, links) in that turn: once "
        "every item is closed and your turn is over, the gateway ends this loop, so "
        "open the next item in that same turn to keep it. If the user says stop "
        "while items are open, send that report, then, in a later step, call "
        "autonudge_stop.",
        "Conductor patrol (armed by the gateway when you dispatched work and had no "
        "active loop). Run work_ledger_read with compact=true, unless this wake names "
        "an item whose status is done. For done items call the accept_eval tool with no "
        "arguments: it reads each done item's bar from your ledger and returns the "
        "worker's report beside each verdict. Settle a pass with "
        "one write, work_ledger_record action=close state=accepted verdict=pass; "
        "record any other answer with "
        "work_ledger_record action=verdict. A done whose report says it "
        "finished a step and whose own acceptance is a later step is not a failed "
        "attempt: do not count it in fails or reject it; send it the next step with "
        "session_send with steer: true. "
        "Answer question and blocked "
        "items with session_send with steer: true. An item whose reason is approval "
        "waits on a person, and so does one whose reason is needs_human unless your "
        "own rules let you decide it. Do not answer such an item yourself: load and "
        "call work_ask_record for it, then put the question to the user in your "
        "reply, not with ask_question, which would block this turn. Ignore "
        "progress. This loop has no cycle cap; its one "
        "bound is the 7-day runaway backstop. When you close the last item, send the "
        "user one final report (what landed, what is left, links) in that turn: once "
        "every item is closed and your turn is over, the gateway ends this loop, so "
        "open the next item in that same turn to keep it. If the user says stop "
        "while items are open, send that report, then, in a later step, call "
        "autonudge_stop.",
        "Conductor patrol (armed by the gateway when you dispatched work and had no "
        "active loop). Run work_ledger_read with compact=true, unless this wake names "
        "an item whose status is done. For done items call the accept_eval tool with no "
        "arguments: it reads each done item's bar from your ledger and returns the "
        "worker's report beside each verdict. Settle a pass with "
        "one write, work_ledger_record action=close state=accepted verdict=pass; "
        "record any other answer with "
        "work_ledger_record action=verdict. A done whose report says it "
        "finished a step and whose own acceptance is a later step is not a failed "
        "attempt: do not count it in fails or reject it; send it the next step with "
        "session_send with steer: true. "
        "Answer question and blocked "
        "items with session_send with steer: true. Ignore progress. This loop has no cycle cap; its one "
        "bound is the 7-day runaway backstop. When you close the last item, send the "
        "user one final report (what landed, what is left, links) in that turn: once "
        "every item is closed and your turn is over, the gateway ends this loop, so "
        "open the next item in that same turn to keep it. If the user says stop "
        "while items are open, send that report, then, in a later step, call "
        "autonudge_stop.",
        "Conductor patrol (armed by the gateway when you dispatched work and had no "
        "active loop). Run work_ledger_read with compact=true, unless this wake names "
        "an item whose status is done. For done items call the accept_eval tool with no "
        "arguments: it reads each done item's bar from your ledger and returns the "
        "worker's report beside each verdict. Settle a pass with "
        "one write, work_ledger_record action=close state=accepted verdict=pass; "
        "record any other answer with "
        "work_ledger_record action=verdict. A done whose report says it "
        "finished a step and whose own acceptance is a later step is not a failed "
        "attempt: do not count it in fails or reject it; send it the next step with "
        "session_send with steer: true. "
        "Answer question and blocked "
        "items with session_send with steer: true. Ignore progress. This loop has no cycle cap; its one "
        "bound is the 7-day runaway backstop. When every item is terminal and nothing "
        "is queued, or the user says stop, first send "
        "the user one final report (what landed, what is left, links); then, in a "
        "later step, call autonudge_stop.",
        "Conductor patrol (armed by the gateway when you dispatched work and had no "
        "active loop). Run work_ledger_read with compact=true, unless this wake names "
        "an item whose status is done. For done items call the accept_eval tool with no "
        "arguments: it reads each done item's bar from your ledger and returns the "
        "worker's report beside each verdict. Settle a pass with "
        "one write, work_ledger_record action=close state=accepted verdict=pass; "
        "record any other answer with "
        "work_ledger_record action=verdict. A done whose report says it "
        "finished a step and whose own acceptance is a later step is not a failed "
        "attempt: do not count it in fails or reject it; send it the next step with "
        "session_send. "
        "Answer question and blocked "
        "items with session_send. Ignore progress. This loop has no cycle cap; its one "
        "bound is the 7-day runaway backstop. When every item is terminal and nothing "
        "is queued, or the user says stop, first send "
        "the user one final report (what landed, what is left, links); then, in a "
        "later step, call autonudge_stop.",
        "Conductor patrol (armed by the gateway when you dispatched work and had no "
        "active loop). Run work_ledger_read with compact=true, unless this wake names "
        "an item whose status is done. For done items call the accept_eval tool with no "
        "arguments: it reads each done item's bar from your ledger and returns the "
        "worker's report beside each verdict. Settle a pass with "
        "one write, work_ledger_record action=close state=accepted verdict=pass; "
        "record any other answer with "
        "work_ledger_record action=verdict. A done whose report says it "
        "finished a step and whose own acceptance is a later step is not a failed "
        "attempt: do not count it in fails or reject it; send it the next step with "
        "session_send. "
        "Answer question and blocked "
        "items with session_send. Ignore progress. This loop has no cycle cap; its one "
        "bound is the 7-day runaway backstop. When every item is terminal or the user "
        "says stop, first send "
        "the user one final report (what landed, what is left, links); then, in a "
        "later step, call autonudge_stop.",
        "Conductor patrol (armed by the gateway when you dispatched work and had no "
        "active loop). Run work_ledger_read with compact=true. For each item with status "
        "done, read its bar with a full work_ledger_read, pass the done-only "
        "accept_batch to the accept_eval tool, and record the "
        "answer with work_ledger_record action=verdict. A done whose report says it "
        "finished a step and whose own acceptance is a later step is not a failed "
        "attempt: do not count it in fails or reject it; send it the next step with "
        "session_send. "
        "Answer question and blocked "
        "items with session_send. Ignore progress. This loop has no cycle cap; its one "
        "bound is the 7-day runaway backstop. When every item is terminal or the user "
        "says stop, first send "
        "the user one final report (what landed, what is left, links); then, in a "
        "later step, call autonudge_stop.",
        "Conductor patrol (armed by the gateway when you dispatched work and had no "
        "active loop). Run work_ledger_read with compact=true. For each item with status "
        "done, read its bar with a full work_ledger_read, pass the done-only "
        "accept_batch to the accept_eval tool, and record the "
        "answer with work_ledger_record action=verdict. Answer question and blocked "
        "items with session_send. Ignore progress. This loop has no cycle cap; its one "
        "bound is the 7-day runaway backstop. When every item is terminal or the user "
        "says stop, first send "
        "the user one final report (what landed, what is left, links); then, in a "
        "later step, call autonudge_stop.",
        "Conductor patrol (armed by the gateway when you dispatched work and had no "
        "active loop). Run work_ledger_read with compact=true. For each item with status "
        "done, read its bar with a full work_ledger_read, pass the done-only "
        "accept_batch to the accept_eval tool, and record the "
        "answer with work_ledger_record action=verdict. Answer question and blocked "
        "items with session_send. Ignore progress. Tune this loop with "
        "monitor_update; call autonudge_stop when every item is terminal or the user "
        "says stop.",
        "Conductor patrol (armed by the gateway when you dispatched work and had no "
        "active loop). Run work_ledger_read with compact=true. For each item with status "
        "done, read its bar with a full work_ledger_read, pipe the done-only "
        "accept_batch into the goal-conductor skill's accept_eval.py, and record the "
        "answer with work_ledger_record action=verdict. Answer question and blocked "
        "items with session_send. Ignore progress. Tune this loop with "
        "monitor_update; call autonudge_stop when every item is terminal or the user "
        "says stop.",
    }
)

#: Rides the bind reply whenever no ``work-ledger`` watch is active after the
#: bind -- a refused arm (a crew/member slot), a disabled service, or a slot whose
#: one loop watches something else -- so the conductor is told in the same turn
#: that nobody is patrolling and what to call.
ARM_YOURSELF_NOTE = (
    "No patrol runs on your session. Arm one yourself with monitor_start "
    'watch="work-ledger" before you end this turn, or your workers\' reports go unread.'
)

#: Rides the reply instead when the slot's loop was stopped and is kept
#: (``user-stopped``): no re-arm may displace it, so an arm would only be refused.
KEPT_STOP_NOTE = (
    "No patrol runs on your session: its loop was stopped and is kept. Arm none and "
    "do not wait on this round. If the user wants watching again, ask them to resume "
    "or clear it in the goal popover."
)

#: Rides a dispatch reply when the caller holds no work ledger: a work-ledger
#: watch would have nothing to read, so none is armed and the caller is told
#: what fits instead.
NO_LEDGER_NOTE = (
    "No patrol runs on your session and you hold no work ledger. Before you end "
    "this turn, arm a monitor_start loop that reads the session you opened with "
    "session_read_message, or watches the one PR you wait on."
)

#: Outcomes :func:`ensure_patrol` returns, surfaced on the bind reply as ``patrol``.
ARMED = "armed"
EXISTING = "existing"
REFUSED = "refused"
UNSUPPORTED = "unsupported"


def reply_line(resp: dict[str, Any]) -> str:
    """The patrol outcome a dispatch reply ends with, always present.

    A dispatch route answers ``patrol``, ``patrol_reason`` and, when no
    work-ledger watch is active afterwards, ``patrol_note``. A reply missing
    ``patrol`` reads ``unknown`` with the arm-yourself note, so a dispatch never
    looks patrolled when nothing says it is.
    """
    patrol = str(resp.get("patrol") or "")
    if not patrol:
        return f" patrol=unknown. {ARM_YOURSELF_NOTE}"
    reason = str(resp.get("patrol_reason") or "unspecified")
    note = str(resp.get("patrol_note") or "")
    return f" patrol={patrol} ({reason})" + (f". {note}" if note else "")


def nudge_slot_for(state: Any, conductor_key: str) -> str | None:
    """The autonudge binding key of *conductor_key*, or ``None`` if none exists.

    The ledger key is the dashboard-prefix-stripped spelling, which for a
    dashboard session IS the bare slot key loops bind to; channel keys map
    through ``autonudge.binding_key_for``. Anything else (a ``cron:`` or
    ``subagent:`` key, a slot that is gone) has no loop to arm or read.
    """
    from kiro_crew.autonudge import binding_key_for

    key = (conductor_key or "").strip()
    if not key:
        return None
    channel = binding_key_for(key)
    if channel is not None:
        return channel
    try:
        return key if state.get_slot(key) is not None else None
    except Exception:  # noqa: BLE001 - a slot-table read must not fail the caller
        logger.debug("slot lookup failed for %s", key, exc_info=True)
        return None


def is_fixed_patrol_payload(loop: Any) -> bool:
    """Whether a stored *loop* still carries exactly the fixed default patrol.

    The fire-time guard reads this before a default-patrol grant admits a wake on
    a crewmate's thread: the loop store is agent-writable, so the grant covers the
    fixed text and watch it was given for, not whatever the row holds later. Every
    field a wake's text or subject is built from must be the fixed one.
    """
    monitor = getattr(loop, "monitor", None)
    return (
        getattr(loop, "default_patrol", False) is True
        # Gated, as armed: an ungated row would hand delivery to the structured
        # monitor controller, whose envelope carries text this grant never covered.
        and getattr(loop, "gate", False) is True
        and getattr(loop, "message", None) in SHIPPED_PATROL_MESSAGES
        and not getattr(loop, "banner", "")
        and not getattr(loop, "judge", None)
        and monitor is not None
        and getattr(monitor, "kind", None) == PATROL_WATCH
        and not getattr(monitor, "wake_instructions", "")
    )


async def attested_caller_slot(request: Any, state: Any) -> str:
    """The binding key of the member thread this dispatch request comes from, or "".

    Answers non-blank only when both hold:

    * the transport attests the request's ``X-Session-Key`` (the Unix-socket peer
      check or the signed per-session token, ``member_memory_auth.session_key_is_attested``),
      read through ``member_request_scope`` -- the header alone is never enough;
    * that session's execution record names a member (``selection_kind == "member"``).

    The answer is derived from the attested session alone, not from the ledger the
    route wrote to. ``admits_member_default_patrol`` then compares it with the
    patrol's target slot, so the patrol lands only on the caller's own thread.
    Never raises: any failure is "".
    """
    try:
        from kiro_crew import session_ledger
        from kiro_crew.dashboard.handlers._shared import member_request_scope

        scope = await member_request_scope(request)
        execution = scope.execution
        if not scope.verified or not scope.session or execution is None:
            return ""
        if getattr(execution, "selection_kind", "") != "member":
            return ""
        # Derived from the ATTESTED session alone, never from *conductor_key*, so the
        # authorizer's own-thread check compares two independent values.
        return nudge_slot_for(state, session_ledger.ledger_key(scope.session)) or ""
    except Exception:  # noqa: BLE001 - an unattested caller is simply not admitted
        logger.debug("patrol caller attestation failed", exc_info=True)
        return ""


def _stopped_row_is_replaceable(loop: Any) -> bool:
    from kiro_crew.autonudge_service.model import _stopped_row_is_replaceable as replaceable

    try:
        return bool(replaceable(loop))
    except Exception:  # noqa: BLE001 - an unreadable row is evidence, not replaceable
        return False


def _loop_on(state: Any, conductor_key: str) -> tuple[Any, Any, str | None]:
    from kiro_crew.autonudge import get_instance

    svc = get_instance()
    slot = nudge_slot_for(state, conductor_key)
    if svc is None or slot is None:
        return svc, None, slot
    try:
        return svc, svc.get_by_slot(slot), slot
    except Exception:  # noqa: BLE001 - a store read must not fail the caller
        logger.debug("loop lookup failed for %s", slot, exc_info=True)
        return svc, None, slot


def has_active_patrol(state: Any, conductor_key: str) -> bool:
    """Whether the conductor's slot holds an ACTIVE ``work-ledger`` watch.

    Keyed on the watch, not on any loop: a slot holds one loop, so a conductor
    whose loop watches a pull request has nobody reading its ledger. Unreadable
    reads False.
    """
    svc, loop, _slot = _loop_on(state, conductor_key)
    if svc is None or loop is None or not getattr(loop, "active", False):
        return False
    try:
        return bool(svc._observes_work_ledger(loop))
    except Exception:  # noqa: BLE001 - a store read must not fail the caller
        logger.debug("work-ledger watch check failed for %s", conductor_key, exc_info=True)
        return False


#: Why :func:`ensure_patrol` answered what it did, surfaced as ``patrol_reason``.
REASON_NO_LOOP = "no-loop"
REASON_REPLACED = "replaced-system-stopped"
REASON_ACTIVE_LEDGER = "active-work-ledger"
REASON_ACTIVE_OTHER = "active-other-watch"
REASON_USER_STOPPED = "user-stopped"
REASON_OUTSIDE_ARM = "outside-arm-refused"
REASON_CANNOT_HOST = "session-cannot-host-loop"
REASON_ARM_FAILED = "arm-failed"
REASON_DISABLED = "autonudge-disabled"
REASON_NO_LEDGER = "no-ledger"


def patrol_note(
    state: Any, conductor_key: str, reason: str, *, has_ledger: bool = True
) -> str | None:
    """The note a dispatch reply carries, or ``None`` when the caller is patrolled.

    With a ledger, patrolled means an active work-ledger watch. Without one, any
    active loop is the patrol: it watches the session or PR the caller opened.
    """
    if not has_ledger:
        if reason in (REASON_ACTIVE_LEDGER, REASON_ACTIVE_OTHER):
            return None
        # A kept stop refuses the caller's own arm too, ledger or not.
        return KEPT_STOP_NOTE if reason == REASON_USER_STOPPED else NO_LEDGER_NOTE
    if has_active_patrol(state, conductor_key):
        return None
    return KEPT_STOP_NOTE if reason == REASON_USER_STOPPED else ARM_YOURSELF_NOTE


def _refusal_reason(state: Any, slot: str, status: object) -> str:
    from kiro_crew.autonudge_authz import _EXTERNAL_ARM_REFUSED_MODES

    try:
        current = state.get_slot(slot)
    except Exception:  # noqa: BLE001 - a slot-table read must not fail the caller
        current = None
    if str(getattr(current, "mode", "") or "") in _EXTERNAL_ARM_REFUSED_MODES:
        return REASON_OUTSIDE_ARM
    if status == 403:
        return REASON_CANNOT_HOST
    return REASON_ARM_FAILED


async def ensure_patrol(
    state: Any,
    conductor_key: str,
    *,
    has_ledger: bool = True,
    source: str = "work-ledger-bind",
    attested_caller: str = "",
) -> tuple[str, str]:
    """Leave the conductor's slot with a work-ledger patrol, or say why not.

    Answers ``(outcome, reason)``: *outcome* is one of ``ARMED``, ``EXISTING``,
    ``REFUSED``, ``UNSUPPORTED`` and *reason* one of the ``REASON_*`` tokens.

    A slot holds one loop. An ACTIVE loop is left alone. An inactive loop the
    SYSTEM stopped -- its subject went terminal, a bound ran out, whoever armed
    it -- counts as no loop and is replaced, because a new bind is new work to
    patrol. An inactive loop a PERSON stopped is retained evidence and is
    refused with ``user-stopped``. The split is ``_stopped_row_is_replaceable``,
    the allowlist a directive re-arm uses, so this path cannot revive a stop a
    directive could not.

    A caller with no work ledger (*has_ledger* False, which the caller reads
    through the store's own route seam) gets nothing armed (``no-ledger``): the
    watch would read nothing and fire on its timer for a day. A person's stop on
    its slot still answers ``user-stopped``: its own arm would be refused too.

    *attested_caller* is what :func:`attested_caller_slot` answered for the
    dispatch request, or "". It lets a crewmate's own thread take this patrol;
    any other slot ignores it.

    Never raises: every failure is logged and answered as an outcome, because
    the dispatch that called this has already committed.
    """
    try:
        svc, loop, slot = _loop_on(state, conductor_key)
        if svc is None or slot is None:
            logger.warning(
                "conductor patrol not armed for %s: %s",
                conductor_key,
                "auto-nudge is disabled" if svc is None else "session cannot host a loop",
            )
            return UNSUPPORTED, REASON_DISABLED if svc is None else REASON_CANNOT_HOST
        rearm = False
        if loop is not None:
            if getattr(loop, "active", False):
                try:
                    ledger = bool(svc._observes_work_ledger(loop))
                except Exception:  # noqa: BLE001 - a store read must not fail the caller
                    ledger = False
                return EXISTING, REASON_ACTIVE_LEDGER if ledger else REASON_ACTIVE_OTHER
        if loop is not None:
            # Before the ledger check: a person's stop is kept whether or not the
            # caller holds a ledger, and the caller's own arm is refused over it.
            if not _stopped_row_is_replaceable(loop):
                if has_ledger:
                    logger.warning(
                        "conductor patrol not armed for %s: its loop was stopped by a person",
                        conductor_key,
                    )
                return REFUSED, REASON_USER_STOPPED
            rearm = True
        if not has_ledger:
            return UNSUPPORTED, REASON_NO_LEDGER
        from kiro_crew.autonudge import is_channel_key
        from kiro_crew.autonudge_authz import authorize_and_add_nudge
        from kiro_crew.autonudge_service.model import SERVICE_SHUTTING_DOWN_MESSAGE
        from kiro_crew.monitoring.models import MonitorCreationSurface

        _armed, error, status = await authorize_and_add_nudge(
            svc=svc,
            state=state,
            slot_key=slot,
            message=PATROL_MESSAGE,
            idle_secs=PATROL_INTERVAL_SECS,
            max_cycles=PATROL_MAX_CYCLES,
            max_runtime_secs=patrol_max_runtime_secs(),
            watch=PATROL_WATCH,
            gate=True,
            # The audit tag: which dispatch route armed this patrol.
            source=source,
            caller=PATROL_CALLER,
            # Create-only: a loop that appeared since the read above wins, and
            # nothing is ever stacked beside it. Stopped-row displacement only for
            # the system-stopped row above.
            replace_existing=False,
            replace_stopped=rearm,
            # The tag that lets the conductor's own ``monitor_start`` replace this
            # loop instead of meeting a 409 (``NudgeLoop.default_patrol``).
            default_patrol=True,
            # Admits this arm on the caller's OWN member thread only; "" (any
            # caller the route could not attest) admits nothing extra.
            attested_caller_slot_key=attested_caller,
            creation_surface=(
                MonitorCreationSurface.CHANNEL
                if is_channel_key(slot)
                else MonitorCreationSurface.DASHBOARD
            ),
        )
    except Exception:  # noqa: BLE001 - the bind already committed
        logger.warning("conductor patrol arm failed for %s", conductor_key, exc_info=True)
        return REFUSED, REASON_ARM_FAILED
    if error is not None:
        if (
            status == 503
            and error == SERVICE_SHUTTING_DOWN_MESSAGE
            and getattr(svc, "accepting_mutations", True) is False
        ):
            # The gateway is shutting down: ``add`` returned its canonical admission
            # refusal after closure. Other 503s (audit or credential outages) remain
            # warnings even when they race the same closed-admission window.
            logger.debug(
                "conductor patrol not armed for %s: auto-nudge is shutting down", conductor_key
            )
            return REFUSED, _refusal_reason(state, slot, status)
        logger.warning(
            "conductor patrol arm refused for %s: %s [status %s]", conductor_key, error, status
        )
        return REFUSED, _refusal_reason(state, slot, status)
    logger.info("conductor patrol armed on %s", slot)
    return ARMED, REASON_REPLACED if rearm else REASON_NO_LOOP


async def patrol_after_dispatch(
    request: Any,
    state: Any,
    caller_session_key: str,
    result: dict[str, Any],
    *,
    source: str,
    reopened: bool = False,
) -> dict[str, Any]:
    """A committed session-control dispatch's *result*, with its caller left patrolled.

    Adds the ``patrol`` fields :func:`reply_line` reads. *source* names the calling
    route in the audit. *reopened* is a dispatch that opened a closed session again.
    Closing a conductor ends its loop and closes its workers, so one that reopens a
    worker is patrolled again; a caller with no work ledger only opens a chat, so it
    gets *result* as it is. Never raises, as :func:`ensure_patrol` does not.
    """
    from kiro_crew import session_ledger
    from kiro_crew.dashboard.handlers.work_ledger import holds_ledger

    caller = session_ledger.ledger_key(caller_session_key)
    ledger = await holds_ledger(caller)
    if reopened and not ledger:
        return result
    # Attested only while the caller holds a ledger: without one nothing is armed.
    attested = await attested_caller_slot(request, state) if ledger else ""
    patrol, reason = await ensure_patrol(
        state,
        caller,
        has_ledger=ledger,
        source=source,
        attested_caller=attested,
    )
    result = {**result, "patrol": patrol, "patrol_reason": reason}
    note = patrol_note(state, caller, reason, has_ledger=ledger)
    if note:
        result["patrol_note"] = note
    return result
