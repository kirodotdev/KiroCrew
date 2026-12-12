"""A KAS native sub-agent in flight is a tool in flight, not a model wait.

KAS streams its own sub-agent on the parent's session: the spawn is a
``tool_call`` stamped ``_meta.kiro.kind = "agent-subtask"``, which
``_handle_kas_subagent`` takes for the roster before the in-flight tracker sees
it. Nothing then tells the dispatch loop a call is running, so the parent turn
stays ``_stale_eligible`` and is judged by the model-wait (stale) clock while the
sub-agent's own call runs quietly. A quiet call is probed with ``session/cancel``
once the stale window passes, while the very same quiet call run by the parent
itself gets the tool branch's build-scale forbearance.

The test drives the real dispatch loop (``AcpSessionHandle.prompt``) on a fake
tick clock and counts the ``session/cancel`` notifications the handle sends. The
oracle's two checks are pinned to what a quiet tree reads (``check_tool`` UNKNOWN
flat; ``check_model_wait`` one of the three readings below). The parent's own call
has a tracker row, so the tool branch asks ``check_tool``; the sub-agent's spawn
and its child's calls have none, so the tool branch reads "no in-flight tool
state" without asking the oracle, and the tool window alone bounds the turn.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from acp_tool_silence_helpers import _TICK, _Turn, _update, install_tick_clock

from kiro_crew.acp.liveness import LivenessOracle
from kiro_crew.acp.session_handle import AcpSessionHandle, WatchdogSettings
from kiro_crew.acp.types import (
    ACP_BACKEND_KAS,
    EVENT_COMPLETE,
    METHOD_SESSION_UPDATE,
    STOP_REASON_TOOL_STALL,
    JsonRpcMessage,
)
from kiro_crew.testing.ids import UNALLOCATABLE_PID

#: The stale (model-wait) window and the tool branch's suspect window, in ticks.
_STALE = 32 * _TICK
_TOOL_SUSPECT = 400 * _TICK
#: The sub-agent's quiet call runs from tick 4 to tick 200: past the stale window,
#: well inside the tool window.
_CHILD_END = 200


def _settings() -> WatchdogSettings:
    return WatchdogSettings(
        check_after_secs=8 * _TICK,
        stale_window_secs=_STALE,
        model_silent_probe_secs=2 * _STALE,
        tool_stall_suspect_secs=_TOOL_SUSPECT,
        tool_stall_hard_cap_secs=_TOOL_SUSPECT,
        # No per-call silence timer: this is about the oracle arms alone.
        builtin_tool_silence_secs=0.0,
        mcp_network_silence_secs=0.0,
        mcp_stdio_silence_secs=0.0,
        subagent_silence_secs=0.0,
    )


_SPAWN_META = {"kiro": {"kind": "agent-subtask", "agentSubtaskId": "st-1"}}
_CHILD_META = {"kiro": {"agentSubtaskId": "st-1", "toolName": "execute_bash"}}


def _kas_subagent_script(tick: int, handle) -> list[JsonRpcMessage]:
    """KAS spawns a sub-agent (the captured frame shape of
    ``fixtures/acp_frames/kas/tools-allowlist-subagent-live.jsonl``), whose child
    runs one quiet shell command that ends at ``_CHILD_END``."""
    if tick == 1:
        return [
            _update(
                {
                    "sessionUpdate": "tool_call",
                    "toolCallId": "invoke_subagent_tc1",
                    "title": "Sub-agent: builder",
                    "kind": "other",
                    "status": "pending",
                    "rawInput": {"name": "builder", "prompt": "run the test suite"},
                    "_meta": _SPAWN_META,
                }
            )
        ]
    if tick == 2:
        return [
            _update(
                {
                    "sessionUpdate": "tool_call_update",
                    "toolCallId": "invoke_subagent_tc1",
                    "status": "in_progress",
                    "_meta": _SPAWN_META,
                }
            )
        ]
    if tick == 4:
        return [
            _update(
                {
                    "sessionUpdate": "tool_call",
                    "toolCallId": "run_command_tc2",
                    "title": "Run the test suite",
                    "kind": "execute",
                    "status": "pending",
                    "rawInput": {"command": "make test"},
                    "_meta": _CHILD_META,
                }
            )
        ]
    if tick == _CHILD_END:
        return [
            _update(
                {
                    "sessionUpdate": "tool_call_update",
                    "toolCallId": "run_command_tc2",
                    "status": "completed",
                    "rawOutput": {"items": [{"Text": "ok"}]},
                    "_meta": _CHILD_META,
                }
            ),
            _update(
                {
                    "sessionUpdate": "tool_call_update",
                    "toolCallId": "invoke_subagent_tc1",
                    "status": "completed",
                    "_meta": _SPAWN_META,
                }
            ),
        ]
    return []


def _parent_shell_script(tick: int, handle) -> list[JsonRpcMessage]:
    """The same quiet command, run by the parent itself."""
    if tick == 1:
        return [
            _update(
                {
                    "sessionUpdate": "tool_call",
                    "toolCallId": "run_command_tc2",
                    "title": "Run the test suite",
                    "kind": "execute",
                    "status": "pending",
                    "rawInput": {"command": "make test"},
                    "_meta": {"kiro": {"toolName": "execute_bash"}},
                }
            )
        ]
    if tick == _CHILD_END:
        return [
            _update(
                {
                    "sessionUpdate": "tool_call_update",
                    "toolCallId": "run_command_tc2",
                    "status": "completed",
                    "rawOutput": {"items": [{"Text": "ok"}]},
                }
            )
        ]
    return []


#: What the oracle reads off a quiet process tree in model-wait mode, one row per
#: window the stale branch picks: a flat tree (``stale_window_secs``), a flat tree
#: holding an established socket such as the engine's keep-alive model connection
#: (``model_silent_probe_secs``), and a flat tree with no socket at all (DEAD, which
#: the stale branch probes as soon as ``check_after_secs`` passes).
_MODEL_WAIT_READINGS = {
    "flat": ("unknown", "backend subtree flat (cpu+io delta 0)"),
    "established_flat": ("unknown", "established_flat: backend subtree flat (cpu+io delta 0)"),
    "dead": ("dead", "no established backend socket and flat counters (cpu+io delta 0)"),
}


def _turn(monkeypatch, clock, script, model_wait_reading) -> tuple[_Turn, list[str]]:
    turn = _Turn(clock, script, backend=ACP_BACKEND_KAS)
    turn.handle._watchdog = _settings()
    # The oracle needs a pid to be asked at all. Its two checks are pinned on the
    # class (the handle builds a fresh oracle at every dispatch) to what a quiet
    # tree reads, so nothing here reads this host's process table.
    turn.handle._runtime.pid = UNALLOCATABLE_PID
    consults: list[str] = []

    def _model_wait(_oracle, _pid):
        consults.append("model_wait")
        return model_wait_reading

    def _tool(_oracle, _pid, _tool_state):
        consults.append("tool")
        return "unknown", "shell child alive, tree flat (cpu+io delta 0)"

    monkeypatch.setattr(LivenessOracle, "check_model_wait", _model_wait)
    monkeypatch.setattr(LivenessOracle, "check_tool", _tool)

    def _end_after_child(tick: int, handle) -> list[JsonRpcMessage]:
        frames = script(tick, handle)
        if tick == _CHILD_END + 1:
            return [JsonRpcMessage(id=turn.prompt_id, result={"stopReason": "end_turn"})]
        return frames

    turn.queue._script = _end_after_child
    return turn, consults


def _cancels(turn: _Turn) -> int:
    return sum(
        1
        for call in turn.handle._runtime.send_notification.await_args_list
        if call.args and call.args[0] == "session/cancel"
    )


@pytest.mark.parametrize("reading", sorted(_MODEL_WAIT_READINGS))
@pytest.mark.asyncio
async def test_a_quiet_kas_subagent_is_not_probed_as_a_stale_model_wait(monkeypatch, reading):
    clock = install_tick_clock(monkeypatch)
    turn, consults = _turn(monkeypatch, clock, _kas_subagent_script, _MODEL_WAIT_READINGS[reading])

    events = await turn.prompt()

    assert events[-1].kind == EVENT_COMPLETE
    # The sub-agent was running a call the whole time: no probe may stop it.
    assert _cancels(turn) == 0, (
        f"session/cancel sent {_cancels(turn)} time(s) at t={turn.cancelled_at} "
        f"while the KAS sub-agent's call ran; oracle consults: {sorted(set(consults))}"
    )
    assert events[-1].stop_reason == "end_turn"


@pytest.mark.parametrize("reading", sorted(_MODEL_WAIT_READINGS))
@pytest.mark.asyncio
async def test_the_same_quiet_call_run_by_the_parent_is_not_probed(monkeypatch, reading):
    """The control: the parent's own quiet call is judged by the tool window."""
    clock = install_tick_clock(monkeypatch)
    turn, consults = _turn(monkeypatch, clock, _parent_shell_script, _MODEL_WAIT_READINGS[reading])

    events = await turn.prompt()

    assert _cancels(turn) == 0
    assert events[-1].stop_reason == "end_turn"
    assert "model_wait" not in consults


@pytest.mark.parametrize("reading", sorted(_MODEL_WAIT_READINGS))
@pytest.mark.asyncio
async def test_a_kas_subagent_silent_past_the_tool_window_is_still_ended(monkeypatch, reading):
    """A sub-agent that never settles and sends nothing more is still ended: by the
    tool branch's stall end at the tool window, never earlier by the stale clock."""
    clock = install_tick_clock(monkeypatch)
    turn, consults = _turn(monkeypatch, clock, _kas_subagent_script, _MODEL_WAIT_READINGS[reading])

    def _spawn_only(tick: int, handle) -> list[JsonRpcMessage]:
        return _kas_subagent_script(tick, handle) if tick < _CHILD_END else []

    turn.queue._script = _spawn_only

    events = await turn.prompt()

    assert _cancels(turn) == 1
    assert turn.cancelled_at is not None and turn.cancelled_at >= _TOOL_SUSPECT
    assert events[-1].stop_reason == STOP_REASON_TOOL_STALL
    # The spawn has no tracker row, so the oracle's tool check is never asked.
    assert "tool" not in consults


def _spawn_then(status: str):
    """The spawn starts, then settles with *status* at tick 3; the turn then waits
    on the model, quietly."""

    def script(tick: int, handle) -> list[JsonRpcMessage]:
        if tick == 1:
            return _kas_subagent_script(1, handle)
        if tick == 3:
            return [
                _update(
                    {
                        "sessionUpdate": "tool_call_update",
                        "toolCallId": "invoke_subagent_tc1",
                        "status": status,
                        "_meta": _SPAWN_META,
                    }
                )
            ]
        return []

    return script


@pytest.mark.parametrize("status", ["completed", "failed"])
@pytest.mark.asyncio
async def test_a_settled_kas_subagent_leaves_the_turn_a_model_wait_again(monkeypatch, status):
    """Once the spawn settles, a silent model wait is probed exactly as today."""
    clock = install_tick_clock(monkeypatch)
    turn, consults = _turn(monkeypatch, clock, _spawn_then(status), _MODEL_WAIT_READINGS["dead"])

    await turn.prompt()

    assert _cancels(turn) == 1
    # DEAD probes once ``check_after_secs`` (8 ticks) passes the settling frame.
    assert turn.cancelled_at == (3 + 8 + 1) * _TICK
    assert "model_wait" in consults


def _pipeline(stage: dict) -> JsonRpcMessage:
    return _update(
        {
            "sessionUpdate": "tool_call",
            "toolCallId": "pipeline_tc1",
            "title": "Pipeline",
            "status": "in_progress",
            "_meta": {"kiro": {"pipeline": {"stages": [{"agentSubtaskId": "st-1", **stage}]}}},
        }
    )


def _pipeline_script(first: dict):
    def script(tick: int, handle) -> list[JsonRpcMessage]:
        if tick == 1:
            return [_pipeline(first)]
        if tick == _CHILD_END:
            return [_pipeline({"name": "a", "status": "completed"})]
        return []

    return script


@pytest.mark.parametrize(
    ("stage", "probed"),
    [
        # A stage that names no status is running (the roster's own default).
        ({"name": "a"}, False),
        ({"name": "a", "status": "in_progress"}, False),
        # Running as the dashboard reads it (``NATIVE_CHILD_RUNNING_STATUSES``).
        ({"name": "a", "status": "queued"}, False),
        # Any other word closes the card and reads as not running, as today.
        ({"name": "a", "status": "cancelled"}, True),
    ],
    ids=["no-status", "in_progress", "queued", "closed-word"],
)
@pytest.mark.asyncio
async def test_a_running_pipeline_stage_is_a_call_in_flight(monkeypatch, stage, probed):
    clock = install_tick_clock(monkeypatch)
    turn, _consults = _turn(
        monkeypatch, clock, _pipeline_script(stage), _MODEL_WAIT_READINGS["dead"]
    )

    await turn.prompt()

    assert _cancels(turn) == (1 if probed else 0)


_SPAWN_FIXTURE = (
    Path(__file__).parent
    / "fixtures"
    / "acp_frames"
    / "kas"
    / "tools-allowlist-subagent-live.jsonl"
)


def test_the_captured_spawn_keeps_the_turn_on_the_tool_branch_until_it_settles():
    """The captured KAS spawn, frame by frame: from the spawn's ``pending`` until its
    ``completed`` the turn has a call in flight, the child's own calls included."""
    rt = MagicMock()
    rt.pid = None
    rt.acp_backend = ACP_BACKEND_KAS
    rt.is_alive = MagicMock(return_value=True)
    rt.send_notification = AsyncMock()
    rt.send_request = AsyncMock(return_value=1)
    frames = [
        json.loads(line)
        for line in _SPAWN_FIXTURE.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    updates = [f for f in frames if f.get("method") == METHOD_SESSION_UPDATE]
    handle = AcpSessionHandle(updates[0]["params"]["sessionId"], asyncio.Queue(), rt)
    seen = []
    for frame in updates:
        handle._handle_update(JsonRpcMessage(method=METHOD_SESSION_UPDATE, params=frame["params"]))
        update = frame["params"]["update"]
        if update.get("sessionUpdate") in ("tool_call", "tool_call_update"):
            seen.append(
                (
                    update["toolCallId"].split("_toolu", 1)[0],
                    update.get("status"),
                    handle._tool_dispatched,
                    handle._stale_eligible,
                )
            )

    in_flight, settled = (True, False), (False, True)
    assert [row[:2] for row in seen] == [
        ("toolu_bdrk_01FYpio2uzgTvJK4uE3GsEmA", "in_progress"),
        ("toolu_bdrk_01FYpio2uzgTvJK4uE3GsEmA", "completed"),
        ("toolu_bdrk_01UAeePTCn26r688Qe5odtf9", "pending"),
        ("toolu_bdrk_01UAeePTCn26r688Qe5odtf9", "in_progress"),
        ("toolu_bdrk_01UAeePTCn26r688Qe5odtf9", "completed"),
        ("invoke_subagent", "pending"),
        ("invoke_subagent", "in_progress"),
        ("run_command", "pending"),
        ("run_command", "failed"),
        ("invoke_subagent", "completed"),
    ]
    assert [row[2:] for row in seen] == [
        in_flight,
        settled,
        in_flight,
        in_flight,
        settled,
        # The spawn and everything its child runs: one call in flight.
        in_flight,
        in_flight,
        in_flight,
        in_flight,
        settled,
    ]


def test_a_parent_call_ending_while_the_sub_agent_runs_leaves_a_call_dispatched():
    """The parent's own call ends while the captured spawn still runs: the turn still
    has a call in flight, so ``_tool_dispatched`` stays set at that call's end."""
    rt = MagicMock()
    rt.pid = None
    rt.acp_backend = ACP_BACKEND_KAS
    rt.is_alive = MagicMock(return_value=True)
    rt.send_notification = AsyncMock()
    rt.send_request = AsyncMock(return_value=1)
    updates = [
        frame
        for frame in (
            json.loads(line)
            for line in _SPAWN_FIXTURE.read_text(encoding="utf-8").splitlines()
            if line.strip()
        )
        if frame.get("method") == METHOD_SESSION_UPDATE
    ]
    sid = updates[0]["params"]["sessionId"]
    handle = AcpSessionHandle(sid, asyncio.Queue(), rt)
    for frame in updates:
        handle._handle_update(JsonRpcMessage(method=METHOD_SESSION_UPDATE, params=frame["params"]))
        if frame["params"]["update"].get("toolCallId", "").startswith("invoke_subagent"):
            break  # the spawn's ``pending``: its roster row runs from here
    for status, kind in (("in_progress", "tool_call"), ("completed", "tool_call_update")):
        update = {"sessionUpdate": kind, "toolCallId": "parent-own", "status": status}
        update.update({"title": "Tool Load", "kind": "other", "rawInput": {}})
        handle._handle_update(
            JsonRpcMessage(
                method=METHOD_SESSION_UPDATE, params={"sessionId": sid, "update": update}
            )
        )

    assert (handle._tool_dispatched, handle._stale_eligible) == (True, False)
