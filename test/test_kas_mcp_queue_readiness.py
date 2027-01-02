"""The managed-readiness barrier waits for a server that is queued, not stuck.

KAS connects one process's MCP servers a few at a time and reports a queued server
as ``connecting``; Crew's managed servers are merged last, so on an agent with many
servers they can still be queued when the plain budget runs out. These tests pin
that the barrier keeps waiting while the host's connect queue visibly moves (any
session's snapshot settles more servers), up to a bounded allowance, and that every
other path keeps failing exactly where it failed before: no movement, a pending
server that is not ``connecting``, a runtime with no progress tracker.

The clock is scripted: the handle's queue replays frames at set times and raises
the wait's timeout at a set time, so no test sleeps or races a real deadline. It
is two clocks, as on Windows, where a host sleep moves ``time.monotonic()`` and
leaves ``platform_compat.awake_now()`` where it was.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from session_handle_helpers import bare_session_handle

from kiro_crew import platform_compat
from kiro_crew.acp import session_handle
from kiro_crew.acp.mcp_connect_progress import McpConnectProgress
from kiro_crew.acp.mcp_session_report import McpSessionReport
from kiro_crew.acp.mcp_spawn_gate_read import GateRead, GateWaiter
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.session_handle_mcp import (
    GOVERNED_SETTLE_SECS,
    QUEUE_EXTENSION_SECS,
    KasGovernanceOffError,
)
from kiro_crew.acp.session_handle_runtime_contract import AcpRequestTimeout
from kiro_crew.acp.types import METHOD_KAS_MCP_STATUS, JsonRpcMessage
from kiro_crew.mcp_gateway.hashing import queue_session_digest

_SID = "sess-queue"
_OTHER = "sess-other"
_CLIENT = {"kiro": {"resource": {"source": {"origin": "client"}}}}
_PROFILE = {"kiro": {"resource": {"source": {"origin": "profile"}}}}
_BUDGET = 90.0
_CORE = "kirocrew-core"


def _status(*servers: dict, session: str = _SID) -> JsonRpcMessage:
    return JsonRpcMessage(
        method=METHOD_KAS_MCP_STATUS, params={"sessionId": session, "servers": list(servers)}
    )


def _crew(status: str) -> dict:
    entry: dict = {"name": _CORE, "status": status, "_meta": _CLIENT}
    if status == "connected":
        entry["tools"] = [{"name": "ping", "description": "probe", "disabled": False}]
    return entry


def _agent_servers(settled: int, total: int = 8) -> list[dict]:
    """An agent's own servers, the first *settled* of them connected."""
    return [
        {
            "name": f"agent-{i}",
            "status": "connected" if i < settled else "connecting",
            "_meta": _PROFILE,
        }
        for i in range(total)
    ]


class _Clock:
    """``awake_now`` counts awake time only; ``monotonic`` counts a host sleep too.

    The two start apart, so a time read from the wrong one is never a plausible one.
    """

    def __init__(self) -> None:
        self.awake = 1000.0
        self.slept = 4000.0

    def awake_now(self) -> float:
        return self.awake

    def monotonic(self) -> float:
        return self.awake + self.slept


class _ScriptedQueue:
    """The handle's queue, replaying ``(at, frame)`` steps on a scripted clock.

    A frame step moves the clock to *at* and returns the frame, after feeding it to
    the runtime's progress tracker the way the reader loop does. A ``None`` frame
    moves the clock to *at* and raises the wait's timeout; a third value is how
    long the host slept before it, which only ``monotonic`` counts. Running out of
    steps is a test bug, reported instead of hanging.
    """

    def __init__(self, clock: _Clock, progress: McpConnectProgress | None, steps) -> None:
        self._clock = clock
        self._progress = progress
        self._steps = list(steps)

    async def get(self) -> JsonRpcMessage:
        while True:
            if not self._steps:
                raise AssertionError("the barrier read past the scripted frames")
            at, frame, *slept = self._steps.pop(0)
            self._clock.awake = 1000.0 + at
            self._clock.slept += sum(slept)
            if frame is None:
                raise asyncio.TimeoutError
            if self._progress is not None:
                self._progress.observe(frame)
            # Another session's frame reaches the tracker only, as on the reader.
            if (frame.params or {}).get("sessionId") == _SID:
                return frame

    def put_nowait(self, _item) -> None:  # pragma: no cover - runtime death path only
        raise AssertionError("unexpected runtime death")

    def empty(self) -> bool:
        # A scripted frame arrives when it is read, so none is ever waiting.
        return True

    @property
    def unread(self) -> int:
        return len(self._steps)


def _handle(monkeypatch, steps, *, tracked: bool = True) -> AcpSessionHandle:
    clock = _Clock()
    # Through the facade: its mirror forwards the patch to every owner that binds
    # ``time``, and its undo restores them all.
    monkeypatch.setattr(session_handle, "time", SimpleNamespace(monotonic=clock.monotonic))
    monkeypatch.setattr(platform_compat, "awake_now", clock.awake_now)
    progress = McpConnectProgress() if tracked else None
    handle = bare_session_handle(runtime=None)
    handle._session_id = _SID
    handle._mcp_report = McpSessionReport()
    handle._mcp_report.begin_session([])
    handle._queue = _ScriptedQueue(clock, progress, steps)  # type: ignore[assignment]
    handle._apply_init_notification = lambda *_a, **_k: None  # type: ignore[method-assign]
    if progress is not None:
        handle._runtime = SimpleNamespace(mcp_connect_progress=progress)
    return handle


async def _wait(handle: AcpSessionHandle) -> None:
    await handle.wait_mcp_ready((_CORE,), _BUDGET)


# ── the tracker ───────────────────────────────────────────────────────────────


def test_only_a_rise_in_settled_servers_moves_the_epoch():
    progress = McpConnectProgress()
    progress.observe(_status(_crew("connecting"), *_agent_servers(0)))
    assert progress.epoch == 0
    progress.observe(_status(_crew("connecting"), *_agent_servers(2)))
    assert progress.epoch == 1
    # The same snapshot again, and a reconnect that drops the count, are no movement.
    progress.observe(_status(_crew("connecting"), *_agent_servers(2)))
    progress.observe(_status(_crew("connecting"), *_agent_servers(1)))
    assert progress.epoch == 1
    progress.observe(_status(_crew("connecting"), *_agent_servers(1)))
    assert progress.epoch == 1
    progress.observe(_status(_crew("connecting"), *_agent_servers(3)))
    assert progress.epoch == 2


def test_another_sessions_settling_counts_and_other_frames_do_not():
    progress = McpConnectProgress()
    progress.observe(_status(*_agent_servers(1), session=_OTHER))
    assert progress.epoch == 1
    for frame in (
        JsonRpcMessage(id=7, method=METHOD_KAS_MCP_STATUS, params={"sessionId": _SID}),
        JsonRpcMessage(method="_kiro/tools/didChange", params={"sessionId": _SID, "tags": []}),
        JsonRpcMessage(method=METHOD_KAS_MCP_STATUS, params={"servers": _agent_servers(5)}),
        JsonRpcMessage(method=METHOD_KAS_MCP_STATUS, params={"sessionId": _SID, "servers": 3}),
        JsonRpcMessage(method=METHOD_KAS_MCP_STATUS, params=None),
    ):
        progress.observe(frame)
    assert progress.epoch == 1


def test_the_tracker_forgets_the_oldest_session_past_its_cap():
    progress = McpConnectProgress()
    for i in range(1100):
        progress.observe(_status(*_agent_servers(1), session=f"s-{i}"))
    assert progress.epoch == 1100
    assert len(progress._last) == 1024


def test_the_tracker_keeps_a_fixed_size_key_for_any_session_id():
    progress = McpConnectProgress()
    progress.observe(_status(*_agent_servers(1), session="x" * 1_000_000))
    assert progress.epoch == 1
    assert [len(key) for key in progress._last] == [16]


def test_a_reload_of_the_same_session_counts_its_servers_settling_again():
    # A live MCP reload or a mode switch starts the same session id over from none
    # settled; its rises are queue movement even below the earlier activation's count.
    progress = McpConnectProgress()
    progress.observe(_status(*_agent_servers(9, total=9)))
    assert progress.epoch == 1
    progress.observe(_status(_crew("connecting"), *_agent_servers(0, total=9)))
    progress.observe(_status(_crew("connecting"), *_agent_servers(4, total=9)))
    assert progress.epoch == 2


# ── the barrier ───────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_queued_server_starts_after_the_budget_while_the_queue_moves(monkeypatch):
    handle = _handle(
        monkeypatch,
        [
            (1, _status(_crew("connecting"), *_agent_servers(0))),
            (60, _status(_crew("connecting"), *_agent_servers(4))),
            # The budget ends with the queue still ahead of kirocrew-core.
            (_BUDGET, None),
            (120, _status(_crew("connecting"), *_agent_servers(8))),
            (130, _status(_crew("connected"), *_agent_servers(8))),
        ],
    )
    await _wait(handle)


@pytest.mark.asyncio
async def test_with_no_movement_the_start_fails_at_the_budget_as_before(monkeypatch):
    handle = _handle(
        monkeypatch,
        [
            (1, _status(_crew("connecting"), *_agent_servers(0))),
            (_BUDGET, None),
        ],
    )
    with pytest.raises(AcpRequestTimeout) as caught:
        await _wait(handle)
    assert str(caught.value) == (
        "KAS managed MCP readiness timed out after 90s: kirocrew-core: connecting"
    )


@pytest.mark.asyncio
async def test_a_host_sleep_does_not_spend_the_budget(monkeypatch):
    handle = _handle(
        monkeypatch,
        [
            (1, _status(_crew("connecting"), *_agent_servers(0))),
            # The host slept 150s. The loop's timer counted it and fired at wake,
            # 20s of awake time in.
            (20, None, 150),
            (30, _status(_crew("connected"), *_agent_servers(0))),
        ],
    )
    await _wait(handle)


@pytest.mark.asyncio
async def test_after_a_host_sleep_the_start_still_fails_at_the_awake_budget(monkeypatch):
    handle = _handle(
        monkeypatch,
        [
            (1, _status(_crew("connecting"), *_agent_servers(0))),
            (20, None, 150),
            (_BUDGET, None),
        ],
    )
    with pytest.raises(AcpRequestTimeout) as caught:
        await _wait(handle)
    assert str(caught.value) == (
        "KAS managed MCP readiness timed out after 90s: kirocrew-core: connecting"
    )
    # It failed at the awake budget, not at the wake.
    assert handle._queue.unread == 0  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_the_governance_checkpoint_is_on_the_awake_clock(monkeypatch):
    governance_off = JsonRpcMessage(
        method="_kiro/mcp/governance_disabled",
        params={"sessionId": _SID, "reason": "api_failure"},
    )
    handle = _handle(monkeypatch, [(1, governance_off), (1 + GOVERNED_SETTLE_SECS, None)])
    with pytest.raises(KasGovernanceOffError):
        await _wait(handle)
    assert handle._queue.unread == 0  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_movement_does_not_extend_a_wait_for_a_server_that_is_not_connecting(
    monkeypatch,
):
    # Connected without its tools: no queue stands between it and readiness.
    hidden = {"name": _CORE, "status": "connected", "_meta": _CLIENT}
    handle = _handle(
        monkeypatch,
        [
            (1, _status(hidden, *_agent_servers(0))),
            (60, _status(hidden, *_agent_servers(4))),
            (_BUDGET, None),
        ],
    )
    with pytest.raises(AcpRequestTimeout) as caught:
        await _wait(handle)
    assert "timed out after 90s: kirocrew-core: tools not advertised" in str(caught.value)


@pytest.mark.asyncio
async def test_an_extension_needs_new_movement_since_the_last_one(monkeypatch):
    handle = _handle(
        monkeypatch,
        [
            (1, _status(_crew("connecting"), *_agent_servers(0))),
            (60, _status(_crew("connecting"), *_agent_servers(4))),
            (_BUDGET, None),
            # Extended to +180; nothing settles in that window.
            (_BUDGET * 2, None),
        ],
    )
    with pytest.raises(AcpRequestTimeout) as caught:
        await _wait(handle)
    message = str(caught.value)
    assert message.startswith("KAS managed MCP readiness timed out after 180s: kirocrew-core")
    assert "agent.session_start_timeout_secs" in message


@pytest.mark.asyncio
async def test_after_an_extension_a_server_missing_its_tools_gets_no_queue_advice(monkeypatch):
    hidden = {"name": _CORE, "status": "connected", "_meta": _CLIENT}
    handle = _handle(
        monkeypatch,
        [
            (1, _status(_crew("connecting"), *_agent_servers(0))),
            (60, _status(_crew("connecting"), *_agent_servers(4))),
            (_BUDGET, None),
            (150, _status(hidden, *_agent_servers(8))),
            (_BUDGET * 2, None),
        ],
    )
    with pytest.raises(AcpRequestTimeout) as caught:
        await _wait(handle)
    message = str(caught.value)
    assert message == (
        "KAS managed MCP readiness timed out after 180s: kirocrew-core: tools not advertised"
    )


@pytest.mark.asyncio
async def test_a_queue_that_keeps_moving_still_fails_at_the_allowance(monkeypatch):
    ceiling = _BUDGET + QUEUE_EXTENSION_SECS
    steps: list = [(1, _status(_crew("connecting"), *_agent_servers(0, total=40)))]
    settled = 0
    at = 1.0
    while at < ceiling:
        at += 30
        settled += 1
        steps.append((min(at, ceiling), _status(_crew("connecting"), *_agent_servers(settled, 40))))
    steps.append((ceiling, None))
    handle = _handle(monkeypatch, steps)
    with pytest.raises(AcpRequestTimeout) as caught:
        await _wait(handle)
    assert f"timed out after {ceiling:g}s" in str(caught.value)


@pytest.mark.asyncio
async def test_another_sessions_settling_extends_the_wait(monkeypatch):
    handle = _handle(
        monkeypatch,
        [
            (1, _status(_crew("connecting"), *_agent_servers(0))),
            # An earlier session's servers, ahead in the same process queue, settle.
            (50, _status(*_agent_servers(3), session=_OTHER)),
            (_BUDGET, None),
            (100, _status(_crew("connected"), *_agent_servers(8))),
        ],
    )
    await _wait(handle)


@pytest.mark.asyncio
async def test_a_runtime_without_a_tracker_never_extends(monkeypatch):
    handle = _handle(
        monkeypatch,
        [
            (1, _status(_crew("connecting"), *_agent_servers(0))),
            (60, _status(_crew("connecting"), *_agent_servers(4))),
            (_BUDGET, None),
        ],
        tracked=False,
    )
    with pytest.raises(AcpRequestTimeout, match="timed out after 90s"):
        await _wait(handle)


# ── the bound ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("budget", [90, 900])
def test_the_subagent_startup_watchdog_outlives_session_new_plus_the_longest_wait(
    budget, monkeypatch
):
    from kiro_crew.config import live
    from kiro_crew.config.sections_agent import AgentConfig
    from kiro_crew.subagent import SubagentManager

    manager = SubagentManager.__new__(SubagentManager)
    manager._startup_timeout_override = None
    snapshot = SimpleNamespace(agent=AgentConfig(session_start_timeout_secs=budget))
    monkeypatch.setattr(live, "snapshot", lambda: snapshot)
    # session/new may spend its whole budget, then the barrier its budget plus
    # the queue allowance; the watchdog must not reap that start first.
    assert manager._startup_deadline > budget + budget + QUEUE_EXTENSION_SECS


# ── the reader feeds the tracker ──────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_reader_counts_a_status_frame_for_a_session_it_does_not_route():
    from acp_runtime_helpers import (
        _drain,
        _feed,
        _make_runtime,
        _register,
        _start_reader,
        _stop_reader,
    )

    def raw(msg: JsonRpcMessage) -> dict:
        return {"jsonrpc": "2.0", "method": msg.method, "params": msg.params}

    rt, reader, _proc = _make_runtime()
    queues = _register(rt, _SID)
    task = await _start_reader(rt)
    try:
        _feed(reader, raw(_status(*_agent_servers(2), session=_OTHER)))
        _feed(reader, raw(_status(_crew("connecting"), *_agent_servers(1))))
        await _drain(reader)
    finally:
        await _stop_reader(task)
    assert rt.mcp_connect_progress.epoch == 2
    # Routing is unchanged: only the registered session's frame reached a queue.
    assert queues[_SID].qsize() == 1


@pytest.mark.asyncio
async def test_a_malformed_status_entry_does_not_stop_the_reader():
    from acp_runtime_helpers import (
        _drain,
        _feed,
        _make_runtime,
        _register,
        _start_reader,
        _stop_reader,
    )

    rt, reader, _proc = _make_runtime()
    queues = _register(rt, _SID)
    task = await _start_reader(rt)
    try:
        for bad in ([], {"x": 1}, 7, None):
            _feed(
                reader,
                {
                    "jsonrpc": "2.0",
                    "method": METHOD_KAS_MCP_STATUS,
                    "params": {"sessionId": _OTHER, "servers": [{"name": "ext", "status": bad}]},
                },
            )
        _feed(
            reader,
            {
                "jsonrpc": "2.0",
                "method": METHOD_KAS_MCP_STATUS,
                "params": {"sessionId": _SID, "servers": _agent_servers(1)},
            },
        )
        await _drain(reader)
        assert not task.done()
    finally:
        await _stop_reader(task)
    assert rt.mcp_connect_progress.epoch == 1
    assert queues[_SID].qsize() == 1


# ── the MCP gateway's spawn gate ─────────────────────────────────────────────

_STUB_ARGV = ("/usr/bin/python3", "-m", "kiro_crew.mcp_gateway.stub", "--server", _CORE)
_KEY = "dashboard:chat-queue"


def _gated(monkeypatch, steps, reads, *, stubbed: bool = True) -> tuple[AcpSessionHandle, list]:
    """A handle whose required server launches as a broker stub, and whose spawn
    gate reads answer *reads* in turn: the first is the baseline at the start, and
    a baseline that answers None is tried once more. A ``(granted, queued)`` pair
    reads as a gate that lists no waiters.

    Returns the handle and the list of reads still unanswered, so a test can pin
    how many reads the barrier made.
    """
    from kiro_crew.acp import mcp_spawn_gate_read

    handle = _handle(monkeypatch, steps)
    handle._session_key = _KEY
    handle._mcp_launches = {_CORE: (_STUB_ARGV,) if stubbed else (("/bin/kirocrew", "mcp"),)}
    pending = list(reads)

    async def read():
        if not pending:
            raise AssertionError("the barrier read the spawn gate more often than scripted")
        answer = pending.pop(0)
        return answer if answer is None or isinstance(answer, GateRead) else GateRead(*answer)

    monkeypatch.setattr(mcp_spawn_gate_read, "read_spawn_gate", read)
    return handle, pending


def _no_movement() -> list:
    """This session's own servers never settle: the epoch stays put."""
    return [(1, _status(_crew("connecting"), *_agent_servers(0)))]


@pytest.mark.asyncio
async def test_the_spawn_gate_granting_with_waiters_extends_once_and_the_start_goes_on(
    monkeypatch,
):
    steps = [
        *_no_movement(),
        (_BUDGET, None),
        (100, _status(_crew("connected"), *_agent_servers(0))),
    ]
    handle, left = _gated(monkeypatch, steps, [(10, 23), (28, 5)])
    await _wait(handle)
    assert left == []


@pytest.mark.asyncio
async def test_a_gate_that_keeps_granting_extends_up_to_the_ceiling_then_fails(monkeypatch):
    ceiling = _BUDGET + QUEUE_EXTENSION_SECS
    steps = [*_no_movement(), (_BUDGET, None), (_BUDGET * 2, None), (_BUDGET * 3, None)]
    steps.append((ceiling, None))
    handle, left = _gated(monkeypatch, steps, [(10, 23), (20, 15), (30, 9), (40, 4)])
    with pytest.raises(AcpRequestTimeout) as caught:
        await _wait(handle)
    # Read at the start and at each deadline before the ceiling, never at it.
    assert left == []
    assert str(caught.value) == (
        f"KAS managed MCP readiness timed out after {ceiling:g}s: kirocrew-core: connecting. "
        "The MCP gateway was still starting servers a few at a time, with 4 start(s) "
        "waiting; an agent with many servers may need a larger "
        "`agent.session_start_timeout_secs`."
    )


@pytest.mark.asyncio
async def test_a_gate_that_stops_answering_is_not_named_in_the_timeout(monkeypatch):
    # It extended once on the gate; the read at the next deadline failed, so the
    # count of waiting starts is 90s old and the message does not repeat it.
    steps = [*_no_movement(), (_BUDGET, None), (_BUDGET * 2, None)]
    handle, left = _gated(monkeypatch, steps, [(10, 23), (28, 5), None])
    with pytest.raises(AcpRequestTimeout) as caught:
        await _wait(handle)
    assert left == []
    assert "MCP gateway" not in str(caught.value)
    assert str(caught.value).startswith(
        "KAS managed MCP readiness timed out after 180s: kirocrew-core: connecting. "
        "The host was still connecting"
    )


@pytest.mark.asyncio
async def test_a_gate_that_granted_nothing_fails_at_the_budget_as_before(monkeypatch):
    handle, left = _gated(monkeypatch, [*_no_movement(), (_BUDGET, None)], [(10, 23), (10, 23)])
    with pytest.raises(AcpRequestTimeout) as caught:
        await _wait(handle)
    assert left == []
    assert str(caught.value) == (
        "KAS managed MCP readiness timed out after 90s: kirocrew-core: connecting"
    )


@pytest.mark.asyncio
async def test_a_gate_whose_count_started_over_does_not_extend(monkeypatch):
    # A restarted daemon counts from zero again: a lower count is not a grant.
    handle, left = _gated(monkeypatch, [*_no_movement(), (_BUDGET, None)], [(10, 23), (2, 23)])
    with pytest.raises(AcpRequestTimeout, match=r"timed out after 90s: kirocrew-core: connecting$"):
        await _wait(handle)
    assert left == []


@pytest.mark.asyncio
async def test_a_gate_with_no_waiters_left_does_not_extend(monkeypatch):
    # It granted starts, but none is queued: nothing stands between the server and a permit.
    handle, _left = _gated(monkeypatch, [*_no_movement(), (_BUDGET, None)], [(10, 3), (14, 0)])
    with pytest.raises(AcpRequestTimeout, match=r"timed out after 90s: kirocrew-core: connecting$"):
        await _wait(handle)


@pytest.mark.parametrize(
    "reads",
    [[None, None, (28, 5)], [(10, 23), None], [None, None, None]],
    ids=["no-baseline", "no-deadline-read", "never-read"],
)
@pytest.mark.asyncio
async def test_an_unreadable_gate_never_extends(monkeypatch, reads):
    # None is what the reader answers for a daemon that is down, slow, raising or
    # answering nothing (pinned by the reader's own tests below).
    handle, _left = _gated(monkeypatch, [*_no_movement(), (_BUDGET, None)], reads)
    with pytest.raises(AcpRequestTimeout, match=r"timed out after 90s: kirocrew-core: connecting$"):
        await _wait(handle)


@pytest.mark.asyncio
async def test_a_baseline_that_missed_once_is_read_again_and_the_wait_can_extend(monkeypatch):
    steps = [
        *_no_movement(),
        (_BUDGET, None),
        (100, _status(_crew("connected"), *_agent_servers(0))),
    ]
    handle, left = _gated(monkeypatch, steps, [None, (10, 23), (28, 5)])
    await _wait(handle)
    assert left == []


@pytest.mark.asyncio
async def test_gate_movement_does_not_extend_a_server_that_is_not_connecting(monkeypatch):
    hidden = {"name": _CORE, "status": "connected", "_meta": _CLIENT}
    handle, _left = _gated(
        monkeypatch, [(1, _status(hidden, *_agent_servers(0))), (_BUDGET, None)], [(10, 23)]
    )
    with pytest.raises(AcpRequestTimeout) as caught:
        await _wait(handle)
    assert str(caught.value) == (
        "KAS managed MCP readiness timed out after 90s: kirocrew-core: tools not advertised"
    )


@pytest.mark.asyncio
async def test_a_session_not_launched_through_the_gateway_never_reads_the_gate(monkeypatch):
    handle, left = _gated(
        monkeypatch, [*_no_movement(), (_BUDGET, None)], [(10, 23), (28, 5)], stubbed=False
    )
    with pytest.raises(AcpRequestTimeout, match=r"timed out after 90s: kirocrew-core: connecting$"):
        await _wait(handle)
    assert len(left) == 2


def _on_front(monkeypatch, handle: AcpSessionHandle) -> None:
    """Grant *handle*'s required server on Crew's HTTP front, as ``serve_over_http`` does.

    The session's element is then an ``http`` element with no argv, so the roster
    holds only the agent spec's direct launch, never the stub's. The front runs only
    with the Runtime Fabric on.
    """
    from kiro_crew.mcp_gateway import http_session

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    handle.stub_session_token = "stub-tok"
    frame = {"token": "front-tok", "servers": [_CORE]}
    granted = http_session._Granted("/run/gw.sock", frame, 40000, 1)
    monkeypatch.setitem(http_session._GRANTED, "stub-tok", granted)


@pytest.mark.asyncio
async def test_a_server_served_on_the_front_extends_while_the_spawn_gate_grants(monkeypatch):
    # The front opens it through the daemon's stub handler, so it waits in the same gate.
    steps = [
        *_no_movement(),
        (_BUDGET, None),
        (100, _status(_crew("connected"), *_agent_servers(0))),
    ]
    handle, left = _gated(monkeypatch, steps, [(10, 23), (28, 5)], stubbed=False)
    _on_front(monkeypatch, handle)
    await _wait(handle)
    assert left == []


@pytest.mark.asyncio
async def test_a_server_served_on_the_front_fails_at_the_budget_when_the_gate_grants_nothing(
    monkeypatch,
):
    handle, left = _gated(
        monkeypatch, [*_no_movement(), (_BUDGET, None)], [(10, 23), (10, 23)], stubbed=False
    )
    _on_front(monkeypatch, handle)
    with pytest.raises(AcpRequestTimeout, match=r"timed out after 90s: kirocrew-core: connecting$"):
        await _wait(handle)
    assert left == []


# ── where this session's servers stood in the spawn gate ────────────────────

_CRON = "kirocrew-cron"
_MINE = queue_session_digest(_KEY)


def _managed(name: str, status: str) -> dict:
    return {"name": name, "status": status, "_meta": _CLIENT}


def _both_connecting() -> list:
    return [(1, _status(_managed(_CORE, "connecting"), _managed(_CRON, "connecting")))]


def _read(granted: int, queued: int, *places: tuple) -> GateRead:
    """A gate read listing *places*, each ``(server, position, waited_secs)`` for this
    session or ``(server, position, waited_secs, session digest)``."""
    return GateRead(
        granted,
        queued,
        tuple(
            GateWaiter(pos, waited, server, rest[0] if rest else _MINE)
            for server, pos, waited, *rest in places
        ),
    )


async def _wait_both(handle: AcpSessionHandle) -> None:
    handle._mcp_launches[_CRON] = (_STUB_ARGV[:-1] + (_CRON,),)
    await handle.wait_mcp_ready((_CORE, _CRON), _BUDGET)


@pytest.mark.asyncio
async def test_the_timeout_names_where_each_pending_server_stood_in_the_spawn_gate(monkeypatch):
    ceiling = _BUDGET + QUEUE_EXTENSION_SECS
    steps = [*_both_connecting(), (_BUDGET, None), (_BUDGET * 2, None), (_BUDGET * 3, None)]
    steps.append((ceiling, None))
    reads = [
        _read(10, 23, (_CORE, 19, 5.0), (_CRON, 20, 5.0)),
        _read(14, 19, (_CORE, 15, 21.0), (_CRON, 16, 21.0)),
        _read(18, 15, (_CORE, 9, 51.0), (_CRON, 10, 51.0)),
        _read(22, 12, (_CORE, 4, 81.0), (_CRON, 5, 81.0)),
    ]
    handle, left = _gated(monkeypatch, steps, reads)
    with pytest.raises(AcpRequestTimeout) as caught:
        await _wait_both(handle)
    assert left == []
    assert str(caught.value) == (
        f"KAS managed MCP readiness timed out after {ceiling:g}s: "
        "kirocrew-core: waiting for a spawn permit (position 4 of 12, 81s), "
        "kirocrew-cron: waiting for a spawn permit (position 5 of 12, 81s). "
        "The MCP gateway was still starting servers a few at a time, with 12 start(s) "
        "waiting; an agent with many servers may need a larger "
        "`agent.session_start_timeout_secs`."
    )
    assert caught.value.mcp_readiness_timeout is True


@pytest.mark.asyncio
async def test_a_gate_that_granted_nothing_still_names_how_far_back_the_server_was(monkeypatch):
    # Far back behind a gate that did not move: a larger budget is not the fix,
    # and the message says where the server stood rather than only "connecting".
    reads = [_read(10, 23, (_CORE, 19, 5.0)), _read(10, 23, (_CORE, 19, 85.0))]
    handle, left = _gated(monkeypatch, [*_no_movement(), (_BUDGET, None)], reads)
    with pytest.raises(AcpRequestTimeout) as caught:
        await _wait(handle)
    assert left == []
    assert str(caught.value) == (
        "KAS managed MCP readiness timed out after 90s: "
        "kirocrew-core: waiting for a spawn permit (position 19 of 23, 85s)"
    )


@pytest.mark.asyncio
async def test_another_sessions_place_for_the_same_server_is_not_this_ones(monkeypatch):
    theirs = queue_session_digest("dashboard:someone-else")
    reads = [_read(10, 23, (_CORE, 2, 5.0, theirs)), _read(10, 23, (_CORE, 2, 85.0, theirs))]
    handle, _left = _gated(monkeypatch, [*_no_movement(), (_BUDGET, None)], reads)
    with pytest.raises(AcpRequestTimeout, match=r"timed out after 90s: kirocrew-core: connecting$"):
        await _wait(handle)


@pytest.mark.asyncio
async def test_a_server_the_read_did_not_place_keeps_its_own_state(monkeypatch):
    # kirocrew-cron holds a permit (or is past the list's cap): it is not listed.
    reads = [_read(10, 23, (_CORE, 3, 5.0)), _read(10, 23, (_CORE, 3, 85.0))]
    handle, _left = _gated(monkeypatch, [*_both_connecting(), (_BUDGET, None)], reads)
    with pytest.raises(AcpRequestTimeout) as caught:
        await _wait_both(handle)
    assert str(caught.value) == (
        "KAS managed MCP readiness timed out after 90s: "
        "kirocrew-core: waiting for a spawn permit (position 3 of 23, 85s), "
        "kirocrew-cron: connecting"
    )


@pytest.mark.asyncio
async def test_a_last_read_that_failed_names_no_place(monkeypatch):
    # Extended once on the gate; the next read failed, so the places it had are
    # 90s old and the message keeps today's wording, as it does for the count.
    steps = [*_no_movement(), (_BUDGET, None), (_BUDGET * 2, None)]
    reads = [_read(10, 23, (_CORE, 9, 5.0)), _read(28, 5, (_CORE, 2, 60.0)), None]
    handle, left = _gated(monkeypatch, steps, reads)
    with pytest.raises(AcpRequestTimeout) as caught:
        await _wait(handle)
    assert left == []
    assert "spawn permit" not in str(caught.value)
    assert str(caught.value).startswith(
        "KAS managed MCP readiness timed out after 180s: kirocrew-core: connecting. "
    )


@pytest.mark.asyncio
async def test_a_listed_server_that_is_not_connecting_keeps_its_own_words(monkeypatch):
    hidden = {"name": _CORE, "status": "connected", "_meta": _CLIENT}
    handle, _left = _gated(
        monkeypatch,
        [(1, _status(hidden, *_agent_servers(0))), (_BUDGET, None)],
        [_read(10, 23, (_CORE, 1, 5.0))],
    )
    with pytest.raises(AcpRequestTimeout) as caught:
        await _wait(handle)
    assert str(caught.value) == (
        "KAS managed MCP readiness timed out after 90s: kirocrew-core: tools not advertised"
    )


@pytest.mark.asyncio
async def test_a_session_with_no_key_finds_no_place(monkeypatch):
    # The daemon names a stub with no attested session by an empty digest; an
    # empty key on this side must not match those entries.
    reads = [_read(10, 23, (_CORE, 1, 5.0, "")), _read(10, 23, (_CORE, 1, 85.0, ""))]
    handle, _left = _gated(monkeypatch, [*_no_movement(), (_BUDGET, None)], reads)
    handle._session_key = ""
    with pytest.raises(AcpRequestTimeout, match=r"timed out after 90s: kirocrew-core: connecting$"):
        await _wait(handle)


# ── reading the spawn gate ───────────────────────────────────────────────────


class _Manager:
    def __init__(self, reply=None, *, raises: BaseException | None = None, hangs: bool = False):
        self._reply, self._raises, self._hangs = reply, raises, hangs

    async def stats(self):
        if self._hangs:
            await asyncio.Event().wait()
        if self._raises is not None:
            raise self._raises
        return self._reply


def _state(monkeypatch, manager) -> None:
    """Publish *manager* the way the broker does, through the real setter."""
    from kiro_crew.mcp_gateway import live_manager

    monkeypatch.setattr(live_manager, "_LIVE_MANAGER", None)
    live_manager.set_live_manager(manager)


@pytest.mark.asyncio
async def test_the_reader_takes_the_gate_counts_off_the_existing_stats_reply(monkeypatch):
    from kiro_crew.acp.mcp_spawn_gate_read import read_spawn_gate

    reply = {"type": "stats", "admission": {"spawn_gate": {"granted": 19, "queued": 23}}}
    _state(monkeypatch, _Manager(reply))
    assert await read_spawn_gate() == GateRead(19, 23)


@pytest.mark.parametrize(
    "manager",
    [
        None,
        _Manager({}),
        _Manager({"type": "stats"}),
        _Manager({"admission": {"spawn_gate": {"granted": True, "queued": 1}}}),
        _Manager({"admission": {"spawn_gate": {"granted": "19", "queued": 1}}}),
        _Manager(raises=OSError("socket gone")),
    ],
    ids=["no-manager", "empty", "no-admission", "bool", "string", "raises"],
)
@pytest.mark.asyncio
async def test_the_reader_answers_none_for_anything_but_two_counts(monkeypatch, manager):
    from kiro_crew.acp.mcp_spawn_gate_read import read_spawn_gate

    _state(monkeypatch, manager)
    assert await read_spawn_gate() is None


@pytest.mark.asyncio
async def test_a_daemon_that_does_not_answer_is_no_movement_within_the_stats_bound(monkeypatch):
    from kiro_crew.acp.mcp_spawn_gate_read import read_spawn_gate
    from kiro_crew.mcp_gateway import manager as manager_mod

    monkeypatch.setattr(manager_mod, "_PING_TIMEOUT_SECS", 0.01)  # flake-ok: stats never answers
    _state(monkeypatch, _Manager(hangs=True))
    assert await read_spawn_gate() is None


@pytest.mark.asyncio
async def test_the_reader_takes_the_waiting_list_and_skips_entries_it_cannot_read(monkeypatch):
    from kiro_crew.acp.mcp_spawn_gate_read import read_spawn_gate

    good = {"position": 4, "waited_secs": 81.2, "priority": "fg", "server": _CORE, "session": "d"}
    waiting = [
        good,
        "not an entry",
        {**good, "position": True},
        {**good, "position": 0},
        {**good, "waited_secs": "81"},
        {**good, "server": None},
        {**good, "session": 7},
        {**good, "position": 5, "waited_secs": 81, "server": _CRON},
    ]
    gate = {"granted": 19, "queued": 12, "waiting": waiting}
    _state(monkeypatch, _Manager({"type": "stats", "admission": {"spawn_gate": gate}}))
    assert await read_spawn_gate() == GateRead(
        19, 12, (GateWaiter(4, 81.2, _CORE, "d"), GateWaiter(5, 81.0, _CRON, "d"))
    )


@pytest.mark.parametrize("waiting", ["a list", {"position": 1}, None], ids=["str", "dict", "none"])
@pytest.mark.asyncio
async def test_a_waiting_list_that_is_not_a_list_still_reads_the_counts(monkeypatch, waiting):
    from kiro_crew.acp.mcp_spawn_gate_read import read_spawn_gate

    gate = {"granted": 19, "queued": 12, "waiting": waiting}
    _state(monkeypatch, _Manager({"type": "stats", "admission": {"spawn_gate": gate}}))
    assert await read_spawn_gate() == GateRead(19, 12)


def test_a_server_queued_twice_for_one_session_is_placed_at_its_first_place():
    read = _read(1, 9, (_CORE, 2, 30.0), (_CORE, 6, 10.0), (_CRON, 7, 9.0, "other"))
    assert read.places(_KEY, (_CORE, _CRON)) == {_CORE: GateWaiter(2, 30.0, _CORE, _MINE)}
    assert read.places(_KEY, (_CRON,)) == {}
    assert read.places("", (_CORE, _CRON)) == {}


def _orchestrator() -> SimpleNamespace:
    """The orchestrator fields the broker's install and stop steps touch, with no
    dashboard state and no Slack: the gateway most desktop installs run."""
    gateway_cfg = SimpleNamespace(resource_subscriptions=SimpleNamespace(enabled=False))
    return SimpleNamespace(
        _cfg=SimpleNamespace(mcp_gateway=gateway_cfg),
        _mcp_gateway_manager=None,
        _mcp_gateway_pending=None,
        _mcp_gateway_start_retry=None,
        _mcp_resolve_prefetch=None,
        _mcp_resource_subscription_task=None,
        _background_tasks=set(),
        _refresh_mcp_overlays=lambda *_a, **_k: None,
        _apply_mcp_stub=lambda *_a, **_k: None,
        _schedule_mcp_launch_approval_persist=lambda *_a, **_k: None,
        # Resource subscriptions are off here: nothing starts, nothing to stop.
        _start_resource_subscriptions=lambda *_a, **_k: None,
        _stop_resource_subscriptions=_no_subscriptions_to_stop,
        dashboard_state=None,
    )


async def _no_subscriptions_to_stop() -> None:
    return None


@pytest.fixture
def _broker(monkeypatch):
    """The broker's install and stop steps, reached through the gateway module.

    Their functions read every name from that module's globals, which it binds
    when it is imported, so the owner module imported by itself cannot run them.
    """
    from kiro_crew.mcp_gateway import live_manager, overlay_refresh
    from kiro_crew.slack.gateway import GatewayOrchestrator

    monkeypatch.setattr(live_manager, "_LIVE_MANAGER", None)
    yield GatewayOrchestrator
    overlay_refresh.set_overlay_refresher(None)


_REPLY = {"type": "stats", "admission": {"spawn_gate": {"granted": 7, "queued": 3}}}


class _Stoppable(_Manager):
    async def shutdown(self):
        return None


@pytest.mark.asyncio
async def test_a_gateway_without_slack_publishes_its_broker_to_the_reader(_broker):
    from kiro_crew.acp.mcp_spawn_gate_read import read_spawn_gate

    # No set_dashboard_state call and no dashboard state: only the broker's install.
    _broker._mark_mcp_broker_ready(
        _orchestrator(), _Stoppable(_REPLY), None, None, frozenset(), False
    )
    assert await read_spawn_gate() == GateRead(7, 3)


@pytest.mark.asyncio
async def test_a_stopped_broker_reads_as_no_manager(_broker):
    from kiro_crew.acp.mcp_spawn_gate_read import read_spawn_gate
    from kiro_crew.mcp_gateway import live_manager

    orch = _orchestrator()
    _broker._mark_mcp_broker_ready(orch, _Stoppable(_REPLY), None, None, frozenset(), False)
    await _broker._stop_mcp_broker(orch)
    assert live_manager.live_manager() is None
    assert await read_spawn_gate() is None
