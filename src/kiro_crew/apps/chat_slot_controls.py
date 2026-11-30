"""What an app changes on its own chat slot between turns (App Kit seam level 23).

A former built-in that drives worker slots changed things on them through private
gateway names. Each change here is the gateway's own operation, reached by name at
call time, and held to the narrower half of what the dashboard's own control allows:

* :func:`switch_model` lands between turns only, through the deferral and the
  deferred session reset a queued ``session_set_model`` pick takes, and takes only a
  model id the model picker would take from a caller that is not the owner.

``ChatSlotSDK`` is the one caller, after its own ownership checks.

Owning spec: ``docs/system-specs/modules/app-kit-platform.md`` § 41.
"""

from __future__ import annotations

import importlib
import logging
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


def _own_session_key(slot: Any, app: str, operation: str) -> str:
    """*slot*'s session key when it is the slot's own, else an audited :class:`ChatSlotRefused`.

    Owning a slot does not imply owning the session it runs on: a slot bound to a
    channel thread runs that thread's session (``slot_ownership.own_session_key``), and
    the dashboard's own routes refuse an app there (``_app_cancel_denied``).
    """
    session_key = str(_host(_HANDLERS, "effective_session_key")(slot))
    if session_key == _host(_HANDLERS, "own_session_key")(slot):
        return session_key
    reason = "app does not own the session this slot is linked to"
    _host(_HANDLERS, "audit_app_slot_denial")(app, operation, str(slot.key), reason)
    raise ChatSlotRefused(reason)


def switch_model(state: Any, slot: Any, model: str, *, app: str) -> str:
    """Point *slot*'s next turn at *model*: ``""`` when it is set, else why it must wait.

    Only on the slot's own session: one linked to a session the app has no claim on
    (a channel thread) is refused with :class:`ChatSlotRefused` and audited under *app*,
    as the model picker refuses an app there. Then the model picker's id rules, for a
    caller that is not the owner: the
    "Auto (decision model)" entry is refused (``ChatSlotRefused``; arming it is the
    owner's), a deprecated id is mapped to its replacement, and an id the slot's
    harness cannot run is refused (``ValueError``, ``_model_rejected_reason``). Then,
    synchronously, so no turn can start in between: a running slot answers
    :data:`MODEL_SWITCH_TURN_RUNNING`, a deferral ``model_switch_deferred`` names
    (a picker transaction in flight, another alias mid-turn) answers its reason, and a
    queued pick answers :data:`MODEL_SWITCH_PICK_PENDING`; nothing is written and the
    caller asks again later. Otherwise ``slot.model`` is written, the pick generation
    bumped (so the model-fallback restore does not undo it and a person's later pick
    still reads as theirs), the deferred reset armed (``arm_model_switch_reset``, so
    the next turn resumes the conversation on the new model and the running session
    is not cut) and the slot marked for the next save. The same model is ``""`` with
    nothing written.
    """
    session_key = _own_session_key(slot, app, "chat.slot_model")
    if _host(_HANDLERS, "_is_jev_route_pick")(model):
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
    if (getattr(slot, "model", "") or "") == model:
        return ""
    slot.model = model
    generation = getattr(slot, "_model_pick_gen", None)
    if isinstance(generation, int) and not isinstance(generation, bool):
        slot._model_pick_gen = generation + 1
    _host(_SESSION_CONTROL, "arm_model_switch_reset")(state, slot)
    slot._dirty = True
    push = getattr(state, "push_slots_update", None)
    if callable(push):
        push()
    return ""


__all__ = [
    "MODEL_SWITCH_PICK_PENDING",
    "MODEL_SWITCH_TURN_RUNNING",
    "switch_model",
]
