"""``ctx.chat_slots.slots`` and ``status``: an app lists its own slots and reads their state.

An app with many worker slots needs the list of the ones it holds and, for each, whether
it is busy, queued or waiting on someone (App Kit seam level 24), without walking the
gateway's slot registry by key prefix or reading a slot's private attributes. What
these tests pin is that the list and the status reach only slots stamped with the app's
name, and that a status never carries a row's text.
"""

from __future__ import annotations

from typing import Any

import pytest

from kiro_crew.apps.chat_slot_sdk import ChatSlotSDK
from kiro_crew.apps.chat_slot_status import STATUS_ROW_FIELDS, slot_status

APP = "slot-probe"
SECRET = "the transcript text an app must not read through a status"


class _Slot:
    def __init__(self, key: str, app: str | None, *, row: Any = None) -> None:
        self.key = key
        if app is not None:
            self._app = app
        self.agent = "reviewer"
        self.workspace = "team"
        self.model = ""
        self.running = False
        self.messages = [{"role": "user", "content": SECRET}, {"role": "assistant"}]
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


def test_slots_lists_only_the_slots_stamped_with_the_app():
    mine = _Slot(f"{APP}-a", APP)
    also_mine = _Slot(f"{APP}-b", APP)
    longer_name = _Slot(f"{APP}-tools-c", f"{APP}-tools")
    persons_chat = _Slot(f"{APP}-d", None)
    other = _Slot("chat-1-1", "")
    state = _State(mine, longer_name, persons_chat, other, also_mine)
    assert ChatSlotSDK(APP).slots(state) == [mine, also_mine]


def test_slots_is_empty_on_a_state_without_a_registry():
    assert ChatSlotSDK(APP).slots(object()) == []


def test_status_carries_the_rows_state_and_no_row_text():
    row = {field: f"value-{field}" for field in STATUS_ROW_FIELDS}
    row.update({"messages": [{"content": SECRET}], "last_message": SECRET, "title": SECRET})
    slot = _Slot(f"{APP}-a", APP, row=row)
    status = ChatSlotSDK(APP).status(_State(slot), slot.key)
    assert status is not None
    assert SECRET not in repr(status)
    assert {field: status[field] for field in STATUS_ROW_FIELDS} == {
        field: f"value-{field}" for field in STATUS_ROW_FIELDS
    }
    assert (status["agent"], status["workspace"], status["model"]) == ("reviewer", "team", "")
    assert status["roles"] == ["user", "assistant"]
    assert status["key"] == slot.key
    assert status["window_pending"] is False


def test_a_status_whose_row_cannot_be_built_falls_back_to_running_alone():
    slot = _Slot(f"{APP}-a", APP, row=RuntimeError("row failed"))
    slot.running = True
    status = slot_status(slot)
    assert status["running"] is True
    assert all(status[field] is None for field in STATUS_ROW_FIELDS if field != "running")


@pytest.mark.parametrize("owner", [None, f"{APP}-tools", "another"])
def test_status_answers_nothing_for_a_slot_the_app_does_not_own(owner):
    slot = _Slot(f"{APP}-a", owner, row={"running": True})
    assert ChatSlotSDK(APP).status(_State(slot), slot.key) is None


def test_status_answers_nothing_for_a_key_with_no_live_slot():
    assert ChatSlotSDK(APP).status(_State(), f"{APP}-gone") is None


def test_status_refuses_a_key_outside_the_apps_prefix():
    with pytest.raises(ValueError):
        ChatSlotSDK(APP).status(_State(), "chat-1-1")


class _RestoredSlot(_Slot):
    """A restored sidebar row: reading ``messages`` would load its transcript from disk."""

    window_pending = True

    @property
    def messages(self) -> list[dict[str, Any]]:  # type: ignore[override]
        raise AssertionError("a status read loaded the transcript window")

    @messages.setter
    def messages(self, value: list[dict[str, Any]]) -> None:
        self._held = value

    def loaded_messages(self) -> list[dict[str, Any]]:
        return []


def test_status_never_loads_a_restored_rows_window():
    slot = _RestoredSlot(f"{APP}-a", APP, row={"running": False})
    status = ChatSlotSDK(APP).status(_State(slot), slot.key)
    assert status is not None
    assert (status["roles"], status["window_pending"]) == ([], True)


def test_status_reads_roles_from_the_rows_held_in_memory():
    slot = _Slot(f"{APP}-a", APP, row={})
    slot.loaded_messages = lambda: [{"role": "user"}, {"role": "tool"}]  # type: ignore[attr-defined]
    assert ChatSlotSDK(APP).status(_State(slot), slot.key)["roles"] == ["user", "tool"]
