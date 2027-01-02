"""What an app changes on its own chat slot between turns (App Kit seam level 24).

A former built-in that drives worker slots changed things on them through private
gateway names. Each change here is the gateway's own operation, reached by name at
call time, and held to the narrower half of what the dashboard's own control allows:

* :func:`switch_model` lands between turns only, through the deferral and the
  deferred session reset a queued ``session_set_model`` pick takes, and takes only a
  model id the model picker would take from a caller that is not the owner.
* :func:`revoke_trust` only removes: it clears the slot's trust and the session's
  cached auto policy, and never grants or raises an approval mode.
* :func:`set_close_hooks` registers under the app's own name, so the gateway calls
  them only for a slot stamped with that name.

``ChatSlotSDK`` is the one caller, after its own ownership checks.

Owning spec: ``docs/system-specs/modules/app-kit-platform.md`` § 41.
"""

from __future__ import annotations

import importlib
import inspect
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from kiro_crew.apps.chat_slot_sdk import ChatSlotRefused

logger = logging.getLogger(__name__)

_HANDLERS = "kiro_crew.dashboard.chat_handlers"
_SESSION_CONTROL = "kiro_crew.dashboard.session_control"

#: :func:`switch_model`'s answer while a turn runs on the slot.
MODEL_SWITCH_TURN_RUNNING = "turn running"
#: :func:`switch_model`'s answer while a ``session_set_model`` pick waits for the next turn.
MODEL_SWITCH_PICK_PENDING = "pick pending"


def _host(module: str, name: str) -> Any:
    """``module.name``, read when called so a moved or replaced name is seen."""
    return getattr(importlib.import_module(module), name)


#: The model picker's app refusal for a slot bound to a session it does not own
#: (``chat_api.app_admission._app_cancel_denied``).
FOREIGN_SESSION_DENIED = "app does not own the session this slot is linked to"


def _deny(app: str, operation: str, slot: Any, reason: str) -> ChatSlotRefused:
    """The refusal, after one app-isolation SEL denial row through the host's writer."""
    _host(_HANDLERS, "audit_app_slot_denial")(app, operation, str(getattr(slot, "key", "")), reason)
    return ChatSlotRefused(reason)


def _own_session_key(slot: Any, app: str) -> str:
    """*slot*'s session key when it is the slot's own, else an audited :class:`ChatSlotRefused`.

    Owning a slot does not imply owning the session it runs on: a slot bound to a
    channel thread runs that thread's session (``slot_ownership.own_session_key``), and
    the model picker refuses an app there (``_app_cancel_denied``), recorded under
    ``chat.slot_model`` with :data:`FOREIGN_SESSION_DENIED`, as here.
    """
    session_key = str(_host(_HANDLERS, "effective_session_key")(slot))
    if session_key == _host(_HANDLERS, "own_session_key")(slot):
        return session_key
    raise _deny(app, "chat.slot_model", slot, FOREIGN_SESSION_DENIED)


def _audit_owner_only(app: str, slot: Any) -> None:
    """The model picker's SEL row for a refused "Auto (decision model)" arm, under *app*.

    ``switch_slot_model`` writes it for a caller that is not the owner; the seam writes
    the same row, attributed to the app. Best-effort: the refusal stands regardless.
    """
    try:
        _host("kiro_crew.sel", "sel")().log_api_access(
            caller=f"app:{app}",
            operation="chat_slot_model_jev_route",
            outcome="denied",
            source="owner_only",
            resources=f"slot={getattr(slot, 'key', '')}",
            error="non-owner identity rejected",
        )
    except Exception:  # noqa: BLE001 - the refusal must still be raised
        logger.warning("%s: could not record a refused decision-model arm", app, exc_info=True)


def switch_model(state: Any, slot: Any, model: str, *, app: str) -> str:
    """Point *slot*'s next turn at *model*: ``""`` when it is set, else why it must wait.

    Only on the slot's own session: one linked to a session the app has no claim on
    (a channel thread) is refused with :class:`ChatSlotRefused` and audited under *app*,
    as the model picker refuses an app there. Then the model picker's id rules, for a
    caller that is not the owner: the
    "Auto (decision model)" entry is refused (``ChatSlotRefused``, with the picker's
    ``chat_slot_model_jev_route`` denial row; arming it is the owner's), a deprecated id is mapped to its replacement, and an id the slot's
    harness cannot run is refused (``ValueError``, ``_model_rejected_reason``). Then,
    synchronously, so no turn can start in between: a running slot answers
    :data:`MODEL_SWITCH_TURN_RUNNING`, a deferral ``model_switch_deferred`` names
    (a picker transaction in flight, another alias mid-turn) answers its reason, and a
    queued pick answers :data:`MODEL_SWITCH_PICK_PENDING`; nothing is written and the
    caller asks again later. Otherwise the pick commits as a queued
    ``session_set_model`` pick does (``apply_pending_model_pick``): it answers the
    routing question, so "Auto (decision model)" routing (``slot.jev_route``) ends
    whether or not the model moves; and when the model moves, or a fallback model is
    serving the session so the wire model differs from an equal pin, ``slot.model`` is
    written, the pick generation bumped (so the model-fallback restore does not undo it
    and a person's later pick still reads as theirs) and the switch owed to the next turn
    (``owe_model_switch``, so that turn resumes the conversation on the new model, and
    neither the running session nor a background job of it is cut). Any change marks the slot for the next
    save and pushes the slot list. The same model with no routing and no fallback is
    ``""`` with nothing written.
    """
    session_key = _own_session_key(slot, app)
    if _host(_HANDLERS, "_is_jev_route_pick")(model):
        _audit_owner_only(app, slot)
        raise ChatSlotRefused("routing the model choice to the decision model is owner-only")
    model = str(_host(_HANDLERS, "_normalize_model")(model))
    reason = _host(_HANDLERS, "_model_rejected_reason")(model, session_keys=(session_key,))
    if reason:
        raise ValueError(str(reason))
    if getattr(slot, "running", False):
        return MODEL_SWITCH_TURN_RUNNING
    deferred = _host(_SESSION_CONTROL, "model_switch_deferred")(state, slot)
    if deferred:
        return str(deferred)
    if getattr(slot, "_pending_model_pick", None) is not None:
        return MODEL_SWITCH_PICK_PENDING
    changed = (
        (getattr(slot, "model", "") or "") != model
        or bool(getattr(slot, "_active_fallback_model", None))
        or bool(getattr(slot, "_refusal_fallback_primary", None))
    )
    routed = bool(getattr(slot, "jev_route", False))
    if not changed and not routed:
        return ""
    if routed:
        # A concrete pick answers the routing question, as it does from the picker.
        slot.jev_route = False
    if changed:
        slot.model = model
        generation = getattr(slot, "_model_pick_gen", None)
        if isinstance(generation, int) and not isinstance(generation, bool):
            slot._model_pick_gen = generation + 1
        _host(_SESSION_CONTROL, "owe_model_switch")(state, slot)
    slot._dirty = True
    push = getattr(state, "push_slots_update", None)
    if callable(push):
        push()
    return ""


def revoke_trust(state: Any, slot: Any, *, app: str) -> bool:
    """Take auto-approval off *slot* and its session; whether the slot held it.

    Only on the slot's own session and transcript, the mode picker's rule for an app
    (``slot_ownership.app_owns_slot_session``): any other slot is refused before anything
    changes, with the picker's ``chat_mode`` denial row (``SESSION_CONTROL_DENIED``),
    because the revoke clears the session's shared state, which there would be someone
    else's.
    Then ``chat_utils_slots.revoke_slot_trust``, the revoke a stopped crew runs: the
    slot's ``_trust`` and that of every slot sharing its session are cleared, and the
    session's cached ``approval_policy`` is written ``""``, so the spawn gate and a
    child's tool approval ask again. Nothing is granted and no mode is set: a read-only
    trust (``_trust_reads``) and a scoped grant (``ctx.auto_approve``) are left as they
    are, and so is yolo, which both readers check live. A revoke that took a held trust
    away is recorded in the security event log as the dashboard's own revoke is
    (``mode_change:normal``), under ``app:<app>``; a failed record never keeps the
    trust.
    """
    if not _host(_HANDLERS, "app_owns_slot_session")(app, slot):
        raise _deny(app, "chat_mode", slot, str(_host(_HANDLERS, "SESSION_CONTROL_DENIED")))
    held = bool(getattr(slot, "_trust", False))
    _host("kiro_crew.dashboard.chat_utils_slots", "revoke_slot_trust")(state, slot)
    if held:
        try:
            _host("kiro_crew.sel", "sel")().log_api_access(
                caller=f"app:{app}",
                operation="mode_change:normal",
                outcome="disabled",
                resources=str(slot.key),
            )
        except Exception:  # noqa: BLE001 - the revoke stands whether or not it is recorded
            logger.warning("%s: could not record a trust revoke", app, exc_info=True)
    return held


#: A close or undo hook: called with the slot's key, a coroutine function or a plain one.
SlotKeyHook = Callable[[str], Awaitable[None] | None]

_TEARDOWN = "kiro_crew.apps.teardown"


def _awaiting(hook: SlotKeyHook) -> Callable[[str], Awaitable[None]]:
    """*hook* as the coroutine function the teardown registry awaits."""

    async def _call(slot_key: str) -> None:
        result = hook(slot_key)
        if inspect.isawaitable(result):
            await result

    return _call


def set_close_hooks(app: str, on_closed: SlotKeyHook, on_undone: SlotKeyHook) -> None:
    """Register *app*'s slot-close hook and its undo, together, replacing any earlier pair.

    By reference to ``apps.teardown``'s registries, keyed by *app*: the dashboard's close
    calls the hook for a slot whose ``_app`` is *app* and nothing else, so neither hook
    ever hears of another app's slot or a person's chat. *on_closed* runs when a person
    closes one of the app's tabs (or ``ChatSlotSDK.archive`` closes it), before the
    close commits; one that raises fails the close, and the tab stays, because for a
    worker the hook is the write that stops it. *on_undone* runs when a close that
    already told the app then fails, so the app takes its stop back. Both are needed:
    a stop that cannot be taken back is the half-applied state the pair exists to
    avoid. The registries are process memory, emptied by a restart and by an uninstall
    (``forget_app_hooks``), so an app registers again from its own startup or watchdog.
    """
    if not callable(on_closed) or not callable(on_undone):
        raise TypeError("a close hook and its undo must both be callables")
    _host(_TEARDOWN, "register_slot_close_hook")(app, _awaiting(on_closed))
    _host(_TEARDOWN, "register_slot_close_undo_hook")(app, _awaiting(on_undone))


def clear_close_hooks(app: str) -> None:
    """Drop *app*'s slot-close hook and its undo. Safe when none is registered."""
    _host(_TEARDOWN, "unregister_slot_close_hook")(app)
    _host(_TEARDOWN, "unregister_slot_close_undo_hook")(app)


__all__ = [
    "MODEL_SWITCH_PICK_PENDING",
    "MODEL_SWITCH_TURN_RUNNING",
    "SlotKeyHook",
    "clear_close_hooks",
    "revoke_trust",
    "set_close_hooks",
    "switch_model",
]
