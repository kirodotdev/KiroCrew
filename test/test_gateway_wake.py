"""The idle wait every gateway turn of an idle chat shares (``dashboard.gateway_wake``).

Pinned with a real chat slot: the start runs once the chat is idle (no turn, no queued
message, no open approval, no Pause), once per kind and chat however often it is asked
for, not once nothing needs it or it is held, and never in a closed chat or a
stopping gateway. ``test_terminal_run_wake`` and ``test_card_continuation`` pin the two
turns built on it.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from chat_runner_coverage_helpers import _runner_state

from kiro_crew.dashboard import gateway_wake, mate_welcome
from kiro_crew.testing.wait import async_wait_until

KEY = "chat-1"
KIND = "card_result"


class _Chat:
    """A real slot, and what the wakes asked of it did."""

    def __init__(self, state: Any):
        self.state = state
        self.slot = state.get_or_create_slot(name=KEY)
        self.needed = True
        self.holds = False
        self.starts: list[str] = []
        self.held: list[str] = []

    def ask(self, kind: str = KIND) -> asyncio.Task[None] | None:
        return gateway_wake.start_when_idle(
            self.state,
            self.slot,
            kind=kind,
            still_needed=lambda: self.needed,
            held=lambda: self.holds,
            on_held=lambda: self.held.append(kind),
            start=lambda: self.starts.append(kind),
            settle=0,
            poll=0,
        )

    async def settle(self) -> None:
        await async_wait_until(
            lambda: not getattr(self.state, "_gateway_wakes", None),
            describe=lambda: "the wake",
        )


def _run(tmp_path: Any, monkeypatch: Any, scenario: Callable[[_Chat], Awaitable[None]]) -> _Chat:
    async def go() -> _Chat:
        state, _client = _runner_state(tmp_path)
        state.subagents = None
        chat = _Chat(state)
        monkeypatch.setattr(mate_welcome, "app_is_stopping", lambda _state: False)
        await scenario(chat)
        await chat.settle()
        return chat

    return asyncio.run(go())


async def _turns_pass(count: int = 20) -> None:
    for _ in range(count):
        await asyncio.sleep(0)


def test_an_idle_chat_starts_at_once(tmp_path, monkeypatch):
    async def scenario(chat):
        assert chat.ask() is not None

    assert _run(tmp_path, monkeypatch, scenario).starts == [KIND]


def test_a_running_turn_is_waited_for(tmp_path, monkeypatch):
    async def scenario(chat):
        release = asyncio.Event()
        chat.slot.task = asyncio.get_running_loop().create_task(release.wait())
        chat.ask()
        await _turns_pass()
        assert chat.starts == []
        release.set()

    assert _run(tmp_path, monkeypatch, scenario).starts == [KIND]


def test_a_queued_message_goes_first(tmp_path, monkeypatch):
    async def scenario(chat):
        chat.slot.queue_append("and then deploy")
        chat.ask()
        await _turns_pass()
        assert chat.starts == []
        # The message's own turn would take what the wake was for.
        chat.slot._queue.clear()
        chat.needed = False

    assert _run(tmp_path, monkeypatch, scenario).starts == []


def test_an_open_approval_is_waited_for(tmp_path, monkeypatch):
    async def scenario(chat):
        approval = asyncio.get_running_loop().create_future()
        chat.slot._approval_futures["req-1"] = approval
        chat.ask()
        await _turns_pass()
        assert chat.starts == [] and not approval.done()
        approval.set_result("approved")

    assert _run(tmp_path, monkeypatch, scenario).starts == [KIND]


def test_a_pause_is_waited_for(tmp_path, monkeypatch):
    paused = [True]
    monkeypatch.setattr("kiro_crew.crew_pause.holds_slot", lambda _slot: paused[0])

    async def scenario(chat):
        chat.ask()
        await _turns_pass()
        assert chat.starts == []
        paused[0] = False

    assert _run(tmp_path, monkeypatch, scenario).starts == [KIND]


def test_one_wake_per_kind_and_chat(tmp_path, monkeypatch):
    async def scenario(chat):
        release = asyncio.Event()
        chat.slot.task = asyncio.get_running_loop().create_task(release.wait())
        assert chat.ask() is not None
        assert gateway_wake.pending(chat.state, KIND, chat.slot)
        # Joined: the waiting wake covers it.
        assert chat.ask() is None
        # Another kind waits on its own.
        assert chat.ask("terminal_run") is not None
        release.set()

    chat = _run(tmp_path, monkeypatch, scenario)
    assert sorted(chat.starts) == sorted([KIND, "terminal_run"])


def test_a_wake_no_longer_needed_starts_nothing(tmp_path, monkeypatch):
    async def scenario(chat):
        chat.needed = False
        chat.ask()

    chat = _run(tmp_path, monkeypatch, scenario)
    assert chat.starts == [] and chat.held == []


def test_a_held_wake_says_so_and_starts_nothing(tmp_path, monkeypatch):
    async def scenario(chat):
        chat.holds = True
        chat.ask()

    chat = _run(tmp_path, monkeypatch, scenario)
    assert chat.starts == [] and chat.held == [KIND]


@pytest.mark.parametrize("gone", ["closing", "replaced", "stopping"])
def test_a_closed_chat_or_a_stopping_gateway_starts_nothing(tmp_path, monkeypatch, gone):
    async def scenario(chat):
        release = asyncio.Event()
        chat.slot.task = asyncio.get_running_loop().create_task(release.wait())
        chat.ask()
        if gone == "closing":
            chat.slot._closing = 1
        elif gone == "replaced":
            chat.state._slots.pop(KEY)
            chat.state.get_or_create_slot(name=KEY)
        else:
            monkeypatch.setattr(mate_welcome, "app_is_stopping", lambda _state: True)
        release.set()

    chat = _run(tmp_path, monkeypatch, scenario)
    assert chat.starts == [] and chat.held == []


def test_a_failing_look_ends_the_wake_and_a_new_call_starts_again(tmp_path, monkeypatch):
    async def scenario(chat):
        def broken() -> bool:
            raise RuntimeError("boom")

        gateway_wake.start_when_idle(
            chat.state,
            chat.slot,
            kind=KIND,
            still_needed=broken,
            held=lambda: False,
            on_held=lambda: None,
            start=lambda: chat.starts.append("never"),
            settle=0,
            poll=0,
        )
        await chat.settle()
        assert chat.ask() is not None

    assert _run(tmp_path, monkeypatch, scenario).starts == [KIND]
