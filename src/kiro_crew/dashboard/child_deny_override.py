"""A spawned sub-agent's deny-rule refusal under Normal or Trust: the override card.

A ``spawn_run`` / ``spawn_sub_agents`` child follows the mode of the chat its spawn
tree started from (``deny_override.spawned_child_deny_pass``). Under a live YOLO an
unlocked deny rule is passed with no card. Under Normal or Trust the chat shows the
override card it shows for its own calls (Allow once, Allow for this session,
Reject) as a coordinator approval: the same rule checks, the same card fields, and
the same owner-only click (``live_turn._refuse_override_answer``). That click, or
turning YOLO on when a live YOLO would have drawn no card (:func:`yolo_would_pass`),
allows it (``ApprovalCoordinator.resolve_state_override``): a plain approve, a trust
sweep, a Slack button or a pinned card settles nothing. An allow is judged
again by the gate and the transport floor with that rule and the chat's session
overrides waived, and writes its audit row as the person's or YOLO's
(``tool_permission._deny_rule_pass``).

"Allow for this session" adds the key to the chat's ``_deny_waivers``, the set the
chat's own override card writes, only after the second judgement allowed the
call (``Ask.deny_commit``). Later calls in that chat and its sub-agents carry the
key from the gate's first judgement on (:func:`spawned_child_session_waivers`),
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

from kiro_crew.dashboard.deny_override import (
    DENY_OVERRIDE_KEY_SHOWN_AS,
    DENY_OVERRIDE_META_KEY,
    DenyOverrideOffer,
    deny_override_enabled,
    live_dashboard_state,
    override_card_stop,
    slot_is_owners,
    unlocked_deny_key,
)
from kiro_crew.security import deny_scope
from kiro_crew.security.deny_waiver import deny_key_description
from kiro_crew.trust_patterns import extract_bash_command

logger = logging.getLogger(__name__)

#: The card field that carries the rule's scope stop into the coordinator record
#: (``deny_override_*`` fields are copied there), read when YOLO is turned on.
DENY_OVERRIDE_STOP_KEY = "deny_override_stop"


def _root_chat(root_session_key: str, state: Any = None) -> tuple[Any, Any]:
    """``(state, slot)`` of the dashboard chat *root_session_key* names, or ``(None, None)``.

    The slot must be one a person created and drives from the dashboard, where no
    other work has run (``_others_wrote``): that work may be what steers the run.
    """
    if not root_session_key.startswith("dashboard:"):
        return None, None
    from kiro_crew.dashboard.chat_utils_slots import dashboard_slot_key

    state = live_dashboard_state(state)
    get_slot = getattr(state, "get_slot", None)
    slot = get_slot(dashboard_slot_key(root_session_key)) if callable(get_slot) else None
    if state is None or slot is None or not slot_is_owners(slot):
        return None, None
    if getattr(slot, "_others_wrote", False) is True:
        return None, None
    return state, slot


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


def spawn_not_reached_by_chat_yolo(root_session_key: str) -> bool:
    """Whether a spawn asked for now must not start unasked on chat *root_session_key*'s "auto".

    True when that "auto" rests on the chat's own YOLO alone
    (:func:`auto_rests_on_chat_yolo`) and the spawn came from a turn that does not
    follow the chat's mode (``deny_override.SPAWN_FOLLOWS_CHAT_MODE``: a channel's,
    a teammate's or a cron's): that spawn asks, as the run's own calls would.
    """
    from kiro_crew.dashboard.deny_override import SPAWN_FOLLOWS_CHAT_MODE

    return not SPAWN_FOLLOWS_CHAT_MODE.get() and auto_rests_on_chat_yolo(root_session_key)


def spawned_child_chat_yolo(root_session_key: str, info: Any, *, state: Any = None) -> bool:
    """Whether the own YOLO of the chat a spawned run's tree started from reaches it now.

    Asked per request, so a YOLO turned on after the run started reaches its next
    call and one turned off stops it. The run follows its chat's mode
    (``info._deny_follows_chat_mode``: never a run a cron's, a teammate's or a
    channel's turn started), the root is a dashboard chat a person drives with no
    other work in it (:func:`_root_chat`), and that chat's YOLO reaches its slot
    (``effective_mode.chat_yolo_reaches``). An unknown root, or any error: False.
    """
    try:
        if getattr(info, "_deny_follows_chat_mode", False) is not True:
            return False
        # Nor a run a non-owner's channel turn reached (``messaging.owner_grants``).
        if getattr(info, "_owner_grants_withheld", False) is True:
            return False
        _, slot = _root_chat(root_session_key, state)
        if slot is None:
            return False
        from kiro_crew.dashboard.effective_mode import chat_yolo_reaches

        return chat_yolo_reaches(slot)
    except Exception:
        logger.debug("Could not read the root chat's own YOLO", exc_info=True)
        return False


def _offered_key(tier: str, reason: str) -> str | None:
    """The unlocked deny rule's key a card may offer, else ``None``. Blocking."""
    key = unlocked_deny_key(tier, reason)
    if key is None or not deny_override_enabled():
        return None
    return key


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
    state, slot = _root_chat(root_session_key, state)
    if slot is None:
        return frozenset()
    key = await asyncio.to_thread(_offered_key, tier, reason)
    if key is None:
        return frozenset()
    stop = await asyncio.to_thread(deny_scope.rule_stop, key)
    scope, by = await _ask_owner(state, slot, ask, key, reason, watch, stop)
    if scope not in ("once", "session") or not await asyncio.to_thread(deny_override_enabled):
        # Rejected, expired, or the switch went off while the card showed.
        return frozenset()
    if by == "yolo" and await asyncio.to_thread(deny_scope.applies_under_yolo, key):
        # Turning YOLO on answered it, but the rule is now at the YOLO stop.
        return frozenset()

    def _commit() -> bool:
        # The chat ended or other work reached it since: the allow grants nothing.
        if _root_chat(root_session_key, state)[1] is not slot:
            return False
        if scope == "session":
            slot._deny_waivers.add(key)
        return True

    ask.deny_waived_by_person = by == "person"
    ask.deny_waiver_scope = scope
    ask.deny_commit = _commit
    return frozenset({key})


async def spawned_child_session_waivers(
    root_session_key: str, info: Any, ask: Any, *, state: Any = None
) -> frozenset[str]:
    """The keys the chat a spawned run follows allows for this session, for *ask*.

    The same conditions as the run's deny pass: the run follows its chat's mode
    (``info._deny_follows_chat_mode``), the call is one an override may reach,
    its client carries waivers to the transport floor, and the chat is one a
    person drives with no other work in it. Empty otherwise.
    """
    from kiro_crew.dashboard.deny_override import call_may_override, client_accepts_deny_waivers

    if getattr(info, "_deny_follows_chat_mode", False) is not True:
        return frozenset()
    if not call_may_override(ask.event):
        return frozenset()
    if not client_accepts_deny_waivers(getattr(ask.wire, "client", None)):
        return frozenset()
    _, slot = _root_chat(root_session_key, state)
    waivers = (
        frozenset(getattr(slot, "_deny_waivers", ()) or ()) if slot is not None else frozenset()
    )
    if not waivers or not await asyncio.to_thread(deny_override_enabled):
        return frozenset()
    return waivers


def yolo_would_pass(state: Any, record: Any, stop_of: Callable[..., str] | None = None) -> bool:
    """Whether a live YOLO would have drawn no card for the coordinator override *record*.

    The card's chat is one a person created and drives from the dashboard, no
    other work reached it, a live YOLO reaches it, and the scope stop of the rule
    that drew the card is below YOLO: as saved now (*stop_of*, ``deny_scope.rule_stops_now``
    read off the loop by the caller; ``deny_override.override_card_stop``), else as
    recorded on the card (:data:`DENY_OVERRIDE_STOP_KEY`,
    YOLO when the record has none). These are the conditions of the spawned child's
    YOLO pass (``deny_override.spawned_child_yolo_waivers``). Blocking: it reads config.
    """
    record = record or {}
    get_slot = getattr(state, "get_slot", None)
    key = str(record.get("slot") or "")
    slot = get_slot(key) if callable(get_slot) and key else None
    if slot is None or not slot_is_owners(slot) or getattr(slot, "_others_wrote", False) is True:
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
    return deny_override_enabled()


def sweep_yolo_override_cards(
    state: Any, audit: Any, *, session: str = "", stop_of: Callable[..., str] | None = None
) -> None:
    """Allow once every waiting sub-agent override card a live YOLO would not have drawn.

    Run when YOLO is turned on: for the whole gateway (*session* empty), or for
    one chat's own YOLO, where only the cards of the chat whose session is
    *session* are answered. *audit* is called with each card id answered. *stop_of*
    is each rule's stop as saved now (:func:`yolo_would_pass`). The run judges each
    call again (``resolve_state_override``).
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
        if yolo_would_pass(state, record, stop_of) and ApprovalCoordinator.resolve_state_override(
            state, aid, DENY_OVERRIDE_ONCE, by="yolo"
        ):
            audit(aid)


async def _ask_owner(
    state: Any, slot: Any, ask: Any, key: str, reason: str, watch: Any, stop: str
) -> tuple[str, str]:
    """Show the override card in *slot*; ``(scope, answered by)``, or ``("", "")``."""
    # Through the chat runner, the one importer of its owners (it serves their
    # names at run time); imported here for the cycle.
    _deny_override_card_meta = importlib.import_module(
        "kiro_crew.dashboard.chat_runner"
    )._deny_override_card_meta

    card: dict[str, str] = {}
    _deny_override_card_meta(
        card,
        DenyOverrideOffer(key=key, reason=reason or "blocked", detail=deny_key_description(key)),
    )
    # Every display field is redacted where the coordinator records the card.
    command = extract_bash_command(getattr(ask.event, "tool_input", "") or "") or ""
    if command:
        card["deny_override_command"] = command
    # The rule's scope stop, read by :func:`yolo_would_pass`.
    card[DENY_OVERRIDE_STOP_KEY] = stop
    # The exact refusal key: the coordinator keeps it with the card's future in memory
    # only, never on the record (``deny_override.hold_exact_key``).
    card["key"] = key
    # A request id is counted per connection, so it recurs across runs.
    approval_id = f"{ask.request_id}-{uuid.uuid4().hex[:12]}"
    token = watch.opened(ask) if watch is not None else None
    decision, by, cause = "rejected", "host", ""
    expired: list[str] = []
    try:
        approved = await state.request_approval(
            approval_id,
            "subagent",
            getattr(ask.event, "title", "") or "",
            tool_input=getattr(ask.event, "tool_input", "") or "",
            tool_purpose=getattr(ask.event, "tool_purpose", "") or "",
            slot=slot.key,
            # Told an expiry's cause; a stop's cancellation reaches the run.
            on_host_decision=expired.append,
            deny_override=card,
        )
        answered_by = card.get("by", "") if approved else ""
        if approved and answered_by == "yolo":
            decision = "approved"
        elif approved or not expired:
            decision, by = ("approved" if approved else "rejected"), ""
        else:
            cause = expired[0]
        return (card.get("scope", ""), answered_by) if approved else ("", "")
    finally:
        if watch is not None:
            watch.closed(token, decision, by, cause)
