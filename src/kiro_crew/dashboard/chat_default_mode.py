"""The start mode of a plain chat the owner opens from the dashboard.

``dashboard.default_approval_mode`` (``normal``, ``trust_reads``, ``approve_for_me`` or
``trust``) is the mode the owner chose ahead of time for the plain chats they start with New
chat: the chat picker's All chats mode (``chat_api.mode_scope``). Approve for me is turned on
only where the new chat can hold it (a KAS session the owner drives, permitted by policy);
elsewhere the chat starts on Normal. The create
route (``chat_api/slot_create.py``) calls :func:`seed_new_chat` once, on a slot it
just minted, before the slot's first frame, and only when the create asks for it
(``start_mode_default: true``): the browser sends that from the person's own New
chat entry points (``createSlot``'s ``startModeDefault``, implied by
``crewModeDefault``), so an app page's create through the same client never gets it. A
person's fork (``chat_fork.api_chat_slot_fork``, Keep this chat included) is a new chat
too and calls it the same way, before the child's first frame. The mode goes through
:func:`slot_approval_seed.seed_slot_approval`, the seed a crewmate's thread and a
Slack code channel take, never through ``apply_approval_mode``: that is a person's
press, and its Reads ends a declared YOLO grant, which opening a chat must not do.
So the seed clamps to the ``approval_modes`` policy, leaves YOLO alone, and writes
the ``mode_change:<mode>`` SEL record under :data:`SEED_CALLER`. A Trust start marks
``_trust_owner_set``: the owner chose it for their own chats, so it is on record as the
owner's own, as their Trust press is, and no other creation path gets the mark.

The machine owner's own create gets it, and so does a Shared Crew teammate's create of
a session while they still have access (:func:`_teammate_seeder`; the decision record on
teammates in a session, and the maintainer's standard that a teammate is treated as
the owner), audited under their own name. An app, a cron,
an agent's internal call, a crewmate's chat (its Profile seeds it at the first turn,
and a seed never replaces a posture the slot already holds) and every create the
route reports as not plain keep how they start today. See
``docs/request-for-change/rfc-default-approval-mode.md`` section 3.2.

A create may also name its own start mode (``start_mode``: ``trust_reads`` or ``trust``),
which ``kirocrew chat --headless --approval-mode trust`` sends. It takes the same gate, clamp
and seed in place of the stored mode, and, being the caller's choice for this one chat,
it also reaches a crewmate's chat.
"""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from typing import Any

logger = logging.getLogger(__name__)

#: The SEL caller of a default's seed, so an audit tells a default from a pick.
SEED_CALLER = "chat_default_mode"


def configured_mode(cfg: Any) -> str:
    """The stored start mode; All chats off, or a missing, unknown or mistyped value, is ``normal``."""
    from kiro_crew.config.sections import DEFAULT_APPROVAL_MODES

    dashboard = getattr(cfg, "dashboard", None)
    mode = getattr(dashboard, "default_approval_mode", "normal")
    return mode if isinstance(mode, str) and mode in DEFAULT_APPROVAL_MODES else "normal"


def _owner_browser_request(request: Any) -> bool:
    """The machine owner's own dashboard session: no teammate, app or internal caller."""
    from kiro_crew.dashboard.handlers.source_providers import is_host_owner_dashboard_request

    return (
        request.headers.get("X-Internal-Secret") is None
        and request.get("internal_auth") is not True
        and is_host_owner_dashboard_request(request)
    )


def _teammate_seeder(request: Any, slot: Any) -> str:
    """The Shared Crew teammate creating session *slot* from their own browser, or ``""``.

    Only while they still have access (``turn_sender.still_admitted``), never an app's
    or an internal caller's request. Never raises.
    """
    try:
        if request.headers.get("X-Internal-Secret") is not None:
            return ""
        if request.get("internal_auth") is True:
            return ""
        from kiro_crew.dashboard.deny_override import teammate_in_session
        from kiro_crew.shared_crew.turn_sender import sender_of, still_admitted

        senders = sender_of(request)
        if not senders or not still_admitted(senders) or not teammate_in_session(request, slot):
            return ""
        return str(request.get("user") or senders[0])
    except Exception:  # noqa: BLE001 -- unreadable is no teammate's create
        return ""


def _still_acting(request: Any, slot: Any) -> bool:
    """``deny_override.teammate_still_acting``, read at the seed's write."""
    from kiro_crew.dashboard.deny_override import teammate_still_acting

    return teammate_still_acting(request, slot)


def _audit_seed(caller: str, slot: Any, mode: str) -> None:
    """Record a new chat taking *mode*, by *caller*. Never raises."""
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller=caller,
            operation=f"mode_change:{mode}",
            outcome="enabled",
            resources=str(getattr(slot, "key", "")),
        )
    except Exception:  # noqa: BLE001 -- the seed stands; the audit failure is logged
        logger.warning("SEL audit failed for a new chat's start mode")


async def seed_new_chat(
    state: Any, request: Any, slot: Any, cfg: Any, execution: Any, requested: Any = None
) -> str:
    """Put the owner's just-created plain chat *slot* on the stored start mode.

    *execution* is the selection the create just recorded. *requested* is the create's
    own ``start_mode`` as sent; when set it replaces the stored mode, and a value that
    is not ``trust_reads`` or ``trust`` seeds nothing. Returns ``"policy"`` when the
    ``approval_modes`` ceiling holds the chat below the mode, else ``""``. Never
    raises: a failed seed leaves the chat on Normal and the create stands.
    """
    mode = requested if requested else configured_mode(cfg)
    owner = _owner_browser_request(request)
    teammate = "" if owner else _teammate_seeder(request, slot)
    if not (owner or teammate):
        return ""
    if not requested and mode == "approve_for_me":
        return await _seed_approve_for_me(state, request, slot, cfg, execution, teammate=teammate)
    if mode not in ("trust_reads", "trust"):
        return ""
    from kiro_crew.dashboard.instance_pane_marker import relayed_by_pane

    if relayed_by_pane(request) and (requested or mode == "trust"):
        # A pane relayed for a capability holder may give no standing grant
        # (instance_pane_marker), and a Trust start is one; nor does a pane ever name a
        # start mode of its own (it cannot pick one): the chat stays on Normal.
        return ""
    try:
        from kiro_crew.dashboard.crewmate_approval import crewmate_name_for

        if not requested and crewmate_name_for(cfg, execution):
            return ""
        from kiro_crew.approval_mode_policy import (
            clamp_session_mode,
            ensure_resolved,
            verdict_pending,
        )

        if verdict_pending():
            # A ceiling is being installed: its passing deny is not the answer.
            await asyncio.to_thread(ensure_resolved)
            if state._slots.get(slot.key) is not slot:
                return ""
        if clamp_session_mode(mode) != mode:
            return "policy"
        if teammate and not _still_acting(request, slot):
            return ""
        from kiro_crew.dashboard.slot_approval_seed import seed_slot_approval

        # Only the owner's own browser create, or a teammate's in a session, reaches here
        # (checked above), so a Trust start is their own choice and answers override
        # cards like a press.
        seed_slot_approval(
            state,
            slot,
            mode,
            caller=f"{SEED_CALLER}:{teammate}" if teammate else SEED_CALLER,
            owner_set=True,
        )
    except Exception:
        logger.warning("Could not seed the start mode of new chat %s", slot.key, exc_info=True)
    return ""


def panel_may_hold(request: Any, mode: str) -> bool:
    """Whether the owner's new Ask Kiro Crew chat may start on *mode* now, ``""`` never. A
    memory read. What takes reads is asked before (``desktop_chat_defaults``)."""
    from kiro_crew.agent_sdk.kas_approve_for_me import engine_supported
    from kiro_crew.approval_mode_policy import session_mode_permitted
    from kiro_crew.dashboard.instance_pane_marker import relayed_by_pane

    if not mode or not session_mode_permitted(mode):
        return False
    if not _owner_browser_request(request) or relayed_by_pane(request):
        return False
    return mode == "trust_reads" or engine_supported()


def seed_panel_chat(state: Any, request: Any, slot: Any, mode: str, *, order: int) -> None:
    """Put the owner's new Ask Kiro Crew chat *slot* on *mode*, in the step that makes it.
    Never raises. *mode* is on record for it; one set for every chat since *order*, or
    on its way, wins. It may have missed this chat, so the doubt ends on Normal."""
    from kiro_crew.dashboard import approve_for_me, late_press
    from kiro_crew.dashboard.chat_trust_restart import ended_modes
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key
    from kiro_crew.sel_off_loop import write_off_loop

    try:
        if not panel_may_hold(request, mode) or late_press.every_chat_since(state, order):
            return
        if ended_modes(state).get(mode, 0) > order:  # in every chat: YOLO for the gateway did
            return
        if mode == "trust_reads":
            from kiro_crew.dashboard.slot_approval_seed import seed_slot_approval

            log = SimpleNamespace(
                log_api_access=lambda **_row: write_off_loop(
                    lambda: _audit_seed(SEED_CALLER, slot, mode)
                )
            )
            seed_slot_approval(
                state, slot, mode, caller=SEED_CALLER, sel=lambda: log, owner_set=True
            )
        elif approve_for_me.offered_on(slot):
            approve_for_me.approve_for_me_keys(state).add(effective_session_key(slot))
            slot._panel_mode = mode
            write_off_loop(lambda: _audit_seed(SEED_CALLER, slot, mode))
    except Exception:
        logger.warning("Could not seed the mode of panel chat %s", slot.key, exc_info=True)


async def _seed_approve_for_me(
    state: Any, request: Any, slot: Any, cfg: Any, execution: Any, *, teammate: str = ""
) -> str:
    """Start the owner's new plain chat with Approve for me on, where it can hold it."""
    from kiro_crew.dashboard.instance_pane_marker import relayed_by_pane

    if relayed_by_pane(request):
        return ""
    try:
        from kiro_crew.approval_mode_policy import session_mode_permitted
        from kiro_crew.dashboard.crewmate_approval import crewmate_name_for
        from kiro_crew.dashboard.mode_scope import (
            Pick,
            approve_for_me_eligible,
            approve_for_me_on,
            save_widening,
        )

        if crewmate_name_for(cfg, execution):
            return ""
        if not session_mode_permitted("approve_for_me"):
            return "policy"
        if not await approve_for_me_eligible(state, slot):
            return ""
        # A teammate's seed is fenced at both writes (the saved proposal and the live
        # key), each after its own waits: a revoke or a close meanwhile ends it there.
        fence = (lambda: _still_acting(request, slot)) if teammate else None
        saved = Pick(lambda: None, fence or (lambda: True), None)
        # Saved before it takes effect: a record the disk refused leaves it on Normal.
        if not await save_widening(
            state, [slot], "approve_for_me", owner_set=True, pick=saved, own_pick=False
        ):
            return ""
        try:
            turned_on = await approve_for_me_on(state, slot, fence)
        finally:
            saved.release()
        if teammate and turned_on:
            # Recorded only when it took effect: a check at activation can still refuse it.
            _audit_seed(f"{SEED_CALLER}:{teammate}", slot, "approve_for_me")
    except Exception:
        logger.warning("Could not start new chat %s on Approve for me", slot.key, exc_info=True)
    return ""
