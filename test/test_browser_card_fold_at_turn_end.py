"""The live browser card folds with the turn that opened it, whatever frame ends it.

A ``/prompts get <name>`` turn runs the saved prompt as a nested ``_run_chat``
at depth 1 and hands that frame the turn's tail, so the outer frame runs none.
``_end_turn_tail`` must fold the card from the frame that ends the turn: the
top-level frame, the ``/prompts get`` re-entry, or a monitor wake that reached
the provider. A monitor wake its gates refused folds nothing.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from chat_regenerate_cov80_helpers import state_fixture  # noqa: F401
from chat_runner_coverage_helpers import _drive, _runner_state, _set_stream, _slot

from kiro_crew.browser_harness import live_hub as lh
from kiro_crew.dashboard import chat_runner
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent

pytestmark = pytest.mark.asyncio


class _Published:
    """The hub's owner-only publish, recorded."""

    def __init__(self) -> None:
        self.states: list[str] = []

    async def __call__(self, _event: str, payload: dict[str, Any]) -> None:
        self.states.append(payload.get("state", ""))


@pytest.fixture
def hub():
    """A fresh gateway hub, bound to a recording publish, as ``get_live_hub`` returns it."""
    lh.reset_live_hub()
    h = lh.get_live_hub()
    published = _Published()
    h.bind(published, None)
    yield h, published
    lh.reset_live_hub()


def _open_card(h: lh.LiveHub, key: str) -> None:
    """What the turn's first ``browser`` op does: open the card's turn, show it live."""
    h.turn_started(key, "turn-1")
    h.set_state(key, lh.STATE_LIVE)


async def _settled(h: lh.LiveHub) -> None:
    while h._tasks:
        await asyncio.gather(*list(h._tasks), return_exceptions=True)
        # A gather of done tasks does not yield; let their discard callbacks run.
        await asyncio.sleep(0)


def _exit(
    *,
    depth: int = 0,
    monitor_wake: bool = False,
    reached_provider: bool = False,
):
    turn_exit = chat_runner._TurnExit()
    turn_exit.depth = depth
    turn_exit.monitor_wake = monitor_wake
    turn_exit.reached_provider = reached_provider
    return turn_exit


@pytest.mark.parametrize(
    "depth,monitor_wake,reached_provider,folds",
    [
        pytest.param(0, False, True, True, id="top_level_turn"),
        pytest.param(0, False, False, True, id="top_level_turn_refused_before_the_provider"),
        pytest.param(1, False, True, True, id="prompts_get_reentry"),
        pytest.param(1, False, False, True, id="prompts_get_reentry_refused_before_the_provider"),
        pytest.param(1, True, True, True, id="monitor_wake_that_reached_the_provider"),
        pytest.param(1, True, False, False, id="monitor_wake_its_gates_refused"),
        pytest.param(0, True, False, True, id="depth_0_final_monitor_wake"),
    ],
)
async def test_the_frame_that_ends_the_turn_folds_the_card(
    state, hub, depth, monitor_wake, reached_provider, folds
) -> None:
    h, published = hub
    slot = state.get_or_create_slot("s1")
    _open_card(h, slot.key)
    turn_exit = _exit(depth=depth, monitor_wake=monitor_wake, reached_provider=reached_provider)
    with patch.object(chat_runner, "_hand_off_queue", new=AsyncMock()):
        await chat_runner._end_turn_tail(state, slot, turn_exit)
    await _settled(h)
    sess = h.get(slot.key)
    assert sess.ended is folds
    assert (sess.state == lh.STATE_DONE) is folds
    assert (lh.STATE_DONE in published.states) is folds


async def test_a_nested_turn_without_a_card_is_a_no_op(state, hub) -> None:
    h, published = hub
    slot = state.get_or_create_slot("s1")
    with patch.object(chat_runner, "_hand_off_queue", new=AsyncMock()):
        await chat_runner._end_turn_tail(state, slot, _exit(depth=1, reached_provider=True))
    assert h.get(slot.key) is None
    assert published.states == []


# ── through the real turn runner ──


def _saved_prompt(text: str):
    return patch.object(chat_runner, "_resolve_prompt_mention", return_value=(text, "ok", ""))


async def _run(tmp_path, h: lh.LiveHub, message: str, *, card_seen: list[bool] | None = None):
    state, client = _runner_state(tmp_path)
    slot = _slot()
    _open_card(h, slot.key)
    _set_stream(
        client,
        [
            LLMEvent(kind=EVENT_TEXT_CHUNK, text="checked"),
            LLMEvent(kind=EVENT_COMPLETE, stop_reason="end_turn"),
        ],
    )
    if card_seen is not None:
        stream = client.stream

        async def _watching(*args: Any, **kwargs: Any):
            # Still inside the turn: the card must not have folded yet.
            card_seen.append(h.get(slot.key).ended)
            async for ev in stream(*args, **kwargs):
                yield ev

        client.stream = _watching
    with patch.object(
        lh.LiveHub, "turn_ended", autospec=True, side_effect=lh.LiveHub.turn_ended
    ) as ended:
        await _drive(state, slot, message)
    await _settled(h)
    return state, client, slot, ended


async def test_a_prompts_get_turn_folds_the_card_it_opened(tmp_path, hub) -> None:
    """The repro: the provider gets the expanded prompt, the turn ends, the card folds."""
    h, published = hub
    seen: list[bool] = []
    with _saved_prompt("check the card"):
        state, client, slot, ended = await _run(
            tmp_path, h, "/prompts get card-check", card_seen=seen
        )
    state.sessions.get_or_create.assert_awaited()
    assert seen and seen[0] is False
    sess = h.get(slot.key)
    assert sess.ended is True
    assert sess.state == lh.STATE_DONE
    assert lh.STATE_DONE in published.states
    assert ended.call_count == 1


async def test_a_top_level_turn_folds_the_card_once(tmp_path, hub) -> None:
    h, published = hub
    seen: list[bool] = []
    _state, _client, slot, ended = await _run(tmp_path, h, "check the card", card_seen=seen)
    assert seen and seen[0] is False
    assert h.get(slot.key).ended is True
    assert published.states.count(lh.STATE_DONE) == 1
    assert ended.call_count == 1
