"""``ctx.chat_slots.set_model``: an app switches its own slot's model between turns.

A former built-in that picks the model its worker's next turn runs on (a cheap one for
a triage turn, the work model for an acting one) wrote ``slot.model`` and armed the
deferred session reset by private name (App Kit seam level 24). What these tests pin is
that the switch lands between turns only, through the same deferral and reset a queued
``session_set_model`` pick takes, that it takes only an id the model picker would take
from a caller that is not the owner, and that it reaches only the app's own live slot.

The gateway's model rules and session control are replaced by recorders at the modules
the seam reads them from; no session runs.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.apps.chat_slot_controls import MODEL_SWITCH_PICK_PENDING, MODEL_SWITCH_TURN_RUNNING
from kiro_crew.apps.chat_slot_sdk import ChatSlotRefused, ChatSlotSDK

APP = "slot-probe"
KEY = f"{APP}-job-1"


class _Slot:
    def __init__(self, key: str = KEY, app: str | None = APP) -> None:
        self.key = key
        if app is not None:
            self._app = app
        self.model = "work-model"
        self._model_pick_gen = 3
        self._pending_model_pick: Any = None
        self._dirty = False
        self.task: asyncio.Future[Any] | None = None

    @property
    def running(self) -> bool:
        return self.task is not None and not self.task.done()


class _State:
    def __init__(self, *slots: _Slot) -> None:
        self._slots = {slot.key: slot for slot in slots}
        self.pushes = 0

    def get_slot(self, key: str) -> _Slot | None:
        return self._slots.get(key)

    def push_slots_update(self) -> None:
        self.pushes += 1


@pytest.fixture
def gateway(monkeypatch):
    """The picker's id rules and the session control, recorded."""
    seen: dict[str, Any] = {
        "armed": [],
        "rejected": {},
        "deferred": "",
        "checked": [],
        "linked": {},
        "denials": [],
        "sel": [],
    }

    def _rejected(model, *, session_keys):
        seen["checked"].append((model, tuple(session_keys)))
        return seen["rejected"].get(model)

    handlers = "kiro_crew.dashboard.chat_handlers"
    control = "kiro_crew.dashboard.session_control"
    monkeypatch.setattr(f"{handlers}._is_jev_route_pick", lambda raw: raw == "auto:route")
    monkeypatch.setattr(f"{handlers}._normalize_model", lambda m: {"old-id": "new-id"}.get(m, m))
    monkeypatch.setattr(
        f"{handlers}.effective_session_key",
        lambda slot: seen["linked"].get(slot.key, f"dashboard:{slot.key}"),
    )
    monkeypatch.setattr(f"{handlers}.own_session_key", lambda slot: f"dashboard:{slot.key}")
    monkeypatch.setattr(
        "kiro_crew.sel.sel",
        lambda: SimpleNamespace(log_api_access=lambda **row: seen["sel"].append(row)),
    )
    monkeypatch.setattr(
        f"{handlers}.audit_app_slot_denial",
        lambda app, op, name, reason: seen["denials"].append((app, op, name)),
    )
    monkeypatch.setattr(f"{handlers}._model_rejected_reason", _rejected)
    monkeypatch.setattr(f"{control}.model_switch_deferred", lambda state, slot: seen["deferred"])
    monkeypatch.setattr(
        f"{control}.arm_model_switch_reset", lambda state, slot: seen["armed"].append(slot)
    )
    return seen


def test_a_switch_writes_the_model_bumps_the_pick_and_arms_the_deferred_reset(gateway):
    slot = _Slot()
    state = _State(slot)
    assert ChatSlotSDK(APP).set_model(state, slot, "triage-model") == ""
    assert slot.model == "triage-model"
    assert slot._model_pick_gen == 4
    assert slot._dirty is True
    assert gateway["armed"] == [slot]
    assert gateway["checked"] == [("triage-model", (f"dashboard:{KEY}",))]
    assert state.pushes == 1


def test_the_same_model_writes_nothing(gateway):
    slot = _Slot()
    assert ChatSlotSDK(APP).set_model(_State(slot), slot, "work-model") == ""
    assert (slot._model_pick_gen, gateway["armed"], slot._dirty) == (3, [], False)


def test_a_deprecated_id_is_written_as_its_replacement(gateway):
    slot = _Slot()
    ChatSlotSDK(APP).set_model(_State(slot), slot, "old-id")
    assert slot.model == "new-id"


def test_the_default_model_is_a_switch_like_any_other(gateway):
    slot = _Slot()
    assert ChatSlotSDK(APP).set_model(_State(slot), slot, "") == ""
    assert slot.model == ""
    assert gateway["armed"] == [slot]


def test_a_running_turn_keeps_its_model_and_nothing_is_written(gateway):
    async def _go() -> str:
        slot = _Slot()
        slot.task = asyncio.get_running_loop().create_future()
        answer = ChatSlotSDK(APP).set_model(_State(slot), slot, "triage-model")
        assert (slot.model, gateway["armed"]) == ("work-model", [])
        slot.task.cancel()
        return answer

    assert asyncio.run(asyncio.wait_for(_go(), 30.0)) == MODEL_SWITCH_TURN_RUNNING


def test_a_deferral_the_session_control_names_is_answered_and_nothing_is_written(gateway):
    gateway["deferred"] = "alias mid-turn"
    slot = _Slot()
    assert ChatSlotSDK(APP).set_model(_State(slot), slot, "triage-model") == "alias mid-turn"
    assert (slot.model, gateway["armed"]) == ("work-model", [])


def test_a_queued_pick_is_left_to_commit(gateway):
    slot = _Slot()
    slot._pending_model_pick = object()
    assert ChatSlotSDK(APP).set_model(_State(slot), slot, "triage-model") == (
        MODEL_SWITCH_PICK_PENDING
    )
    assert slot.model == "work-model"


def test_an_id_the_harness_cannot_run_is_refused(gateway):
    gateway["rejected"]["display-only"] = "not a model id this harness runs"
    slot = _Slot()
    with pytest.raises(ValueError, match="not a model id"):
        ChatSlotSDK(APP).set_model(_State(slot), slot, "display-only")
    assert slot.model == "work-model"


def test_routing_to_the_decision_model_is_the_owners_and_refused(gateway):
    slot = _Slot()
    with pytest.raises(ChatSlotRefused, match="owner-only"):
        ChatSlotSDK(APP).set_model(_State(slot), slot, "auto:route")
    assert slot.model == "work-model"
    assert gateway["checked"] == []


def test_a_model_that_is_not_text_is_refused(gateway):
    slot = _Slot()
    with pytest.raises(ValueError, match="string"):
        ChatSlotSDK(APP).set_model(_State(slot), slot, None)  # type: ignore[arg-type]


@pytest.mark.parametrize("owner", [None, "", f"{APP}-tools", "another"])
def test_a_slot_the_app_does_not_own_is_refused_untouched(gateway, owner):
    slot = _Slot(app=owner)
    with pytest.raises(ChatSlotRefused):
        ChatSlotSDK(APP).set_model(_State(slot), slot, "triage-model")
    assert slot.model == "work-model"


def test_a_kept_slot_object_is_refused_once_another_slot_holds_its_key(gateway):
    kept = _Slot()
    with pytest.raises(ChatSlotRefused):
        ChatSlotSDK(APP).set_model(_State(_Slot()), kept, "triage-model")
    assert kept.model == "work-model"


def test_a_slot_linked_to_a_session_it_does_not_own_is_refused_and_audited(gateway):
    gateway["linked"][KEY] = "slack:1700000000.000100"
    slot = _Slot()
    with pytest.raises(ChatSlotRefused, match="does not own the session"):
        ChatSlotSDK(APP).set_model(_State(slot), slot, "triage-model")
    assert slot.model == "work-model"
    assert gateway["denials"] == [(APP, "chat.slot_model", KEY)]


def test_a_concrete_switch_ends_decision_model_routing(gateway):
    slot = _Slot()
    slot.jev_route = True
    assert ChatSlotSDK(APP).set_model(_State(slot), slot, "triage-model") == ""
    assert (slot.model, slot.jev_route) == ("triage-model", False)
    assert gateway["armed"] == [slot]


def test_the_same_model_still_ends_routing_without_a_reset(gateway):
    slot = _Slot()
    slot.jev_route = True
    state = _State(slot)
    assert ChatSlotSDK(APP).set_model(state, slot, "work-model") == ""
    assert (slot.jev_route, slot._dirty, state.pushes) == (False, True, 1)
    assert (slot._model_pick_gen, gateway["armed"]) == (3, [])


def test_the_same_model_under_a_serving_fallback_still_arms_the_reset(gateway):
    slot = _Slot()
    slot._active_fallback_model = "fallback-model"
    assert ChatSlotSDK(APP).set_model(_State(slot), slot, "work-model") == ""
    assert (slot.model, slot._model_pick_gen) == ("work-model", 4)
    assert gateway["armed"] == [slot]
