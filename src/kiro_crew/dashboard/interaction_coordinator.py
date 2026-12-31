"""Approval and question lifecycles behind the DashboardState facade."""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Callable
from typing import Any

from kiro_crew.approval_reading.gateway import keep_reading, watched
from kiro_crew.constants import DENY_CAUSE_APPROVAL_TIMEOUT
from kiro_crew.cron_service.claims import RUN_CLAIM
from kiro_crew.dashboard.crew_api_question_index import (
    card_ended,
    card_opened,
    owner_read_covers,
)
from kiro_crew.shared_crew.collab import DecisionKind, DecisionState
from kiro_crew.shared_crew.collaborators import (
    broadcast_to_collaborators,
    deliver_to_collaborators,
)
from kiro_crew.shared_crew.contracts import Principal
from kiro_crew.shared_crew.decisions import (
    MAX_RETAINED_DECISIONS,
    decisions_for,
    open_and_broadcast,
    question_decision_id,
    running_turn_initiator,
    settle_after_wait,
    state_approval_decision_id,
    system_initiator,
)

_Redactor = Callable[[str], tuple[str, object]]

#: Outcome of a wait that ended without an answer. The client derives every
#: decided outcome from ``approved`` alone, so this is the one decision that
#: rides in the ``approval_resolved`` payload: without it an expired card
#: renders as a rejection.
_EXPIRED_DECISION = "expired"
#: The audit outcome of a wait whose id a later same-id request took over.
_SUPERSEDED_DECISION = "superseded"
#: Question endings in which nobody answered; their shared decision is closed.
_UNANSWERED_REASONS = frozenset({"expired", "withdrawn", "no_client"})


def _redact(text: object, redact_url: _Redactor, redact_secret: _Redactor) -> str:
    value, _ = redact_url(str(text or ""))
    value, _ = redact_secret(value)
    return value


def _instance_of(state: Any, approval_id: str) -> str:
    """The ``instance`` of the coordinator record currently held under *approval_id*."""
    record = state._pending_approvals.get(approval_id)
    instance = record.get("instance") if isinstance(record, dict) else ""
    return instance if isinstance(instance, str) else ""


def native_resolution_target(mid: str | None) -> dict[str, str]:
    """The fields naming a chat runner's resolved request on ``approval_resolved``.

    ``origin`` tells a client the frame is the runner's own, so it never
    settles a coordinator row under a colliding id; ``mid`` (the permission
    row's delivery identity, when it has one) names the row. Every producer of
    a native resolution frame spells it through here.
    """
    return {"origin": "native", **({"mid": mid} if mid else {})}


def _push_slots(state: Any) -> None:
    """Recompute the slot lane flags; a failed push never breaks the approval."""
    try:
        state.push_slots_update()
    except Exception:
        state._log.debug("push_slots_update failed after approval status change", exc_info=True)


def _bounded_purpose(text: str) -> str:
    """Cap a redacted approval purpose to the display bound native purposes use."""
    # Circular import: chat_utils imports state, which imports this module.
    from kiro_crew.dashboard.chat_utils import _MAX_TOOL_PURPOSE, _redact_tool_field

    return _redact_tool_field(text, limit=_MAX_TOOL_PURPOSE)


def _bool_outcome(future: asyncio.Future[bool]) -> str | None:
    """The decision a settled boolean approval future carries, else ``None``."""
    if future.cancelled() or not future.done() or future.exception() is not None:
        return None
    return "approved" if future.result() else "rejected"


#: How many ended coordinator requests keep their target for a late click:
#: as many as the shared decision registry keeps decisions, so a late click
#: on a request whose decision is still on record always finds its target.
_SETTLED_TARGETS_CAP = MAX_RETAINED_DECISIONS
#: The longest approval id a settled target is kept under. A longer id is
#: not remembered, so a late click on it answers as an unknown request.
_MAX_SETTLED_ID_CHARS = 256


def _remember_settled_target(state: Any, approval_id: str, record: dict) -> None:
    """Keep the slot and instance of the request that last ended under *approval_id*.

    The shared decision under a coordinator id is keyed by the id alone, and a
    later request reusing the id replaces it. A late click on an ended request
    may adopt the settled decision only when that decision is this request's.
    """
    if len(approval_id) > _MAX_SETTLED_ID_CHARS:
        return
    targets: dict[str, tuple[str, str]] = state.__dict__.setdefault(
        "_settled_coordinator_targets", {}
    )
    targets.pop(approval_id, None)
    targets[approval_id] = (str(record.get("slot") or ""), str(record.get("instance") or ""))
    while len(targets) > _SETTLED_TARGETS_CAP:
        targets.pop(next(iter(targets)))


def settled_coordinator_target(state: Any, approval_id: str) -> tuple[str, str] | None:
    """The ``(slot, instance)`` of the request that last ended under *approval_id*."""
    targets = state.__dict__.get("_settled_coordinator_targets") or {}
    return targets.get(approval_id)


#: Where :meth:`ApprovalCoordinator.resolve_state_override` puts an allow's scope,
#: and who answered (``"person"``, or ``"yolo"`` when turning YOLO on did).
_OVERRIDE_SCOPE = "deny_override_scope"
_OVERRIDE_BY = "deny_override_by"


def is_override_record(record: object) -> bool:
    """Whether the coordinator *record* is a deny-rule override card."""
    from kiro_crew.dashboard.deny_override import DENY_OVERRIDE_META_KEY

    return isinstance(record, dict) and bool(record.get(DENY_OVERRIDE_META_KEY))


def _slot_decision(approved: bool, rejected_once: bool) -> str:
    """The decision string a slot's approval future carries."""
    if approved:
        return "approved"
    return "rejected_once" if rejected_once else "rejected"


class _ScriptsChanged(Exception):
    """A yes arrived for a card whose script files differ from what it read."""

    def __init__(self, files: list[dict[str, str]]) -> None:
        super().__init__(files)
        self.files = files


class ApprovalCoordinator:
    """Own registration, waiting, auditing, and resolution of approvals."""

    @staticmethod
    async def request(*args: Any, **kwargs: Any) -> bool:
        """:meth:`_request_once`, asked again for as long as a yes finds a script
        file changed since the card read it: that press runs nothing."""
        changed: list[dict[str, str]] = []
        while True:
            try:
                return await ApprovalCoordinator._request_once(*args, changed=changed, **kwargs)
            except _ScriptsChanged as stale:
                changed = stale.files

    @staticmethod
    async def _request_once(
        state: Any,
        approval_id: str,
        source: str,
        tool: str,
        *,
        tool_input: str,
        tool_purpose: str,
        slot: str,
        is_background: bool,
        redact_url: _Redactor,
        redact_secret: _Redactor,
        run_task_id: str = "",
        task_index: int | None = None,
        on_host_decision: Callable[[str], object] | None = None,
        person_only: bool = False,
        yolo_answers: bool = False,
        aws_first_use: str = "",
        soft_confirm: str = "",
        soft_confirm_why: str = "",
        session_allow: str = "",
        safety_flagged: str = "",
        deny_override: dict[str, str] | None = None,
        requester: str = "",
        shell_command: str = "",
        shell_cwd: str = "",
        shell_run_cwd: str = "",
        changed: list[dict[str, str]],
    ) -> bool:
        """Wait for a person's answer; an expired or cancelled wait answers ``False``.

        A caller that records who decided passes *on_host_decision*: it is told
        ``DENY_CAUSE_APPROVAL_TIMEOUT`` before an expiry's ``False``, and a
        cancellation is raised to it, because nobody refused. *person_only* marks
        a request a trust grant's sweep must leave open (``person_ask``), and
        *yolo_answers* one of those that turning YOLO on answers, as a live YOLO would have
        drawn no card for it (``approval_posture.mode_answers_card``).
        *aws_first_use* is a first-use AWS card's mark (``person_ask.aws_card_mark``);
        *soft_confirm* and *soft_confirm_why* name a soft-confirm card's catalog row
        and its reason (``person_ask.soft_card_mark``); *session_allow* says a yes covers
        its kind for the chat's session (``session_approvals``). *safety_flagged* says that
        Kiro Agent flagged the call (``person_ask.flagged_mark``). *deny_override* makes the
        card a deny-rule override card: its display fields (``deny_override_*``,
        already redacted) go on the record, only :meth:`resolve_state_override`
        can allow it, and on an allow the answer's scope (``"once"`` /
        ``"session"``) is written back to it under ``"scope"``. Its ``"key"``, the exact
        refusal key, is kept with the future in memory only (``deny_override.hold_exact_key``),
        never on the record. *requester* names what asked
        (a cron job's id, agent and name); it is user-authored, so it is folded to
        one line, redacted and bounded like the purpose.
        """
        reading_id, watch = "", None
        if shell_command:
            why = (
                "deny_override"
                if deny_override is not None
                else "soft_confirm" if soft_confirm else "unknown"
            )
            reading_id = keep_reading(
                shell_command, cwd=shell_cwd, why=why, run_cwd=shell_run_cwd, changed=changed
            )
            watch = watched(reading_id)
        loop = asyncio.get_running_loop()
        future: asyncio.Future[bool] = loop.create_future()
        state._approval_futures[approval_id] = future
        record: dict[str, Any] = {
            "id": approval_id,
            # The request id is the caller's and can recur; this names THIS
            # request, so a card rendered from an earlier record with the same
            # id cannot resolve its replacement.
            "instance": uuid.uuid4().hex,
            "source": source,
            "tool": _redact(tool, redact_url, redact_secret),
            "tool_input": _redact(tool_input, redact_url, redact_secret),
            # Retained and broadcast, so bounded here like the native path's
            # purpose: a caller's multi-megabyte purpose never reaches the record.
            "tool_purpose": _bounded_purpose(_redact(tool_purpose, redact_url, redact_secret)),
            "slot": slot,
            "ts": time.time(),
        }
        if requester:
            one_line = " ".join("".join(c if c.isprintable() else " " for c in requester).split())
            record["requester"] = _bounded_purpose(_redact(one_line, redact_url, redact_secret))
        # The job whose run asks, so the Schedule page can say that it waits.
        if source == "cron" and (run := RUN_CLAIM.get()) is not None:
            record["job_id"] = run[0]
        if person_only:
            record["person_only"] = True
            if yolo_answers:
                record["yolo_answers"] = True
        if reading_id:
            record["reading_id"] = reading_id
        if aws_first_use:
            record["aws_first_use"] = aws_first_use
        if soft_confirm:
            record["soft_confirm"] = soft_confirm
            record["soft_confirm_why"] = soft_confirm_why
        if session_allow:
            record["session_allow"] = session_allow
        if safety_flagged:
            record["safety_flagged"] = safety_flagged
        if deny_override is not None:
            from kiro_crew.dashboard.deny_override import hold_exact_key

            # Redacted here like the record's other display fields.
            record.update(
                {
                    k: _redact(v, redact_url, redact_secret)
                    for k, v in deny_override.items()
                    if k.startswith("deny_override_")
                }
            )
            # The exact refusal key stays with the future, off the record.
            hold_exact_key(future, deny_override.get("key", ""))
        if run_task_id and isinstance(task_index, int) and not isinstance(task_index, bool):
            # A task gate names its run and task as fields, so a project page
            # finds its own run's gate in the global listing without reading
            # anything out of the id, which stays opaque.
            record["run_task_id"] = run_task_id
            record["task_index"] = task_index
        state._pending_approvals[approval_id] = record
        state.broadcast_ws("approval", state._pending_approvals[approval_id])
        decision_id = state_approval_decision_id(approval_id)
        open_and_broadcast(
            state, decision_id, DecisionKind.APPROVAL, slot or "state", system_initiator(source)
        )
        # A code-channel conductor's worker: its channel's work board shows this
        # wait too, and clears it when answered (one dict lookup otherwise).
        from kiro_crew.slack.code_channels.board import note_session_turn

        note_session_turn(slot)
        future.add_done_callback(lambda _done: note_session_turn(slot))
        # The record names its owning slot, and the slot projection reads the
        # live records through ``pending_coordinator_approvals``: this push is
        # what moves the parent slot into the Needs Approval lane. Without it
        # the lane, the command palette and Crew Companion's session watch all
        # keep reading the slot as idle until some unrelated push happens.
        _push_slots(state)
        from kiro_crew.dashboard import deferred_approvals, session_approvals
        from kiro_crew.dashboard.approval_posture import was_mode_answered
        from kiro_crew.late_approvals import card_secs, note_answered_by_mode, note_yes_holds

        timeout = card_secs(
            state._BACKGROUND_APPROVAL_TIMEOUT_SECS if is_background else state._APPROVAL_TIMEOUT
        )
        try:
            approved = await asyncio.wait_for(future, timeout=timeout)
            if approved and watch is not None and (files := await watch.changed()):
                state._audit_approval(slot or "state", approval_id, False, "asked_again")
                raise _ScriptsChanged(files)
            session_approvals.pass_session_yes(state, approval_id, future)
            if was_mode_answered(state, approval_id):
                note_answered_by_mode()
            holds = deferred_approvals.holds_of(future)
            if approved and watch is not None and watch.marks:
                # A yes kept for a later call holds only while the scripts read the same.
                read, was = watch, holds

                def on_record() -> bool:
                    return read.unchanged() and (was is None or was.on_record())

                holds = deferred_approvals.YesHolds(
                    on_record=on_record, now=was.now if was else lambda: True
                )
            if holds is not None:
                note_yes_holds(holds)
            if deny_override is not None:
                deny_override["scope"] = str(record.get(_OVERRIDE_SCOPE, "")) if approved else ""
                deny_override["by"] = str(record.get(_OVERRIDE_BY, "")) if approved else ""
            return approved
        except asyncio.TimeoutError:
            # A tool permission request waiting on this prompt hears that nobody
            # answered, rather than reading the ``False`` as a person's no.
            from kiro_crew.llm_helpers import note_approval_expired

            note_approval_expired()
            if on_host_decision is not None:
                on_host_decision(DENY_CAUSE_APPROVAL_TIMEOUT)
            return False
        except asyncio.CancelledError:
            if on_host_decision is not None:
                raise
            return False
        finally:
            # The id is the caller's and can recur while this wait is open; a
            # later request then owns the record and the future under it. Only
            # this request's own are retired and removed, judged by the future
            # this wait created: the replacement's card, buttons and resolver
            # stay live, and its own exit takes the slot out of the lane.
            if state._approval_futures.get(approval_id) is future:
                # A future that never carried a decision means the wait expired
                # or was cancelled: retire the approval BEFORE popping it, or
                # the rendered card keeps live buttons that answer 404 forever
                # because no ``approval_resolved`` frame is ever emitted. A
                # resolved future (done with a result) is retired by
                # resolve()/resolve_state(); retiring again here would double
                # the broadcast on the healthy path.
                if future.cancelled() or not future.done():
                    ApprovalCoordinator._retire_unresolved(state, approval_id, slot)
                if future.done() and not future.cancelled():
                    future.exception()  # read, so a failed wait is never reported as unread
                _remember_settled_target(state, approval_id, record)
                state._pending_approvals.pop(approval_id, None)
                state._approval_futures.pop(approval_id, None)
                settle_after_wait(state, decision_id, _bool_outcome(future), DecisionState.EXPIRED)
                # Every exit -- decided, expired, cancelled -- leaves the record
                # gone, so one push here takes the slot back out of the lane.
                _push_slots(state)
            elif future.cancelled() or not future.done():
                # Superseded by a same-id request: its frame, record and slot
                # lane now belong to the replacement and are left alone, but
                # this wait still ended undecided and the audit trail says so,
                # under its own outcome so the replacement's rows stay distinct.
                state._audit_approval(slot or "state", approval_id, False, _SUPERSEDED_DECISION)

    @staticmethod
    def _retire_unresolved(state: Any, approval_id: str, slot_key: str) -> None:
        """Retire an approval whose wait ends without a decision.

        The card is client-injected from the WS ``approval`` frame, and the
        ``approval_resolved`` broadcast retires it. The supplied slot key stays
        the routing identity even when the slot is absent from ``state._slots``.
        Slot permission rows belong to the chat-runner registry, whose
        per-connection ids can collide with coordinator ids, so this registry
        never touches them.
        """
        decision = _EXPIRED_DECISION
        session_key = slot_key if slot_key else "state"
        try:
            state._audit_and_broadcast_approval(
                session_key,
                approval_id,
                False,
                decision,
                origin="coordinator",
                instance=_instance_of(state, approval_id),
            )
        except Exception:
            state._log.warning(
                "audit/broadcast failed for expired approval %s", approval_id, exc_info=True
            )

    @staticmethod
    def audit(
        state: Any,
        session_key: str,
        approval_id: str,
        approved: bool,
        decision: str,
        *,
        audit_provider: Callable[[], Any],
    ) -> None:
        """Record one approval outcome in the SEL, without telling any client."""
        try:
            audit_provider().log_tool_invocation(
                session_key=session_key,
                tool_name="approval_decision",
                outcome=decision or ("approved" if approved else "rejected"),
                request_id=approval_id,
                source="dashboard",
            )
        except Exception:
            state._log.warning("SEL audit failed for approval resolution", exc_info=True)

    @staticmethod
    def audit_and_broadcast(
        state: Any,
        session_key: str,
        approval_id: str,
        approved: bool,
        decision: str,
        *,
        audit_provider: Callable[[], Any],
        origin: str = "",
        instance: str = "",
        mid: str = "",
    ) -> None:
        ApprovalCoordinator.audit(
            state, session_key, approval_id, approved, decision, audit_provider=audit_provider
        )
        try:
            payload: dict = {"id": approval_id, "approved": approved}
            if session_key and session_key != "state":
                payload["slot"] = session_key
            # Names WHICH request was resolved, so a client settles the rows
            # raised for that request and no other. A coordinator resolution
            # carries the record's instance (the id recurs); a chat runner's
            # carries the mid of its permission row. ``origin`` says which
            # registry, so a frame from one never settles the other's row
            # under a colliding id. The caller names it: a coordinator record
            # with no instance is still a coordinator resolution.
            if origin == "coordinator":
                payload["origin"] = "coordinator"
                if instance:
                    payload["instance"] = instance
            elif origin == "native":
                payload.update(native_resolution_target(mid))
            # A decided approval's payload stays as it is: approved/rejected
            # is derivable from ``approved``, and the client renders it so.
            if decision == _EXPIRED_DECISION:
                payload["decision"] = decision
            state.broadcast_ws("approval_resolved", payload)
        except Exception:
            state._log.warning("WS broadcast failed for approval resolution", exc_info=True)

    @staticmethod
    def resolve_state(state: Any, approval_id: str, approved: bool) -> bool:
        if approved and is_override_record(state._pending_approvals.get(approval_id)):
            # Only ``resolve_state_override`` allows a deny-rule override card (the
            # owner's override click, or turning YOLO on where YOLO would pass it): a
            # plain approve, a sweep, a Slack button or a pinned card settles nothing.
            return False
        future = state._approval_futures.get(approval_id)
        if future and not future.done():
            future.set_result(approved)
            state._audit_and_broadcast_approval(
                "state",
                approval_id,
                approved,
                origin="coordinator",
                instance=_instance_of(state, approval_id),
            )
            return True
        return False

    @staticmethod
    def resolve_state_override(
        state: Any, approval_id: str, action: str, *, by: str = "person"
    ) -> bool:
        """Allow the deny-rule override card *approval_id* with *action*.

        *action* is one of ``deny_override.DENY_OVERRIDE_ACTIONS``; its scope, and
        *by* (``"person"``, ``"yolo"`` for the sweep when YOLO is turned on, or
        ``"session"`` for a yes to its kinds on another card), are
        written on the record for the waiting request. False for any other card,
        any other action, or a request already settled. The caller has checked the
        owner's own click, or that a live YOLO would have drawn no card.
        """
        from kiro_crew.dashboard.deny_override import override_decision

        record = state._pending_approvals.get(approval_id)
        outcome, scope = override_decision(action)
        future = state._approval_futures.get(approval_id)
        if outcome != "approved" or not is_override_record(record) or not future:
            return False
        if future.done():
            return False
        record[_OVERRIDE_SCOPE] = scope
        record[_OVERRIDE_BY] = by
        future.set_result(True)
        state._audit_and_broadcast_approval(
            str(record.get("slot") or "state"),
            approval_id,
            True,
            action,
            origin="coordinator",
            instance=_instance_of(state, approval_id),
        )
        return True

    @staticmethod
    def resolve(
        state: Any,
        approval_id: str,
        approved: bool,
        *,
        rejected_once: bool,
        permission_marker: Callable[[list[dict], str, str], bool],
    ) -> bool:
        if state.resolve_state_approval(approval_id, approved):
            if rejected_once:
                state._log.warning(
                    "approval %s resolved at state level; decision %r downgraded to rejected",
                    approval_id,
                    _slot_decision(approved, rejected_once),
                )
            return True
        for slot in state._slots.values():
            if ApprovalCoordinator.resolve_on_slot(
                state,
                slot,
                approval_id,
                approved,
                rejected_once=rejected_once,
                permission_marker=permission_marker,
            ):
                return True
        return False

    @staticmethod
    def resolve_on_slot(
        state: Any,
        slot: Any,
        approval_id: str,
        approved: bool,
        *,
        rejected_once: bool,
        permission_marker: Callable[[list[dict], str, str], bool],
        expected_future: asyncio.Future[str] | None = None,
        by_session: bool = False,
    ) -> bool:
        """Resolve *approval_id* on *slot*'s own future only; never a state-level one.

        *by_session*: the owner's yes to the same question on another card answers this one
        (``session_approvals.answered_with``), a security-rule override card by its Allow
        once: the call is judged again, and the kept yes passes the rule.

        With *expected_future*, resolve only while the slot still holds THAT
        future under the id: request ids recur within one slot, so a caller that
        judged one request across an await must not settle a newer same-id one.
        """
        future = slot._approval_futures.get(approval_id)
        if not future or future.done():
            return False
        if expected_future is not None and future is not expected_future:
            return False
        decision = answer = _slot_decision(approved, rejected_once)
        if approved:
            from kiro_crew.dashboard.deny_override import (
                DENY_OVERRIDE_ONCE,
                is_deny_override_card,
            )

            if is_deny_override_card(slot.messages, approval_id):
                answer = DENY_OVERRIDE_ONCE
            if answer == DENY_OVERRIDE_ONCE and not by_session:
                # Only the owner's own override click on the slot route answers
                # a security-rule override card; a plain approve from any other
                # route would be recorded as approved and then refused, so it
                # settles nothing and the card stays open.
                return False
        # Read before the result lands: the row's mid is reported only while
        # its request is pending.
        mid = slot.approval_instance(approval_id) or ""
        future.set_result(answer)
        if permission_marker(slot.messages, approval_id, decision):
            # The periodic flush skips clean slots; the resolved marker
            # must become durable before its future disappears.
            slot._dirty = True
        state._audit_and_broadcast_approval(
            slot.key, approval_id, approved, decision, origin="native", mid=mid
        )
        state.push_slots_update()
        return True


def _question_initiator(state: Any, slot_key: str) -> Principal:
    """Who started the turn that asked (``running_turn_initiator``)."""
    return running_turn_initiator(getattr(state, "_slots", {}).get(slot_key))


#: Retained outcomes cover one ask per live dashboard slot; terminal entries yield first.
_AGENT_ASK_RETENTION_LIMIT = 500

#: The coordinator's own clock, so a test can freeze it without patching ``time``.
_monotonic = time.monotonic

#: An app embed is sent no ``question_card`` frame; it polls instead, at its slowest
#: every ``EMBED_QUESTION_POLL_IDLE_MS`` (10 s, ``app-sdk/EmbedQuestionCard.tsx``).
#: A poll this recent counts as a receiver; the margin covers one missed poll.
_EMBED_POLL_LIVE_SECS = 20.0


def note_embed_poll(slot: Any) -> None:
    """Record that *slot*'s cards were just read through its poll route (``slot_question.py``)."""
    slot._embed_question_polled_at = _monotonic()


def _embed_is_polling(state: Any, slot_key: str) -> bool:
    polled = getattr(state._slots.get(slot_key), "_embed_question_polled_at", None)
    return polled is not None and _monotonic() - polled <= _EMBED_POLL_LIVE_SECS


def _card_payload(fields: dict[str, Any], brief: dict[str, str]) -> dict[str, Any]:
    """A blocking card's ``question_card`` payload: *fields*, its ``brief`` when it has
    one, then ``ts``. A card with no brief is the payload it always was."""
    payload = dict(fields)
    if brief:
        payload["brief"] = brief
    payload["ts"] = time.time()
    return payload


def _tell_channel_thread(slot_key: str, card_id: str, session_key: str = "") -> None:
    """Tell the Slack thread whose turn raised question *card_id* about it
    (``channel_host.card_notice``). By kind alone: a question's text is the
    asker's, and a browser step's card puts its target and paths in it."""
    from kiro_crew.channel_host import card_notice

    card_notice.note_card(slot_key, card_id, card_notice.QUESTION, session_key=session_key)


class QuestionCoordinator:
    """Own stateless cards and legacy blocking question futures."""

    _RECENT_RESOLUTION_LIMIT = 200
    _RECENT_RESOLUTION_TTL_SECS = 600

    @staticmethod
    def _record_resolution(state: Any, ask_id: str, reason: str) -> None:
        recent = getattr(state, "_recent_question_resolutions", None)
        if recent is None:
            recent = {}
            state._recent_question_resolutions = recent
        recent.pop(ask_id, None)
        recent[ask_id] = (reason, time.monotonic())
        QuestionCoordinator.recent_resolutions(state)

    @staticmethod
    def recent_resolutions(state: Any) -> dict[str, str]:
        """Return recent blocking ask endings after pruning by age and count."""
        recent = getattr(state, "_recent_question_resolutions", None)
        if not recent:
            return {}
        cutoff = time.monotonic() - QuestionCoordinator._RECENT_RESOLUTION_TTL_SECS
        for ask_id, (_, retired_at) in list(recent.items()):
            if retired_at < cutoff:
                recent.pop(ask_id, None)
        while len(recent) > QuestionCoordinator._RECENT_RESOLUTION_LIMIT:
            recent.pop(next(iter(recent)))
        return {ask_id: reason for ask_id, (reason, _) in recent.items()}

    @staticmethod
    def redact_questions(
        questions: list[dict],
        *,
        redact_url: _Redactor,
        redact_secret: _Redactor,
    ) -> list[dict]:
        from kiro_crew.validation_parts.ask_question_card import (
            _ASK_MAX_CONSEQUENCE_LEN,
            _ASK_MAX_REASON_LEN,
            brief_text_cut,
        )

        safe_questions: list[dict] = []
        seen_questions: set[str] = set()
        for question in questions:
            safe_question = dict(question)
            for field in ("question", "header"):
                safe_question[field] = _redact(safe_question.get(field), redact_url, redact_secret)
            if "recommended_reason" in safe_question:
                safe_question["recommended_reason"] = _redact(
                    safe_question["recommended_reason"], redact_url, redact_secret
                )
            if "recommended_reason" in safe_question:
                # The brief fields are cut after redaction (``validate_ask_user_question``
                # leaves them whole within a bound).
                safe_question["recommended_reason"] = brief_text_cut(
                    str(safe_question["recommended_reason"] or ""), _ASK_MAX_REASON_LEN
                )
            normalized = " ".join(str(safe_question.get("question") or "").split()).casefold()
            if normalized in seen_questions:
                raise ValueError(
                    "questions collapse to identical text after redaction; "
                    "rephrase so each question is distinguishable"
                )
            seen_questions.add(normalized)

            safe_options: list[dict] = []
            seen_labels: set[str] = set()
            for option in safe_question.get("options") or []:
                safe_option = dict(option)
                for field in ("label", "description", "consequence"):
                    if field in safe_option or field != "consequence":
                        safe_option[field] = _redact(
                            safe_option.get(field), redact_url, redact_secret
                        )
                if "consequence" in safe_option:
                    safe_option["consequence"] = brief_text_cut(
                        str(safe_option["consequence"] or ""), _ASK_MAX_CONSEQUENCE_LEN
                    )
                normalized_label = " ".join(str(safe_option.get("label") or "").split()).casefold()
                if normalized_label in seen_labels:
                    raise ValueError(
                        "option labels collapse to identical text after redaction; "
                        "rephrase so every option is distinguishable"
                    )
                seen_labels.add(normalized_label)
                safe_options.append(safe_option)
            safe_question["options"] = safe_options
            if "recommended" in safe_question:
                # Redacted as its label is, so it still names that option; one it no
                # longer names is dropped with its reason.
                recommended = _redact(safe_question["recommended"], redact_url, redact_secret)
                if recommended in {str(o.get("label") or "") for o in safe_options}:
                    safe_question["recommended"] = recommended
                else:
                    safe_question.pop("recommended", None)
                    safe_question.pop("recommended_reason", None)
            safe_questions.append(safe_question)
        return safe_questions

    @staticmethod
    def redact_brief(
        brief: dict[str, str] | None,
        *,
        redact_url: _Redactor,
        redact_secret: _Redactor,
    ) -> dict[str, str]:
        """The card's brief (``background``, ``why_you``) redacted like its questions."""
        from kiro_crew.validation_parts.ask_question_card import (
            _ASK_MAX_BACKGROUND_LEN,
            _ASK_MAX_WHY_YOU_LEN,
            brief_text_cut,
        )

        caps = {"background": _ASK_MAX_BACKGROUND_LEN, "why_you": _ASK_MAX_WHY_YOU_LEN}
        # Redacted whole, then cut: a cut first could split a credential so its
        # pattern does not match.
        safe = {
            field: brief_text_cut(_redact(brief.get(field), redact_url, redact_secret), cap)
            for field, cap in caps.items()
            if brief and brief.get(field)
        }
        return {field: value for field, value in safe.items() if value}

    @staticmethod
    async def post_card(
        state: Any, slot_key: str, questions: list[dict], *, native: bool = False
    ) -> int:
        """Post one non-blocking card and record it on the slot.

        ``native`` marks kiro-cli's own ``AskUserQuestion`` card, raised while
        its turn is still running and waiting on the answer. The client routes
        that card's answer as a steer into the live turn, where the MCP
        ``ask_question`` card (posted after the turn ended) starts a next turn
        even while sub-agents keep the slot busy. Both are otherwise the same
        server-owned card: one ``card_id``, one record, one retirement. The
        flag rides the frame AND the record so a reload rehydrates the routing
        with the card.
        """
        safe_questions = state._redact_questions(questions)
        card_id = f"card-{uuid.uuid4().hex[:16]}"
        # Register before an await so a user row racing a backpressured socket
        # can retire the card instead of leaving needs_input stuck afterward.
        state.mark_question_pending(
            slot_key,
            blocking=False,
            card_id=card_id,
            questions=safe_questions,
            native=native,
        )
        if native:
            # The running turn's own question: a Slack thread that started it is told.
            _tell_channel_thread(slot_key, card_id)
        payload = {
            "slot": slot_key,
            "card_id": card_id,
            "questions": safe_questions,
            "native": native,
            "ts": time.time(),
        }
        return int(await deliver_to_collaborators(state, "question_card", payload))

    @staticmethod
    def mark_pending(
        state: Any,
        slot_key: str,
        *,
        blocking: bool,
        card_id: str,
        questions: list[dict] | None,
        native: bool = False,
    ) -> None:
        slot = state._slots.get(slot_key)
        if slot is None or not card_id:
            return
        if not blocking:
            # The UI renders one stateless card per slot, so a replacement must
            # retire the old stateless record while preserving blocking asks.
            for existing_id, record in list(slot._question_pending.items()):
                if not record.get("blocking"):
                    slot._question_pending.pop(existing_id, None)
        entry: dict = {"ts": time.time(), "blocking": blocking}
        if questions is not None:
            entry["questions"] = questions
        if native:
            entry["native"] = True
        slot._question_pending[card_id] = entry
        state._push_slots()

    @staticmethod
    def clear_pending(
        state: Any,
        slot_key: str,
        *,
        blocking: bool | None,
        card_id: str | None,
        reason: str | None = None,
    ) -> bool:
        slot = state._slots.get(slot_key)
        if slot is None or not slot._question_pending:
            return False
        retired = [
            (current_id, bool(record.get("blocking")))
            for current_id, record in slot._question_pending.items()
            if (card_id is None or current_id == card_id)
            and (blocking is None or bool(record.get("blocking")) == blocking)
        ]
        if not retired:
            return False
        for current_id, _ in retired:
            slot._question_pending.pop(current_id, None)
        state._broadcast_question_retired(slot_key, retired, reason=reason)
        state._push_slots()
        return True

    @staticmethod
    def broadcast_retired(
        state: Any,
        slot_key: str,
        cards: list[tuple[str, bool]],
        *,
        reason: str | None = None,
    ) -> None:
        for card_id, blocking in cards:
            if not card_id:
                continue
            payload = (
                {"ask_id": card_id, "slot": slot_key, "reason": reason or "withdrawn"}
                if blocking
                else {"card_id": card_id, "slot": slot_key}
            )
            try:
                broadcast_to_collaborators(state, "question_card_resolved", payload)
            except Exception:
                state._log.warning("WS broadcast failed for card retirement", exc_info=True)

    @staticmethod
    def push_slots(state: Any) -> None:
        try:
            state.push_slots_update()
        except Exception:
            state._log.debug("push_slots_update failed after question status change", exc_info=True)

    @staticmethod
    async def request(
        state: Any,
        ask_id: str,
        slot_key: str,
        questions: list[dict],
        timeout: int | None,
        brief: dict[str, str] | None = None,
    ) -> dict[str, str] | None:
        loop = asyncio.get_running_loop()
        future: asyncio.Future[dict[str, str] | None] = loop.create_future()
        safe_questions = state._redact_questions(questions)
        payload = _card_payload(
            {"ask_id": ask_id, "slot": slot_key, "questions": safe_questions},
            state._redact_brief(brief) if brief else {},
        )
        state._pending_questions[ask_id] = payload
        state._question_futures[ask_id] = future
        state.mark_question_pending(slot_key, blocking=True, card_id=ask_id)
        broadcast_to_collaborators(state, "question_card", payload)
        decision_id = question_decision_id(ask_id)
        open_and_broadcast(
            state,
            decision_id,
            DecisionKind.QUESTION,
            slot_key,
            _question_initiator(state, slot_key),
        )

        window = timeout if timeout is not None else state._QUESTION_TIMEOUT_DEFAULT
        window = max(1, min(int(window), state._QUESTION_TIMEOUT_MAX))
        card_opened(state, payload, time.time() + window, future)
        terminal_reason = "withdrawn"
        try:
            answers = await asyncio.wait_for(future, timeout=window)
            terminal_reason = QuestionCoordinator.recent_resolutions(state).get(ask_id) or (
                "answered" if answers is not None else "dismissed"
            )
            return answers
        except asyncio.TimeoutError:
            terminal_reason = "expired"
            QuestionCoordinator._record_resolution(state, ask_id, terminal_reason)
            return None
        except asyncio.CancelledError:
            QuestionCoordinator._record_resolution(state, ask_id, terminal_reason)
            return None
        finally:
            state._pending_questions.pop(ask_id, None)
            state._question_futures.pop(ask_id, None)
            # Ended already unless nobody settled it: its window ran out or its caller left.
            card_ended(
                state, ask_id, "expired" if terminal_reason == "expired" else "tool_cancelled"
            )
            settle_after_wait(
                state,
                decision_id,
                terminal_reason if terminal_reason in ("answered", "dismissed") else None,
                (
                    DecisionState.EXPIRED
                    if terminal_reason == "expired"
                    else DecisionState.WITHDRAWN
                ),
            )
            state.clear_question_pending(
                slot_key,
                blocking=True,
                card_id=ask_id,
                reason=terminal_reason,
            )
            try:
                broadcast_to_collaborators(
                    state,
                    "question_card_resolved",
                    {"ask_id": ask_id, "reason": terminal_reason},
                )
            except Exception:
                state._log.warning("WS broadcast failed for question resolution", exc_info=True)

    @staticmethod
    def resolve(
        state: Any,
        ask_id: str,
        answers: dict[str, str] | None,
        *,
        reason: str | None = None,
        responder: Principal | None = None,
        response_id: str = "",
    ) -> bool:
        """Settle one blocking question.

        With a ``responder`` (a person answering through the dashboard) the
        settle goes through the shared decision registry, so of two collaborators
        answering at once exactly one settles it; the loser reads the settled
        decision from the registry.
        """
        future = state._question_futures.get(ask_id)
        if future is None or future.done():
            return False
        terminal_reason = reason or ("answered" if answers is not None else "dismissed")
        if responder is not None:
            registry = decisions_for(state)
            decision_id = question_decision_id(ask_id)
            if registry.get(decision_id) is None:
                payload = state._pending_questions.get(ask_id) or {}
                slot_key = str(payload.get("slot") or "")
                registry.open(
                    decision_id,
                    DecisionKind.QUESTION,
                    slot_key,
                    _question_initiator(state, slot_key),
                )
            resolution = registry.resolve(
                decision_id,
                response_id=response_id,
                responder=responder,
                outcome=terminal_reason,
                apply=lambda: not future.done(),
            )
            if not resolution.applied:
                return False
            if resolution.decision is not None:
                from kiro_crew.shared_crew.decisions import broadcast_decision

                broadcast_decision(state, resolution.decision)
        ask = getattr(state, "_agent_asks", {}).get(ask_id)
        if ask is not None:
            # Why the wait ended, for the tool result. The answer map alone
            # cannot say it: None is a Dismiss, a composer reply, an expiry and
            # a slot reset all at once, and the agent acts differently on each.
            ask["reason"] = terminal_reason
        QuestionCoordinator._record_resolution(state, ask_id, terminal_reason)
        future.set_result(answers)
        card_ended(state, ask_id, terminal_reason)
        if responder is None:
            # No verified responder: an expiry or withdrawal closes the decision,
            # any other ending resolves it with an Unknown responder.
            settle_after_wait(
                state,
                question_decision_id(ask_id),
                None if terminal_reason in _UNANSWERED_REASONS else terminal_reason,
                (
                    DecisionState.EXPIRED
                    if terminal_reason == "expired"
                    else DecisionState.WITHDRAWN
                ),
            )
        if ask is not None:
            # Synchronously, not as a done-callback: a callback runs a loop tick
            # later, and in that window the card is still on screen and still
            # counted as needs_input for a wait that has already ended.
            QuestionCoordinator._retire_agent_card(state, ask_id, reason=terminal_reason)
        return True

    @staticmethod
    def cancel_for_slot(state: Any, slot_key: str) -> int:
        pending_ids = [
            ask_id
            for ask_id, payload in state._pending_questions.items()
            if payload.get("slot") == slot_key
        ]
        cancelled = 0
        for ask_id in pending_ids:
            if QuestionCoordinator.resolve(state, ask_id, None, reason="withdrawn"):
                cancelled += 1
        return cancelled

    # ── Agent asks: the blocking MCP ``ask_question`` ────────────────────────
    #
    # The tool call itself blocks, so the answers return as its TOOL RESULT and
    # never as a message the user appears to have typed. That is the whole point
    # of this path: question text is agent-authored, and echoing it back inside a
    # user-role turn would hand that text the user's authority.
    #
    # It is split into open + bounded waits rather than one held request so the
    # MCP subprocess can ping the session keepalive between slices. A single
    # request held for the whole ask is exactly what the legacy
    # ``request``'s ``_QUESTION_TIMEOUT_MAX`` exists to cap: the ACP tool-stall
    # watchdog kills a tool call that stays silent for ``_TOOL_STALL_TIMEOUT``
    # (720s).

    @staticmethod
    def _reserve_agent_ask_slot(state: Any) -> bool:
        now = _monotonic()
        while len(state._agent_asks) >= _AGENT_ASK_RETENTION_LIMIT:
            # Only an outcome past its staleness grace yields; a fresh one may still be collected.
            terminal_id = next(
                (
                    current_id
                    for current_id, ask in state._agent_asks.items()
                    if ask["future"].done()
                    and ask.get("watcher") is not None
                    and now - ask["last_poll"] > state._AGENT_ASK_STALE_SECS
                ),
                None,
            )
            if terminal_id is None:
                return False
            terminal = state._agent_asks.pop(terminal_id)
            watcher = terminal.get("watcher")
            if watcher is not None and not watcher.done():
                watcher.cancel()
        return True

    @staticmethod
    async def open_agent_ask(
        state: Any,
        ask_id: str,
        slot_key: str,
        session_key: str,
        questions: list[dict],
        brief: dict[str, str] | None = None,
    ) -> int | None:
        """Show a blocking card for *session_key*'s own slot; return clients reached.

        The window is the fixed ``state._AGENT_ASK_WINDOW_DEFAULT``; no caller sets it.
        Zero clients means nobody can answer. The ask is then torn down at once so
        the caller can fall back instead of blocking on a card no one sees, unless it
        was already settled during the send, whose outcome is kept for collection, or
        an app embed is polling the slot's cards or the machine owner read the whole
        list of waiting questions lately (``owner_read_covers``, never for a card that
        approves a browser step), each counted as one client.
        An ask withdrawn while the send was still awaiting its sockets also yields 0.
        ``None``
        means only live asks occupy the retention cap, so this ask was not registered.
        """
        safe_questions = state._redact_questions(questions)
        safe_brief = state._redact_brief(brief) if brief else {}
        if not QuestionCoordinator._reserve_agent_ask_slot(state):
            return None
        loop = asyncio.get_running_loop()
        future: asyncio.Future[dict[str, str] | None] = loop.create_future()
        payload = _card_payload(
            {"ask_id": ask_id, "slot": slot_key, "questions": safe_questions}, safe_brief
        )
        now = _monotonic()
        state._agent_asks[ask_id] = {
            "session_key": session_key,
            "slot": slot_key,
            "questions": safe_questions,
            "future": future,
            "reason": None,
            "deadline": now + state._AGENT_ASK_WINDOW_DEFAULT,
            "last_poll": now,
        }
        state._pending_questions[ask_id] = payload
        state._question_futures[ask_id] = future
        state.mark_question_pending(slot_key, blocking=True, card_id=ask_id)
        open_and_broadcast(
            state,
            question_decision_id(ask_id),
            DecisionKind.QUESTION,
            slot_key,
            _question_initiator(state, slot_key),
        )
        clients = int(await deliver_to_collaborators(state, "question_card", payload))
        retained = state._agent_asks.get(ask_id)
        if retained is None or retained["future"] is not future:
            # The tool gave up while this send was awaiting a slow socket, and its
            # withdrawal already retired the card: nothing is left to watch.
            return 0
        unseen = clients == 0 and not future.done() and not _embed_is_polling(state, slot_key)
        if unseen:
            unseen = not await owner_read_covers(state, slot_key, safe_questions)
            if state._agent_asks.get(ask_id) is not retained:
                # Withdrawn while the owner's chat list was read.
                return 0
        if unseen and not future.done():
            QuestionCoordinator.resolve(state, ask_id, None, reason="no_client")
            state._agent_asks.pop(ask_id, None)
            return 0
        # A card reloaded from /pending can be settled while this send is still
        # awaiting the sockets in its snapshot. That outcome was already accepted, so
        # keep it for the tool to collect even when the send itself reached nobody.
        clients = max(clients, 1)
        card_opened(state, payload, time.time() + retained["deadline"] - _monotonic())
        if not future.done():
            # Shown and still waiting: a Slack thread that started the turn is told.
            _tell_channel_thread(slot_key, ask_id, session_key)
        if future.done():
            # Settled during the awaits above, when there was no question to end yet.
            card_ended(state, ask_id, retained["reason"])
        retained["watcher"] = asyncio.create_task(
            QuestionCoordinator._watch_agent_ask(state, ask_id, state._AGENT_ASK_STALE_SECS)
        )
        return clients

    @staticmethod
    def _retire_agent_card(state: Any, ask_id: str, *, reason: str) -> None:
        """Take the card off every screen the moment its wait ends, however it ended."""
        payload = state._pending_questions.pop(ask_id, None)
        state._question_futures.pop(ask_id, None)
        slot_key = (payload or {}).get("slot") or (state._agent_asks.get(ask_id) or {}).get("slot")
        if slot_key:
            state.clear_question_pending(
                slot_key,
                blocking=True,
                card_id=ask_id,
                reason=reason,
            )
        try:
            broadcast_to_collaborators(
                state,
                "question_card_resolved",
                {"ask_id": ask_id, "reason": reason},
            )
        except Exception:
            state._log.warning("WS broadcast failed for question resolution", exc_info=True)

    @staticmethod
    async def wait_agent_ask(
        state: Any, ask_id: str, session_key: str, slice_secs: float
    ) -> dict[str, Any] | None:
        """Wait up to *slice_secs* for the ask; ``None`` if *session_key* does not own it.

        Returns ``{"status": "pending"}`` while the user is still deciding, else the
        final outcome. The outcome stays readable until the watcher drops it, so a
        wait whose response was lost can be retried.
        """
        ask = state._agent_asks.get(ask_id)
        if ask is None or ask["session_key"] != session_key:
            return None
        future = ask["future"]
        now = _monotonic()
        ask["last_poll"] = now
        if not future.done() and now >= ask["deadline"]:
            QuestionCoordinator.resolve(state, ask_id, None, reason="expired")
        if not future.done():
            remaining = max(0.0, ask["deadline"] - now)
            try:
                await asyncio.wait_for(asyncio.shield(future), timeout=min(slice_secs, remaining))
            except asyncio.TimeoutError:
                if _monotonic() < ask["deadline"]:
                    return {"status": "pending"}
                QuestionCoordinator.resolve(state, ask_id, None, reason="expired")
        answers = future.result()
        return {
            "status": ask.get("reason") or ("answered" if answers is not None else "dismissed"),
            "questions": [
                {"question": q.get("question", ""), "header": q.get("header", "")}
                for q in ask["questions"]
            ],
            "answers": answers or {},
        }

    @staticmethod
    def withdraw_agent_ask(state: Any, ask_id: str, session_key: str) -> bool:
        """The tool call was cancelled: pull the card and forget the ask.

        A card two tool calls wait on (``ask["waiters"]``, set where a second call
        joins it) stays, open or answered, for the other one: only the last call
        to leave pulls it and forgets its answer.
        """
        ask = state._agent_asks.get(ask_id)
        if ask is None or ask["session_key"] != session_key:
            return False
        waiters = ask.get("waiters", 1)
        if waiters > 1:
            ask["waiters"] = waiters - 1
            return True
        if not ask["future"].done():
            # The index tells a withdrawn tool call from a stopped turn; the card does not.
            card_ended(state, ask_id, "tool_cancelled")
        QuestionCoordinator.resolve(state, ask_id, None, reason="withdrawn")
        state._agent_asks.pop(ask_id, None)
        return True

    @staticmethod
    async def _watch_agent_ask(state: Any, ask_id: str, stale_after: float) -> None:
        """Expire the ask at its deadline, or once its tool call stops polling.

        Without the staleness half a crashed MCP subprocess would leave its card
        on screen for the whole window, collecting an answer nothing will read.
        A resolved ask nobody collects is dropped after the same grace.
        """
        tick = max(1.0, min(15.0, stale_after / 4))
        while True:
            ask = state._agent_asks.get(ask_id)
            if ask is None:
                return
            now = _monotonic()
            if ask["future"].done():
                if now - ask["last_poll"] > stale_after:
                    state._agent_asks.pop(ask_id, None)
                    return
            elif now - ask["last_poll"] > stale_after or now >= ask["deadline"]:
                QuestionCoordinator.resolve(state, ask_id, None, reason="expired")
            await asyncio.sleep(tick)
