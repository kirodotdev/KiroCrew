"""``ctx.chat_slots.open(memory_mode=)``: a new slot's memory mode, stamped as the route stamps it.

An app that opens its own chat slot may name its memory mode (App Kit seam level 102), as
``POST /api/chat/slots`` takes ``memory_mode``. What these tests pin is the vocabulary
(``normal`` is ``persistent``), that an unknown value creates nothing, that an omitted
mode leaves the call as it was, and that an existing slot keeps the mode it has.
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import Any

import pytest

from kiro_crew.apps.chat_slot_sdk import ChatSlotSDK

APP = "slot-probe"
KEY = f"{APP}-job-1"


class _Slot:
    def __init__(self, key: str, app: str, fields: dict[str, Any]) -> None:
        self.key = key
        self._app = app
        self.project = ""
        self.memory_mode = fields.get("memory_mode", "persistent")


class _State:
    def __init__(self) -> None:
        self._slots: dict[str, _Slot] = {}
        self.conversation_log = None
        self.created: list[dict[str, Any]] = []

    def get_slot(self, key: str) -> _Slot | None:
        return self._slots.get(key)

    def get_or_create_slot(self, *, name: str, app: str = "", **fields: Any) -> _Slot:
        self.created.append({"name": name, "app": app, **fields})
        return self._slots.setdefault(name, _Slot(name, app, fields))

    def suspend_slots_push(self) -> Any:
        return contextlib.nullcontext()


def _open(state: _State, **kwargs: Any) -> tuple[Any, bool]:
    return asyncio.run(asyncio.wait_for(ChatSlotSDK(APP).open(state, KEY, **kwargs), 30.0))


@pytest.mark.parametrize(
    ("asked", "stamped"),
    [
        ("normal", "persistent"),
        ("persistent", "persistent"),
        ("incognito", "incognito"),
        ("temporary", "temporary"),
    ],
)
def test_a_new_slot_is_stamped_with_the_named_mode(asked, stamped):
    state = _State()
    slot, created = _open(state, memory_mode=asked)
    assert created
    assert slot.memory_mode == stamped
    assert state.created == [{"name": KEY, "app": APP, "memory_mode": stamped}]


@pytest.mark.parametrize("omitted", [None, ""])
def test_an_omitted_mode_leaves_the_call_as_it_was(omitted):
    state = _State()
    _open(state, memory_mode=omitted)
    assert state.created == [{"name": KEY, "app": APP}]


@pytest.mark.parametrize("bad", ["forever", "Incognito", "private"])
def test_an_unknown_mode_is_refused_and_creates_nothing(bad):
    state = _State()
    with pytest.raises(ValueError, match="memory_mode must be one of"):
        _open(state, memory_mode=bad)
    assert state.created == []


def test_a_mode_that_is_not_a_string_is_refused_and_creates_nothing():
    state = _State()
    with pytest.raises(ValueError, match="memory_mode must be a string"):
        _open(state, memory_mode=1)
    assert state.created == []


def test_an_existing_slot_keeps_its_mode():
    state = _State()
    _open(state, memory_mode="incognito")
    slot, created = _open(state, memory_mode="persistent")
    assert not created
    assert slot.memory_mode == "incognito"
    assert len(state.created) == 1


@pytest.mark.parametrize("mode", ["incognito", "temporary"])
def test_the_gateways_real_state_mints_a_restricted_slot(tmp_path, mode):
    """Against the real slot store: the slot is born in the mode, and is restricted."""
    from chat_test_helpers import _make_state

    state = _make_state(tmp_path)
    slot, created = _open(state, memory_mode=mode)
    assert created
    assert slot.memory_mode == mode
    assert slot.is_restricted
    assert slot._app == APP
