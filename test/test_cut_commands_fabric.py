"""What a turn that goes on after its engine ended is told of the commands it had open.

Pins runtime-ownership.md, "What a turn is told of its commands": a command Crew knows to
have ended with the engine was stopped partway, any other may still be running, and a turn
with none open is told nothing of them. A task step starts again in a new session, and is told
of the attempt before. The commands are real processes; the engine is a double that dies as a
runtime does, through ``runtime_death.announce``.
"""

from __future__ import annotations

import asyncio
import functools
import itertools
import os
import secrets
import shlex
import signal
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, AsyncIterator, Callable, Iterator
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from chat_test_helpers import _make_state
from dashboard_approval_helpers import _context_builder
from dashboard_chat_helpers import drain_background, run_chat_client, wire_run_chat_sessions
from taskrunner_helpers import _make_mock_sessions
from test_acp_runtime_tool_commands import (  # noqa: F401  (fixture)
    _kill_group,
    _make_runtime,
    _needs_pidfd,
    _quick,
    _reap_instance,
    _reap_session,
    _recorded,
    _start_engine,
    _stop_reader,
)
from turn_harness import APPROVED, REJECTED, Raise, TurnScript, run_turn

import kiro_crew.dashboard
from kiro_crew import platform_compat, runtime_death, task_executor
from kiro_crew.acp.liveness import InFlightToolTracker, ToolCallState
from kiro_crew.acp.transport_errors import AcpProcessDied
from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_PERMISSION_REQUEST,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
    EVENT_TOOL_RESULT,
    AcpEvent,
)
from kiro_crew.agent_sdk.cut_commands_fabric import CUT_ATTEMPT_TEXT, at_death, note_death
from kiro_crew.cut_answer_fabric import ALREADY_SHOWN
from kiro_crew.dashboard import cut_commands_fabric, transient_resume, worker_recovery
from kiro_crew.dashboard.chat import _run_chat
from kiro_crew.dashboard.chat_turn.regenerate_swap import RegenerateTarget
from kiro_crew.dashboard.chat_utils import _CONN_RECOVER_MSG, _MANUAL_RESUME_MSG
from kiro_crew.dashboard.state import STALE_RECOVERY_PREFIX, build_stale_recovery_prompt
from kiro_crew.hooks import ToolHookResult
from kiro_crew.prompt_segments import SOURCE_USER, segments_of
from kiro_crew.task_models import RESUME_HINT, Project, Task
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import async_wait_until, default_timeout, finished
from kiro_crew.timed_out_call import build_timed_out_continuation

linux_only = pytest.mark.skipif(
    sys.platform != "linux", reason="an engine's commands are recorded on Linux alone"
)

_REQUEST = "Deploy it, once only."
_SID = "sid-a"
#: A shell whose command moves to a process group of its own, as ``timeout`` does.
_MOVES = "import os; os.setpgid(0, 0); os.execvp('cat', ['cat'])"
_IN_ITS_OWN_GROUP = ("sh", "-c", f"{shlex.join([sys.executable, '-c', _MOVES])}; :")


@pytest.fixture(autouse=True)
def _told_of_deaths(request):
    """As a gateway started with the switch on: the listener it subscribes at its start."""
    if "runtime_fabric_off" not in request.fixturenames:
        request.getfixturevalue("runtime_fabric_on")
        runtime_death.subscribe(note_death)


class _Engine:
    """One engine of the chat, from its session's start to its death."""

    pid, sandbox_wrapped_by_crew, engine_is_child = UNALLOCATABLE_PID, False, False

    def __init__(self) -> None:
        self._tool_commands: dict[int, str] = {}
        self._calls = InFlightToolTracker()
        handle = SimpleNamespace(_runtime=self, _session_id=_SID, _tool_tracker=self._calls)
        self.session = SimpleNamespace(_handle=handle, _runtime=self)

    def call(
        self, call_id: str, *, dispatched: float | None = None, is_shell: bool = True
    ) -> AcpEvent:
        at = platform_compat.boottime_now() if dispatched is None else dispatched
        self._calls.dispatch(call_id, ToolCallState(is_shell=is_shell, dispatch_boot_ts=at))
        return AcpEvent(
            kind=EVENT_TOOL_CALL,
            tool_call_id=call_id,
            title="make deploy",
            tool_kind="execute",
            tool_input='{"command": "make deploy"}',
            is_shell=is_shell,
        )

    def die(self) -> AcpProcessDied:
        runtime_death.announce(
            self, reason="process exited (rc=-9)", expected=False, leases=1, acp_sessions=1
        )
        return AcpProcessDied("process exited")


@pytest.fixture
def run_command() -> Iterator[Callable[..., subprocess.Popen]]:
    """Start a command as an engine does, in a session of its own that names its chat."""
    started: list[subprocess.Popen] = []

    def start(
        engine: _Engine, sid: str = _SID, argv: tuple[str, ...] = ("cat",)
    ) -> subprocess.Popen:
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            env={**os.environ, "KIRO_SESSION_ID": sid},
            start_new_session=True,
        )
        started.append(proc)
        assert proc.stdin is not None and proc.stdout is not None
        proc.stdin.write(b"up\n")
        proc.stdin.flush()
        assert proc.stdout.readline() == b"up\n"  # only now is its environment readable
        start_id = platform_compat.get_process_start_id(proc.pid)
        assert start_id is not None
        engine._tool_commands[proc.pid] = start_id
        return proc

    yield start
    for proc in started:
        proc.communicate(timeout=default_timeout())  # each ends with its input


def _end(proc: subprocess.Popen) -> None:
    proc.kill()
    proc.wait(timeout=default_timeout())


Act = Callable[[_Engine], AsyncIterator[AcpEvent]]


async def _answers(_engine: _Engine) -> AsyncIterator[AcpEvent]:
    yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="Done.")
    yield AcpEvent(kind=EVENT_COMPLETE)


async def _dies_with_no_command(engine: _Engine) -> AsyncIterator[AcpEvent]:
    yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="Looking at it.")
    yield engine.call("listed")
    yield AcpEvent(kind=EVENT_TOOL_RESULT, tool_call_id="listed", tool_output="ok", tool_final=True)
    engine._calls.result("listed", terminal=True)
    raise engine.die()


async def _dies_at_once(engine: _Engine) -> AsyncIterator[AcpEvent]:
    """Before a word of its answer, so the retry sends the same prompt again."""
    raise engine.die()
    yield


@pytest.fixture
def chat(tmp_path, monkeypatch):
    """A chat whose turns run one act each, every one on an engine of its own; its prompts."""
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state._hook_store = MagicMock(fire=AsyncMock(return_value=[]))
    state.context_builder = MagicMock()
    state.context_builder.build_message = lambda text, *a, **k: (
        text,
        MagicMock(action=None, text=""),
    )
    prompts: list[str] = []
    acts: list[Act] = []

    async def stream(message: str) -> AsyncIterator[AcpEvent]:
        prompts.append(message)
        engine = _Engine()
        client._client = engine.session
        async for event in (acts.pop(0) if acts else _answers)(engine):
            yield event

    client = run_chat_client(stream)
    client.client = MagicMock(resumed=True)
    wire_run_chat_sessions(state, client)
    state.sessions.get_or_create = AsyncMock(return_value=(client, True, True))

    async def send(*script: Act, text: str = _REQUEST, **row: Any) -> list[str]:
        acts[:] = script
        slot = state.get_or_create_slot("cut")
        slot._titled = True
        role, meta = ("inject", {"injectKind": "recovery"}) if row else ("user", None)
        sent = slot.append(role, text, meta=meta)
        with patch("kiro_crew.dashboard.chat_runner._recovery_delay", new=AsyncMock()):
            await _run_chat(
                state, slot, text, _current_message=sent, _synthetic_recovery_turn=bool(row)
            )
            await drain_background(state)
        return prompts

    send.state = state  # type: ignore[attr-defined]
    return send


def _cut(start: Any, *fates: str, first: int = 1, **call: Any) -> Act:
    """A turn whose engine dies under one command for each of *fates*: what became of it.
    The calls are numbered from *first* on."""

    async def act(engine: _Engine) -> AsyncIterator[AcpEvent]:
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="Deploying.")
        procs = []
        for at, _fate in enumerate(fates, first):
            yield engine.call(f"call-{at}", **call)
            procs.append(start(engine) if start else None)
        for fate, proc in zip(fates, procs):
            if fate == "finished before":
                _end(proc)
        died = engine.die()
        for fate, proc in zip(fates, procs):
            if fate == "ended with it":
                _end(proc)
        raise died

    return act


def _retry(told: str = "") -> str:
    """How the prompt of an automatic retry ends when *told* is what it adds on the commands:
    each of these turns had written something."""
    return _CONN_RECOVER_MSG + ALREADY_SHOWN + told


@linux_only
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fate, told",
    [
        ("ended with it", cut_commands_fabric.CUT_TEXT),
        ("outlived it", cut_commands_fabric.UNSURE_TEXT),
        ("finished before", cut_commands_fabric.UNSURE_TEXT),
    ],
    ids=["ended", "outlived", "finished"],
)
async def test_the_next_turn_is_told_what_became_of_a_command(chat, run_command, fate, told):
    _first, retried = await chat(_cut(run_command, fate))
    assert retried.endswith(_retry(told))


@linux_only
@pytest.mark.asyncio
async def test_a_command_of_which_a_process_is_left_was_not_stopped(chat, run_command):
    """The shell is gone with its process group; what it ran stands in another one."""
    start = functools.partial(run_command, argv=_IN_ITS_OWN_GROUP)
    _first, retried = await chat(_cut(start, "ended with it"))
    assert retried.endswith(_retry(cut_commands_fabric.UNSURE_TEXT))


@linux_only
@pytest.mark.asyncio
async def test_a_command_whose_processes_cannot_be_read_may_still_be_running(
    chat, run_command, monkeypatch
):
    monkeypatch.setattr(platform_compat, "linux_session_members", lambda sid: None)
    _first, retried = await chat(_cut(run_command, "ended with it"))
    assert retried.endswith(_retry(cut_commands_fabric.UNSURE_TEXT))


@linux_only
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fates, told",
    [
        (("ended with it", "ended with it"), cut_commands_fabric.CUT_TEXT),
        (("ended with it", "outlived it"), cut_commands_fabric.UNSURE_TEXT),
        (("finished before", "ended with it"), cut_commands_fabric.UNSURE_TEXT),
    ],
    ids=["both-ended", "one-outlived", "one-finished"],
)
async def test_of_two_commands_only_what_holds_for_both_is_said(chat, run_command, fates, told):
    _first, retried = await chat(_cut(run_command, *fates))
    assert retried.endswith(_retry(told))


@linux_only
@_needs_pidfd
@pytest.mark.usefixtures("_quick")
@pytest.mark.xdist_group(name="acp_runtime_tool_commands")
@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["crashed", "killed"])
async def test_a_real_engines_end_names_the_command_it_cut(tmp_path, monkeypatch, how):
    """A death is announced before the record of its commands is emptied, a kill's too."""
    monkeypatch.setenv("KIRO_SESSION_ID", _SID)
    instance = secrets.token_hex(8)
    rt, _, _ = _make_runtime()
    proc, command, _runner = await _start_engine(tmp_path, instance)
    calls = _Engine()
    calls.call("call-1")
    calls.session._handle._runtime = rt
    reader = None
    try:
        reader = await _recorded(rt, proc, instance, command)
        rt._reader_task = reader  # so a kill stops it first, and ends no command through it
        if how == "crashed":
            os.kill(proc.pid, signal.SIGKILL)
        else:
            await finished(rt.kill(), "the kill")
            _kill_group(command)  # as an engine does that goes down on its SIGTERM
        await async_wait_until(lambda: reader.done() and not rt._tool_commands)
        assert at_death(calls.session) == (["call-1"], [command])
        # After a crash Crew ends every process of the command. An engine ends the command's
        # own process group alone, and this command has a job in another one.
        left = await asyncio.to_thread(cut_commands_fabric._any_left, {command})
        assert left == (how == "killed")
    finally:
        if reader is not None:
            await _stop_reader(reader)
        _reap_instance(instance)
        _reap_session(command)
        await finished(proc.wait(), "the engine reap")


@pytest.mark.asyncio
async def test_a_command_nobody_recorded_may_still_be_running(chat):
    """As on macOS and Windows, where no engine's commands are recorded or ended."""
    _first, retried = await chat(_cut(None, "unknown"))
    assert retried.endswith(_retry(cut_commands_fabric.UNSURE_TEXT))


@pytest.mark.asyncio
async def test_a_turn_with_no_command_open_is_told_nothing_of_commands(chat):
    """Whatever the turn before it left without a result."""
    slot = chat.state.get_or_create_slot("cut")
    slot.append("user", "List it.")
    left = {"tool_call_id": "left", "kind": "execute"}
    slot.append("tool", "Tool: ls", "msg msg-tool", meta=left)
    slot.append("assistant", "Listed.")
    _first, retried = await chat(_dies_with_no_command)
    assert retried.endswith(_retry())


@pytest.mark.asyncio
async def test_a_command_of_the_answer_a_regenerate_replaces_is_not_told(chat):
    """The prompt leaves that answer out, so no command without a result stands in it."""

    async def act(engine: _Engine) -> AsyncIterator[AcpEvent]:
        slot = chat.state._slots["cut"]
        left = {"tool_call_id": "left", "kind": "execute"}
        old = slot.append("tool", "Tool: make", "msg msg-tool", meta=left)
        slot._regenerate_target = RegenerateTarget(slot._turn_generation, [old], "key", "cut")
        async for event in _dies_with_no_command(engine):
            if event.kind != EVENT_TEXT_CHUNK:  # a word of its own would settle the swap
                yield event

    _first, retried = await chat(act)
    assert retried.endswith(_CONN_RECOVER_MSG)


@linux_only
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "second, told",
    [
        ("at once", cut_commands_fabric.CUT_TEXT),
        ("under text", cut_commands_fabric.CUT_TEXT),
        ("ended with it", cut_commands_fabric.CUT_TEXT),
        ("outlived it", cut_commands_fabric.UNSURE_TEXT),
        ("not recorded", cut_commands_fabric.UNSURE_TEXT),
    ],
    ids=["at-once", "only-text", "ended", "outlived", "not-recorded"],
)
async def test_the_last_of_several_deaths_still_tells_of_the_first_ones_command(
    chat, run_command, second, told
):
    """And of both commands only what holds for both."""
    bare = {"at once": _dies_at_once, "under text": _dies_with_no_command}
    start = None if second == "not recorded" else run_command
    then = bare.get(second) or _cut(start, second, first=2)
    prompts = await chat(_cut(run_command, "ended with it"), then)
    assert len(prompts) == 3
    assert prompts[-1].endswith(_retry(told))


@linux_only
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text",
    [
        worker_recovery.resume_body("start_failed", 1),
        transient_resume.resume_body(1),
        f"{STALE_RECOVERY_PREFIX}\n{build_stale_recovery_prompt()}",
    ],
    ids=["a-worker", "a-chat", "a-stalled-turn"],
)
async def test_a_later_failure_of_another_kind_hides_no_cut_command(chat, run_command, text):
    """The engine died under the command, and the retry's own start failed, or it went silent."""
    sessions = chat.state.sessions
    claimed = sessions.get_or_create.return_value
    sessions.get_or_create.side_effect = itertools.chain(
        [claimed, RuntimeError("no engine started")], itertools.repeat(claimed)
    )
    assert len(await chat(_cut(run_command, "ended with it"))) == 1
    [_first, resumed] = await chat(text=text, resumed=True)
    assert resumed.endswith(text + cut_commands_fabric.CUT_TEXT)


@linux_only
@pytest.mark.asyncio
async def test_the_record_holds_the_commands_of_the_running_turn_alone(chat, run_command):
    """One an earlier turn left without a result is that turn's."""
    await chat(_cut(run_command, "ended with it"))
    await chat(_cut(run_command, "ended with it", first=2))
    assert list(cut_commands_fabric._cut[chat.state._slots["cut"]]) == ["call-2"]


@linux_only
@pytest.mark.asyncio
async def test_a_neighbours_command_is_not_taken_for_the_chats(chat, run_command):
    """Chats of one engine share one record: each command names its own."""
    _first, retried = await chat(_cut(lambda engine: run_command(engine, "sid-b"), "ended with it"))
    assert retried.endswith(_retry(cut_commands_fabric.UNSURE_TEXT))


@linux_only
@pytest.mark.asyncio
async def test_a_job_from_before_the_call_is_not_taken_for_its_command(chat, run_command):
    later = platform_compat.boottime_now() + 3600
    _first, retried = await chat(_cut(run_command, "ended with it", dispatched=later))
    assert retried.endswith(_retry(cut_commands_fabric.UNSURE_TEXT))


@pytest.mark.asyncio
async def test_the_retry_itself_keeps_mains_words(chat, monkeypatch):
    """Its row, so a later retry looks at the commands again, and the turn's own message: a
    model step knows a continued turn by it, and changes no model in the middle of an answer."""
    slot = chat.state.get_or_create_slot("cut")
    slot._active_fallback_model = "backup"
    asked = AsyncMock()
    monkeypatch.setattr("kiro_crew.dashboard.chat_runner._probe_fallback_restore_for_slot", asked)
    prompts = await chat(_cut(None, "unknown"))
    assert prompts[-1].endswith(_retry(cut_commands_fabric.UNSURE_TEXT))
    [row] = [m for m in slot.messages if m["role"] == "inject"]
    assert row["content"] == _CONN_RECOVER_MSG
    assert len(prompts) == 2 and asked.await_count == 1  # for the person's own message


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text, told",
    [
        (_MANUAL_RESUME_MSG, cut_commands_fabric.UNSURE_TEXT),
        (worker_recovery.resume_body("restart", 1), cut_commands_fabric.UNSURE_TEXT),
        (worker_recovery.resume_body("runtime_died", 1), cut_commands_fabric.UNSURE_TEXT),
        (worker_recovery.resume_body("error", 1), cut_commands_fabric.UNSURE_TEXT),
        (str(build_timed_out_continuation("make deploy", 720)), ""),
    ],
    ids=["a-person", "a-worker", "a-worker-whose-engine-died", "a-failed-turn", "a-stalled-call"],
)
async def test_a_turn_a_restart_cut_says_its_command_may_still_run(chat, text, told):
    """What the gateway knew of its engines' commands went with it; the rows did not."""
    from kiro_crew.dashboard import chat_persistence

    state = chat.state
    slot = state.get_or_create_slot("cut")
    slot.append("user", _REQUEST)
    for call_id, result in (("built", {"done": True}), ("shipped", {})):
        meta = {"tool_call_id": call_id, "kind": "execute", "input": "{}", **result}
        slot.append("tool", f"Tool: {call_id}", "msg msg-tool", meta=meta)
    await asyncio.to_thread(chat_persistence._save_slot_to_history, state, slot, force=True)
    del state._slots["cut"]
    restored = await asyncio.to_thread(chat_persistence._rehydrate_slot_from_history, state, "cut")
    assert restored is not None and restored is not slot

    [prompt] = await chat(text=text, resumed=True)
    assert prompt.endswith(text + told)
    by_the_user = "".join(part for source, part in segments_of(prompt) if source == SOURCE_USER)
    assert not told or told not in by_the_user, "the gateway's words pass for the user's"

    for row in restored.messages:
        if row["role"] == "tool":
            row["meta"]["done"] = True
    assert "A command without a result" not in (await chat(text=text, resumed=True))[-1]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "answers, open_",
    [
        ([APPROVED], {"c"}),
        ([REJECTED], set()),
        ([APPROVED, APPROVED], {"c"}),
        ([APPROVED, REJECTED], set()),
    ],
    ids=["allowed", "refused", "folder-allowed", "folder-refused"],
)
async def test_a_command_nobody_allowed_never_started(answers, open_):
    """A second card under the same call is KAS's for the folder, asked after the first yes."""
    call = dict(tool_call_id="c", title="make deploy", tool_kind="execute", is_shell=True)
    folder = dict(tool_call_id="c", title="List Directory", tool_kind="other", folder_round=True)
    asked = [
        AcpEvent(kind=EVENT_PERMISSION_REQUEST, request_id=str(at), **(folder if at else call))
        for at in range(len(answers))
    ]
    record = await run_turn(
        TurnScript(
            events=[
                AcpEvent(kind=EVENT_TOOL_CALL, **call),
                *asked,
                Raise(AcpProcessDied("process exited")),
            ],
            answers={str(at): answer for at, answer in enumerate(answers)},
        )
    )
    rows = [dict(row) for row in record.window]
    assert cut_commands_fabric._open_commands(rows) == open_
    cards = [at for at, row in enumerate(rows) if row["role"] == "permission"]
    assert len(cards) == len(answers)
    # The engine died under the last card: nobody had answered it.
    assert cut_commands_fabric._open_commands(rows[: cards[-1] + 1]) == set()


@pytest.mark.asyncio
async def test_only_a_shell_call_that_may_have_started_is_open():
    """codex names an MCP call ``execute`` too, and a rule refuses a call with no card."""
    shell = dict(title="make", tool_kind="execute", is_shell=True)
    docs = dict(title="search", tool_kind="execute", tool_name="search", mcp_server_name="docs")
    rule = _context_builder(ToolHookResult.deny("not here"))
    record = await run_turn(
        TurnScript(
            events=[
                AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="runs", **shell),
                AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="searches", **docs),
                AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="refused", **shell),
                AcpEvent(
                    kind=EVENT_PERMISSION_REQUEST, request_id="1", tool_call_id="refused", **shell
                ),
                Raise(AcpProcessDied("process exited")),
            ],
            setup=lambda ctx: setattr(ctx.state, "context_builder", rule),
        )
    )
    assert "permission" not in {row["role"] for row in record.window}
    assert cut_commands_fabric._open_commands(record.window) == {"runs"}


@linux_only
@pytest.mark.asyncio
async def test_a_card_that_waits_hides_no_command_beside_it(chat, run_command):
    """Two calls were open and one command ran: the other call was waiting for a yes."""
    asked = '{"request_id": "1", "tool_call_id": "asked"}'

    async def act(engine: _Engine) -> AsyncIterator[AcpEvent]:
        yield engine.call("asked")
        chat.state._slots["cut"].append("permission", "rm", asked)
        async for event in _cut(run_command, "ended with it")(engine):
            yield event

    _first, retried = await chat(act)
    assert retried.endswith(_retry(cut_commands_fabric.CUT_TEXT))


async def _task_step(work_dir: Path, *script: Act) -> list[str]:
    """The "Resume" section in the prompt of each attempt at a task step, which run *script*."""
    prompts: list[str] = []
    acts = list(script)
    provider = MagicMock(context_usage_pct=MagicMock(return_value=0.0), approve_tool=AsyncMock())

    async def stream(prompt: str) -> AsyncIterator[AcpEvent]:
        prompts.append(prompt)
        engine = _Engine()
        provider._client = engine.session
        async for event in (acts.pop(0) if acts else _answers)(engine):
            yield event

    provider.stream = stream
    sessions = _make_mock_sessions()
    sessions.get_or_create.return_value = (provider, True, False)
    task = Task(index=1, title="Deploy", description=_REQUEST)
    run = Project(spec_path=str(work_dir / "t.md"), spec_content="s", status="running")
    run.tasks = [task]
    assert await task_executor.execute_task(
        run=run,
        task=task,
        sessions=sessions,
        ctx=None,
        agent="",
        on_tool_approval=None,
        auto_test=False,
        test_cmd=[],
        work_dir=work_dir,
        on_notify=AsyncMock(),
        session_key="taskrunner:t:1",
    )
    heading = "\n## Resume (do not restart)\n"
    return [one.partition(heading)[2].partition("\n\n")[0] for one in prompts]


@pytest.mark.asyncio
async def test_a_task_step_that_starts_again_is_told_of_the_attempt_before(tmp_path, monkeypatch):
    """Once, however many of its engines die, and its session shows it none of them."""
    monkeypatch.setattr(platform_compat, "boottime_now", lambda: None)  # as on Windows
    dies = _cut(None, "unknown")
    told = f"{RESUME_HINT} {CUT_ATTEMPT_TEXT}"
    assert await _task_step(tmp_path, dies, dies) == ["", told, told]
    for no_command in (_dies_with_no_command, _cut(None, "unknown", is_shell=False)):
        assert await _task_step(tmp_path, no_command) == ["", RESUME_HINT]


@pytest.mark.asyncio
async def test_off_the_retry_reads_mains_words(runtime_fabric_off, chat, tmp_path, monkeypatch):
    monkeypatch.delattr(kiro_crew.dashboard, "cut_commands_fabric")
    monkeypatch.setitem(sys.modules, "kiro_crew.dashboard.cut_commands_fabric", None)
    _first, retried = await chat(_cut(None, "unknown"))
    assert retried.endswith(_CONN_RECOVER_MSG)
    assert await _task_step(tmp_path, _cut(None, "unknown")) == ["", RESUME_HINT]


@pytest.mark.parametrize("on", [True, False], ids=["on", "off"])
def test_a_gateway_hears_of_its_engines_deaths_from_its_start(on, monkeypatch):
    from kiro_crew.dashboard.server_runtime.maintenance import _kick_tab_index_warm

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1" if on else "0")
    monkeypatch.setattr(runtime_death, "_listeners", [])
    state = SimpleNamespace(conversation_log=None, _background_tasks=set(), _slots={})
    _kick_tab_index_warm(state)  # type: ignore[arg-type]
    assert (note_death in runtime_death._listeners) is on


@linux_only
def test_a_call_with_a_result_leaves_the_record(run_command):
    """So a chat holds no more than the calls it has open, whatever it went through."""
    engine = _Engine()
    engine.call("call-1")
    proc = run_command(engine)
    engine.die()
    meta: dict[str, Any] = {"tool_call_id": "call-1", "kind": "execute"}
    slot: Any = type("Slot", (), {})()
    slot.messages = [{"role": "tool", "content": "Tool: make", "meta": meta}]
    cut_commands_fabric.note_cut_commands(slot, SimpleNamespace(_client=engine.session))
    assert cut_commands_fabric._cut[slot] == {"call-1": [proc.pid]}
    meta["done"] = True
    cut_commands_fabric.note_cut_commands(slot, SimpleNamespace(_client=_Engine().session))
    assert cut_commands_fabric._cut[slot] == {}
