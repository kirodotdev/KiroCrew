"""The liveness oracle judges a shell call by its command, even when the command
arrives only on the call's first update.

opencode's ``tool_call`` for ``bash`` carries ``rawInput: {"cwd": ...}`` only; the
command arrives on the ``in_progress`` ``tool_call_update``
(``test/fixtures/acp_frames/opencode/concurrent-prompt-steer-live.jsonl``, lines 4-5,
opencode 1.19.6 off the wire). claude-agent-acp sends ``rawInput: {}`` first
(``claude/builtins-bash-edit-webfetch-live.jsonl``, lines 2-3). When the oracle's
``ToolCallState`` keeps the first frame's input, opencode's shell-child match key
is the working directory path. Any process started since the dispatch whose argv
names that path (a compiler invoked with absolute sources, a test binary under the
project) is then "this command", and when that process exits while the real
command keeps running, the oracle answers DEAD, which the dispatch loop acts on at
once with the tool-stall cancel.

These tests feed the recorded frames through the real session handle and the
sub-agent reaper, then run the oracle over a fake ``/proc`` tree on an injected
clock and count verdicts, never time. A command taken from an update is liveness
evidence only: it never gives the call process-cleanup authority.
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from test_acp_liveness import FakeProc, _Clock
from test_tool_stall_kills_shell_tree import RUNTIME, _darwin_oracle, _DarwinTree

from kiro_crew import platform_compat
from kiro_crew.acp import session_handle as sh
from kiro_crew.acp.liveness import VERDICT_DEAD, VERDICT_WORKING, LivenessOracle, ToolCallState
from kiro_crew.acp.liveness_command import match_fragment
from kiro_crew.acp.types import EVENT_TOOL_CALL, EVENT_TOOL_CALL_UPDATE, JsonRpcMessage
from kiro_crew.subagent import SubagentInfo, SubagentManager

_FRAMES = Path(__file__).parent / "fixtures" / "acp_frames"
_CWD = "/work/proj-alpha"
_COMMAND = "make -j4 all"


def _recorded_bash_frames() -> list[dict]:
    """opencode's ``tool_call`` and first ``in_progress`` update for one bash call,
    with the recorded placeholders filled in (the cwd, and this test's command)."""
    frames = []
    fixture = _FRAMES / "opencode" / "concurrent-prompt-steer-live.jsonl"
    for line in fixture.read_text(encoding="utf-8").splitlines():
        if '"call_sleep"' not in line or "session/update" not in line:
            continue
        frame = json.loads(line.replace("<cwd>", _CWD))
        update = frame["params"]["update"]
        if update["sessionUpdate"] == "tool_call" or (
            update["sessionUpdate"] == "tool_call_update"
            and update.get("status") == "in_progress"
            and not frames[1:]
        ):
            if "command" in (update.get("rawInput") or {}):
                update["rawInput"]["command"] = _COMMAND
                update["title"] = _COMMAND
            frames.append(frame)
        if len(frames) == 2:
            return frames
    raise AssertionError("the opencode fixture no longer records the bash call")


def _recorded_claude_bash_frames() -> list[dict]:
    """claude-agent-acp's Bash ``tool_call`` (``rawInput: {}``) and its two updates."""
    fixture = _FRAMES / "claude" / "builtins-bash-edit-webfetch-live.jsonl"
    frames = [
        json.loads(line)
        for line in fixture.read_text(encoding="utf-8").splitlines()
        if '"toolu_stub_002_0"' in line and "session/update" in line
    ]
    return [f for f in frames if "rawInput" in f["params"]["update"]][:3]


def _handle(frames: list[dict], backend: str = "opencode") -> sh.AcpSessionHandle:
    rt = MagicMock()
    rt._last_activity = time.monotonic()
    rt.pid = None
    rt.acp_backend = backend
    rt.is_alive = MagicMock(return_value=True)
    rt.send_notification = AsyncMock()
    rt.send_request = AsyncMock(return_value=1)
    return sh.AcpSessionHandle(frames[0]["params"]["sessionId"], asyncio.Queue(), rt)


def _handle_after(frames: list[dict], backend: str = "opencode") -> sh.AcpSessionHandle:
    handle = _handle(frames, backend)
    for frame in frames:
        handle._handle_update(JsonRpcMessage(method=frame["method"], params=frame["params"]))
    return handle


def _build_tree(tmp_path) -> FakeProc:
    """runtime 100 -> bash -c <command> 200 -> make 300 -> two compilers that name
    the project path in their argv, as a build with absolute sources does."""
    fake = FakeProc(tmp_path / "proc")
    fake.add_pid(100, cmdline="opencode acp", children=[200])
    fake.add_pid(200, cmdline=f"/bin/bash -c {_COMMAND}", children=[300])
    fake.add_pid(300, cmdline=_COMMAND, children=[401, 402], cpu=5)
    fake.add_pid(401, cmdline=f"cc -c {_CWD}/src/a.c -o a.o", cpu=1)
    fake.add_pid(402, cmdline=f"cc -c {_CWD}/src/b.c -o b.o", cpu=1)
    return fake


def _oracle_on_fake_clock(fake: FakeProc, tool: ToolCallState) -> tuple[LivenessOracle, _Clock]:
    """An oracle on an injected clock, with *tool*'s boot-clock dispatch stamp moved
    onto it, as ``test_acp_liveness._shell_tool`` does: the handle stamped the real
    boot clock, and FakeProc's synthetic start ticks must read as after dispatch on
    any host, whatever its uptime."""
    clock = _Clock()
    tool.dispatch_boot_ts = clock.t
    return LivenessOracle(str(fake.root), now=clock, sample_min_secs=3.0), clock


def _verdicts_while_the_build_runs(fake: FakeProc, tool: ToolCallState) -> list[tuple[str, str]]:
    """Tick the oracle at the dispatch loop's 5 s cadence while the compilers
    finish and the next one starts; bash and make run on. Returns every verdict."""
    oracle, clock = _oracle_on_fake_clock(fake, tool)
    verdicts = [oracle.check_tool(100, tool)]
    fake.remove_pid(401)
    fake.remove_pid(402)
    fake.add_pid(300, cmdline=_COMMAND, children=[403], cpu=9)
    fake.add_pid(403, cmdline=f"cc -c {_CWD}/src/c.c -o c.o", cpu=1)
    for _tick in range(5):
        clock.advance(5.0)
        verdicts.append(oracle.check_tool(100, tool))
    assert (fake.root / "200").exists()  # the command's own shell is still running
    return verdicts


def _dead(verdicts: list[tuple[str, str]]) -> list[str]:
    return [evidence for verdict, evidence in verdicts if verdict == VERDICT_DEAD]


def test_a_running_opencode_build_is_not_dead_when_a_compiler_naming_the_cwd_exits(
    tmp_path,
):
    handle = _handle_after(_recorded_bash_frames())
    tool = handle._inflight_tool
    assert tool is not None and tool.is_shell

    verdicts = _verdicts_while_the_build_runs(_build_tree(tmp_path), tool)

    assert _dead(verdicts) == [], verdicts
    assert match_fragment(tool.command) == _COMMAND


def test_a_running_opencode_build_in_a_subagent_is_not_dead_either(tmp_path):
    """The sub-agent reaper records the same two events (``_note_tool_dispatch`` then
    ``_note_tool_update``) and judges the same state with the same oracle."""
    frames = _recorded_bash_frames()
    handle = _handle(frames)
    events = []
    for frame in frames:
        events.extend(
            handle._handle_update(JsonRpcMessage(method=frame["method"], params=frame["params"]))
        )
    call = next(ev for ev in events if ev.kind == EVENT_TOOL_CALL)
    update = next(ev for ev in events if ev.kind == EVENT_TOOL_CALL_UPDATE)
    info = SubagentInfo(id="a1b2c3d4", task="t", agent="")
    SubagentManager._note_tool_dispatch(info, call, backend="opencode")
    SubagentManager._note_tool_update(info, update)
    tool = info._inflight_tool
    assert tool is not None and tool.is_shell

    verdicts = _verdicts_while_the_build_runs(_build_tree(tmp_path), tool)

    assert _dead(verdicts) == [], verdicts


def test_an_opencode_build_whose_shell_really_died_is_still_dead(tmp_path):
    """The command's own shell exits with no result frame: DEAD after the grace,
    as before the refinement."""
    handle = _handle_after(_recorded_bash_frames())
    tool = handle._inflight_tool
    fake = _build_tree(tmp_path)
    oracle, clock = _oracle_on_fake_clock(fake, tool)

    assert oracle.check_tool(100, tool)[0] == VERDICT_WORKING
    for pid in (402, 401, 300, 200):
        fake.remove_pid(pid)
    fake.add_pid(100, cmdline="opencode acp", children=[])
    verdicts = []
    for _tick in range(5):
        clock.advance(5.0)
        verdicts.append(oracle.check_tool(100, tool))

    assert _dead(verdicts), verdicts


def test_a_claude_bash_call_takes_its_command_from_the_first_update():
    frames = _recorded_claude_bash_frames()
    assert frames[0]["params"]["update"]["rawInput"] == {}

    handle = _handle_after(frames[:1], backend="claude")
    assert match_fragment(handle._inflight_tool.command) == ""
    for frame in frames[1:]:
        handle._handle_update(JsonRpcMessage(method=frame["method"], params=frame["params"]))

    assert match_fragment(handle._inflight_tool.command) == "touch made.txt"


def _shell_state(command: str, *, is_shell: bool = True) -> ToolCallState:
    return ToolCallState(title="bash", command=command, is_shell=is_shell)


@pytest.mark.parametrize(
    ("first", "update", "is_shell"),
    [
        # kiro-cli, KAS and codex name the command on the first frame.
        ('{\n  "command": "cargo test"\n}', '{\n  "command": "rm -rf target"\n}', True),
        ("cargo test", '{\n  "command": "rm -rf target"\n}', True),
        # An argv list, and a brace group that is shell text, not JSON.
        ('{\n  "command": ["bash", "-lc", "cargo test"]\n}', '{\n  "command": "ls"\n}', True),
        ("{ make all; } > build.log", '{\n  "command": "rm -rf target"\n}', True),
        # An update that carries no command.
        ('{\n  "cwd": "/work/proj"\n}', '{\n  "cwd": "/work/proj"\n}', True),
        ('{\n  "cwd": "/work/proj"\n}', '{\n  "command": ""\n}', True),
        ('{\n  "cwd": "/work/proj"\n}', '{\n  "command": "   "\n}', True),
        ('{\n  "cwd": "/work/proj"\n}', '{\n  "command": [1]\n}', True),
        ('{\n  "cwd": "/work/proj"\n}', '{\n  "command": []\n}', True),
        ('{\n  "cwd": "/work/proj"\n}', "", True),
        ('{\n  "cwd": "/work/proj"\n}', None, True),
        # A call that is not a shell call.
        ("{}", '{\n  "command": "cargo test"\n}', False),
    ],
)
def test_a_shell_input_that_needs_no_refinement_is_left_as_it_is(first, update, is_shell):
    state = _shell_state(first, is_shell=is_shell)

    assert state.refine_shell_input(update) is False
    assert state.command == first
    assert state.shell_cleanup_disqualified is False


@pytest.mark.parametrize(
    "first",
    [
        '{\n  "command": ""\n}',
        '{\n  "command": "   "\n}',
        '{\n  "cwd": "/work/\'command\': x"\n}',
    ],
)
def test_a_first_frame_whose_command_is_unusable_takes_the_update(first):
    state = _shell_state(first)

    assert state.refine_shell_input('{\n  "command": "cargo test"\n}') is True
    assert match_fragment(state.command) == "cargo test"


def _second_call(frames: list[dict]) -> dict:
    """A second bash dispatch, under another id, that names its command."""
    frame = json.loads(json.dumps(frames[0]))
    update = frame["params"]["update"]
    update["toolCallId"] = "call_other"
    update["rawInput"] = {"command": "sleep 300"}
    return frame


def _feed(handle: sh.AcpSessionHandle, frame: dict) -> None:
    handle._handle_update(JsonRpcMessage(method=frame["method"], params=frame["params"]))


def test_refining_the_judged_call_retires_the_oracle():
    """A child the old oracle tracked on the cwd key is not this command's."""
    first, update = _recorded_bash_frames()
    handle = _handle([first])
    _feed(handle, first)
    before = handle._oracle

    _feed(handle, update)

    assert handle._oracle is not before


def _dispatch_baseline(tool: ToolCallState) -> tuple:
    return (
        tool.dispatch_ts,
        tool.dispatch_boot_ts,
        tool.dispatch_steady_ts,
        tool.dispatch_parked_secs,
    )


def test_refining_keeps_the_calls_dispatch_baseline():
    """The command goes into the same state: a child started before the update
    still dates after the dispatch, and no window counts from the update."""
    first, update = _recorded_bash_frames()
    handle = _handle([first])
    _feed(handle, first)
    tool = handle._inflight_tool
    baseline = _dispatch_baseline(tool)

    _feed(handle, update)

    assert handle._inflight_tool is tool
    assert _dispatch_baseline(tool) == baseline
    assert match_fragment(tool.command) == _COMMAND


def test_refining_a_subagents_call_keeps_its_dispatch_baseline():
    frames = _recorded_bash_frames()
    handle = _handle(frames)
    events = [
        ev
        for frame in frames
        for ev in handle._handle_update(
            JsonRpcMessage(method=frame["method"], params=frame["params"])
        )
    ]
    call = next(ev for ev in events if ev.kind == EVENT_TOOL_CALL)
    update = next(ev for ev in events if ev.kind == EVENT_TOOL_CALL_UPDATE)
    info = SubagentInfo(id="a1b2c3d4", task="t", agent="")
    SubagentManager._note_tool_dispatch(info, call, backend="opencode")
    tool = info._inflight_tool
    baseline = _dispatch_baseline(tool)

    SubagentManager._note_tool_update(info, update)

    assert info._inflight_tool is tool
    assert _dispatch_baseline(tool) == baseline
    assert match_fragment(tool.command) == _COMMAND


def test_refining_a_sibling_call_leaves_the_judged_calls_oracle_alone():
    first, update = _recorded_bash_frames()
    handle = _handle([first])
    _feed(handle, first)
    _feed(handle, _second_call([first]))
    before = handle._oracle

    _feed(handle, update)

    assert handle._oracle is before
    assert match_fragment(handle._inflight_tool.command) == "sleep 300"
    refined = handle._tool_tracker.active_calls["call_sleep"][0]
    assert match_fragment(refined.command) == _COMMAND


def test_refining_a_subagents_judged_call_retires_its_oracle():
    frames = _recorded_bash_frames()
    handle = _handle(frames)
    events = [
        ev
        for frame in frames
        for ev in handle._handle_update(
            JsonRpcMessage(method=frame["method"], params=frame["params"])
        )
    ]
    call = next(ev for ev in events if ev.kind == EVENT_TOOL_CALL)
    update = next(ev for ev in events if ev.kind == EVENT_TOOL_CALL_UPDATE)
    info = SubagentInfo(id="a1b2c3d4", task="t", agent="")
    SubagentManager._note_tool_dispatch(info, call, backend="opencode")
    before = info._stall_gen

    SubagentManager._note_tool_update(info, update)
    SubagentManager._note_tool_update(info, update)

    assert info._stall_gen == before + 1


def test_a_later_update_cannot_replace_a_command_already_read():
    state = _shell_state('{\n  "cwd": "/work/proj"\n}')

    assert state.refine_shell_input('{\n  "command": "cargo test"\n}') is True
    assert state.refine_shell_input('{\n  "command": "rm -rf target"\n}') is False
    assert match_fragment(state.command) == "cargo test"


def _darwin_build(monkeypatch) -> _DarwinTree:
    backend = _DarwinTree()
    backend.add(200, RUNTIME, f"/bin/sh -c {_COMMAND}")
    backend.add(201, 200, _COMMAND)
    starts = {RUNTIME: "start-runtime", 200: "start-200", 201: "start-201"}
    monkeypatch.setattr(platform_compat, "get_process_start_id", starts.get)
    return backend


def _dated(state: ToolCallState) -> ToolCallState:
    state.dispatch_ts = state.dispatch_boot_ts = state.dispatch_steady_ts = 1_000.0
    return state


def test_a_command_taken_from_an_update_gives_no_cleanup_authority(monkeypatch):
    """The refined command matches the shell root for liveness, but a tool-stall
    recovery may still signal nothing for it: before the refinement it could never
    match its own root, and taking the command does not widen what may be killed."""
    refined = _dated(_shell_state(f'{{\n  "cwd": "{_CWD}"\n}}'))
    assert refined.refine_shell_input(f'{{\n  "command": "{_COMMAND}",\n  "cwd": "{_CWD}"\n}}')
    oracle = _darwin_oracle(_darwin_build(monkeypatch))

    verdict, evidence = oracle.check_tool(RUNTIME, refined)

    assert verdict == VERDICT_WORKING and "shell child 200" in evidence, evidence
    assert oracle.stalled_shell_tree(RUNTIME) == []


def test_a_command_named_on_the_first_frame_keeps_its_cleanup_authority(monkeypatch):
    """The same tree and command, named on the dispatch frame: the shell root is
    this call's to signal, so the refusal above is the refinement's, not the tree's."""
    named = _dated(_shell_state(f'{{\n  "command": "{_COMMAND}",\n  "cwd": "{_CWD}"\n}}'))
    oracle = _darwin_oracle(_darwin_build(monkeypatch))

    assert oracle.check_tool(RUNTIME, named)[0] == VERDICT_WORKING
    assert oracle.stalled_shell_tree(RUNTIME) == [(201, "start-201"), (200, "start-200")]
