"""The ``[TURN METER]`` line: the bounded chat turn's time limit, as facts.

The gateway stops a dashboard chat turn at a time limit the model never saw. These
tests pin how the line states the limit, the time used and when it runs out, that a
reading it cannot state gives no line and never fails the turn, that
``session.turn_meter`` turns it on (it is off by default), and that the reading is the deadline of the
bounded turn that owns the slot, never one a bare turn inherited.
"""

from __future__ import annotations

import asyncio
import contextvars
import gc
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from chat_test_helpers import _make_state, drain_background_tasks
from loop_clock_helpers import fake_clock

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.loader_builders import _build_session_config
from kiro_crew.context_assembly import turn
from kiro_crew.context_assembly.turn import TurnTime
from kiro_crew.context_blocks import split_blocks
from kiro_crew.dashboard import chat_runner, turn_dispatch
from kiro_crew.dashboard.handlers.kas_app_calls import _clear_turn_budget

#: A Thursday at 10:00 UTC.
_NOW = 1767261600.0
_H = 3600.0
_M = "[TURN METER] "


@pytest.mark.parametrize(
    ("turn_time", "expected"),
    [
        pytest.param(
            TurnTime(4 * _H, 4 * _H - 23 * 60, _NOW),
            "turn time limit 4h, 23m used as of this message, runs out about 13:37 UTC",
            id="limit-used-end",
        ),
        pytest.param(
            TurnTime(24 * _H, 24 * _H - 20, _NOW),
            "turn time limit 24h, under 1m used as of this message, "
            "runs out about 2026-01-02 09:59 UTC",
            id="fresh-turn-ends-another-day",
        ),
        pytest.param(
            TurnTime(359, 359, _NOW),
            "turn time limit 5m 59s, under 1m used as of this message, runs out about 10:05 UTC",
            id="limit-with-seconds",
        ),
        pytest.param(
            TurnTime(_H + 5, _H + 5, _NOW),
            "turn time limit 1h 5s, under 1m used as of this message, runs out about 11:00 UTC",
            id="hours-and-seconds",
        ),
        pytest.param(
            TurnTime(1.5 * _H, 1.5 * _H - 119, _NOW),
            "turn time limit 1h 30m, 1m used as of this message, runs out about 11:28 UTC",
            id="used-floored",
        ),
        pytest.param(
            TurnTime(_H, 2 * _H, _NOW),
            "turn time limit 1h, under 1m used as of this message, runs out about 11:00 UTC",
            id="remaining-capped-at-limit",
        ),
        # The time the message took to build after the reading counts as used.
        pytest.param(
            TurnTime(_H, _H, _NOW - 150),
            "turn time limit 1h, 2m used as of this message, runs out about 10:57 UTC",
            id="build-time-counts",
        ),
        pytest.param(TurnTime(_H, 60, _NOW - 61), "", id="ran-out-while-building"),
        pytest.param(TurnTime(_H, _H, float("nan")), "", id="nan-reading-time"),
        pytest.param(None, "", id="no-reading"),
        pytest.param(TurnTime(0, 60, _NOW), "", id="zero-limit"),
        pytest.param(TurnTime(float("nan"), 60, _NOW), "", id="nan-limit"),
        pytest.param(TurnTime(_H, 0, _NOW), "", id="no-time-left"),
        pytest.param(TurnTime(_H, -5, _NOW), "", id="past-the-deadline"),
        pytest.param(TurnTime(_H, float("nan"), _NOW), "", id="nan-remaining"),
        pytest.param(TurnTime(_H, float("inf"), _NOW), "", id="infinite-remaining"),
    ],
)
def test_the_line_states_the_turn_clock(turn_time: TurnTime | None, expected: str) -> None:
    line = turn.turn_meter_line(turn_time, monotonic_now=_NOW, wall_now=_NOW)

    assert line == (f"{_M}{expected}\n\n" if expected else "")


def test_the_line_is_its_own_block() -> None:
    line = turn.turn_meter_line(TurnTime(_H, _H, _NOW), monotonic_now=_NOW, wall_now=_NOW)

    # Its own line and separator, and no text the assembly appends after it.
    assert split_blocks(line + "unmarked note\n").get("turn_meter") == len(line)


@pytest.fixture
def meter_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(turn, "turn_meter_on", lambda: True)


def _at(monkeypatch: pytest.MonkeyPatch, monotonic: float, wall: float = _NOW) -> None:
    clock = SimpleNamespace(monotonic=lambda: monotonic, time=lambda: wall)
    monkeypatch.setattr(turn, "_time", clock)


@pytest.mark.usefixtures("meter_on")
class TestThePart:
    def test_it_states_the_turn_it_is_given_at_the_build(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Three minutes of build on the turn's clock, while the wall clock stepped back.
        _at(monkeypatch, monotonic=500.0 + 180, wall=_NOW - 60)

        assert turn.turn_meter_part(turn_time=TurnTime(_H, _H, 500.0)) == (
            f"{_M}turn time limit 1h, 3m used as of this message, runs out about 10:56 UTC\n\n"
        )

    def test_a_run_given_no_turn_time_gets_no_line(self) -> None:
        assert turn.turn_meter_part(turn_time=None) == ""

    @pytest.mark.parametrize(
        ("turn_time", "now"),
        [
            pytest.param(TurnTime(float("inf"), 60, _NOW), _NOW, id="infinite-limit"),
            pytest.param(TurnTime(_H, _H, 0.0), 1e300, id="end-past-the-calendar"),
        ],
    )
    def test_a_reading_it_cannot_format_costs_the_line_not_the_turn(
        self, monkeypatch: pytest.MonkeyPatch, turn_time: TurnTime, now: float
    ) -> None:
        with pytest.raises((ArithmeticError, OSError, ValueError)):
            turn.turn_meter_line(turn_time, monotonic_now=turn_time.read_at, wall_now=now)
        _at(monkeypatch, monotonic=turn_time.read_at, wall=now)

        assert turn.turn_meter_part(turn_time=turn_time) == ""


def test_the_setting_turns_it_on(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = KiroCrewConfig()
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: cfg))
    reading = TurnTime(_H, _H, time.monotonic())

    assert cfg.session.turn_meter is False
    assert turn.turn_meter_part(turn_time=reading) == ""
    cfg.session.turn_meter = True
    assert turn.turn_meter_part(turn_time=reading).startswith(_M)


def test_a_setting_that_cannot_be_read_costs_the_line(monkeypatch: pytest.MonkeyPatch) -> None:
    def unreadable(cls: object) -> KiroCrewConfig:
        raise OSError("config gone")

    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(unreadable))

    assert turn.turn_meter_part(turn_time=TurnTime(_H, _H, time.monotonic())) == ""


@pytest.mark.usefixtures("meter_on", "ample_host_resources")
def test_the_built_message_carries_it_before_the_request(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.context import ContextBuilder
    from kiro_crew.learn import LessonStore
    from kiro_crew.memory import MemoryStore
    from kiro_crew.skills import SkillsLoader

    builder = ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "ws"),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
        lessons=LessonStore(base_dir=tmp_path),
    )
    _at(monkeypatch, monotonic=500.0)
    message, _ = builder.build_message(
        "how long do I have?",
        is_new_session=False,
        session_key="dashboard:chat-1",
        turn_time=TurnTime(_H, _H, 500.0),
    )

    assert f"{_M}turn time limit 1h, under 1m used as of this message" in message
    assert message.index("[TURN METER]") < message.index("[CURRENT USER REQUEST")
    assert message.endswith("how long do I have?")


async def _in_bounded_turn(read: Any, limit: float = 600.0) -> Any:
    """Await *read(slot)* inside a ``_bounded_turn`` that owns *slot*, as a dispatch does."""
    slot = SimpleNamespace(task=None)
    wrapper = asyncio.ensure_future(turn_dispatch._bounded_turn(read(slot), limit))
    slot.task = wrapper
    return await wrapper


class TestTheTurnTime:
    def test_it_is_the_bounded_turns_own_deadline(self) -> None:
        async def body() -> tuple[TurnTime | None, TurnTime | None, TurnTime | None]:
            async def inside(slot: Any) -> tuple[TurnTime | None, TurnTime | None]:
                seen = turn_dispatch.bounded_turn_time(slot)
                # A KAS app's ask clears the deadline for the context it runs in.
                _clear_turn_budget()
                return seen, turn_dispatch.bounded_turn_time(slot)

            with fake_clock():
                seen, after_clear = await _in_bounded_turn(inside)
            return seen, after_clear, turn_dispatch.bounded_turn_time(SimpleNamespace(task=None))

        seen, after_clear, outside = asyncio.run(body())

        assert seen is not None
        assert seen.limit_secs == 600.0
        # The loop clock is frozen; only float rounding of its start value remains.
        assert seen.remaining_secs == pytest.approx(600.0, abs=1e-6)
        assert after_clear is None
        assert outside is None

    def test_a_child_task_of_the_turn_reads_it_too(self) -> None:
        # Shared Crew fair admission runs the turn's chat in a child task.
        async def inside(slot: Any) -> TurnTime | None:
            async def child() -> TurnTime | None:
                return turn_dispatch.bounded_turn_time(slot)

            return await asyncio.create_task(child())

        async def body() -> TurnTime | None:
            with fake_clock():
                return await _in_bounded_turn(inside)

        seen = asyncio.run(body())

        assert seen is not None
        assert seen.limit_secs == 600.0

    @pytest.mark.parametrize("in_child", [False, True], ids=["inline", "in-a-child-task"])
    def test_a_bare_turn_started_inside_one_states_no_limit(self, in_child: bool) -> None:
        # An idle slot's enqueue_or_run_prompt starts the turn as a bare slot.task,
        # which inherits the launching turn's deadline but runs under no limit.
        async def inside(launching_slot: Any) -> TurnTime | None:
            slot = SimpleNamespace(task=None)

            async def bare() -> TurnTime | None:
                if not in_child:
                    return turn_dispatch.bounded_turn_time(slot)

                async def child() -> TurnTime | None:
                    return turn_dispatch.bounded_turn_time(slot)

                return await asyncio.create_task(child())

            slot.task = asyncio.create_task(bare())
            return await slot.task

        async def body() -> TurnTime | None:
            with fake_clock():
                return await _in_bounded_turn(inside)

        assert asyncio.run(body()) is None

    def test_a_queued_turn_reads_the_deadline_armed_at_its_permit(self) -> None:
        async def body() -> TurnTime | None:
            with fake_clock() as clock:

                async def inside(slot: Any) -> TurnTime | None:
                    start_limit = turn_dispatch.hold_turn_limit()
                    await clock.advance(120)
                    start_limit()
                    return turn_dispatch.bounded_turn_time(slot)

                return await _in_bounded_turn(inside)

        seen = asyncio.run(body())

        assert seen is not None
        assert seen.remaining_secs == pytest.approx(600.0, abs=1e-6)

    def test_the_owner_is_restored_after_the_turn(self) -> None:
        async def body() -> tuple[object, object]:
            with fake_clock():
                # Awaited directly, so the turn's set lands in this context.
                inside = await turn_dispatch._bounded_turn(_owner(), 600.0)
            return inside, turn_dispatch._TURN_TASK.get()

        async def _owner() -> object:
            return turn_dispatch._TURN_TASK.get()

        inside, after = asyncio.run(body())

        assert inside is not None
        assert after is None

    def test_a_context_copied_in_the_turn_keeps_no_finished_turn_alive(self) -> None:
        # Each queued turn starts from its predecessor's context.
        async def body() -> contextvars.Context:
            held: dict[str, contextvars.Context] = {}

            async def inside(slot: Any) -> None:
                held["context"] = contextvars.copy_context()

            with fake_clock():
                await _in_bounded_turn(inside)
            return held["context"]

        context = asyncio.run(body())
        gc.collect()

        owner = context[turn_dispatch._TURN_TASK]
        assert owner is not None
        assert owner() is None

    def test_a_context_from_a_finished_turn_states_no_limit(self) -> None:
        async def body() -> TurnTime | None:
            held: dict[str, contextvars.Context] = {}

            async def inside(slot: Any) -> None:
                held["context"] = contextvars.copy_context()

            with fake_clock():
                await _in_bounded_turn(inside, limit=86400.0)
            await asyncio.sleep(0)
            gc.collect()

            async def read() -> TurnTime | None:
                return turn_dispatch.bounded_turn_time(SimpleNamespace(task=None))

            return await asyncio.get_running_loop().create_task(read(), context=held["context"])

        assert asyncio.run(body()) is None


@pytest.mark.parametrize(
    ("stored", "loaded"),
    [({}, False), ({"turn_meter": False}, False), ({"turn_meter": True}, True)],
)
def test_the_loader_reads_the_setting(stored: dict[str, Any], loaded: bool) -> None:
    assert _build_session_config(stored).turn_meter is loaded


@pytest.mark.asyncio
async def test_a_bounded_chat_turn_builds_its_message_with_its_turn_time(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.context import ContextBuilder
    from kiro_crew.memory import MemoryStore
    from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent
    from kiro_crew.skills import SkillsLoader

    builder = ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "workspace"),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
    )
    state = _make_state(tmp_path, context_builder=builder)
    state.context_builder.build_message = MagicMock(return_value=("task", None))
    state.context_builder.ensure_store = AsyncMock(return_value=object())
    provider = MagicMock()

    async def stream(*args: Any, **kwargs: Any) -> Any:
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="Done.")
        yield LLMEvent(kind=EVENT_COMPLETE)

    provider.stream = stream
    state.sessions.get_or_create = AsyncMock(return_value=(provider, True, False))
    state.sessions.consume_replay_suppression = MagicMock(return_value=False)
    state.sessions.consume_needs_reinjection = MagicMock(return_value=False)
    state.sessions.record_failure = AsyncMock()
    monkeypatch.setattr(chat_runner, "title_then_refresh", AsyncMock())
    monkeypatch.setattr(chat_runner, "generate_session_summary", AsyncMock())
    slot = state.get_or_create_slot("turn-meter")
    slot.append("user", "how long do I have?")

    wrapper = asyncio.ensure_future(
        turn_dispatch._bounded_turn(
            chat_runner._run_chat(state, slot, "how long do I have?"), 600.0
        )
    )
    slot.task = wrapper
    await asyncio.wait_for(wrapper, 30)
    await asyncio.wait_for(drain_background_tasks(state), 30)

    state.context_builder.build_message.assert_called()
    turn_time = state.context_builder.build_message.call_args.kwargs["turn_time"]
    assert isinstance(turn_time, TurnTime)
    assert turn_time.limit_secs == 600.0
