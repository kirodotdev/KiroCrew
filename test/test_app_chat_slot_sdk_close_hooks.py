"""``ctx.chat_slots.set_close_hooks``: an app hears when a person closes one of its tabs.

An app whose tab is only the visible half of a worker it drives on a timer must stop
the worker when a person closes the tab, and take that stop back when the close then
fails; it registered both by private name in the teardown registry (App Kit seam
level 24). What these tests pin is that the seam registers the pair under the app's own
name only, so the gateway calls it for that app's slots and no other, that a plain
function and a coroutine function both serve, and that a hook that raises is reported
as the failure the close refuses on.

The real teardown registries run, emptied for each test.
"""

from __future__ import annotations

import asyncio
from functools import partial
from typing import Any

import pytest

from kiro_crew.apps import teardown
from kiro_crew.apps.chat_slot_sdk import ChatSlotSDK

APP = "slot-probe"
KEY = f"{APP}-crew-1"


@pytest.fixture(autouse=True)
def _empty_registries(_floor_monkeypatch):
    _floor_monkeypatch.setattr(teardown, "_SLOT_CLOSE_HOOKS", {})
    _floor_monkeypatch.setattr(teardown, "_SLOT_CLOSE_UNDO_HOOKS", {})


def _run(coro: Any) -> Any:
    return asyncio.run(asyncio.wait_for(coro, 30.0))


def test_the_pair_is_called_by_slot_key_for_the_apps_own_name_only():
    heard: list[tuple[str, str]] = []

    async def _closed(key: str) -> None:
        heard.append(("closed", key))

    def _undone(key: str) -> None:
        heard.append(("undone", key))

    ChatSlotSDK(APP).set_close_hooks(_closed, _undone)
    assert _run(teardown.notify_slot_closed(APP, KEY)) is True
    assert _run(teardown.notify_slot_close_undone(APP, KEY)) is True
    assert _run(teardown.notify_slot_closed("another-app", "another-app-x")) is True
    assert _run(teardown.notify_slot_closed(f"{APP}-tools", f"{APP}-tools-x")) is True
    assert heard == [("closed", KEY), ("undone", KEY)]


def test_a_partial_of_a_coroutine_function_is_awaited():
    heard: list[tuple[str, str]] = []

    async def _hook(key: str, *, root: str) -> None:
        heard.append((root, key))

    ChatSlotSDK(APP).set_close_hooks(partial(_hook, root="r1"), partial(_hook, root="r2"))
    _run(teardown.notify_slot_closed(APP, KEY))
    assert heard == [("r1", KEY)]


def test_a_hook_that_raises_is_the_failure_the_close_refuses_on():
    async def _broken(key: str) -> None:
        raise OSError("could not record the stop")

    ChatSlotSDK(APP).set_close_hooks(_broken, _broken)
    assert _run(teardown.notify_slot_closed(APP, KEY)) is False
    assert _run(teardown.notify_slot_close_undone(APP, KEY)) is False


def test_registering_again_replaces_the_pair():
    heard: list[str] = []
    sdk = ChatSlotSDK(APP)
    sdk.set_close_hooks(lambda key: heard.append("first"), lambda key: None)
    sdk.set_close_hooks(lambda key: heard.append("second"), lambda key: None)
    _run(teardown.notify_slot_closed(APP, KEY))
    assert heard == ["second"]


def test_clearing_drops_both_hooks():
    heard: list[str] = []
    sdk = ChatSlotSDK(APP)
    sdk.set_close_hooks(lambda key: heard.append("closed"), lambda key: heard.append("undone"))
    sdk.clear_close_hooks()
    assert _run(teardown.notify_slot_closed(APP, KEY)) is True
    assert _run(teardown.notify_slot_close_undone(APP, KEY)) is True
    assert heard == []


@pytest.mark.parametrize("pair", [(None, lambda key: None), (lambda key: None, "not callable")])
def test_a_pair_missing_either_hook_is_refused_and_registers_nothing(pair):
    with pytest.raises(TypeError):
        ChatSlotSDK(APP).set_close_hooks(*pair)
    assert teardown._SLOT_CLOSE_HOOKS == {}
    assert teardown._SLOT_CLOSE_UNDO_HOOKS == {}


def test_uninstall_forgets_a_pair_the_seam_registered():
    ChatSlotSDK(APP).set_close_hooks(lambda key: None, lambda key: None)
    teardown.forget_app_hooks(APP)
    assert APP not in teardown._SLOT_CLOSE_HOOKS
    assert APP not in teardown._SLOT_CLOSE_UNDO_HOOKS
