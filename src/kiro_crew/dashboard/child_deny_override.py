"""A spawned sub-agent's deny-rule refusal under Normal or Trust: the override card.

A ``spawn_run`` / ``spawn_sub_agents`` child follows the mode of the chat its spawn
tree started from (``deny_override.spawned_child_deny_pass``). Under a live YOLO an
unlocked deny rule is passed with no card, and so is one of a kind the owner already
said yes to in the chat (``session_approvals``). Otherwise the chat shows the
override card it shows for its own calls (Allow once, Allow for this session,
Reject) as a coordinator approval: the same rule checks, the same card fields, and
the same owner-only click (``live_turn._refuse_override_answer``). That click, or
turning YOLO on when a live YOLO would have drawn no card (:func:`yolo_would_pass`),
allows it (``ApprovalCoordinator.resolve_state_override``): a plain approve, a trust
sweep, a Slack button or a pinned card settles nothing. An allow is judged
again by the gate and the transport floor with that rule and the chat's session
overrides waived, and writes its audit row as the person's or YOLO's
(``tool_permission._deny_rule_pass``).

"Allow for this session" adds the key to the chat's ``_deny_waivers``, and under Trust
what the yes covers to its session approvals (the rule's kind, and each cloud service
the command runs a dangerous operation of), the sets the chat's own override card
writes, only after the second judgement allowed the call, or named another rule whose
own card is then drawn (``Ask.deny_commit``). Later calls in that chat and its sub-agents
carry the key from the gate's first judgement on (:func:`spawned_child_session_waivers`),
so they meet no card and go on through the run's own ladder, as the chat's own
calls do, until the chat ends or the gateway restarts.
"""

from __future__ import annotations

import asyncio
import importlib
import logging
import uuid
from collections.abc import Callable
from typing import Any

from kiro_crew import person_ask
from kiro_crew.agent_sdk.tool_input import stated_reason
from kiro_crew.dashboard import answering_mode, session_approvals
from kiro_crew.dashboard.deny_override import (
    DENY_OVERRIDE_KEY_SHOWN_AS,
    DENY_OVERRIDE_META_KEY,
    DenyOverrideOffer,
    deny_override_enabled,
    live_dashboard_state,
    others_may_steer,
    override_card_stop,
    slot_takes_chat_mode,
    unlocked_deny_key,
)
from kiro_crew.security import deny_scope, soft_confirm
from kiro_crew.security.deny_waiver import deny_key_description
from kiro_crew.trust_patterns import extract_bash_command

logger = logging.getLogger(__name__)

#: The card field that carries the rule's scope stop into the coordinator record
#: (``deny_override_*`` fields are copied there), read when YOLO is turned on.
DENY_OVERRIDE_STOP_KEY = "deny_override_stop"


def auto_rests_on_chat_yolo(root_session_key: str, *, state: Any = None) -> bool:
    """Whether a stored ``"auto"`` under chat *root_session_key* can rest on its own YOLO only.

    True while that chat holds a live per-chat YOLO, no gateway grant is on, and
    the chat holds no Trust of its own (``_trust``, a scoped trust): then the
    ``"auto"`` reaches only a run whose spawn tree started from a turn that follows
    the chat's mode (:func:`spawned_child_chat_yolo`). A root slot that cannot be
    read while that YOLO is live answers True, so the origin check still applies.
    Any error: True. A memory read.
    """
    try:
        if not root_session_key.startswith("dashboard:"):
            return False
        from kiro_crew.dashboard import chat_yolo

        if not chat_yolo.live(root_session_key):
            return False
        from kiro_crew.safety_override import safety_override

        if safety_override().has_grant():
            return False
        from kiro_crew.dashboard.chat_utils_slots import dashboard_slot_key

        state = live_dashboard_state(state)
        get_slot = getattr(state, "get_slot", None)
        slot = get_slot(dashboard_slot_key(root_session_key)) if callable(get_slot) else None
        if slot is None:
            return True
        from kiro_crew.dashboard.slot_projection import live_trust_scope

        return not (getattr(slot, "_trust", False) is True or live_trust_scope(slot))
    except Exception:
        logger.debug("Could not read what a stored auto rests on", exc_info=True)
        return True


def spawn_not_reached_by_chat_yolo(root_session_key: str, *, follows: bool) -> bool:
    """Whether a spawn must not start unasked on chat *root_session_key*'s "auto".

    True when that "auto" rests on the chat's own YOLO alone
    (:func:`auto_rests_on_chat_yolo`) and the spawn came from a turn that does not
    follow the chat's mode (*follows*: never a channel's, a teammate's or a cron's): that
    spawn asks, as the run's own calls would.
    """
    return not follows and auto_rests_on_chat_yolo(root_session_key)


def spawned_child_chat_yolo(root_session_key: str | None, info: Any, *, state: Any = None) -> bool:
    """Whether the own YOLO of the chat a spawned run's tree started from reaches it now.

    Asked per request, so a YOLO turned on after the run started reaches its next
    call and one turned off stops it. A chat answers for the run
    (``answering_mode.run_takes_mode``: never for one a cron's, a teammate's or a channel's turn
    started) and that chat's YOLO reaches its slot (``effective_mode.chat_yolo_reaches``).
    An unknown root, or any error: False.
    """
    try:
        if root_session_key is None or not answering_mode.run_takes_mode(info, root_session_key):
            return False
        _, slot = answering_mode.owners_chat(root_session_key, state)
        if slot is None:
            return False
        from kiro_crew.dashboard.effective_mode import chat_yolo_reaches

        return chat_yolo_reaches(slot, any_turn=True)
    except Exception:
        logger.debug("Could not read the root chat's own YOLO", exc_info=True)
        return False


def offered_key(tier: str, reason: str) -> str | None:
    """The unlocked deny rule's key a card may offer, else ``None``. Blocking."""
    key = unlocked_deny_key(tier, reason)
    if key is None or not deny_override_enabled():
        return None
    return key


async def _kinds_covered(slot: Any, ask: Any, key: str) -> tuple[str, ...]:
    """What one yes under Trust to the refused *key* covers for *slot*'s session.

    The rule's kind and, because the one card asks for all, each cloud service *ask* runs
    a dangerous operation of and each held Bot limit on it (``Ask.deny_limits``). ``()``
    for a rule held for a person.
    """
    kind = session_approvals.deny_kind(key)
    if not kind:
        return ()
    services = await soft_confirm.held_services(ask.event, session_approvals.cloud_services(slot))
    return (kind, *session_approvals.held_kinds(services, ask.deny_limits))


async def spawned_child_override(
    root_session_key: str,
    ask: Any,
    tier: str,
    reason: str,
    *,
    watch: Any = None,
    state: Any = None,
) -> frozenset[str]:
    """The deny-rule key the owner allows for a spawned child's refused *ask*, or none.

    The chat's session overrides were waived from the first judgement on
    (:func:`spawned_child_session_waivers`), so the refused key is a new one: the
    chat shows the override card and waits, inside the run's approval *watch*
    (``ApprovalWatch``: the wait flag and the crew-log pair). The owner's allow,
    or turning YOLO on (:func:`yolo_would_pass`), answers the call;
    ``ask.deny_commit``, run by ``tool_permission._deny_rule_pass`` once the second
    judgement allowed the call, reads the chat again and only then keeps a
    session scope.
    """
    state, slot = answering_mode.owners_chat(root_session_key, state)
    if slot is None:
        return frozenset()
    key = await asyncio.to_thread(offered_key, tier, reason)
    if key is None:
        return frozenset()
    stop = await asyncio.to_thread(deny_scope.rule_stop, key)
    mode = answering_mode.of_session(state, root_session_key).mode
    kinds = await _kinds_covered(slot, ask, key) if mode == "trust" else ()
    scope, by = await _ask_owner(state, slot, ask, key, reason, watch, stop, mode=mode, kinds=kinds)
    if by == answering_mode.SESSION:
        # A yes to the same kinds on another card, which kept them.
        ask.deny_kinds |= frozenset(kinds)
    if scope == "session" and _covers_one_call(ask.event, key, mode):
        scope = "once"
    if scope not in ("once", "session") or not await asyncio.to_thread(deny_override_enabled):
        # Rejected, expired, or the switch went off while the card showed.
        return frozenset()
    if by == "yolo" and await asyncio.to_thread(deny_scope.applies_under_yolo, key):
        # Turning YOLO on answered it, but the rule is now at the YOLO stop.
        return frozenset()

    def _commit() -> bool:
        # The chat ended or other work reached it since: the allow grants nothing.
        if answering_mode.owners_chat(root_session_key, state)[1] is not slot:
            return False
        if scope == "session":
            slot._deny_waivers.add(key)
            session_approvals.remember(slot, kinds)
        return True

    # An earlier card of the same command may have been answered already.
    if by == "person":
        ask.deny_waived_by_person = True
    else:
        ask.deny_answered_by.add(by)
    if scope == "session":
        ask.deny_kinds |= frozenset(kinds)
        ask.deny_waiver_scope = scope
    ask.deny_commit = _commit
    return frozenset({key})


async def spawned_child_session_waivers(
    root_session_key: str | None, info: Any, ask: Any, *, state: Any = None
) -> frozenset[str]:
    """The keys the chat a spawned run follows allows for this session, for *ask*.

    The same conditions as the run's deny pass: a chat answers for the run
    (``answering_mode.of_run``), the call is one an override may reach, and its client
    carries waivers to the transport floor. Empty otherwise.
    """
    from kiro_crew.dashboard.deny_override import call_may_override, client_accepts_deny_waivers

    if not call_may_override(ask.event):
        return frozenset()
    if not client_accepts_deny_waivers(getattr(ask.wire, "client", None)):
        return frozenset()
    answer = answering_mode.of_run(state, info, root_session_key)
    waivers = frozenset(getattr(answer.chat, "_deny_waivers", ()) or ())
    if answer.mode:
        waivers = frozenset(k for k in waivers if not deny_scope.held_for_a_person(k))
    if not waivers or not await asyncio.to_thread(deny_override_enabled):
        return frozenset()
    return waivers


def yolo_would_pass(
    state: Any,
    record: Any,
    stop_of: Callable[..., str] | None = None,
    *,
    enabled: bool | None = None,
) -> bool:
    """Whether a live YOLO would have drawn no card for the coordinator override *record*.

    The card's chat is one a person created and drives from the dashboard, no
    other work reached it, a live YOLO reaches it, and the scope stop of the rule
    that drew the card is below YOLO: as saved now (*stop_of*, ``deny_scope.rule_stops_now``
    read off the loop by the caller; ``deny_override.override_card_stop``), else as
    recorded on the card (:data:`DENY_OVERRIDE_STOP_KEY`,
    YOLO when the record has none). These are the conditions of the spawned child's
    YOLO pass (``deny_override.spawned_child_deny_pass``). Blocking: it reads config,
    unless *enabled* carries ``deny_override_enabled()`` as the caller read it off the loop.
    """
    record = record or {}
    get_slot = getattr(state, "get_slot", None)
    key = str(record.get("slot") or "")
    slot = get_slot(key) if callable(get_slot) and key else None
    if slot is None or not slot_takes_chat_mode(slot) or others_may_steer(slot):
        return False
    if not (state.is_yolo_active() and state.yolo_reaches(slot)):
        return False
    # The rule's stop as saved now when the caller read it (*stop_of*), else the
    # one recorded when the card was drawn. The answer's own re-check
    # (:func:`spawned_child_override`) reads the saved stop again off the loop.
    if stop_of is not None:
        stop = override_card_stop(
            stop_of,
            state._approval_futures.get(str(record.get("id") or "")),
            str(record.get(DENY_OVERRIDE_META_KEY) or ""),
            shown=bool(record.get(DENY_OVERRIDE_KEY_SHOWN_AS)),
        )
    else:
        stop = str(record.get(DENY_OVERRIDE_STOP_KEY) or deny_scope.STOP_YOLO)
    if deny_scope.applies_in(stop, deny_scope.STOP_YOLO):
        return False
    return deny_override_enabled() if enabled is None else enabled


def sweep_yolo_override_cards(
    state: Any,
    audit: Any,
    *,
    session: str = "",
    stop_of: Callable[..., str] | None = None,
    enabled: bool | None = None,
) -> None:
    """Allow once every waiting sub-agent override card a live YOLO would not have drawn.

    Run when YOLO is turned on: for the whole gateway (*session* empty), or for
    one chat's own YOLO, where only the cards of the chat whose session is
    *session* are answered. *audit* is called with each card id answered. *stop_of*
    is each rule's stop as saved now and *enabled* the override switch, both read off the
    loop by a caller on it (:func:`yolo_would_pass`). The run judges each call again
    (``resolve_state_override``).
    """
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key
    from kiro_crew.dashboard.deny_override import DENY_OVERRIDE_ONCE
    from kiro_crew.dashboard.interaction_coordinator import (
        ApprovalCoordinator,
        is_override_record,
    )

    for aid in list(state._approval_futures):
        fut = state._approval_futures.get(aid)
        record = state._pending_approvals.get(aid) or {}
        if fut is None or fut.done() or not is_override_record(record):
            continue
        if session:
            get_slot = getattr(state, "get_slot", None)
            slot = get_slot(str(record.get("slot") or "")) if callable(get_slot) else None
            if slot is None or effective_session_key(slot) != session:
                continue
        if yolo_would_pass(
            state, record, stop_of, enabled=enabled
        ) and ApprovalCoordinator.resolve_state_override(state, aid, DENY_OVERRIDE_ONCE, by="yolo"):
            audit(aid)


def _covers_one_call(event: Any, key: str, mode: str) -> bool:
    """Whether a yes to *event*'s override card is never kept: with the chat on a *mode*, to
    a rule held for a person; on any chat, to a call Kiro Agent flagged, as on the chat's own
    card (``override_card._flagged_card_meta``)."""
    held = bool(mode) and deny_scope.held_for_a_person(key)
    return held or bool(person_ask.flagged(event))


async def _ask_owner(
    state: Any,
    slot: Any,
    ask: Any,
    key: str,
    reason: str,
    watch: Any,
    stop: str,
    *,
    mode: str = "",
    kinds: tuple[str, ...] = (),
) -> tuple[str, str]:
    """Show the override card in *slot*; ``(scope, answered by)``, or ``("", "")``.

    With the chat on a *mode* a yes to a rule held for a person covers this one call, and
    under Trust a yes to any other covers *kinds* for the session, each named as on the
    chat's own card (``chat_turn.override_card._note_session_scope``).
    """
    # Through the chat runner, the one importer of its owners (it serves their
    # names at run time); imported here for the cycle.
    _deny_override_card_meta = importlib.import_module(
        "kiro_crew.dashboard.chat_runner"
    )._deny_override_card_meta

    event = ask.shown
    card: dict[str, str] = {}
    _deny_override_card_meta(
        card,
        DenyOverrideOffer(key=key, reason=reason or "blocked", detail=deny_key_description(key)),
        await soft_confirm.card_mark(
            event, session_approvals.cloud_services(slot) if mode else frozenset()
        ),
    )
    # Every display field is redacted where the coordinator records the card.
    command = extract_bash_command(getattr(event, "tool_input", "") or "") or ""
    if command:
        card["deny_override_command"] = command
    if _covers_one_call(event, key, mode):
        card[session_approvals.ONCE_ONLY_META_KEY] = "1"
    elif kinds:
        card[session_approvals.SESSION_ONLY_META_KEY] = session_approvals.card_value(kinds)
    # The rule's scope stop, read by :func:`yolo_would_pass`.
    card[DENY_OVERRIDE_STOP_KEY] = stop
    # The exact refusal key: the coordinator keeps it with the card's future in memory
    # only, never on the record (``deny_override.hold_exact_key``).
    card["key"] = key
    # A request id is counted per connection, so it recurs across runs.
    approval_id = f"{ask.request_id}-{uuid.uuid4().hex[:12]}"
    token = watch.opened(ask) if watch is not None else None

    def _answered_elsewhere() -> None:
        from kiro_crew.dashboard.deny_override import DENY_OVERRIDE_ONCE
        from kiro_crew.dashboard.interaction_coordinator import ApprovalCoordinator

        ApprovalCoordinator.resolve_state_override(
            state, approval_id, DENY_OVERRIDE_ONCE, by=answering_mode.SESSION
        )

    decision, by, cause = "rejected", "host", ""
    expired: list[str] = []
    try:
        with session_approvals.answered_with(slot, kinds, _answered_elsewhere):
            approved = await state.request_approval(
                approval_id,
                "subagent",
                getattr(event, "title", "") or "",
                tool_input=getattr(event, "tool_input", "") or "",
                tool_purpose=stated_reason(event),
                slot=slot.key,
                # Told an expiry's cause; a stop's cancellation reaches the run.
                on_host_decision=expired.append,
                deny_override=card,
                **person_ask.flagged_mark(ask.event),
            )
        answered_by = card.get("by", "") if approved else ""
        if approved and answered_by in ("yolo", answering_mode.SESSION):
            decision = "approved"
        elif approved or not expired:
            decision, by = ("approved" if approved else "rejected"), ""
            ask.deny_card_rejected = not approved
        else:
            cause = expired[0]
        return (card.get("scope", ""), answered_by) if approved else ("", "")
    finally:
        if watch is not None:
            watch.closed(token, decision, by, cause)
