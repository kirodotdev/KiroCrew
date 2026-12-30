"""Which turn a window, a picture and an end belong to.

A turn's number is made where it starts, a prompt's under the write lock and a wake's as its
first frame is taken from the wire, and each record of that turn keeps it. The tests drive
the real writers and readers.
"""

from __future__ import annotations

import asyncio
import threading
import time
from dataclasses import replace
from queue import Queue
from types import SimpleNamespace
from typing import Any

import pytest
import test_acp_client_agent_started_turns as own_process
import test_claude_shared_agent_turns as shared
from aiohttp.test_utils import TestClient, TestServer
from computer_use_api_helpers import (  # noqa: F401 -- fixtures are requested by name
    _frame_app,
    _make_app,
    home_fixture,
    mock_sel_fixture,
)
from test_claude_shared_runtime import harness  # noqa: F401 -- requested by name

from kiro_crew.acp import session_handle_agent_turns as agent_turns
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.transport_errors import AcpError
from kiro_crew.acp.types import EVENT_COMPLETE, JsonRpcMessage
from kiro_crew.computer_use import display_awake
from kiro_crew.computer_use import live_source as ls
from kiro_crew.computer_use import screencast
from kiro_crew.computer_use import types as cu_types
from kiro_crew.computer_use.index import SnapshotIndex
from kiro_crew.computer_use.screencast import frame_scope
from kiro_crew.computer_use.service import ComputerUseService
from kiro_crew.computer_use.types import (
    AppRef,
    DriverResult,
    ElementRec,
    Snapshot,
    SnapshotRequest,
    StaleIndex,
)
from kiro_crew.testing.fake_computer_use import FakeComputerUseBackend
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import async_wait_until, default_timeout

SESSION = "dashboard:chat-1"
APP = AppRef(name="TextEdit", pid=UNALLOCATABLE_PID, bundle_id="com.apple.TextEdit", window_id=7)
BUDGET = SnapshotRequest(max_nodes=50)


@pytest.fixture
def registry(monkeypatch: pytest.MonkeyPatch) -> ls.DrivingRegistry:
    fresh = ls.DrivingRegistry(clock=lambda: 500.0)
    monkeypatch.setattr(ls, "_shared_driving", fresh)
    return fresh


def _drive(registry: ls.DrivingRegistry, session: str = SESSION, *, window: bool = True) -> int:
    turn = registry.dispatch_started(session)
    if window:
        registry.target_published(session, APP, BUDGET, had_image=True)
    registry.dispatch_ended(session)
    return turn


# ── a prompt ──


class _Runtime:
    """A runtime that writes a prompt as the real one does: *before_write*, then the frame."""

    pid = None
    acp_backend = ""
    supports_image_prompt = False
    recording_allowed = True
    _last_activity = 0.0

    def __init__(self, queue: asyncio.Queue[Any]) -> None:
        self.queue = queue
        self.is_alive = lambda: True
        self.sent: list[str] = []

    async def send_notification(self, *_a: Any, **_k: Any) -> None: ...

    async def send_request(
        self, method: str, _params: Any, *, on_reserved: Any, before_write: Any
    ) -> int:
        on_reserved(7)
        await asyncio.sleep(0)  # the write lock
        if before_write is not None:
            before_write()
        self.sent.append(method)
        self.queue.put_nowait(JsonRpcMessage(id=7, result={"stopReason": "end_turn"}))
        return 7


@pytest.mark.asyncio
@pytest.mark.parametrize("session", [SESSION, "cron:0a1b2c3d", "subagent:d1"])
@pytest.mark.parametrize("ended", ["told", "never told"])
async def test_a_prompt_starts_its_session_with_no_window(registry, session, ended) -> None:
    """A chat's next message, a person in a job's chat after its run, a run's follow-up.

    A scheduled run, a crash and a reconnect tell nobody that the turn is over.
    """
    last = _drive(registry, session)
    if ended == "told":
        registry.turn_ended(session)
    record = ls.track_turn(session)
    queue: asyncio.Queue[Any] = asyncio.Queue()
    handle = AcpSessionHandle("sA", queue, _Runtime(queue), session_key=session)
    async for _event in handle.prompt("what is open?"):
        pass
    assert registry.view(session).target is None
    assert registry.view(session).turn == record.turn and record.turn > last
    _drive(registry, session, window=False)
    assert not registry.view(session).driving(500.0)
    _drive(registry, session)
    assert registry.view(session).driving(500.0)


@pytest.mark.asyncio
async def test_a_wake_while_the_prompt_is_built_leaves_the_prompt_no_window(registry) -> None:
    """An attachment is read while a job's wake drives a window and ends."""
    queue: asyncio.Queue[Any] = asyncio.Queue()
    runtime = _Runtime(queue)
    write = runtime.send_request

    async def slow(method: str, params: Any, **hooks: Any) -> int:
        ls.wake_began(SESSION, SimpleNamespace())
        _drive(registry)
        return await write(method, params, **hooks)

    runtime.send_request = slow  # type: ignore[method-assign]
    handle = AcpSessionHandle("sA", queue, runtime, session_key=SESSION)
    _drive(registry)
    async for _event in handle.prompt("look at this"):
        pass
    assert registry.view(SESSION).target is None


@pytest.mark.asyncio
async def test_a_prompt_its_gate_refuses_starts_no_turn(registry) -> None:
    queue: asyncio.Queue[Any] = asyncio.Queue()
    runtime = _Runtime(queue)
    handle = AcpSessionHandle("sA", queue, runtime, session_key=SESSION)
    turn = _drive(registry)

    def refuse() -> None:
        raise AcpError("stopped")

    with pytest.raises(AcpError):
        async for _event in handle.prompt("never sent", prompt_gate=refuse):
            pass
    assert runtime.sent == []
    assert (registry.view(SESSION).turn, registry.view(SESSION).target) == (turn, APP)


@pytest.mark.asyncio
@pytest.mark.parametrize("refused", [False, True])
async def test_a_prompt_on_a_process_of_its_own(registry, refused) -> None:
    client, _reader, proc = own_process._client()
    client._session_key, client._session_id = SESSION, "s1"
    _drive(registry)

    def gate() -> None:
        assert registry.view(SESSION).target is APP, "it started before its gate was asked"
        if refused:
            raise AcpError("stopped")

    if refused:
        with pytest.raises(AcpError):
            await client._send_prompt("what is open?", prompt_gate=gate)
    else:
        await client._send_prompt("what is open?", prompt_gate=gate)
        assert b"session/prompt" in proc.stdin.write.call_args.args[0]
    assert (registry.view(SESSION).target is APP) is refused


# ── a turn the engine or the agent starts ──


@pytest.mark.usefixtures("harness")
@pytest.mark.parametrize("reached", [True, False])
def test_a_turn_the_agent_starts_keeps_the_window_it_reached_before_it_was_read(
    tmp_path, registry, reached
) -> None:
    """On a shared process: the turn's calls may run before the chat takes the turn."""
    rt, handle = shared._session(tmp_path)
    handle.bind_session_key(SESSION)
    queue = rt._session_queues["s-1"]
    _drive(registry)

    async def scenario() -> None:
        handle.watch_agent_turns(lambda: None)
        queue.put_nowait(shared._chunk("s-1", "the job finished"))
        assert registry.view(SESSION).target is None
        turn = _drive(registry, window=reached)
        queue.put_nowait(shared._autonomous_end("s-1"))
        record = ls.track_turn(SESSION)
        async for _event in handle.stream_unsolicited():
            pass
        assert record.turn == turn == registry.view(SESSION).turn

    asyncio.run(scenario())
    assert (registry.view(SESSION).target is APP) is reached
    asyncio.run(rt.terminate_session("s-1"))


@pytest.mark.asyncio
async def test_a_turn_the_agent_starts_on_a_process_of_its_own(registry) -> None:
    client, reader, _proc = own_process._client(on_turn=lambda _client: None)
    client._session_key, client._session_id = SESSION, "s1"
    _drive(registry)
    await own_process._handed_off(client, reader, own_process._chunk("the job finished"))
    assert registry.view(SESSION).target is None
    assert client._agent_turn_start.live_turn == registry.view(SESSION).turn
    await client._stop_idle_reader()


@pytest.mark.usefixtures("harness")
@pytest.mark.parametrize("busy", ["another wake", "a prompt", "a control reply", "nobody"])
def test_a_wake_has_its_number_whatever_its_reader_does(tmp_path, registry, busy) -> None:
    """On a shared process: its calls run while the chat still reads or waits for another."""
    rt, handle = shared._session(tmp_path)
    handle.bind_session_key(SESSION)
    queue = rt._session_queues["s-1"]

    async def scenario() -> None:
        if busy != "nobody":
            handle.watch_agent_turns(lambda: None)
        if busy == "a control reply":
            handle._awaited_responses.add(99)
        elif busy == "a prompt":

            async def answered(_m: str, _p: Any, *, on_reserved: Any, before_write: Any) -> int:
                on_reserved(7)
                before_write()
                queue.put_nowait(shared._chunk("s-1", "the answer"))
                _drive(registry)
                queue.put_nowait(shared._chunk("s-1", "goes on"))
                assert registry.view(SESSION).target is APP, "its own frames start no turn"
                queue.put_nowait(JsonRpcMessage(id=7, result={"stopReason": "end_turn"}))
                await asyncio.sleep(0)
                return 7

            rt.send_request = answered
            _drive(registry)
        elif busy == "another wake":
            queue.put_nowait(shared._chunk("s-1", "the first job"))
        first = ls.track_turn(SESSION)
        reading = handle.prompt("go on") if busy == "a prompt" else handle.stream_unsolicited()
        if busy in ("a prompt", "another wake"):
            await anext(reading)
            _drive(registry)
            if busy == "another wake":
                queue.put_nowait(shared._autonomous_end("s-1"))
        else:
            _drive(registry)
        queue.put_nowait(shared._chunk("s-1", "the second job"))
        assert registry.view(SESSION).target is None, "numbered as it came off the wire"
        turn = _drive(registry)
        async for _event in reading:
            pass
        assert first.turn is None or first.turn < turn
        queue.put_nowait(shared._autonomous_end("s-1"))
        handle._awaited_responses.clear()
        if busy == "nobody":
            handle.watch_agent_turns(lambda: None)
        handle._rearm_agent_turn()
        second = ls.track_turn(SESSION)
        async for _event in handle.stream_unsolicited():
            pass
        assert second.turn == turn, "the replay keeps the number"
        assert registry.view(SESSION).target is APP

    asyncio.run(scenario())
    asyncio.run(rt.terminate_session("s-1"))


def _reading(tmp_path: Any, scenario: Any) -> None:
    """Run *scenario* on a claude session of a shared process: its runtime, handle and queue."""
    rt, handle = shared._session(tmp_path)
    handle.bind_session_key(SESSION)
    handle.watch_agent_turns(lambda: None)
    asyncio.run(scenario(rt, handle, rt._session_queues["s-1"]))
    asyncio.run(rt.terminate_session("s-1"))


@pytest.mark.usefixtures("harness")
def test_a_wake_after_a_prompt_that_failed_is_a_turn(tmp_path, registry) -> None:
    """The error, and the wake's first frame, come while the prompt's write still drains."""

    async def scenario(rt: Any, handle: Any, queue: Any) -> None:
        async def failed(_m: str, _p: Any, *, on_reserved: Any, before_write: Any) -> int:
            on_reserved(7)
            before_write()
            _drive(registry)
            queue.put_nowait(JsonRpcMessage(id=7, error={"code": -32603, "message": "no"}))
            queue.put_nowait(shared._chunk("s-1", "a job finished"))
            assert registry.view(SESSION).target is None
            return 7

        rt.send_request = failed
        with pytest.raises(AcpError):
            async for _event in handle.prompt("what is open?"):
                pass

    _reading(tmp_path, scenario)


@pytest.mark.usefixtures("harness")
def test_the_frames_between_two_wakes_that_end_the_first(tmp_path, registry) -> None:
    """A reply nobody waits for ends a wake, as it ends its reader; no other frame here does."""

    async def scenario(_rt: Any, handle: Any, queue: Any) -> None:
        def reaches(*frames: JsonRpcMessage) -> bool:
            """Whether the window outlives *frames* and the next chunk."""
            _drive(registry)
            for frame in (*frames, shared._chunk("s-1", "goes on")):
                queue.put_nowait(frame)
            return registry.view(SESSION).target is APP

        queue.put_nowait(shared._chunk("s-1", "the first job"))
        handle._awaited_responses.add(99)
        assert reaches(JsonRpcMessage(id=99, result={})), "a control reply"
        odd = {"sessionUpdate": "usage_update", "_meta": {"_claude/origin": {"kind": ["x"]}}}
        assert reaches(shared._update("s-1", odd)), "an origin of no known kind"
        assert not reaches(JsonRpcMessage(id=5, result={"stopReason": "end_turn"})), "a late one"
        handle._awaited_responses.clear()
        queue.put_nowait(shared._autonomous_end("s-1"))
        _drive(registry)
        shared_frame = shared._chunk("s-1", "whose is it?")
        shared_frame.fanout_no_owner = True
        queue.put_nowait(shared_frame)
        assert registry.view(SESSION).target is APP, "a frame that names no session"

    _reading(tmp_path, scenario)


@pytest.mark.usefixtures("harness")
def test_a_reader_that_leaves_ends_the_turn_it_read(tmp_path, registry) -> None:
    """A wake may send no closing frame, and frames of no turn may still be queued."""

    async def scenario(_rt: Any, handle: Any, queue: Any) -> None:
        queue.put_nowait(shared._chunk("s-1", "the first job"))
        reading = handle.stream_unsolicited()
        await anext(reading)
        queue.put_nowait(shared._update("s-1", {"sessionUpdate": "available_commands_update"}))
        await reading.aclose()
        await handle.wait_turn_done(default_timeout())
        _drive(registry)
        queue.put_nowait(shared._chunk("s-1", "the second job"))
        assert registry.view(SESSION).target is None

    _reading(tmp_path, scenario)


@pytest.mark.usefixtures("harness")
def test_a_reader_that_leaves_ends_no_turn_that_began_since(tmp_path, registry) -> None:
    """A control request took the wake's first frame, so the queue is empty."""

    async def scenario(rt: Any, handle: Any, queue: Any) -> None:
        async def answered(_m: str, _p: Any, *, on_reserved: Any, before_write: Any) -> int:
            on_reserved(7)
            before_write()
            queue.put_nowait(JsonRpcMessage(id=7, result={"stopReason": "end_turn"}))
            return 7

        rt.send_request = answered
        reading = handle.prompt("what is open?")
        while (await anext(reading)).kind != EVENT_COMPLETE:
            pass
        queue.put_nowait(shared._chunk("s-1", "a job finished"))
        queue.get_nowait()
        async for _event in reading:
            pass
        _drive(registry)
        queue.put_nowait(shared._chunk("s-1", "goes on"))
        assert registry.view(SESSION).target is APP

    _reading(tmp_path, scenario)


@pytest.mark.asyncio
async def test_a_wake_is_numbered_while_a_request_reads_a_process_of_its_own(registry) -> None:
    """The request's wait keeps the wake's frames for it: its calls run meanwhile."""
    client, reader, _proc = own_process._client(on_turn=lambda _client: None)
    client._session_key, client._session_id = SESSION, "s1"
    client._maybe_start_idle_reader()
    _drive(registry)
    waiting = asyncio.create_task(client._wait_for_response(5, timeout=default_timeout()))
    await async_wait_until(lambda: client._agent_turn_held is not None)
    own_process._feed(reader, own_process._chunk("the job finished"))
    await async_wait_until(lambda: registry.view(SESSION).target is None)
    turn = _drive(registry)
    own_process._feed(reader, {"jsonrpc": "2.0", "id": 5, "result": {}})
    await waiting
    own_process._feed(reader, own_process._chunk("more"), own_process._AUTONOMOUS_END)
    record = ls.track_turn(SESSION)
    async for _event in client.stream_unsolicited():
        pass
    assert record.turn == turn == registry.view(SESSION).turn
    assert registry.view(SESSION).target is APP
    own_process._feed(reader, own_process._chunk("another job"))
    await async_wait_until(lambda: registry.view(SESSION).target is None)
    await client._stop_idle_reader()


@pytest.mark.usefixtures("harness")
def test_a_prompt_keeps_its_own_number_when_it_reads_a_wakes_frame(tmp_path, registry) -> None:
    """Its end is its own: the wake that it read a frame of goes on."""
    rt, handle = shared._session(tmp_path)
    handle.bind_session_key(SESSION)
    queue = rt._session_queues["s-1"]

    async def scenario() -> None:
        record = ls.track_turn(SESSION)
        written: list[int] = []

        async def send(_m: str, _p: Any, *, on_reserved: Any, before_write: Any) -> int:
            on_reserved(7)
            before_write()
            written.append(registry.turn_of(SESSION))
            wake = shared._chunk("s-1", "a job finished")
            ls.wake_began(SESSION, wake)
            queue.put_nowait(wake)
            queue.put_nowait(JsonRpcMessage(id=7, result={"stopReason": "end_turn"}))
            return 7

        rt.send_request = send
        async for _event in handle.prompt("what is open?"):
            pass
        assert [record.turn] == written
        assert record.turn < registry.turn_of(SESSION)

    asyncio.run(scenario())
    asyncio.run(rt.terminate_session("s-1"))


def _kas_boundary(kind: str, session_id: str = "sA", **fields: Any) -> JsonRpcMessage:
    meta = {"kiro": {"kind": kind, **fields}}
    update = {"sessionUpdate": "session_info_update", "_meta": meta}
    params = {"sessionId": session_id, "update": update}
    return JsonRpcMessage(method="session/update", params=params)


@pytest.mark.asyncio
@pytest.mark.parametrize("kas_jobs", [False, True])
async def test_a_wake_of_the_engine_starts_when_it_is_queued(registry, kas_jobs) -> None:
    """A wake's calls may run before anybody reads it: its reader takes no window away."""
    queue = agent_turns.frame_queue_for(False, kas_jobs)
    handle = AcpSessionHandle("sA", queue, _Runtime(queue), session_key=SESSION)
    if kas_jobs:
        handle.watch_agent_turns(lambda: None)
    _drive(registry)
    queue.put_nowait(_kas_boundary("turn_start", "other-session"))
    queue.put_nowait(_kas_boundary("turn_start", userMessageTag="u1"))
    several = _kas_boundary("turn_start")
    several.params.pop("sessionId")
    several.fanout_no_owner = True
    queue.put_nowait(several)
    assert registry.view(SESSION).target is APP
    start = _kas_boundary("turn_start")
    queue.put_nowait(start)
    assert registry.view(SESSION).target is None
    turn = _drive(registry)
    # Read ahead and put back, as the end of another turn does.
    queue.put_nowait(start)
    assert registry.view(SESSION).target is APP
    queue.put_nowait(_kas_boundary("turn_end"))
    record = ls.track_turn(SESSION)
    async for _event in handle.observe_turn(idle_window=0):
        pass
    assert registry.view(SESSION).target is APP
    assert record.turn == turn


# ── what a turn that is over leaves alone ──


def _walk(app: AppRef = APP) -> Any:
    return SimpleNamespace(
        app=app, key=app.window_key, image_path="/walk.jpg", image_jpeg=b"", captured_at=1.0
    )


@pytest.mark.parametrize("withheld", [True, False])
def test_a_late_end_call_takes_nothing_of_the_turn_that_came_since(
    registry, monkeypatch, withheld
) -> None:
    """The whole tool: the snapshots, the stream and the screen's hold, each under its own
    lock, so nothing is lost wherever the new turn's own work falls between them."""
    from kiro_crew.computer_use import tools

    index = SnapshotIndex()
    svc = ComputerUseService(backend=FakeComputerUseBackend(), idx=index)
    hold = display_awake.DisplayAwakeHold(lambda: SimpleNamespace(set_active=lambda _on: None))
    monkeypatch.setattr(display_awake, "get_shared", lambda: hold)
    accepted = registry.turn_of(SESSION)
    old, new = _walk(), _walk(AppRef(name="Notes", pid=UNALLOCATABLE_PID, window_id=9))

    def end(turn: int) -> None:
        with frame_scope(session_key=SESSION, turn=turn, withheld=withheld):
            args = (tools.TOOL_END_TURN, {}, svc, None, None, None, SESSION, "", "")
            tools._run(*args, kept_back=[])

    with frame_scope(session_key=SESSION, turn=accepted):
        index.put(old, session_key=SESSION, turn=screencast.active_turn())
    ls.prompt_began(SESSION)
    turn = _drive(registry)
    with frame_scope(session_key=SESSION, turn=turn):
        index.put(new, session_key=SESSION, turn=screencast.active_turn())
        hold.hold(SESSION, turn=screencast.active_turn())
    end(accepted)
    assert index.app_keys(SESSION) == (old.key, new.key), "it takes nothing"
    assert registry.view(SESSION).turn_open
    assert hold._deadlines
    end(turn)
    assert index.app_keys(SESSION) == ()
    assert not registry.view(SESSION).turn_open
    assert not hold._deadlines
    hold.stop()


def _index_use(_request: Any) -> tuple[Any, Any, Any]:
    index, walk = SnapshotIndex(), _walk()
    return (
        lambda turn: index.put(walk, session_key=SESSION, turn=turn),
        lambda turn: index.end_turn(session_key=SESSION, turn=turn),
        lambda: bool(index.app_keys(SESSION)),
    )


def _hold_use(request: Any) -> tuple[Any, Any, Any]:
    hold = display_awake.DisplayAwakeHold(lambda: SimpleNamespace(set_active=lambda _on: None))
    request.addfinalizer(hold.stop)
    return (
        lambda turn: hold.hold(SESSION, turn=turn),
        lambda turn: hold.release(SESSION, turn=turn),
        lambda: bool(hold._deadlines),
    )


@pytest.mark.parametrize("use", [_index_use, _hold_use], ids=["snapshots", "screen hold"])
def test_a_late_call_takes_and_leaves_nothing_after_a_later_turn(request, use) -> None:
    """Also once that turn released what it had, so nothing is left to compare with."""
    take, release, held = use(request)
    take(4)
    take(5)
    release(4)
    assert held(), "a late end"
    release(5)
    assert not held()
    take(4)
    assert not held(), "a late call"
    take(5)
    assert held(), "the turn goes on after its end call"
    # A call with no number, outside a gateway.
    release(None)
    assert not held()
    take(None)
    assert held()


def test_the_turns_of_the_oldest_sessions_are_forgotten(monkeypatch) -> None:
    monkeypatch.setattr(cu_types, "MAX_FENCED_SESSIONS", 2)
    fence = cu_types.TurnFence()
    assert not any(fence.late(key, turn) for turn, key in enumerate("abac", start=1))
    assert (fence.late("a", 1), fence.late("c", 1), fence.late("b", 1)) == (True, True, False)


def test_an_end_call_outside_any_gateway_ends_its_session() -> None:
    """``kirocrew computer call``: no turn is known, so the end takes all, as before."""
    index = SnapshotIndex()
    index.put(_walk(), session_key=SESSION)
    index.end_turn(session_key=SESSION)
    assert index.app_keys(SESSION) == ()
    assert screencast.active_turn() is None


@pytest.mark.asyncio
async def test_a_screenshot_whose_turn_is_over_as_it_arrives_is_not_relayed(
    home, mock_sel, registry, monkeypatch
) -> None:
    """The card would take it for its own: it is stamped with the time it arrived at."""
    monkeypatch.setattr("kiro_crew.dashboard.origin.is_loopback", lambda _remote: True)
    monkeypatch.setattr(
        "kiro_crew.computer_use.gate.permitted_observation_channels",
        lambda **_k: {screencast.OBS_SCREENSHOT},
    )
    posts: Queue[Any] = Queue()
    monkeypatch.setattr(screencast, "_post_frame", posts.put)
    snap = SimpleNamespace(
        image_jpeg=b"\xff", has_secure=False, app=APP, image_width=1, image_height=1
    )
    with frame_scope(session_key=SESSION):
        assert screencast.emit_snapshot_frame(snap)
    body = await asyncio.to_thread(posts.get, timeout=default_timeout())
    app, relayed = _frame_app(), []

    async def deliver(_event: str, payload: Any) -> int:
        relayed.append(payload)
        return 1

    app["state"].deliver_ws_owners = deliver
    async with TestClient(TestServer(app)) as client:

        async def subscribers(sent: Any) -> int:
            answer = await client.post("/api/computer-use/frame", json=sent)
            return (await answer.json())["subscribers"]

        assert await subscribers(body) == 1
        ls.prompt_began(SESSION)
        assert await subscribers(body) == 0
        # An older sender names no turn.
        assert await subscribers({k: v for k, v in body.items() if k != "turn"}) == 1
    assert len(relayed) == 2


def test_a_call_accepted_before_the_runners_end_opens_nothing_after_it(registry) -> None:
    """A stop comes while the call waits for a worker, and no prompt follows."""
    record = ls.track_turn(SESSION)
    ls.prompt_began(SESSION)
    accepted = registry.turn_of(SESSION)
    # The agent's own end is not the last word: its next call goes on.
    registry.turn_ended(SESSION, turn=accepted)
    _drive(registry)
    assert registry.view(SESSION).driving(500.0)
    registry.turn_ended(SESSION, turn=record.turn, final=True)
    with frame_scope(session_key=SESSION, turn=accepted):
        ls.publish_target(_walk(), BUDGET)
        assert not registry.in_turn(SESSION, screencast.active_turn())
    assert not registry.view(SESSION).driving(500.0)


def test_a_turn_whose_runner_goes_on_keeps_its_number(registry, monkeypatch) -> None:
    """It waits for an answer while many other chats start turns."""
    monkeypatch.setattr(ls, "MAX_TRACKED_SESSIONS", 2)
    record = ls.track_turn(SESSION)
    ls.prompt_began(SESSION)
    for n in range(4):
        registry.turn_began(f"other-{n}")
    assert registry.turn_of(SESSION) == record.turn
    registry.turn_ended(SESSION, turn=record.turn, final=True)
    for n in range(4):
        registry.turn_began(f"other-{n}")
    assert registry.view(SESSION) is None


def test_a_late_call_neither_reads_nor_drops_a_later_turns_snapshot(registry) -> None:
    index, old, new = SnapshotIndex(), _walk(), _walk()
    old.captured_at = new.captured_at = time.monotonic()
    index.put(old, session_key=SESSION, turn=4)
    assert index.require(old.key, "TextEdit", session_key=SESSION, turn=4) is old
    index.put(new, session_key=SESSION, turn=5)
    with pytest.raises(StaleIndex, match="computer_get_state"):
        index.require(new.key, "TextEdit", session_key=SESSION, turn=4)
    index.invalidate(new.key, session_key=SESSION, turn=4)
    # An action of the last turn, through the service, which finds the window changed.
    svc = ComputerUseService(backend=FakeComputerUseBackend(), idx=index)
    with frame_scope(session_key=SESSION, turn=4):
        with pytest.raises(StaleIndex, match="computer_get_state"):
            svc.cached(APP, session_key=SESSION)
        svc._drifted(APP, ElementRec(index=1, role="AXButton"), None, session_key=SESSION)
    assert index.require(new.key, "TextEdit", session_key=SESSION, turn=5) is new
    index.invalidate(new.key, session_key=SESSION, turn=5)
    assert index.app_keys(SESSION) == ()


@pytest.mark.parametrize("overtaken", [True, False])
def test_a_walk_the_next_turn_overtook_is_not_its_snapshot(registry, overtaken) -> None:
    """Also while that turn has read nothing: the model holds the indices of an older walk."""
    backend = FakeComputerUseBackend()
    svc = ComputerUseService(backend=backend, idx=SnapshotIndex())
    seen = Snapshot(app=APP, captured_at=time.monotonic())
    svc.index.put(seen, session_key=SESSION, turn=registry.turn_of(SESSION))

    def slow(_app: AppRef, _req: Any) -> Any:
        if overtaken:
            ls.prompt_began(SESSION)
        snap = Snapshot(app=APP, captured_at=time.monotonic())
        return DriverResult(ok=True, snapshot=snap)

    backend.snapshot = slow  # type: ignore[method-assign]
    with frame_scope(session_key=SESSION):
        late = svc.snapshot(APP, replace(BUDGET, want_image=False), session_key=SESSION)
    with frame_scope(session_key=SESSION, turn=registry.turn_of(SESSION)):
        assert svc.cached(APP, session_key=SESSION) is (seen if overtaken else late)


def test_no_turn_starts_or_ends_between_the_check_and_the_store(registry, monkeypatch) -> None:
    svc = ComputerUseService(backend=FakeComputerUseBackend(), idx=SnapshotIndex())
    snap = Snapshot(app=APP, captured_at=time.monotonic())
    monkeypatch.setattr(
        svc.backend, "snapshot", lambda _app, _req: DriverResult(ok=True, snapshot=snap)
    )
    put, dropped, seen = svc.index.put, svc.index.end_turn, []
    monkeypatch.setattr(
        svc.index, "put", lambda *a, **k: (seen.append(registry._lock.locked()), put(*a, **k))
    )
    with frame_scope(session_key=SESSION):
        svc.snapshot(APP, replace(BUDGET, want_image=False), session_key=SESSION)
        turn = registry.turn_of(SESSION)
        monkeypatch.setattr(
            svc.index,
            "end_turn",
            lambda **k: (seen.append(registry.in_turn(SESSION, turn)), dropped(**k)),
        )
        svc.end_turn(session_key=SESSION)
    # The store holds the turn; the drop comes once no walk of the turn can store any more.
    assert seen == [True, False]
    assert svc.index.app_keys(SESSION) == ()


def test_a_dispatch_publishes_for_the_turn_it_was_accepted_in(registry) -> None:
    """A slow walk that a new turn overtook, and a call that waited past the next prompt."""
    with frame_scope(session_key=SESSION):
        ls.prompt_began(SESSION)
        ls.publish_target(_walk(), BUDGET)
    assert registry.view(SESSION).target is None
    accepted = registry.turn_of(SESSION)
    ls.prompt_began(SESSION)
    with frame_scope(session_key=SESSION, turn=accepted):
        ls.publish_target(_walk(), BUDGET)
        assert screencast.active_scope().turn == accepted
    view = registry.view(SESSION)
    assert (view.target, view.turn_open, view.in_flight) == (None, False, 0)
    with frame_scope(session_key=SESSION, turn=registry.turn_of(SESSION)):
        ls.publish_target(_walk(), BUDGET)
    assert registry.view(SESSION).driving(500.0)


@pytest.mark.asyncio
@pytest.mark.parametrize("session", ["subagent:d1", SESSION])
async def test_a_capture_still_running_as_a_follow_up_starts_gives_it_nothing(
    home, registry, monkeypatch, session
) -> None:
    """A sub-agent is stopped while the driver captures, and continued on its own session. The
    follow-up is a prompt of its own, so the number taken as the gateway admits the call is
    the stopped run's: the capture, its screenshot and its end say nothing about the new one.
    """
    posts: list[Any] = []
    monkeypatch.setattr(screencast, "_post_frame", posts.append)
    monkeypatch.setattr(
        "kiro_crew.computer_use.gate.permitted_observation_channels",
        lambda **_k: {screencast.OBS_SCREENSHOT},
    )
    monkeypatch.setattr(ls, "_shared_driving", registry)
    capturing, go_on = threading.Event(), threading.Event()
    relayed: list[bool] = []

    def dispatch(tool: str, _args: Any, **_: Any) -> str:
        if tool == "computer_get_state":
            capturing.set()
            assert go_on.wait(default_timeout())
            ls.publish_target(_walk(), BUDGET)
            snap = SimpleNamespace(
                image_jpeg=b"\xff", has_secure=False, app=APP, image_width=1, image_height=1
            )
            relayed.append(screencast.emit_snapshot_frame(snap))
        return "ok"

    monkeypatch.setattr("kiro_crew.computer_use.tools.dispatch_tool", dispatch)
    registry.dispatch_started(session)
    registry.dispatch_ended(session)
    headers = {"X-Session-Key": session}

    def call(client: TestClient, tool: str) -> Any:
        body = {"tool": tool, "args": {}, "session_key": session}
        return client.post("/api/computer-use/invoke", json=body, headers=headers)

    async with TestClient(TestServer(_make_app())) as client:
        late = asyncio.ensure_future(call(client, "computer_get_state"))
        await async_wait_until(capturing.is_set)
        ls.prompt_began(session)
        go_on.set()
        assert (await late).status == 200
        assert (await call(client, "computer_list_apps")).status == 200
    view = registry.view(session)
    assert (view.target, view.in_flight, relayed) == (None, 0, [True])
    # Its screenshot names the stopped run's turn, which the ingress refuses.
    assert not any(registry.in_turn(session, post["turn"]) for post in posts)
    assert not view.driving(500.0)


def test_a_turn_keeps_its_number_before_it_drives(registry) -> None:
    """A chat's first prompt: its own end must find it, however late its first call comes."""
    record = ls.track_turn(SESSION)
    ls.prompt_began(SESSION)
    assert registry.turn_of(SESSION) == record.turn == _drive(registry)
    registry.turn_ended(SESSION, turn=record.turn)
    assert not registry.view(SESSION).turn_open
