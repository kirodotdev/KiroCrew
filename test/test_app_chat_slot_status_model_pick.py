"""``ctx.chat_slots.status``'s model pick, withheld verdict and retry fields (seam level 52).

An app that moves its own worker slot's model between turns with ``set_model`` must
leave alone a model a person picked since, which it told apart by the slot's private
pick generation, and it must know when a turn it sent with consumption callbacks is
still owed a retry, which it read off the slot's private queue. What these tests pin is
that the status answers both as a count or a flag, read from the slot the gateway
holds, that a generation the runtime stamped as its own reads as no pick, that a slot
without the attributes answers ``None`` or ``False``, and that no queued entry, text or
callback reaches the app.
"""

from __future__ import annotations

from typing import Any

import pytest

from kiro_crew.apps.chat_slot_sdk import ChatSlotSDK
from kiro_crew.apps.chat_slot_status import (
    STATUS_ROW_FIELDS,
    model_pick_state,
    retry_queued,
    slot_status,
)

APP = "slot-probe"
SECRET = "the queued text an app must not read through a status"


class _Slot:
    def __init__(self, key: str = f"{APP}-a", *, row: Any = None) -> None:
        self.key = key
        self._app = APP
        self.agent = "worker"
        self.workspace = "team"
        self.model = "model-a"
        self.running = False
        self.messages: list[dict[str, Any]] = []
        self._row = row

    def to_dict(self) -> dict[str, Any]:
        if isinstance(self._row, Exception):
            raise self._row
        return self._row or {}


class _State:
    def __init__(self, *slots: _Slot) -> None:
        self._slots = {slot.key: slot for slot in slots}

    def get_slot(self, key: str) -> _Slot | None:
        return self._slots.get(key)


def _callback(_consumed: bool = True) -> None:
    raise AssertionError("a status read called a consumption callback")


async def _irreversible() -> None:
    raise AssertionError("a status read called a consumption callback")


def _status(slot: _Slot) -> dict[str, Any]:
    status = ChatSlotSDK(APP).status(_State(slot), slot.key)
    assert status is not None
    return status


# ── the model pick generation ───────────────────────────────────────────────


def test_a_deliberate_pick_moves_the_generation_and_is_no_runtime_write():
    slot = _Slot()
    slot._model_pick_gen = 3
    slot._model_runtime_pick_gen = 2
    status = _status(slot)
    assert (status["model_pick_generation"], status["model_pick_by_runtime"]) == (3, False)


def test_a_generation_the_runtime_stamped_reads_as_the_runtimes():
    slot = _Slot()
    slot._model_pick_gen = 4
    slot._model_runtime_pick_gen = 4
    assert model_pick_state(slot) == (4, True)
    status = _status(slot)
    assert (status["model_pick_generation"], status["model_pick_by_runtime"]) == (4, True)
    # A pick after the runtime's write is a pick again.
    slot._model_pick_gen = 5
    assert model_pick_state(slot) == (5, False)


def test_a_slot_with_no_generation_answers_none_and_no_runtime_write():
    slot = _Slot()
    slot._model_runtime_pick_gen = None
    assert model_pick_state(slot) == (None, False)
    status = _status(slot)
    assert (status["model_pick_generation"], status["model_pick_by_runtime"]) == (None, False)


@pytest.mark.parametrize("generation", [True, "3", 3.0, None])
def test_a_generation_that_is_not_an_integer_answers_none(generation):
    slot = _Slot()
    slot._model_pick_gen = generation
    slot._model_runtime_pick_gen = generation
    assert model_pick_state(slot) == (None, False)


# ── the withheld verdict ────────────────────────────────────────────────────


def test_the_withheld_verdict_is_the_rows_answer():
    assert "model_withheld" in STATUS_ROW_FIELDS
    for verdict in (True, False, None):
        assert _status(_Slot(row={"model_withheld": verdict}))["model_withheld"] is verdict


def test_a_row_that_cannot_be_built_leaves_the_verdict_unknown():
    slot = _Slot(row=RuntimeError("row failed"))
    slot._model_pick_gen = 1
    status = slot_status(slot)
    assert status["model_withheld"] is None
    # The pick fields are the slot's own attributes, read whatever the row does.
    assert status["model_pick_generation"] == 1


# ── the queued retry ────────────────────────────────────────────────────────


def test_a_retry_carrying_consumption_callbacks_is_named_and_not_handed_over():
    slot = _Slot()
    slot._queue = [
        {"id": "q1", "content": SECRET},
        {"id": "q2", "content": SECRET, "_on_consumed": _callback},
    ]
    status = _status(slot)
    assert status["retry_queued"] is True
    assert SECRET not in repr(status)
    assert "_callback" not in repr(status) and "q2" not in repr(status)


def test_an_irreversible_consumption_callback_alone_counts():
    slot = _Slot()
    slot._queue = [{"content": SECRET, "_on_irreversibly_consumed": _irreversible}]
    assert retry_queued(slot) is True


def test_plain_queued_messages_are_no_retry():
    slot = _Slot()
    slot._queue = [
        {"content": SECRET},
        {"content": SECRET, "kind": "cron", "_on_consumed": None},
        "not an entry",
    ]
    assert retry_queued(slot) is False
    assert _status(slot)["retry_queued"] is False


@pytest.mark.parametrize("queue", [None, (), {"_on_consumed": _callback}])
def test_a_slot_without_a_queue_list_answers_no_retry(queue):
    slot = _Slot()
    if queue is not None:
        slot._queue = queue
    assert retry_queued(slot) is False


# ── the fields, together ────────────────────────────────────────────────────


def test_the_status_of_a_slot_without_any_of_them_answers_none_and_false():
    status = _status(_Slot())
    assert status["model_pick_generation"] is None
    assert status["model_pick_by_runtime"] is False
    assert status["retry_queued"] is False
    assert status["model_withheld"] is None


def test_a_slot_the_app_does_not_own_answers_no_status_at_all():
    slot = _Slot()
    slot._app = "another"
    slot._model_pick_gen = 9
    slot._queue = [{"content": SECRET, "_on_consumed": _callback}]
    assert ChatSlotSDK(APP).status(_State(slot), slot.key) is None


# ── the gateway's own slot, its writers and the status together ─────────────


@pytest.fixture
def real_slot(tmp_path, monkeypatch):
    """A slot of the gateway's own registry, stamped with the app, and its state."""
    from chat_test_helpers import _make_state

    # The picker's id rule and the session reset are the set_model tests' subject;
    # here they only have to let the pick land.
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_handlers._model_rejected_reason", lambda model, **_kw: None
    )
    monkeypatch.setattr(
        "kiro_crew.dashboard.session_control.arm_model_switch_reset", lambda state, slot: None
    )
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot(name=f"{APP}-worker", app=APP)
    return state, slot


def test_the_gateways_slot_answers_each_field_from_its_own_writers(real_slot):
    state, slot = real_slot
    sdk = ChatSlotSDK(APP)

    def read() -> dict[str, Any]:
        status = sdk.status(state, slot.key)
        assert status is not None
        return {
            field: status[field]
            for field in (
                "model_pick_generation",
                "model_pick_by_runtime",
                "model_withheld",
                "retry_queued",
            )
        }

    start = read()
    assert start == {
        "model_pick_generation": 0,
        "model_pick_by_runtime": False,
        "model_withheld": None,
        "retry_queued": False,
    }
    # The app's own pick, through set_model.
    assert sdk.set_model(state, slot, "probe-model-a") == ""
    assert read()["model_pick_generation"] == 1
    assert read()["model_pick_by_runtime"] is False
    # The provider switch's own write, as server_runtime/config_watch.py makes it.
    slot.model = ""
    slot._model_pick_gen += 1
    slot._model_runtime_pick_gen = slot._model_pick_gen
    assert (read()["model_pick_generation"], read()["model_pick_by_runtime"]) == (2, True)
    # A person's pick after it, and the session's verdict on that model.
    slot.model = "probe-model-b"
    slot._model_pick_gen += 1
    slot.record_model_withheld(True)
    assert read()["model_pick_by_runtime"] is False
    assert read()["model_withheld"] is True
    # The runner's retry of a message sent with a consumption callback.
    fired: list[bool] = []
    slot.queue_insert(0, SECRET, on_consumed=fired.append)
    assert read()["retry_queued"] is True
    assert SECRET not in repr(sdk.status(state, slot.key))
    slot.queue_pop(0)
    assert read()["retry_queued"] is False
    assert fired == []
