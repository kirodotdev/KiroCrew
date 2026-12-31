"""A message the events shim holds: how long it waits, and what ends the wait early.

A session that cannot take a message leaves it with the shim, which asks again on a
wait that doubles from ``RETRY_FIRST_SECS`` to ``RETRY_CAP_SECS``. Two rules keep a
busy chat from costing more than its own turns:

* the wait starts again from the short value after every message the session took;
* a wait behind a running turn ends when that turn ends.

A hold with no running turn (a closed or paused session, a live grant) still waits
the grown value out, and a Stop press is answered on the short timer throughout.
The auto events shim (an MCP event's wake) and Bot messaging's routed queue keep
the same two waits.

Time is the loop's own clock, stepped by ``loop_clock_helpers.FakeClock``: no test
here waits real seconds.
"""

from __future__ import annotations

import asyncio
import contextlib
import sys
from collections import Counter
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from chat_runner_coverage_helpers import _complete, _quiet_sel, _runner_state, _slot
from loop_clock_helpers import FakeClock, fake_clock

from kiro_crew.acp.types import EVENT_TEXT_CHUNK
from kiro_crew.channel_host import (
    auto_boot,
    boot,
    bot_messaging,
    bot_messaging_boot,
    deliver,
    host,
    routing,
    settings,
    shim,
)
from kiro_crew.config.loader_config import KiroCrewConfig
from kiro_crew.dashboard.resource_wakes import slot_key_for
from kiro_crew.providers.base import LLMEvent
from kiro_crew.testing.wait import async_wait_until, await_until

#: One step of the fake clock. A binary fraction, so stepped times add up exactly
#: and every timer the shim arms falls on a step.
_STEP = 1 / 64
#: How long each stand-in turn runs.
_TURN_SECS = 4.0


async def _pass(clock: FakeClock, seconds: float) -> None:
    """Let *seconds* pass on the fake clock, one step and one turn of the loop at a time."""
    for _ in range(round(seconds / _STEP)):
        await clock.advance(_STEP)


def _event(cursor: int, kind: str = "message") -> dict[str, Any]:
    return {
        "eventId": f"chat:bot-main:{cursor}",
        "name": "message.received",
        "cursor": str(cursor),
        "data": {
            "channel_type": "chat",
            "conversation_id": "C1",
            "thread_id": "",
            "message_id": f"m{cursor}",
            "user_id": "U1",
            "text": f"hello {cursor}",
            "kind": kind,
        },
    }


class _Server:
    """What the shim streams: *count* messages waiting from the first open on, and the
    Stop presses a test adds. A stream with nothing new stays open, as a quiet one does."""

    def __init__(self, count: int = 0, *, gated: bool = False) -> None:
        self.messages = [_event(n) for n in range(1, count + 1)]
        self.stops: list[dict[str, Any]] = []
        self.stop_queries = 0
        self.polled = asyncio.Event()
        #: Set by the test to let the first stream answer (set from the start unless *gated*).
        self.go = asyncio.Event()
        if not gated:
            self.go.set()

    async def request(self, method: str, params: dict[str, Any], timeout: float) -> dict[str, Any]:
        assert method == "events/poll"
        if params["name"] == "message.received":
            after = int(params["cursor"])
            waiting = [e for e in self.messages if int(e["cursor"]) > after]
            page = [{k: v for k, v in e.items() if k != "cursor"} for e in waiting]
            return {"events": page, "cursor": str(after), "hasMore": False}
        assert params["name"] == shim.STOP_QUERY
        self.stop_queries += 1
        stops, self.stops = self.stops, []
        return {"events": stops, "cursor": params["cursor"], "hasMore": False}

    @contextlib.asynccontextmanager
    async def stream(
        self, method: str, params: dict[str, Any], idle: Any
    ) -> AsyncIterator[AsyncIterator[dict[str, Any]]]:
        async def frames() -> AsyncIterator[dict[str, Any]]:
            self.polled.set()
            await self.go.wait()
            for e in self.messages:
                if int(e["cursor"]) > int(params["cursor"]):
                    yield {"method": "notifications/events/event", "params": e}
            await asyncio.Event().wait()

        yield frames()


class _Shim(shim.EventsShim):
    """The shim on a stand-in connection, with no cursor write.

    Nothing it does after its first poll leaves the loop (no socket, no thread), so
    a fake clock that steps the loop steps every wait in it. The cursor rules have
    their own tests (``test_channel_host.py``).
    """

    def __init__(self, server: _Server, tmp_path: Path, take: shim.Deliver) -> None:
        super().__init__(
            "chat", "momo", lambda: "", "k", shim.CursorStore(tmp_path / "c.json"), take
        )
        self._server = server

    def _connect(self) -> Any:
        @contextlib.asynccontextmanager
        async def connected() -> AsyncIterator[_Server]:
            yield self._server

        return connected()

    async def _save_cursor(self) -> None:
        return None


async def _stopped(task: asyncio.Task[Any]) -> None:
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


async def _take_all(event: dict[str, Any]) -> bool:
    return True


class TestBusyChat:
    @pytest.mark.asyncio
    async def test_five_messages_at_once_each_start_when_the_turn_before_ends(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        loop = asyncio.get_running_loop()

        async def inline(fn: Any, *args: Any) -> Any:
            return fn(*args)

        # Each stream opens from the stored cursor, read on a thread: run it inline,
        # so the fake clock steps every wait the shim makes.
        monkeypatch.setattr(shim.asyncio, "to_thread", inline)
        server = _Server(count=5, gated=True)
        turns: list[asyncio.Future[None]] = []
        timers: list[asyncio.TimerHandle] = []
        starts: list[float] = []
        began = 0.0

        async def take(event: dict[str, Any]) -> bool:
            # The chat as ``deliver_to_session`` answers for it: one turn at a time,
            # and a message that comes while one runs is refused, never steered.
            if turns and not turns[-1].done():
                return False
            starts.append(loop.time() - began)
            turns.append(loop.create_future())
            timers.append(loop.call_later(_TURN_SECS, turns[-1].set_result, None))
            return True

        s = _Shim(server, tmp_path, take)
        s.turn = lambda: turns[-1] if turns and not turns[-1].done() else None
        task = asyncio.create_task(s.run())
        try:
            await await_until(server.polled, what="the shim's first open")
            with fake_clock() as clock:
                began = loop.time()
                server.go.set()
                # Two minutes at most: the old timer started the fifth after 61.5 s.
                for _ in range(round(120 / _STEP)):
                    if len(starts) == 5:
                        break
                    await clock.advance(_STEP)
        finally:
            for timer in timers:
                timer.cancel()
            await _stopped(task)
        # Each starts as the 4 s turn before it ends: 16 s for the fifth. The margin
        # is one short wait: a start later than that waited out a timer, not a turn.
        assert starts == pytest.approx([0, 4, 8, 12, 16], abs=shim.RETRY_FIRST_SECS)

    @pytest.mark.asyncio
    async def test_the_wait_starts_from_the_short_value_after_each_taken_message(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        server = _Server(count=3)
        #: How often the session refuses each message before it takes it.
        refusals = {"m1": 0, "m2": 3, "m3": 2}
        asks: Counter[str] = Counter()
        waits: list[float] = []
        done = asyncio.Event()

        async def take(event: dict[str, Any]) -> bool:
            message = event["data"]["message_id"]
            asks[message] += 1
            if asks[message] <= refusals[message]:
                return False
            if message == "m3":
                done.set()
            return True

        async def wait_held(client: Any, held_for: float) -> None:
            waits.append(held_for)

        s = _Shim(server, tmp_path, take)
        monkeypatch.setattr(s, "_wait_held", wait_held)
        task = asyncio.create_task(s.run())
        try:
            await await_until(done, what="the third message to be taken")
        finally:
            await _stopped(task)
        first = shim.RETRY_FIRST_SECS
        # m2 waits 0.5, 1, 2 s; m3 starts again at 0.5 s, not at the 4 s m2 grew to.
        assert waits == [first, 2 * first, 4 * first, first, 2 * first]

    @pytest.mark.asyncio
    async def test_the_auto_events_shim_starts_from_the_short_value_too(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        refusals = {"e1": 0, "e2": 2, "e3": 1}
        asks: Counter[str] = Counter()
        waits: list[float] = []
        done = asyncio.Event()

        async def take(event: dict[str, Any]) -> bool:
            asks[event["eventId"]] += 1
            if asks[event["eventId"]] <= refusals[event["eventId"]]:
                return False
            if event["eventId"] == "e3":
                done.set()
            return True

        async def wait_held(client: Any, held_for: float) -> None:
            waits.append(held_for)

        class Client:
            async def request(self, method: str, params: dict[str, Any], timeout: float) -> Any:
                events = [{"name": "github.changed", "eventId": e, "data": {}} for e in refusals]
                return {"events": events, "cursor": "c1"}

        @contextlib.asynccontextmanager
        async def connect() -> AsyncIterator[Client]:
            yield Client()

        store = shim.CursorStore(tmp_path / "c.json", pattern=shim.SPEC_CURSOR, default="")
        s = shim.SpecEventsShim("gh", "sub", connect, "github.changed", {}, store, take)
        monkeypatch.setattr(s, "_wait_held", wait_held)
        task = asyncio.create_task(s.run())
        try:
            await await_until(done, what="the third event to be taken")
        finally:
            await _stopped(task)
        first = shim.RETRY_FIRST_SECS
        assert waits == [first, 2 * first, first]


class TestLongHold:
    @pytest.mark.asyncio
    async def test_a_session_that_takes_nothing_is_asked_on_a_wait_that_grows_to_the_cap(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        server = _Server(count=2)
        asks = 0
        waits: list[float] = []
        parked = asyncio.Event()

        async def take(event: dict[str, Any]) -> bool:
            nonlocal asks
            asks += 1
            return False

        async def wait_held(client: Any, held_for: float) -> None:
            waits.append(held_for)
            if len(waits) == 9:
                parked.set()
                await asyncio.Event().wait()

        s = _Shim(server, tmp_path, take)
        monkeypatch.setattr(s, "_wait_held", wait_held)
        task = asyncio.create_task(s.run())
        try:
            await await_until(parked, what="the ninth wait of a session that takes nothing")
        finally:
            await _stopped(task)
        cap = shim.RETRY_CAP_SECS
        assert waits == [0.5, 1.0, 2.0, 4.0, 8.0, 16.0, cap, cap, cap]
        # One ask per wait: it is asked no more often than the waits allow.
        assert asks == len(waits)

    @pytest.mark.asyncio
    async def test_a_hold_with_no_running_turn_waits_the_whole_time(self, tmp_path: Path) -> None:
        server = _Server()
        s = _Shim(server, tmp_path, _take_all)
        with fake_clock() as clock:
            task = asyncio.create_task(s._wait_held(server, shim.RETRY_CAP_SECS))
            try:
                await _pass(clock, shim.RETRY_CAP_SECS - 1)
                assert not task.done()
                await _pass(clock, 2)
                assert task.done()
            finally:
                await _stopped(task)
        # Stop presses were asked for at the start and on every short timer since.
        assert server.stop_queries == shim.RETRY_CAP_SECS / shim.RETRY_FIRST_SECS + 1


class TestHeldBehindATurn:
    @pytest.mark.asyncio
    async def test_the_wait_ends_when_the_turn_that_held_the_message_ends(
        self, tmp_path: Path
    ) -> None:
        server = _Server()
        turn: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        s = _Shim(server, tmp_path, _take_all)
        s.turn = lambda: turn
        with fake_clock() as clock:
            task = asyncio.create_task(s._wait_held(server, shim.RETRY_CAP_SECS))
            try:
                await _pass(clock, 1)
                assert not task.done()
                turn.set_result(None)
                # Less than one short timer: only the turn's end can have ended it.
                await _pass(clock, shim.RETRY_FIRST_SECS / 2)
                assert task.done()
            finally:
                await _stopped(task)

    @pytest.mark.asyncio
    async def test_a_stop_press_is_answered_on_the_short_timer_while_a_turn_holds_the_message(
        self, tmp_path: Path
    ) -> None:
        server = _Server()
        turn: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        took: list[str] = []

        async def take(event: dict[str, Any]) -> bool:
            took.append(event["data"]["kind"])
            return True

        s = _Shim(server, tmp_path, take)
        s.turn = lambda: turn
        with fake_clock() as clock:
            task = asyncio.create_task(s._wait_held(server, shim.RETRY_CAP_SECS))
            try:
                await _pass(clock, 1)
                asked = server.stop_queries
                server.stops.append(_event(90, kind="stop"))
                await _pass(clock, shim.RETRY_FIRST_SECS)
                assert took == ["stop"] and server.stop_queries == asked + 1
                # The turn runs on, so the message stays held.
                assert not task.done()
            finally:
                await _stopped(task)
        # Ending the wait never cancels the session's turn.
        assert not turn.done()


def _in_thread(event: dict[str, Any], thread: str) -> dict[str, Any]:
    event["data"]["thread_id"] = thread
    return event


def _stop(cursor: int, thread: str) -> dict[str, Any]:
    """A Stop pressed in *thread*, as the Slack server names it."""
    event = _in_thread(_event(cursor, kind="stop"), thread)
    event["data"]["message_id"] = thread
    return event


class TestStopNamesItsMessage:
    """A Stop pressed for a message that still waits, while another message's turn runs."""

    async def _pressed(
        self,
        tmp_path: Path,
        stop: dict[str, Any],
        *waiting: dict[str, Any],
        first: dict[str, Any] | None = None,
        other_turn: bool = False,
        ended: bool = False,
        allowed: bool = True,
        again: dict[str, Any] | None = None,
    ) -> tuple[list[str], shim.EventsShim]:
        """What the session was handed after the turn of *first* (message ``m1``) began,
        the messages *waiting* came behind it and *stop* was pressed behind them.

        *other_turn*: another task than the one *first* started runs by then; *ended*: none
        does. *allowed*: what the host answers when asked whether the Stop may act.
        *again*: a second press."""
        turn: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        running: list[asyncio.Future[None]] = []
        took: list[str] = []

        async def take(event: dict[str, Any]) -> bool:
            took.append(event["eventId"])
            running.append(turn)
            return True

        server = _Server()
        s = _Shim(server, tmp_path, take)
        s.turn = lambda: running[0] if running else None
        assert await s._take({"events": [first or _event(1)], "cursor": "1"})
        took.clear()
        if other_turn:
            running[0] = asyncio.get_running_loop().create_future()
        if ended:
            running.clear()

        async def may_stop(event: dict[str, Any]) -> bool:
            return allowed

        s.may_stop = may_stop
        server.messages = [*waiting, stop, *([again] if again else [])]
        server.stops = [stop, *([again] if again else [])]
        await s._answer_held_stops(server)
        return took, s

    @pytest.mark.asyncio
    async def test_the_running_turn_goes_on_and_the_stopped_message_never_starts(
        self, tmp_path: Path
    ) -> None:
        stop = _stop(4, "m3")
        took, s = await self._pressed(tmp_path, stop, _event(2), _event(3))
        assert took == []
        # The queue is read on: only the message nobody stopped starts a turn.
        assert await s._take({"events": [_event(2), _event(3), stop], "cursor": "4"})
        assert took == ["chat:bot-main:2"] and s.cursor == "4"

    @pytest.mark.asyncio
    async def test_a_shim_that_replaces_this_one_starts_no_turn_for_it_either(
        self, tmp_path: Path
    ) -> None:
        stop = _stop(3, "m2")
        await self._pressed(tmp_path, stop, _event(2))
        took: list[str] = []

        async def take(event: dict[str, Any]) -> bool:
            took.append(event["eventId"])
            return True

        fresh = _Shim(_Server(), tmp_path, take)
        await fresh._load_answered()
        assert await fresh._take({"events": [_event(2), stop], "cursor": "3"})
        assert took == []

    @pytest.mark.asyncio
    async def test_a_stop_in_the_running_turns_thread_stops_it_though_a_follow_up_waits(
        self, tmp_path: Path
    ) -> None:
        stop = _stop(3, "m1")
        follow_up = _in_thread(_event(2), "m1")
        took, s = await self._pressed(tmp_path, stop, follow_up)
        assert took == [stop["eventId"]]
        assert await s._take({"events": [follow_up, stop], "cursor": "3"})
        assert took == [stop["eventId"], follow_up["eventId"]]

    @pytest.mark.asyncio
    async def test_the_stopped_message_never_starts_though_the_running_turn_just_ended(
        self, tmp_path: Path
    ) -> None:
        stop = _stop(3, "m2")
        took, s = await self._pressed(tmp_path, stop, _event(2), ended=True)
        assert took == []
        assert await s._take({"events": [_event(2), stop], "cursor": "3"})
        assert took == []

    @pytest.mark.asyncio
    async def test_a_second_press_on_the_same_message_stops_no_other_turn(
        self, tmp_path: Path
    ) -> None:
        took, _ = await self._pressed(tmp_path, _stop(3, "m2"), _event(2), again=_stop(4, "m2"))
        assert took == []

    @pytest.mark.asyncio
    async def test_a_new_task_of_another_threads_turn_goes_on_when_stop_is_pressed_twice(
        self, tmp_path: Path
    ) -> None:
        # The first message's turn retried itself, say: its work is still not m2's.
        again = _stop(4, "m2")
        took, s = await self._pressed(
            tmp_path, _stop(3, "m2"), _event(2), other_turn=True, again=again
        )
        assert took == []
        assert await s._take({"events": [_event(2)], "cursor": "2"})
        assert took == []

    @pytest.mark.asyncio
    async def test_a_turn_from_before_this_shims_first_message_is_stopped(
        self, tmp_path: Path
    ) -> None:
        # The dashboard's, or one the shim before this one started: no thread is known.
        turn: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        took: list[str] = []

        async def take(event: dict[str, Any]) -> bool:
            took.append(event["eventId"])
            return True

        server = _Server()
        s = _Shim(server, tmp_path, take)
        s.turn = lambda: turn
        stop = _stop(2, "m1")
        server.messages, server.stops = [_event(1), stop], [stop]
        await s._answer_held_stops(server)
        assert took == [stop["eventId"]]

    @pytest.mark.asyncio
    async def test_a_stop_that_may_not_act_takes_nothing_off_the_queue(
        self, tmp_path: Path
    ) -> None:
        stop = _stop(3, "m2")
        took, s = await self._pressed(tmp_path, stop, _event(2), allowed=False)
        # Handed on, where the host drops it by the same checks; the message still waits.
        assert took == [stop["eventId"]]
        assert await s._take({"events": [_event(2), stop], "cursor": "3"})
        assert took == [stop["eventId"], "chat:bot-main:2"]

    @pytest.mark.asyncio
    async def test_a_turn_a_reaction_started_is_stopped_as_its_thread_is_not_known(
        self, tmp_path: Path
    ) -> None:
        stop = _stop(3, "m1")
        follow_up = _in_thread(_event(2), "m1")
        reaction = _event(1, kind="reaction")
        reaction["data"]["message_id"] = "a-reply-in-m1"
        took, _ = await self._pressed(tmp_path, stop, follow_up, first=reaction)
        assert took == [stop["eventId"]]

    @pytest.mark.asyncio
    async def test_a_stop_in_a_thread_nothing_waits_in_stops_the_running_turn(
        self, tmp_path: Path
    ) -> None:
        # A thread the agent opened itself, say. Another conversation's message with the
        # same id is not what it was pressed for.
        elsewhere = _event(2)
        elsewhere["data"].update(conversation_id="C2", message_id="m9")
        stop = _stop(3, "m9")
        took, _ = await self._pressed(tmp_path, stop, elsewhere)
        assert took == [stop["eventId"]]


async def _no_session(crew_bot: str, channel: str) -> str | None:
    return None


def _routed_queue(tmp_path: Path, turn: Any) -> tuple[routing.Delivery, list[float]]:
    """Bot messaging's queue as ``ChannelHost`` builds it, holding one message for
    ``dashboard:s`` that the session refuses every time; and the loop time of each try."""
    routes = routing.Routes(tmp_path / "routes.json", _no_session, lambda slug: slug)
    h = host.ChannelHost(
        [], tmp_path, _take_all, lambda env: {}, routed={"chat": routes}, turn=turn
    )
    delivery = h.deliveries["chat"]
    loop = asyncio.get_running_loop()
    tries: list[float] = []

    async def refuse(bot: str, session_key: str, event: dict[str, Any]) -> bool:
        tries.append(loop.time())
        return False

    # Past ``ChannelHost._deliver_for``'s server checks: no server runs here.
    delivery.deliver = refuse
    delivery.queues["dashboard:s"] = [{"bot": "momo", "event": _event(1), "queued_at": 0.0}]
    return delivery, tries


async def _tries_over(delivery: routing.Delivery, tries: list[float], *steps: Any) -> list[float]:
    """Start the queue's delivery on the fake clock, run *steps* (seconds to pass, or
    a callable to call), stop it, and give each try's time from the start."""
    with fake_clock() as clock:
        began = asyncio.get_running_loop().time()
        delivery.wake("dashboard:s")
        # The first try runs now, before the clock moves.
        await asyncio.sleep(0)
        try:
            for step in steps:
                if callable(step):
                    step()
                else:
                    await _pass(clock, step)
        finally:
            await delivery.stop()
    return [t - began for t in tries]


class TestRoutedQueue:
    @pytest.mark.asyncio
    async def test_a_message_held_behind_a_running_turn_is_tried_when_that_turn_ends(
        self, tmp_path: Path
    ) -> None:
        turn: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        delivery, tries = _routed_queue(
            tmp_path, lambda key: turn if key == "dashboard:s" and not turn.done() else None
        )
        # Less than one short timer after the turn's end: only that end can have
        # ended the wait.
        times = await _tries_over(
            delivery, tries, 10, lambda: turn.set_result(None), routing.RETRY_FIRST_SECS / 2
        )
        # On the timer while the turn ran, then at its end (10 s), not at 15.5 s.
        assert times == pytest.approx([0, 0.5, 1.5, 3.5, 7.5, 10], abs=routing.RETRY_FIRST_SECS / 2)

    @pytest.mark.asyncio
    async def test_a_hold_with_no_running_turn_still_backs_off_to_the_cap(
        self, tmp_path: Path
    ) -> None:
        delivery, tries = _routed_queue(tmp_path, lambda key: None)
        times = await _tries_over(delivery, tries, 100)
        # The gaps between tries double from 0.5 s to the 30 s cap. The slack is for
        # the fake clock, which can run a try a step or two after its timer.
        gaps = [later - earlier for earlier, later in zip(times, times[1:])]
        assert times[0] == 0
        assert gaps == pytest.approx([0.5, 1, 2, 4, 8, 16, 30, 30], abs=4 * _STEP)


def _spec() -> settings.ServerSpec:
    spec = settings.parse_server(
        "chat",
        {
            "command": [sys.executable, "-m", "kirocrew_channel_chat"],
            "env": {"CHAT_BOT_TOKEN": "secret://chat-bot"},
            "account": "bot-main",
            "bots": {"momo": {"session": "dashboard:chat-1-a", "allow_senders": ["U1"]}},
        },
    )
    assert spec is not None
    return spec


class TestHostWiring:
    @pytest.mark.asyncio
    async def test_a_bots_shim_asks_for_the_turn_of_its_own_session(self, tmp_path: Path) -> None:
        turn: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        asked: list[str] = []

        def running(session_key: str) -> asyncio.Future[None]:
            asked.append(session_key)
            return turn

        h = host.ChannelHost([_spec()], tmp_path, _take_all, lambda env: {}, turn=running)
        assert h._shim(h.servers[0], "momo", "dashboard:s").turn() is turn
        assert asked == ["dashboard:s"]

    @pytest.mark.asyncio
    async def test_a_host_given_no_turns_wakes_no_shim_early(self, tmp_path: Path) -> None:
        h = host.ChannelHost([_spec()], tmp_path, _take_all, lambda env: {})
        assert h._shim(h.servers[0], "momo", "dashboard:s").turn() is None

    @pytest.mark.asyncio
    async def test_an_auto_events_shim_asks_for_the_turn_of_the_session_it_wakes(
        self, tmp_path: Path
    ) -> None:
        turn: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        slot = SimpleNamespace(task=turn, turn_running=True)
        key = slot_key_for("dashboard:bot")
        orch = SimpleNamespace(
            dashboard_state=SimpleNamespace(get_slot=lambda k: slot if k == key else None)
        )
        supervisor = auto_boot.AutoEvents(orch, {}, [], tmp_path)
        s = supervisor._shim(
            "dashboard:bot", "gh", {"command": sys.executable}, auto_boot.Subscription("e", {})
        )
        # What its held event waits on beside the timer (``EventsShim._wait_held``).
        assert s.turn() is turn
        slot.turn_running = False
        assert s.turn() is None

    @pytest.mark.asyncio
    async def test_bot_messaging_hands_its_host_the_turn_of_each_session(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        turn: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        slot = SimpleNamespace(task=turn, turn_running=True)
        key = slot_key_for("dashboard:s")
        state = SimpleNamespace(get_slot=lambda k: slot if k == key else None)
        captured: dict[str, Any] = {}

        class FakeHost:
            def __init__(self, *a: Any, **k: Any) -> None:
                captured.update(k)

            def server(self, name: str) -> None:
                return None

            async def run(self) -> None:
                return None

        monkeypatch.setattr("kiro_crew.channel_host.host.ChannelHost", FakeHost)
        monkeypatch.setattr(bot_messaging, "server_python", lambda *a: sys.executable)
        monkeypatch.setattr(bot_messaging, "bots_of", lambda cfg: {})
        chat = bot_messaging.BotMessaging(tmp_path / "bm", bot_messaging.Install())
        orch = SimpleNamespace(_cfg=KiroCrewConfig(), dashboard_state=state)
        await bot_messaging_boot._run_bot_messaging(orch, chat)
        # Its routed queues wait on it (``routing.Delivery``).
        turn_of = captured.get("turn")
        assert turn_of is not None and turn_of("dashboard:s") is turn


@contextlib.asynccontextmanager
async def _started_host(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, state: Any, session: str
) -> AsyncIterator[tuple[Any, Any]]:
    """``(deliver, turn)`` as ``boot.start_channel_host`` hands them to the host, for
    one bot whose chat is *session*."""
    args: list[Any] = []
    kwargs: dict[str, Any] = {}
    release = asyncio.Event()

    class FakeHost:
        def __init__(self, *a: Any, **k: Any) -> None:
            args.extend(a)
            kwargs.update(k)

        async def run(self) -> None:
            await release.wait()

    monkeypatch.setattr("kiro_crew.channel_host.host.ChannelHost", FakeHost)
    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: tmp_path)
    monkeypatch.setattr(
        "kiro_crew.channel_host.posture_gate.conversation_permitted", lambda member, conv: True
    )
    cfg = KiroCrewConfig()
    cfg.dashboard.feature_previews = {boot.PREVIEW_NAME: True, "mcp_events": True}
    cfg.channel_servers.servers = {
        "chat": {
            "command": [sys.executable, "-m", "kirocrew_channel_chat"],
            "env": {},
            "account": "bot-main",
            "bots": {"momo": {"session": session, "allow_senders": ["*"]}},
        }
    }
    orch = SimpleNamespace(_cfg=cfg, _channel_host_task=None, dashboard_state=state)
    await boot.start_channel_host(orch, lambda member: True)
    try:
        yield (lambda event: args[2]("chat", "momo", session, event)), kwargs["turn"]
    finally:
        release.set()
        await asyncio.wait_for(orch._channel_host_task, 30)
        await boot.stop_channel_host(orch)


class TestBootWiring:
    @pytest.mark.asyncio
    async def test_no_dashboard_or_no_open_chat_is_no_turn(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with _started_host(monkeypatch, tmp_path, None, "dashboard:chat-1-a") as (_, turn):
            assert turn("dashboard:chat-1-a") is None
        state = SimpleNamespace(get_slot=lambda key: None)
        async with _started_host(monkeypatch, tmp_path, state, "dashboard:chat-1-a") as (_, turn):
            assert turn("dashboard:chat-1-a") is None

    @pytest.mark.asyncio
    async def test_a_message_refused_by_a_running_turn_is_taken_once_that_turn_is_done(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The premise of the early wake, on a real chat turn (``_run_chat``): the
        future the host is handed is the turn that refuses the message, and once it
        is done the session takes the message."""
        state, client = _runner_state(tmp_path)
        slot = _slot()
        slot._empty_response_retries = 2
        session = f"dashboard:{slot.key}"
        end_turn = asyncio.Event()

        async def reply() -> AsyncIterator[Any]:
            await end_turn.wait()
            yield _complete()

        client.stream = MagicMock(side_effect=lambda *a, **k: reply())
        client.stream_command = client.stream

        async def resolve(_state: Any, _key: str) -> Any:
            return slot

        monkeypatch.setattr(deliver, "_resolve_slot", resolve)
        monkeypatch.setattr(state, "get_slot", lambda key: slot if key == slot.key else None)
        # The save is not what this test reads; a refused one would be retried on a timer.
        state.flush_slot_now = MagicMock(return_value=True)
        with _quiet_sel():
            async with _started_host(monkeypatch, tmp_path, state, session) as (take, turn):
                assert turn(session) is None
                assert await take(_event(1)) is True
                running = turn(session)
                assert running is not None and running is slot.task
                assert await take(_event(2)) is False
                assert not running.done()
                end_turn.set()
                await await_until(running, what="the first message's turn")
                assert turn(session) is None
                assert await take(_event(2)) is True
                # Its reply is not held, so its turn may be over already: wait on
                # the chat being free, not on a task that may be gone.
                await async_wait_until(
                    lambda: not slot.running, describe=lambda: f"running={slot.running}"
                )

    @pytest.mark.parametrize("work", ["retry", "subagents"])
    @pytest.mark.parametrize("thread", ["m1", "m2"])
    @pytest.mark.asyncio
    async def test_a_stop_finds_the_threads_work_in_the_turn_that_goes_on_with_it(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, work: str, thread: str
    ) -> None:
        """On real chat turns: the turn of ``m1`` retries itself, or its sub-agents finish
        and the reporting turn runs. Either is a new task that goes on with thread ``m1``:
        a Stop there stops it though a follow-up waits, and one in ``m2`` does not."""
        state, client = _runner_state(tmp_path)
        slot = _slot()
        state._slots[slot.key] = slot
        session = f"dashboard:{slot.key}"
        streams: list[asyncio.Event] = []

        async def reply(end: asyncio.Event) -> AsyncIterator[Any]:
            await end.wait()
            if work == "subagents":
                yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="Started them.")
            yield _complete()  # no text at all: the turn retries itself

        def stream(*_a: Any, **_k: Any) -> AsyncIterator[Any]:
            streams.append(asyncio.Event())
            return reply(streams[-1])

        client.stream = MagicMock(side_effect=stream)
        client.stream_command = client.stream
        if work == "subagents":
            state.subagents = MagicMock(
                running_agents_for=MagicMock(return_value=[]),
                has_in_memory_pending_work_for=MagicMock(return_value=False),
                queued_count_or_none_async=AsyncMock(return_value=0),
            )
            slot._pending_synthesis = True

        async def resolve(_state: Any, _key: str) -> Any:
            return slot

        monkeypatch.setattr(deliver, "_resolve_slot", resolve)
        monkeypatch.setattr(state, "get_slot", lambda key: slot if key == slot.key else None)
        state.flush_slot_now = MagicMock(return_value=True)
        stopped: list[str] = []
        with _quiet_sel():
            async with _started_host(monkeypatch, tmp_path, state, session) as (take, turn):

                async def hand(event: dict[str, Any]) -> bool:
                    if event["data"]["kind"] == "stop":
                        stopped.append(event["eventId"])
                        return True
                    return bool(await take(event))

                server = _Server()
                s = _Shim(server, tmp_path, hand)
                s.turn = lambda: turn(session)
                assert await s._take({"events": [_event(1)], "cursor": "1"})
                first = slot.task
                await async_wait_until(lambda: len(streams) == 1, describe=lambda: "first turn")
                streams[0].set()
                await async_wait_until(lambda: len(streams) == 2, describe=lambda: "next turn")
                running = turn(session)
                assert running is not None and running is not first

                waiting = _in_thread(_event(2), thread) if thread == "m1" else _event(2)
                stop = _stop(3, thread)
                server.messages, server.stops = [waiting, stop], [stop]
                assert await hand(waiting) is False
                await s._answer_held_stops(server)
                assert stopped == ([stop["eventId"]] if thread == "m1" else [])
                assert (waiting["eventId"] in s._seen) is (thread == "m2")
                await _stopped(slot.task)
