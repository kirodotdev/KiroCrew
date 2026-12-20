"""A held channel message starts once the turn that held it ends."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from clock_tick_helpers import assert_elapsed_at_least

from kiro_crew.channel_host import host, settings, shim


def _event(cursor: int) -> dict[str, Any]:
    return {
        "eventId": f"chat:bot-main:{cursor}",
        "name": "message.received",
        "timestamp": "2026-12-20T00:00:00Z",
        "cursor": str(cursor),
        "data": {
            "channel_type": "chat",
            "conversation_id": "C1",
            "thread_id": "",
            "message_id": f"m{cursor}",
            "user_id": "U1",
            "text": f"hello {cursor}",
        },
    }


class _Server:
    """A channel server stand-in: it answers each poll with the events past the cursor."""

    def __init__(self, events: list[dict[str, Any]]):
        self.events = events

    async def __aenter__(self) -> _Server:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def call_tool(self, name: str, args: dict[str, Any], timeout: float) -> Any:
        if name == "events_poll" and args["name"] == shim.STOP_QUERY:
            return {"events": [], "cursor": args["cursor"]}
        after = int(args["cursor"])
        page = [e for e in self.events if int(e["cursor"]) > after]
        if not page:
            await asyncio.sleep(3600)
        return {"events": page, "cursor": page[-1]["cursor"]}


#: The longest a test waits for the shim to reach the state it drives it to.
_CEILING_SECS = 30.0


class _Session:
    """One chat that runs one turn at a time; a turn runs until :meth:`end_turn`."""

    def __init__(self) -> None:
        self.turn: asyncio.Task[None] | None = None
        self._end: asyncio.Future[None] | None = None
        self.started: list[str] = []
        self.all_started = asyncio.Event()
        self.expected = 0

    def running(self) -> asyncio.Task[None] | None:
        return self.turn if self.turn is not None and not self.turn.done() else None

    def end_turn(self) -> None:
        if self._end is not None and not self._end.done():
            self._end.set_result(None)

    async def take(self, event: dict[str, Any]) -> bool:
        if self.running() is not None:
            return False
        self.started.append(event["eventId"])
        if len(self.started) == self.expected:
            self.all_started.set()
        self._end = asyncio.get_running_loop().create_future()
        self.turn = asyncio.create_task(self._run(self._end))
        return True

    async def _run(self, end: asyncio.Future[None]) -> None:
        await end


def _shim(tmp_path: Path, server: _Server, deliver: Any, running: Any = None) -> shim.EventsShim:
    # The hook only when a test hands one in, so the rest run on main's shim too.
    extra = {} if running is None else {"running_turn": running}
    s = shim.EventsShim(
        "chat",
        "momo",
        lambda: "http://127.0.0.1:1/mcp",
        "k",
        shim.CursorStore(tmp_path / "c.json"),
        deliver,
        **extra,
    )
    s._connect = lambda: server  # type: ignore[method-assign]
    return s


class _Enough(BaseException):
    """Ends ``run``, which retries every ``Exception``."""


@pytest.mark.asyncio
async def test_each_waiting_message_starts_right_after_the_turn_before_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The issue's case: several messages at once. Each held message waits on the
    # turn ahead of it, and that turn's end ends the wait: no wait grows past the
    # first, and none runs its timer out. On main the waits grow 0.5, 1, 2, 4 s.
    events = [_event(n) for n in range(1, 6)]
    session = _Session()
    session.expected = len(events)
    waits: list[float] = []
    ended: list[bool] = []
    original = shim.EventsShim._wait_held

    async def wait_held(self: shim.EventsShim, client: Any, held_for: float) -> bool:
        waits.append(held_for)
        # The turn holding the message ends while the shim waits on it.
        session.end_turn()
        result = await original(self, client, held_for)
        ended.append(result)
        return result

    monkeypatch.setattr(shim.EventsShim, "_wait_held", wait_held)
    s = _shim(tmp_path, _Server(events), session.take, session.running)
    runner = asyncio.create_task(s.run())
    try:
        await asyncio.wait_for(session.all_started.wait(), _CEILING_SECS)

        async def saved() -> None:
            # The cursor moves once the take returns, after the turn started.
            while shim.CursorStore(tmp_path / "c.json").load("momo") != "5":
                await asyncio.sleep(0.01)

        await asyncio.wait_for(saved(), _CEILING_SECS)
    finally:
        runner.cancel()
        session.end_turn()
        await asyncio.gather(runner, *filter(None, [session.turn]), return_exceptions=True)
    assert session.started == [e["eventId"] for e in events]
    assert waits == [shim.RETRY_FIRST_SECS] * 4
    assert ended == [True] * 4
    assert s.cursor == "5"
    assert shim.CursorStore(tmp_path / "c.json").load("momo") == "5"


@pytest.mark.asyncio
async def test_a_hold_with_no_running_turn_still_backs_off_to_the_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A closed or paused session, a live grant: nothing to wait on but the timer.
    waits: list[float] = []

    async def wait_held(self: shim.EventsShim, client: Any, held_for: float) -> None:
        waits.append(held_for)
        if len(waits) == 9:
            raise _Enough

    async def refuse(event: dict[str, Any]) -> bool:
        return False

    monkeypatch.setattr(shim.EventsShim, "_wait_held", wait_held)
    s = _shim(tmp_path, _Server([_event(1)]), refuse)
    with pytest.raises(_Enough):
        await asyncio.wait_for(s.run(), _CEILING_SECS)
    assert waits == [0.5, 1.0, 2.0, 4.0, 8.0, 16.0, 30.0, 30.0, 30.0]
    assert s.cursor == "0"


@pytest.mark.asyncio
async def test_the_wait_starts_again_after_a_message_was_taken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The wait grows per held message: one taken ahead of the next starts it again.
    waits: list[float] = []
    answers = iter([True, False, False, False, True, False])
    taken: list[str] = []

    async def wait_held(self: shim.EventsShim, client: Any, held_for: float) -> None:
        waits.append(held_for)
        if len(waits) == 4:
            raise _Enough

    async def deliver(event: dict[str, Any]) -> bool:
        ok = next(answers)
        if ok:
            taken.append(event["eventId"])
        return ok

    monkeypatch.setattr(shim.EventsShim, "_wait_held", wait_held)
    events = [_event(n) for n in range(1, 4)]
    s = _shim(tmp_path, _Server(events), deliver)
    with pytest.raises(_Enough):
        await asyncio.wait_for(s.run(), _CEILING_SECS)
    # 2 held three times (0.5, 1, 2), then taken; 3 held from the first wait again.
    assert waits == [0.5, 1.0, 2.0, 0.5]
    assert taken == ["chat:bot-main:1", "chat:bot-main:2"]
    assert s.cursor == "2"


@pytest.mark.asyncio
async def test_a_refused_stop_press_does_not_start_the_wait_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    waits: list[float] = []
    stop = _event(1)
    stop["data"]["kind"] = "stop"

    async def wait_held(self: shim.EventsShim, client: Any, held_for: float) -> None:
        waits.append(held_for)
        if len(waits) == 3:
            raise _Enough

    async def deliver(event: dict[str, Any]) -> bool:
        # The Stop is taken each time it is offered; the message after it is held.
        return event["data"].get("kind") == "stop"

    monkeypatch.setattr(shim.EventsShim, "_wait_held", wait_held)
    s = _shim(tmp_path, _Server([stop, _event(2)]), deliver)
    with pytest.raises(_Enough):
        await asyncio.wait_for(s.run(), _CEILING_SECS)
    assert waits == [0.5, 1.0, 2.0]


@pytest.mark.asyncio
async def test_the_wait_ends_when_the_running_turn_ends(tmp_path: Path) -> None:
    turn = asyncio.create_task(asyncio.sleep(0.05))
    s = _shim(tmp_path, _Server([]), None, lambda: turn)
    # True: the turn's end, not the 30 s timer, ended the wait.
    assert await s._wait_held(_Server([]), 30.0) is True
    # Waited on, never cancelled.
    assert turn.done() and not turn.cancelled()


@pytest.mark.asyncio
async def test_a_turn_that_outlasts_the_wait_is_not_cancelled(tmp_path: Path) -> None:
    turn = asyncio.create_task(asyncio.sleep(3600))
    s = _shim(tmp_path, _Server([]), None, lambda: turn)
    try:
        assert await s._wait_held(_Server([]), 0.1) is False
        assert not turn.done()
    finally:
        turn.cancel()
        await asyncio.gather(turn, return_exceptions=True)


@pytest.mark.asyncio
async def test_with_no_running_turn_the_wait_is_the_whole_timer(tmp_path: Path) -> None:
    s = _shim(tmp_path, _Server([]), None)
    loop = asyncio.get_running_loop()
    begun = loop.time()
    assert await s._wait_held(_Server([]), 0.3) is False
    assert_elapsed_at_least(loop.time() - begun, 0.3, "the held wait")


@pytest.mark.asyncio
async def test_a_turn_lookup_that_fails_leaves_the_timer(tmp_path: Path) -> None:
    def broken() -> None:
        raise RuntimeError("no dashboard yet")

    s = _shim(tmp_path, _Server([]), None, broken)
    loop = asyncio.get_running_loop()
    begun = loop.time()
    assert await s._wait_held(_Server([]), 0.2) is False
    assert_elapsed_at_least(loop.time() - begun, 0.2, "the held wait")


@pytest.mark.asyncio
async def test_a_refusal_after_the_turn_ended_waits_from_the_first_wait(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The turn that held the message ended, yet the session still refuses it (a
    # paused session, a queue drain): that hold starts again from 0.5 s, not
    # from the wait the long turn grew.
    waits: list[float] = []

    async def wait_held(self: shim.EventsShim, client: Any, held_for: float) -> bool:
        waits.append(held_for)
        if len(waits) == 6:
            raise _Enough
        return len(waits) == 4

    async def refuse(event: dict[str, Any]) -> bool:
        return False

    monkeypatch.setattr(shim.EventsShim, "_wait_held", wait_held)
    s = _shim(tmp_path, _Server([_event(1)]), refuse)
    with pytest.raises(_Enough):
        await asyncio.wait_for(s.run(), _CEILING_SECS)
    assert waits == [0.5, 1.0, 2.0, 4.0, 0.5, 1.0]


@pytest.mark.asyncio
async def test_a_dropped_message_does_not_start_the_wait_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Taken off the queue, never delivered: the session took nothing.
    waits: list[float] = []

    async def wait_held(self: shim.EventsShim, client: Any, held_for: float) -> None:
        waits.append(held_for)
        if len(waits) == 3:
            raise _Enough

    async def deliver(event: dict[str, Any]) -> bool | str:
        return shim.DROPPED if event["cursor"] == "1" else False

    monkeypatch.setattr(shim.EventsShim, "_wait_held", wait_held)
    s = _shim(tmp_path, _Server([_event(1), _event(2)]), deliver)
    with pytest.raises(_Enough):
        await asyncio.wait_for(s.run(), _CEILING_SECS)
    assert waits == [0.5, 1.0, 2.0]
    assert s.cursor == "1"


@pytest.mark.asyncio
async def test_stops_are_answered_on_the_short_timer_while_a_turn_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A Stop press past the held message is answered every 0.5 s, and the turn
    # it ends lets the held message go at once.
    turn = asyncio.create_task(asyncio.sleep(3600))
    asked: list[None] = []

    async def answer_stops(self: shim.EventsShim, client: Any) -> None:
        asked.append(None)
        if len(asked) == 3:
            turn.cancel()

    monkeypatch.setattr(shim.EventsShim, "_answer_held_stops", answer_stops)
    s = _shim(tmp_path, _Server([]), None, lambda: turn)
    assert await s._wait_held(_Server([]), 30.0) is True
    # Answered on each short timer while the turn ran, and once more as it ended.
    assert len(asked) == 4


def _host_spec() -> settings.ServerSpec:
    spec = settings.parse_server(
        "chat",
        {
            "command": [sys.executable, "-m", "kirocrew_channel_chat"],
            "env": {"CHAT_API_BASE": "http://127.0.0.1:9/api", "CHAT_BOT_TOKEN": "secret://t"},
            "account": "bot-main",
            "bots": {"momo": {"session": "dashboard:chat-1-a", "allow_senders": ["U1"]}},
        },
    )
    assert spec is not None
    return spec


async def _deliver(*args: Any) -> bool:
    return True


@pytest.mark.asyncio
async def test_the_host_hands_each_shim_its_own_session_s_turn(tmp_path: Path) -> None:
    turn = asyncio.get_running_loop().create_future()
    asked: list[str] = []

    def running_turn(session_key: str) -> asyncio.Future[Any] | None:
        asked.append(session_key)
        return turn if session_key == "dashboard:a" else None

    h = host.ChannelHost([_host_spec()], tmp_path, _deliver, dict, running_turn=running_turn)
    server = h.servers[0]
    assert h._shim(server, "momo", "dashboard:a").running_turn() is turn
    assert h._shim(server, "momo", "dashboard:b").running_turn() is None
    assert asked == ["dashboard:a", "dashboard:b"]
    # Without one, a shim waits on the timer alone.
    plain = host.ChannelHost([_host_spec()], tmp_path, _deliver, dict)
    assert plain._shim(plain.servers[0], "momo", "dashboard:a").running_turn() is None


@pytest.mark.asyncio
async def test_a_routed_server_s_shim_waits_on_no_turn(tmp_path: Path) -> None:
    from kiro_crew.channel_host.routing import Routes

    async def no_session(crew_bot: str, channel: str) -> None:
        return None

    def running_turn(session_key: str) -> asyncio.Future[Any] | None:
        raise AssertionError("a routed event waits for a session, not a turn")

    spec = _host_spec()
    h = host.ChannelHost(
        [spec],
        tmp_path,
        _deliver,
        dict,
        routed={spec.name: Routes(tmp_path / "r.json", no_session, str)},
        running_turn=running_turn,
    )
    assert h._shim(h.servers[0], "momo", "dashboard:a").running_turn() is None


class _State:
    """A dashboard state stand-in holding one slot under the key the gateway uses."""

    def __init__(self, key: str, slot: Any) -> None:
        self.key, self.slot = key, slot
        self.asked: list[str] = []

    def get_slot(self, key: str) -> Any:
        self.asked.append(key)
        return self.slot if key == self.key else None


@pytest.mark.asyncio
async def test_boot_hands_the_shim_the_bot_slot_s_running_task() -> None:
    from kiro_crew.channel_host import boot
    from kiro_crew.dashboard.resource_wakes import slot_key_for

    key = "dashboard:chat-1-a"
    task = asyncio.create_task(asyncio.sleep(3600))
    try:
        state = _State(slot_key_for(key), SimpleNamespace(task=task))
        # Looked up by the key ``deliver._resolve_slot`` uses for the same session.
        assert boot.running_turn(SimpleNamespace(dashboard_state=state), key) is task
        assert state.asked == [slot_key_for(key)]
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_boot_hands_no_turn_when_none_runs() -> None:
    from kiro_crew.channel_host import boot
    from kiro_crew.dashboard.resource_wakes import slot_key_for

    key = "dashboard:chat-1-a"
    done = asyncio.get_running_loop().create_future()
    done.set_result(None)

    def orch(slot: Any) -> Any:
        return SimpleNamespace(dashboard_state=_State(slot_key_for(key), slot))

    # A finished task, a slot with no task, no slot, no dashboard state.
    assert boot.running_turn(orch(SimpleNamespace(task=done)), key) is None
    assert boot.running_turn(orch(SimpleNamespace(task=None)), key) is None
    assert boot.running_turn(orch(None), key) is None
    assert boot.running_turn(SimpleNamespace(dashboard_state=None), key) is None
