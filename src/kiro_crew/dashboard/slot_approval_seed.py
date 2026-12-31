"""Start a slot in a configured approval posture, without a person's press.

Two places give a slot nobody has touched yet the approval mode its owner chose
ahead of time: a crewmate's thread (the profile's ``approval_mode``) and a Slack
code channel's session (``slack.code_channel_defaults.approval_mode``). Both go
through :func:`seed_slot_approval`, which writes what the dashboard picker's
Reads / Trust write in ``apply_approval_mode`` -- ``_trust`` / ``_trust_reads`` on
every slot sharing the session, the session's approval policy -- and the same
``mode_change:<mode>`` SEL record, with three differences that make it a seed
rather than a person's choice:

* it never touches the process-wide safety override (YOLO): seeding a new
  session is not the documented action that ends an operator's grant;
* it never replaces a posture the slot already holds (a grant, a scope);
* it sweeps no pending approvals: a slot being seeded has none.

Trust is in-memory like every slot's: a restart returns the slot to asking, and
whoever seeded it decides whether to seed again.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)

#: The modes a seed applies. ``normal`` (ask) is the starting posture already,
#: and ``yolo`` is process-global, never a property of one slot.
SEEDABLE_MODES = frozenset({"trust_reads", "trust"})


def _default_sel() -> Any:
    from kiro_crew.sel import sel

    return sel()


def seed_slot_approval(
    state: Any,
    slot: Any,
    mode: str,
    *,
    caller: str,
    sel: Callable[[], Any] = _default_sel,
    owner_set: bool = False,
) -> bool:
    """Put *slot* (and every slot sharing its session) on *mode*.

    Returns True when the posture was applied. A mode outside
    :data:`SEEDABLE_MODES`, or a slot that already holds any trust, is left
    exactly as it is. *caller* names the seeder in the SEL record; *sel* is the
    SEL accessor (a caller whose tests patch its own passes that).

    *owner_set* is True only for the machine owner's own start mode on a plain
    dashboard chat (``chat_default_mode``): the owner chose that Trust, so it marks
    ``_trust_owner_set`` as the owner's own press does. A crewmate Profile or a code
    channel's configured mode leaves it False.
    """
    from kiro_crew.approval_mode_policy import clamp_session_mode

    # A seed cannot raise a slot above what the approval-modes policy allows.
    mode = clamp_session_mode(mode) if mode in SEEDABLE_MODES else mode
    if mode not in SEEDABLE_MODES:
        return False
    if slot._trust or slot._trust_reads or slot._trust_scope:
        return False
    from kiro_crew.dashboard.chat_utils import effective_session_key

    key = effective_session_key(slot)
    for sharing in list(state._slots.values()):
        if effective_session_key(sharing) == key:
            if mode == "trust":
                sharing._trust = True
                sharing._trust_owner_set = owner_set
            else:
                sharing._trust_reads = True
            # The seeder (a crewmate's Profile, a code channel's configured mode)
            # decides this slot's mode, not its creator's later changes
            # (``approval_inheritance``).
            sharing._posture_inherited = False
    # A no-op until the slot's ACP session exists; the runner assigns the policy
    # from ``_trust`` when it creates or resumes one.
    sessions = getattr(state, "sessions", None)
    if sessions is not None:
        # Keyed on what the slots actually hold: the setter refuses a denied grant.
        held_trust = any(
            getattr(s, "_trust_held", getattr(s, "_trust", False))
            for s in list(state._slots.values())
            if effective_session_key(s) == key
        )
        sessions.set_approval_policy(key, "auto" if held_trust else "")
    try:
        sel().log_api_access(
            caller=caller,
            operation=f"mode_change:{mode}",
            outcome="enabled",
            resources=slot.key,
        )
    except Exception:  # pragma: no cover - audit must never change the outcome
        logger.warning("SEL audit failed for approval seed by %s", caller, exc_info=True)
    return True


def tighten_slot_approval(
    state: Any,
    slot: Any,
    ceiling: str,
    *,
    caller: str,
    sel: Callable[[], Any] = _default_sel,
) -> bool:
    """Hold *slot* (and every slot sharing its session) to at most *ceiling*.

    The lowering twin of :func:`seed_slot_approval`: each slot lands on the stricter
    of what it holds and *ceiling* (``normal``, then ``trust_reads``, then
    ``trust``), so nothing is ever raised and a ``trust`` ceiling changes nothing.
    It reads the grants a slot HOLDS, not what the current policy lets it use, so a
    grant a policy deny hides now cannot come back past the ceiling when the deny
    lifts. Like the seed it never touches the process-wide safety override (YOLO)
    and sweeps no pending approvals, since a lowering approves nothing. The mode it
    lands on is the seeder's, not the creator's (``_posture_inherited`` False).
    Returns True when a posture changed. Pure in-memory work, safe on the loop.
    """
    if ceiling not in ("normal", "trust_reads"):
        return False
    from kiro_crew.dashboard.chat_utils import effective_session_key

    key = effective_session_key(slot)
    changed = False
    for sharing in list(state._slots.values()):
        if effective_session_key(sharing) != key:
            continue
        if getattr(sharing, "_trust_held", sharing._trust):
            sharing._trust = False
            sharing._trust_card_scoped = False
            sharing._trust_reads = ceiling == "trust_reads"
        elif ceiling == "normal" and getattr(sharing, "_trust_reads_held", sharing._trust_reads):
            sharing._trust_reads = False
        else:
            continue
        sharing._posture_inherited = False
        changed = True
    if not changed:
        return False
    sync_session_policy(state, slot)
    try:
        sel().log_api_access(
            caller=caller,
            operation=f"mode_change:{ceiling}",
            outcome="enabled",
            resources=slot.key,
        )
    except Exception:  # pragma: no cover - audit must never change the outcome
        logger.warning("SEL audit failed for approval tighten by %s", caller, exc_info=True)
    return True


def sync_session_policy(state: Any, slot: Any) -> None:
    """Store *slot*'s session approval policy from what its sharing slots now hold.

    :func:`_held_policy`'s value. A no-op until the session exists; the runner assigns
    the policy when it creates one.
    """
    sessions = getattr(state, "sessions", None)
    if sessions is None:
        return
    from kiro_crew.dashboard.chat_utils import effective_session_key

    key = effective_session_key(slot)
    sessions.set_approval_policy(key, _held_policy(state, _slots_on(state, key)))


def _slots_on(state: Any, session_key: str) -> list[Any]:
    """The open slots whose turns run on *session_key*."""
    from kiro_crew.dashboard.chat_utils import effective_session_key

    slots = list((getattr(state, "_slots", None) or {}).values())
    return [slot for slot in slots if effective_session_key(slot) == session_key]


def _held_policy(state: Any, sharing: list[Any]) -> str:
    """The approval policy the slots *sharing* one session give it.

    The value a turn's admission writes for its own session
    (``tool_approval._persistable_session_policy``): ``"auto"`` while a slot on the
    session holds a trust or a YOLO grant reaches it (live, or a chat's own one a
    ceiling install only masks), else ``""``.
    """
    from kiro_crew.dashboard.chat_runner import _persistable_session_policy
    from kiro_crew.dashboard.effective_mode import chat_yolo_reaches

    yolo = state.is_yolo_active()
    # A chat's own YOLO a ceiling install only masks still counts: as in
    # ``sync_session_policies``, a "" here would stamp a revocation the unmask never
    # clears, and every reader refuses the "auto" until the grant reads live again.
    auto = any(
        _persistable_session_policy(
            s, (yolo and state.yolo_reaches(s)) or chat_yolo_reaches(s, held=True)
        )
        for s in sharing
    )
    return "auto" if auto else ""


async def open_chat_policy(state: Any, session_key: str) -> str | None:
    """The approval policy of an open dashboard chat, whether or not its session is live.

    A chat keeps its approval mode on its slot while its session is gone (after a
    restart, or before its first turn), so this answers what the chat's next turn would
    store: a Bot's session that has had no turn since the restart takes its Profile's
    mode first, as that turn would give it. ``None`` when *session_key* names no dashboard
    chat, or none that is open.
    """
    if not session_key.startswith("dashboard:"):
        return None
    from kiro_crew.dashboard.chat_utils import slot_history_key
    from kiro_crew.dashboard.crewmate_approval import seed_new_worker
    from kiro_crew.dashboard.deny_override import live_dashboard_state
    from kiro_crew.execution_context import read_session_execution

    state = live_dashboard_state(state)
    for slot in _slots_on(state, session_key):
        if getattr(slot, "_member_approval_seeded", True):
            continue
        try:
            execution = await asyncio.to_thread(read_session_execution, slot_history_key(slot))
            await seed_new_worker(state, slot, execution)
        except Exception:
            # No Profile mode could be read: the chat stays on what it holds, and asks.
            logger.warning("Could not read the Bot behind %s", slot.key, exc_info=True)
    sharing = _slots_on(state, session_key)
    return _held_policy(state, sharing) if sharing else None
