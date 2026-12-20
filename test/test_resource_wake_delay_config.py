"""The resource-wake coalescing window is a config key; 0 delivers each update at once.

``mcp_gateway.resource_subscriptions.wake_window_secs`` replaces the hardcoded 60 s.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from steer_requeue_helpers import _running_slot
from test_mcp_resource_subscription_wake import (  # noqa: F401 -- fixtures ride along
    DAY,
    SLOT,
    _close_windows,
    _ManualSleep,
    _no_active_service,
    _record,
    _service,
    _Turns,
    _updated,
    state,
    turns,
)

from kiro_crew.config.integration_sections import McpResourceSubscriptionsConfig
from kiro_crew.dashboard import resource_wakes as rw
from kiro_crew.testing.wait import async_wait_until


def test_the_config_key_defaults_to_the_old_window() -> None:
    assert McpResourceSubscriptionsConfig().wake_window_secs == rw.COALESCE_WINDOW_SECS == 60.0


def test_a_saved_window_reaches_the_loaded_config() -> None:
    from kiro_crew.config.section_builders import _build_mcp_gateway_config

    def load(subs: dict) -> float:
        built = _build_mcp_gateway_config({"resource_subscriptions": subs})
        return built.resource_subscriptions.wake_window_secs

    assert load({"wake_window_secs": 0}) == 0.0
    assert load({"wake_window_secs": 5}) == 5.0
    assert load({}) == 60.0


@pytest.mark.asyncio
@pytest.mark.parametrize("window", [0.0, rw.COALESCE_WINDOW_SECS])
async def test_an_owed_wake_waits_the_retry_floor_even_with_a_zero_window(
    tmp_path: Path, state: Any, turns: _Turns, window: float  # noqa: F811 -- imported fixtures
) -> None:
    """A full queue under a 0 window must not retry at once, in a loop."""
    service = await _service(tmp_path, _record())
    slot = _running_slot(state, SLOT)
    sleep = _ManualSleep()
    dispatcher = rw.ResourceWakeDispatcher(
        service, lambda: state, window_secs=window, today=lambda: DAY, sleep=sleep
    )

    dispatcher.handle(_updated())
    with patch("kiro_crew.dashboard.slot_queue_repository.MAX_LIVE_QUEUE_ENTRIES", 0):
        await _close_windows(dispatcher, sleep)
    assert slot._queue == []
    await async_wait_until(
        lambda: sleep.waiting() == 1, describe=lambda: f"{sleep.waiting()} retry sleeps"
    )
    first, retry = (secs for secs, _ in sleep.calls)
    assert first == window
    assert retry > 0, "the owed wake retried with no wait"
    assert retry == max(window, rw.OWED_RETRY_SECS)

    await _close_windows(dispatcher, sleep)
    assert len(slot._queue) == 1
    await dispatcher.close()


@pytest.mark.asyncio
async def test_an_update_during_a_fire_keeps_the_retry_floor_with_a_zero_window(
    tmp_path: Path, state: Any, turns: _Turns  # noqa: F811 -- imported fixtures
) -> None:
    """An update that lands mid-fire merges into the owed wake; the floor still holds."""
    service = await _service(tmp_path, _record())
    slot = _running_slot(state, SLOT)
    sleep = _ManualSleep()
    dispatcher = rw.ResourceWakeDispatcher(
        service, lambda: state, window_secs=0.0, today=lambda: DAY, sleep=sleep
    )
    real_deliver = rw.session_deliver.deliver

    async def deliver_with_an_update(*args: Any, **kwargs: Any) -> Any:
        dispatcher.handle(_updated())
        return await real_deliver(*args, **kwargs)

    dispatcher.handle(_updated())
    with (
        patch("kiro_crew.dashboard.slot_queue_repository.MAX_LIVE_QUEUE_ENTRIES", 0),
        patch.object(rw.session_deliver, "deliver", deliver_with_an_update),
    ):
        await _close_windows(dispatcher, sleep)
    assert slot._queue == []
    await async_wait_until(
        lambda: sleep.waiting() == 1, describe=lambda: f"{sleep.waiting()} retry sleeps"
    )
    first, retry = (secs for secs, _ in sleep.calls)
    assert first == 0.0
    assert retry >= rw.OWED_RETRY_SECS, "an update mid-fire retried at the update rate"
    await dispatcher.close()


def test_a_negative_saved_window_falls_back_to_the_default() -> None:
    from kiro_crew.config.section_builders import _build_mcp_gateway_config

    built = _build_mcp_gateway_config({"resource_subscriptions": {"wake_window_secs": -5}})
    assert built.resource_subscriptions.wake_window_secs == 60.0
