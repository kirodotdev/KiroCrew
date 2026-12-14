"""A spawned sub-agent's deny-rule refusal under Normal or Trust: the override card.

A ``spawn_run`` / ``spawn_sub_agents`` child follows the mode of the chat its spawn
tree started from (``deny_override.spawned_child_deny_pass``). Under a live YOLO an
unlocked deny rule is passed with no card. Under Normal or Trust the chat shows the
override card it shows for its own calls (Allow once, Allow for this session,
Reject) as a coordinator approval: the same rule checks, the same card fields, and
the same owner-only click (``live_turn._refuse_override_answer``). Only that click
allows it (``ApprovalCoordinator.resolve_state_override``): a plain approve, a trust
or YOLO sweep, a Slack button or a pinned card settles nothing. An allow is judged
again by the gate and the transport floor with only that rule waived, and writes
the person's audit row (``tool_permission._deny_rule_pass``).

"Allow for this session" adds the key to the chat's ``_deny_waivers``, the set the
chat's own override card writes, only after the second judgement allowed the
call (``Ask.deny_commit``), so later calls in that chat and its sub-agents skip
the card until the chat ends or the gateway restarts.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any

from kiro_crew.dashboard.deny_override import (
    DenyOverrideOffer,
    deny_override_enabled,
    live_dashboard_state,
    slot_is_owners,
    unlocked_deny_key,
)
from kiro_crew.security import redact_credentials, redact_exfiltration_urls
from kiro_crew.security.deny_waiver import deny_key_description
from kiro_crew.trust_patterns import extract_bash_command

logger = logging.getLogger(__name__)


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


def _offered_key(tier: str, reason: str) -> str | None:
    """The unlocked deny rule's key a card may offer, else ``None``. Blocking."""
    key = unlocked_deny_key(tier, reason)
    if key is None or not deny_override_enabled():
        return None
    return key


def _shown(text: str) -> str:
    shown, _ = redact_exfiltration_urls(text)
    shown, _ = redact_credentials(shown)
    return shown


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

    A key the chat already allows for this session answers with no card;
    otherwise the chat shows the override card and waits for the owner's answer,
    inside the run's approval *watch* (``ApprovalWatch``: the wait flag and the
    crew-log pair). On an allow it sets ``ask.deny_waived_by_person``, the scope,
    and ``ask.deny_commit``, which ``tool_permission._deny_rule_pass`` runs once
    the second judgement allowed the call: it reads the chat again and keeps a
    session scope only then.
    """
    state, slot = _root_chat(root_session_key, state)
    if slot is None:
        return frozenset()
    key = await asyncio.to_thread(_offered_key, tier, reason)
    if key is None:
        return frozenset()
    scope = "session"
    if key not in getattr(slot, "_deny_waivers", ()):
        scope = await _ask_owner(state, slot, ask, key, reason, watch)
        if scope not in ("once", "session") or not await asyncio.to_thread(deny_override_enabled):
            # Rejected, expired, or the switch went off while the card showed.
            return frozenset()

    def _commit() -> bool:
        # The chat ended or other work reached it since: the allow grants nothing.
        if _root_chat(root_session_key, state)[1] is not slot:
            return False
        if scope == "session":
            slot._deny_waivers.add(key)
        return True

    ask.deny_waived_by_person = True
    ask.deny_waiver_scope = scope
    ask.deny_commit = _commit
    return frozenset({key})


async def _ask_owner(state: Any, slot: Any, ask: Any, key: str, reason: str, watch: Any) -> str:
    """Show the override card in *slot* and return the owner's scope, or ``""``."""
    # Imported here: the chat turn package imports this module's siblings.
    from kiro_crew.dashboard.chat_turn.tool_approval import _deny_override_card_meta

    card: dict[str, str] = {}
    _deny_override_card_meta(
        card,
        DenyOverrideOffer(
            key=key, reason=_shown(reason or "blocked"), detail=deny_key_description(key)
        ),
    )
    command = _shown(extract_bash_command(getattr(ask.event, "tool_input", "") or "") or "")
    if command:
        card["deny_override_command"] = command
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
        if approved or not expired:
            decision, by = ("approved" if approved else "rejected"), ""
        else:
            cause = expired[0]
        return card.get("scope", "") if approved else ""
    finally:
        if watch is not None:
            watch.closed(token, decision, by, cause)
