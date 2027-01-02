"""A prompt the runtime writes on its own never attaches a picture it names.

After a call's silence timer runs out, a tool stall, a host refusal or any other
recovery, the runtime sends the model a prompt of its own on the same session.
That prompt quotes model-written text: the stalled call's title (for example
``Running: identify /abs/shot.png``), a refused call's title and reason, a Stop
hook's words. The prompt builder upgrades a readable picture path into an image
block only inside the user's own text (:mod:`kiro_crew.prompt_segments`), so each
such prompt goes out as injected context and the picture stays a path in the text.
Such a prompt sends no picture of its own, so a path it names does not stop the
recovery that restarts a session whose kept image the backend rejects.

Each test drives one caller arm through its real turn loop with a provider whose
first prompt ends on the stall (or refusal), and runs the real prompt builder over
exactly the object the arm handed its provider next. One test sends the
continuation through the real provider and client with only the wire faked. The
guard at the end lists every place in ``src`` that builds or sends such a prompt.
"""

from __future__ import annotations

import ast
import asyncio
import base64
import json
import pathlib
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import source_corpus
from slack_handler_helpers import _clean_approval_state  # noqa: F401
from slack_handler_helpers import FakeProvider, FakeSessionManager

from conftest import MockSlackClient
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.prompt_blocks import build_prompt_blocks
from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
    STOP_REASON_END_TURN,
    STOP_REASON_TOOL_STALL,
    AcpEvent,
    AcpPromptStats,
    JsonRpcMessage,
    TurnUsage,
)
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KIRO

# Imported before any test patches the runner: a first import under the patch would
# bind the stub ``_start_next_queued_turn`` by name and keep it after the patch ends.
from kiro_crew.dashboard import chat_handlers  # noqa: F401
from kiro_crew.llm_helpers import stream_and_collect
from kiro_crew.messaging import TransportCapabilities, TurnDriver
from kiro_crew.messaging.renderer import Renderer
from kiro_crew.providers.acp import AcpProvider
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS
from kiro_crew.timed_out_call import build_timed_out_continuation

_FRAMES = pathlib.Path(__file__).parent / "fixtures" / "acp_frames"
# Smallest valid 1x1 PNG.
_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
#: What the session handle writes when a built-in's silence timer runs out.
_SILENCE = (
    "verdict=unknown; idle_secs=301; processes_terminated=0; "
    "silence_timer=builtin: no frame for this call in 301s (bound 300s)"
)
#: An oracle verdict: a shell child that exited without a result frame.
_ORACLE = "verdict=dead; idle_secs=40; processes_terminated=1; shell child exited"
_ANSWER = "The call timed out; I checked it and ran it again."


def _picture(tmp_path: pathlib.Path) -> pathlib.Path:
    path = tmp_path / "shots" / "shot.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_PNG)
    return path


def _title(shot: pathlib.Path) -> str:
    """A model-written tool title that names *shot*, as kiro-cli titles a shell call."""
    return f"Running: identify {shot.as_posix()}"


def _sent_as_text(prompt: str, shot: pathlib.Path) -> None:
    """*prompt* goes out as one text block that still names *shot* as written."""
    blocks = build_prompt_blocks(prompt)
    assert [b["type"] for b in blocks] == ["text"]
    assert shot.as_posix() in blocks[0]["text"]


def _stall(title: str, evidence: str = _SILENCE) -> AcpEvent:
    return AcpEvent(
        kind=EVENT_COMPLETE,
        stop_reason=STOP_REASON_TOOL_STALL,
        title=title,
        text=evidence,
        usage=TurnUsage(credits=1.0),
    )


class _Session:
    """One ACP session: the first prompt runs a call whose silence timer runs out,
    every later one answers. It records the prompt object each send hands it."""

    def __init__(self, title: str) -> None:
        self.title = title
        self.prompts: list[str] = []
        self.last_prompt_stats = AcpPromptStats()
        self.approved: list = []
        self.rejected: list = []

    async def stream(self, message: str, **_kwargs: Any) -> AsyncIterator[AcpEvent]:
        self.prompts.append(message)
        await asyncio.sleep(0)
        if len(self.prompts) == 1:
            yield AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="tc-1", title=self.title)
            yield _stall(self.title)
            return
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text=_ANSWER)
        yield AcpEvent(
            kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN, usage=TurnUsage(credits=1.0)
        )

    async def approve_tool(self, request_id, *args, **kwargs):
        self.approved.append(request_id)

    async def reject_tool(self, request_id):
        self.rejected.append(request_id)


# ── The timed-out continuation, in each arm that sends it inside the turn ──


def test_the_timed_out_continuation_is_context_not_the_users_words(tmp_path):
    from kiro_crew.prompt_segments import SOURCE_INJECTED, segments_of

    shot = _picture(tmp_path)

    continuation = build_timed_out_continuation(_title(shot), 301)

    assert [source for source, _ in segments_of(continuation)] == [SOURCE_INJECTED]
    _sent_as_text(continuation, shot)


@pytest.mark.asyncio
async def test_a_background_turn_sends_the_continuation_as_context(tmp_path):
    shot = _picture(tmp_path)
    session = _Session(_title(shot))

    text = await stream_and_collect(
        session, "fix the notes", retry_transient=False  # type: ignore[arg-type]
    )

    assert text.endswith(_ANSWER)
    assert len(session.prompts) == 2
    _sent_as_text(session.prompts[1], shot)


class _Recorder(Renderer):
    def __init__(self) -> None:
        super().__init__(TransportCapabilities())

    async def on_text_chunk(self, text):
        pass

    async def on_thinking(self, text):
        pass

    async def on_tool_call(self, tool_call_id, title, tool_kind="", tool_purpose=""):
        pass

    async def on_prompt_choice(
        self, options, request_id, tool_title="", tool_purpose="", tool_input=""
    ):
        pass

    async def on_compaction(self, pct):
        pass

    async def on_done(self, stop_reason=""):
        pass

    async def on_steer_consumed(self, summary=""):
        pass


@pytest.mark.asyncio
async def test_a_channel_turn_sends_the_continuation_as_context(tmp_path):
    shot = _picture(tmp_path)
    session = _Session(_title(shot))

    reply = await TurnDriver(session, _Recorder()).run("fix the notes")

    assert reply.endswith(_ANSWER)
    assert len(session.prompts) == 2
    _sent_as_text(session.prompts[1], shot)


class _SlackSession(FakeProvider):
    """The Slack handler's provider double over one recording session."""

    def __init__(self, session: _Session) -> None:
        super().__init__([])
        self._session = session

    def stream(self, message, timeout=120.0):  # type: ignore[override]
        return self._session.stream(message)


@pytest.mark.asyncio
async def test_a_native_slack_turn_sends_the_continuation_as_context(tmp_path):
    from kiro_crew.slack.handler import handle_message

    shot = _picture(tmp_path)
    session = _Session(_title(shot))
    sessions = FakeSessionManager(_SlackSession(session))

    await handle_message(MockSlackClient(), sessions, "C1", "fix the notes", None, "msg1", "U1")

    assert len(session.prompts) == 2
    _sent_as_text(session.prompts[1], shot)


@pytest.mark.asyncio
async def test_an_agent_channel_turn_sends_the_continuation_as_context(tmp_path):
    from kiro_crew import channel as channel_mod
    from kiro_crew.channel import _stream_task

    shot = _picture(tmp_path)
    session = _Session(_title(shot))
    agent = SimpleNamespace(
        id="a1",
        role="dev",
        agent_name="dev",
        session_key="channel:c1:a1",
        approval_policy=SimpleNamespace(value="writes"),
        _approval_future=None,
    )
    room = SimpleNamespace(id="c1", trusted=False, members={})
    room._broadcast = MagicMock()
    room.post = AsyncMock()

    verdict = await _stream_task(agent, room, session, "fix the notes", "t1")

    assert verdict == channel_mod._STREAM_OK
    assert len(session.prompts) == 2
    _sent_as_text(session.prompts[1], shot)


@pytest.mark.asyncio
async def test_the_cli_chat_sends_the_continuation_as_context(tmp_path, capsys):
    from kiro_crew import cli_chat

    shot = _picture(tmp_path)
    session = _Session(_title(shot))

    await cli_chat._send_and_print(session, "fix the notes")  # type: ignore[arg-type]

    assert capsys.readouterr().out.rstrip().endswith(_ANSWER)
    assert len(session.prompts) == 2
    _sent_as_text(session.prompts[1], shot)


@pytest.mark.asyncio
async def test_a_task_runner_step_sends_the_continuation_as_context(tmp_path, monkeypatch):
    from kiro_crew import task_executor
    from kiro_crew.task_models import SESSION_PREFIX, Project, Task, TaskStatus

    monkeypatch.setattr(task_executor, "check_context", AsyncMock())
    monkeypatch.setattr(
        task_executor,
        "build_task_prompt",
        AsyncMock(side_effect=lambda run, task, *a, **k: task.description),
    )
    config = MagicMock()
    config.load.return_value = SimpleNamespace(agent=SimpleNamespace(provider="acp"))
    monkeypatch.setattr(task_executor, "KiroCrewConfig", config)
    shot = _picture(tmp_path)
    session = _Session(_title(shot))
    sessions = MagicMock()
    sessions.record_success = MagicMock()
    sessions.check_context_usage = MagicMock()
    sessions.release = MagicMock()
    sessions.reset = AsyncMock()
    sessions.record_failure = AsyncMock()
    sessions.open_task_session = AsyncMock(return_value=(session, True, False))
    run = Project(spec_path="spec.md", spec_content="body")
    run.task_id = "task-pictures"
    task = Task(index=1, title="notes", description="fix the notes")
    run.tasks = [task]
    run.branch_name = ""
    run.work_dir = ""

    ok = await task_executor.execute_task(
        run,
        task,
        sessions,
        None,
        "agentX",
        None,
        False,
        None,
        "",
        AsyncMock(),
        f"{SESSION_PREFIX}:task-pictures:task1",
    )

    assert ok is True, task.error
    assert task.status is TaskStatus.PASSED
    assert len(session.prompts) == 2
    _sent_as_text(session.prompts[1], shot)


# ── The same continuation through the real provider and client ──


def _kiro_initialize() -> dict:
    """The ``initialize`` result off kiro-cli's committed live capture."""
    path = _FRAMES / "kiro" / "commands-execute-live.jsonl"
    for line in path.read_text(encoding="utf-8").splitlines()[1:]:
        result = json.loads(line).get("result")
        if isinstance(result, dict) and "agentCapabilities" in result:
            return result
    raise AssertionError(f"no initialize result in {path}")


async def _kiro_provider(work_dir: pathlib.Path, sent: list) -> AcpProvider:
    """A real provider over a real kiro client whose wire is *sent*.

    The handshake runs on the committed capture, so the client takes images the
    way kiro-cli advertises it does. Each prompt ends at once.
    """
    client = AcpClient(work_dir=work_dir, acp_backend=ACP_BACKEND_KIRO)
    client._process = MagicMock(returncode=None)
    init = _kiro_initialize()

    async def fake_send(method: str, params: dict, **_kwargs) -> int:
        sent.append((method, params))
        return len(sent)

    async def fake_wait(req_id: int, timeout: float = 50.0, **_kwargs) -> dict:
        del timeout
        return init if sent[req_id - 1][0] == "initialize" else {"sessionId": "s"}

    async def prompt_loop(req_id, timeout):
        del timeout
        yield "complete", JsonRpcMessage(id=req_id, result={"stopReason": "end_turn"})

    client._send_request = AsyncMock(side_effect=fake_send)
    client._wait_for_response = AsyncMock(side_effect=fake_wait)
    client._drain_notifications = AsyncMock()
    client._settle_orphan_steers = AsyncMock()
    await client._initialize_session()
    client.ensure_ready = AsyncMock()
    client._prompt_loop = prompt_loop
    with patch("kiro_crew.providers.acp.AcpClient"):
        provider = AcpProvider(acp_backend=ACP_BACKEND_KIRO, work_dir=work_dir)
    provider._client = client
    return provider


class _StallsFirst:
    """*provider*, except that its first prompt ends on a call's silence timer."""

    def __init__(self, provider: AcpProvider, title: str) -> None:
        self._provider = provider
        self._title = title
        self._prompts = 0

    def __getattr__(self, name: str) -> Any:
        return getattr(self._provider, name)

    async def stream(self, message: str, **kwargs: Any) -> AsyncIterator[Any]:
        self._prompts += 1
        if self._prompts == 1:
            yield _stall(self._title)
            return
        async for event in self._provider.stream(message, **kwargs):
            yield event


@pytest.mark.asyncio
async def test_the_continuation_reaches_the_wire_as_text(tmp_path):
    shot = _picture(tmp_path)
    sent: list = []
    provider = await _kiro_provider(tmp_path, sent)

    await stream_and_collect(
        _StallsFirst(provider, _title(shot)),  # type: ignore[arg-type]
        "fix the notes",
        retry_transient=False,
    )

    prompts = [params["prompt"] for method, params in sent if method == "session/prompt"]
    assert len(prompts) == 1
    assert [b["type"] for b in prompts[0]] == ["text"]
    assert shot.as_posix() in prompts[0][0]["text"]


# ── A sub-agent run: its in-place recovery and its other continuations ──


@pytest.mark.usefixtures("healthy_host_memory", "close_subagent_managers")
@pytest.mark.parametrize("evidence", [_SILENCE, _ORACLE], ids=["silence", "oracle"])
@pytest.mark.asyncio
async def test_a_subagent_recovery_sends_the_stall_nudge_as_context(tmp_path, evidence):
    from subagent_stop_reason_helpers import _manager, _mock_sessions, _spawn_and_wait
    from subagent_stop_reason_helpers import _text as _run_text

    shot = _picture(tmp_path)
    prompts: list[str] = []

    def stream_factory(msg: str, *_args, **_kwargs):
        prompts.append(msg)

        async def _gen():
            if len(prompts) == 1:
                yield SimpleNamespace(
                    kind=EVENT_COMPLETE,
                    stop_reason=STOP_REASON_TOOL_STALL,
                    text=evidence,
                    title=_title(shot),
                    tool_input=f"identify {shot.as_posix()}",
                    runtime_global=False,
                    refusal=None,
                )
            else:
                yield _run_text("retried it")
                yield SimpleNamespace(
                    kind=EVENT_COMPLETE,
                    stop_reason=STOP_REASON_END_TURN,
                    text="",
                    title="",
                    tool_input="",
                    runtime_global=False,
                    refusal=None,
                )

        return _gen()

    info = await _spawn_and_wait(_manager(_mock_sessions(stream_factory)))

    assert info.outcome == "completed"
    assert len(prompts) == 2
    _sent_as_text(prompts[1], shot)


@pytest.mark.usefixtures("close_subagent_managers")
@pytest.mark.asyncio
async def test_a_subagent_refused_turn_resume_is_sent_as_context(tmp_path):
    """The backend ends the turn on a host refusal of a call whose title names a
    picture; the run resumes the same session with the refusal as its next prompt."""
    import test_subagent_refused_turn_resume as refused

    from kiro_crew.hooks import TOOL_DENY, ToolHookResult
    from kiro_crew.providers.base import EVENT_PERMISSION_REQUEST, LLMEvent

    shot = _picture(tmp_path)
    request = LLMEvent(  # type: ignore[call-arg]
        kind=EVENT_PERMISSION_REQUEST,
        title=_title(shot),
        request_id="r1",
        tool_name="exec_command",
        is_shell=True,
        shell_classified=True,
        raw_params_trusted=True,
        raw_tool_params={"command": f"identify {shot.as_posix()}"},
    )
    provider = refused._Provider(cancel_turns=1)

    with patch.object(refused, "_request", return_value=request):
        await refused._run(provider, ToolHookResult(action=TOOL_DENY, reason=refused._REASON))

    assert len(provider.prompts) == 2, provider.prompts
    assert refused._REASON in provider.prompts[1]
    _sent_as_text(provider.prompts[1], shot)


# ── The dashboard chat: the recovery turn it queues for itself ──


def _context_builder(tmp_path: pathlib.Path):
    from kiro_crew.context import ContextBuilder
    from kiro_crew.learn import LessonStore
    from kiro_crew.memory import MemoryStore
    from kiro_crew.skills import SkillsLoader

    return ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "ws"),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
        lessons=LessonStore(base_dir=tmp_path / "lessons"),
    )


@pytest.mark.usefixtures("close_skills_loaders", "close_subagent_managers")
@pytest.mark.parametrize("evidence", [_SILENCE, _ORACLE], ids=["silence", "oracle"])
@pytest.mark.asyncio
async def test_the_dashboard_recovery_turn_sends_the_stall_nudge_as_context(tmp_path, evidence):
    """The chat's turn ends on the stall and queues its recovery; the drain runs it
    as the next turn, and that turn's prompt names the stalled call as text."""
    from chat_runner_coverage_helpers import _complete as _chat_complete
    from chat_runner_coverage_helpers import _quiet_sel, _runner_state, _set_stream, _slot

    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard.chat_turn import queue_drain

    shot = _picture(tmp_path)
    state, client = _runner_state(tmp_path, context_builder=_context_builder(tmp_path))
    slot = _slot()
    slot._empty_response_retries = 2
    _set_stream(client, [_chat_complete(STOP_REASON_TOOL_STALL, title=_title(shot), text=evidence)])

    with (
        _quiet_sel(),
        patch.object(chat_runner, "_start_next_queued_turn", new=AsyncMock(return_value=True)),
    ):
        await chat_runner._run_chat(state, slot, "fix the notes")
        assert slot._tool_stall_retries == 1
        assert await queue_drain._start_next_queued_turn(state, slot) is True
        await asyncio.wait_for(slot.task, FALLBACK_TIMEOUT_SECS)

    prompts = [call.args[0] for call in client.stream.call_args_list]
    assert len(prompts) == 2
    assert _title(shot) in prompts[1]
    _sent_as_text(prompts[1], shot)


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.parametrize(
    ("marker", "payload", "blocks"),
    [
        # A Stop hook's reason, queued with no payload (``_turn_stop_hook``).
        ("HOOK_CONTINUATION_RECOVERY_PREFIX", "", ["text"]),
        # A refused call's title and reason (``_turn_stop_hook``).
        ("REFUSAL_RECOVERY_PREFIX", "continuation", ["text"]),
        # A recovery that replays the person's own message is still their words.
        ("", "original", ["text", "image"]),
    ],
    ids=["hook-continuation", "refusal-recovery", "replay-of-the-persons-message"],
)
@pytest.mark.asyncio
async def test_a_queued_dashboard_recovery_attaches_only_the_persons_own_picture(
    tmp_path, marker, payload, blocks
):
    from chat_runner_coverage_helpers import _quiet_sel, _runner_state, _set_stream, _slot

    from kiro_crew.dashboard import chat_runner, state
    from kiro_crew.dashboard.chat_turn import queue_drain
    from kiro_crew.dashboard.chat_utils import SYNTHETIC_RECOVERY_KIND

    shot = _picture(tmp_path)
    text = f"look at {shot.as_posix()}"
    dashboard, client = _runner_state(tmp_path, context_builder=_context_builder(tmp_path))
    slot = _slot()
    slot._empty_response_retries = 2
    _set_stream(client, [])
    slot.queue_insert(
        0,
        f"{getattr(state, marker)}\n{text}" if marker else text,
        kind=SYNTHETIC_RECOVERY_KIND,
        payload=payload,
    )

    with (
        _quiet_sel(),
        patch.object(chat_runner, "_start_next_queued_turn", new=AsyncMock(return_value=True)),
    ):
        assert await queue_drain._start_next_queued_turn(dashboard, slot) is True
        await asyncio.wait_for(slot.task, FALLBACK_TIMEOUT_SECS)

    prompts = [call.args[0] for call in client.stream.call_args_list]
    assert len(prompts) == 1
    assert [b["type"] for b in build_prompt_blocks(prompts[0])] == blocks


@pytest.mark.usefixtures("close_skills_loaders", "close_subagent_managers")
@pytest.mark.parametrize(
    ("marker", "payload", "assembled", "restarts"),
    [
        ("HOOK_CONTINUATION_RECOVERY_PREFIX", "", True, True),
        ("REFUSAL_RECOVERY_PREFIX", "continuation", True, True),
        ("", "original", True, False),
        # With no context builder the prompt goes out as one plain string, so the
        # picture it names was attached and may be the image rejected.
        ("REFUSAL_RECOVERY_PREFIX", "continuation", False, False),
    ],
    ids=[
        "hook-continuation",
        "refusal-recovery",
        "replay-of-the-persons-message",
        "refusal-recovery-without-a-context-builder",
    ],
)
@pytest.mark.asyncio
async def test_a_recovery_naming_a_picture_restarts_when_a_kept_image_is_rejected(
    tmp_path, marker, payload, assembled, restarts
):
    """The backend rejects an image the session kept from an earlier turn. A recovery
    whose text the runner wrote went out as injected context and sent no picture, so a
    path it names does not stop the recovery that restarts the session without its
    images and replays the turn. A replay of the person's own message attached their
    picture, which may be the one rejected, so that turn ends on the error."""
    from chat_runner_coverage_helpers import _async_iter
    from chat_runner_coverage_helpers import _complete as _chat_complete
    from chat_runner_coverage_helpers import _quiet_sel, _runner_state, _slot

    from kiro_crew.acp.client import AcpError
    from kiro_crew.dashboard import chat_runner, state
    from kiro_crew.dashboard.chat_turn import queue_drain
    from kiro_crew.dashboard.chat_utils import SYNTHETIC_RECOVERY_KIND

    shot = _picture(tmp_path)
    builder = _context_builder(tmp_path) if assembled else None
    dashboard, client = _runner_state(tmp_path, context_builder=builder)
    slot = _slot()
    slot._empty_response_retries = 2
    rejected = AcpError("The model could not process an image", transient=False)
    rejected.structural_terminal = True
    rejected.image_format_unsupported = True
    sent: list[Any] = []

    async def _rejecting() -> AsyncIterator[Any]:
        raise rejected
        yield  # pragma: no cover

    def _stream(prompt: Any, *_args: Any, **_kwargs: Any) -> AsyncIterator[Any]:
        sent.append(prompt)
        return _rejecting() if len(sent) == 1 else _async_iter([_chat_complete()])

    client.stream = MagicMock(side_effect=_stream)
    text = f"look at {shot.as_posix()}"
    slot.queue_insert(
        0,
        f"{getattr(state, marker)}\n{text}" if marker else text,
        kind=SYNTHETIC_RECOVERY_KIND,
        payload=payload,
    )

    with (
        _quiet_sel(),
        patch.object(chat_runner, "_start_next_queued_turn", new=AsyncMock(return_value=True)),
        patch.object(chat_runner, "_recovery_delay", new=AsyncMock()),
    ):
        assert await queue_drain._start_next_queued_turn(dashboard, slot) is True
        await asyncio.wait_for(slot.task, FALLBACK_TIMEOUT_SECS)
        # The restart queues the replay; nothing is queued when the turn ends on the error.
        assert bool(slot._queue) is restarts
        if restarts:
            assert await queue_drain._start_next_queued_turn(dashboard, slot) is True
            await asyncio.wait_for(slot.task, FALLBACK_TIMEOUT_SECS)

    if restarts:
        dashboard.sessions.discard_conversation.assert_awaited_once()
        assert len(sent) == 2
        _sent_as_text(sent[1], shot)
    else:
        dashboard.sessions.discard_conversation.assert_not_awaited()
        assert len(sent) == 1


@pytest.mark.usefixtures("close_skills_loaders", "close_subagent_managers")
@pytest.mark.parametrize("persons_picture", [False, True], ids=["context-only", "persons-words"])
@pytest.mark.asyncio
async def test_queued_context_naming_a_picture_does_not_stop_the_kept_image_restart(
    tmp_path, persons_picture
):
    """Context queued for the turn rides in front of the person's words as injected
    text, so a picture it names was not attached, and the restart without the
    session's images still runs. Words of the person's own that name the picture
    attached it, so that turn ends on the error."""
    from chat_runner_coverage_helpers import _async_iter
    from chat_runner_coverage_helpers import _complete as _chat_complete
    from chat_runner_coverage_helpers import _quiet_sel, _runner_state, _slot

    from kiro_crew.acp.client import AcpError
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard.chat_turn import queue_drain

    shot = _picture(tmp_path)
    dashboard, client = _runner_state(tmp_path, context_builder=_context_builder(tmp_path))
    slot = _slot()
    slot._empty_response_retries = 2
    rejected = AcpError("The model could not process an image", transient=False)
    rejected.structural_terminal = True
    rejected.image_format_unsupported = True
    sent: list[Any] = []

    async def _rejecting() -> AsyncIterator[Any]:
        raise rejected
        yield  # pragma: no cover

    def _stream(prompt: Any, *_args: Any, **_kwargs: Any) -> AsyncIterator[Any]:
        sent.append(prompt)
        return _rejecting() if len(sent) == 1 else _async_iter([_chat_complete()])

    client.stream = MagicMock(side_effect=_stream)
    note = {"content": f"The sub-agent saved {shot.as_posix()}", "source": "panel"}
    assert slot.append_pending_context(note) is True
    words = f"look at {shot.as_posix()}" if persons_picture else "keep going"

    with (
        _quiet_sel(),
        patch.object(chat_runner, "_start_next_queued_turn", new=AsyncMock(return_value=True)),
        patch.object(chat_runner, "_recovery_delay", new=AsyncMock()),
    ):
        await chat_runner._run_chat(dashboard, slot, words)
        assert bool(slot._queue) is not persons_picture
        if not persons_picture:
            assert await queue_drain._start_next_queued_turn(dashboard, slot) is True
            await asyncio.wait_for(slot.task, FALLBACK_TIMEOUT_SECS)

    if persons_picture:
        dashboard.sessions.discard_conversation.assert_not_awaited()
        assert len(sent) == 1
    else:
        dashboard.sessions.discard_conversation.assert_awaited_once()
        assert len(sent) == 2


# ── Every runtime continuation or recovery prompt in src is listed ──

#: The builders of a prompt the runtime writes itself that can quote model-written
#: or hook-written text, and the in-turn senders of the timed-out continuation.
_BUILDERS = frozenset(
    {
        "build_timed_out_continuation",
        "timed_out_continuation",
        "timed_out_call_body",
        "continue_timed_out_calls",
        "build_tool_stall_recovery_prompt",
        "build_refusal_recovery_prompt",
        "build_refused_turn_resume_prompt",
        "build_refusal_steer_notice",
        "steer_refusal_notice",
        "steer_notice_into_refused_turn",
        "child_stop_continuation",
        "parse_hook_continuations",
        "todo_recovery_prompt",
        "build_infra_retry_prompt",
        "build_stale_recovery_prompt",
        "build_recovery_requeue",
        "build_interrupted_turn_preamble",
    }
)

#: module -> "enclosing def -> callee" for every call of a builder above, and
#: "enclosing def -> marker NAME" for every prompt text opened with a recovery
#: marker (``*_RECOVERY_PREFIX``, the card every recovery prompt renders as), one
#: entry per site. Each group says how its text reaches the model.
SITES = {
    # The timed-out continuation is injected by its builder, and every in-turn
    # sender passes it on unchanged (the tests per caller arm above).
    "timed_out_call.py": [
        "build_timed_out_continuation -> marker TOOL_STALL_RECOVERY_PREFIX",
        "build_timed_out_continuation -> timed_out_call_body",
    ],
    "acp/timed_out_continuation.py": [
        "continue_timed_out_calls -> timed_out_continuation",
        "timed_out_continuation -> build_timed_out_continuation",
    ],
    "llm_helpers_parts/turn_stream.py": ["stream_and_collect -> timed_out_continuation"],
    "channel.py": ["_stream_task -> continue_timed_out_calls"],
    "cli_chat.py": [
        "_send_and_print -> continue_timed_out_calls",
        # A steer: one text block on every backend, never built into an image.
        "_steer_user_reply -> steer_notice_into_refused_turn",
    ],
    "messaging/driver.py": [
        "_drive -> continue_timed_out_calls",
        "_steer_host_deny -> steer_refusal_notice",
    ],
    # The fabric's pre-output re-send: the same call with the same open_prompt.
    "messaging/driver_fabric.py": ["resend_events -> continue_timed_out_calls"],
    "slack/handler_runtime/turn.py": ["_run_turn -> continue_timed_out_calls"],
    "task_executor.py": ["execute_task -> continue_timed_out_calls"],
    # A sub-agent run sends every prompt but its assembled task as injected
    # context (``_stream_with_transient_retry``).
    "subagent_manager/run_yields.py": [
        "_yield_for_infra_retry_impl -> build_infra_retry_prompt",
        "_yield_for_stop_recovery_impl -> build_tool_stall_recovery_prompt",
        "_yield_for_stop_recovery_impl -> marker TOOL_STALL_RECOVERY_PREFIX",
    ],
    "subagent_manager/run_turn.py": [
        "_fire_stop_hooks -> child_stop_continuation",
        "_stream_with_transient_retry -> build_refused_turn_resume_prompt",
    ],
    "subagent_manager/stop_hooks.py": [
        "child_stop_continuation -> marker HOOK_CONTINUATION_RECOVERY_PREFIX",
        "child_stop_continuation -> parse_hook_continuations",
    ],
    # A steer of fixed wording and two numbers, text only: it quotes nothing.
    "subagent_manager/limit_bail.py": ["warn_near_turn_limit -> steer_notice_into_refused_turn"],
    # The dashboard queues each as a recovery entry, and the turn that runs a
    # runner-written one sends it as injected context (``_turn_build_prompt``).
    # A replay of the person's own message stays theirs.
    "dashboard/chat_turn/stop_recovery.py": [
        "_tool_stall_recovery_message -> build_tool_stall_recovery_prompt",
        "_tool_stall_recovery_message -> marker TOOL_STALL_RECOVERY_PREFIX",
        "_turn_stop_recovery -> build_recovery_requeue",
        "_turn_stop_recovery -> build_stale_recovery_prompt",
        "_turn_stop_recovery -> marker STALE_RECOVERY_PREFIX",
    ],
    "dashboard/chat_turn/turn_spec_hooks.py": [
        "_turn_stop_hook -> build_refusal_recovery_prompt",
        "_turn_stop_hook -> marker HOOK_CONTINUATION_RECOVERY_PREFIX",
        # The halt card is a transcript row only: nothing is sent.
        "_turn_stop_hook -> marker HOOK_HALTED_RECOVERY_PREFIX",
        "_turn_stop_hook -> marker REFUSAL_RECOVERY_PREFIX",
        "_turn_stop_hook -> parse_hook_continuations",
    ],
    "dashboard/chat_turn/turn_ending.py": ["_turn_ending_chain -> build_infra_retry_prompt"],
    "dashboard/chat_turn/acp_recovery.py": [
        # Fixed wording after an oversized conversation was made smaller.
        "_on_acp_context_overflow -> marker POSTTOKEN_RECOVERY_PREFIX",
        "_on_acp_retryable -> build_recovery_requeue",
        "_on_acp_session_not_found -> build_recovery_requeue",
        "_on_process_died -> build_recovery_requeue",
    ],
    "dashboard/chat_turn/recovery.py": ["_requeue_after_prompt_busy -> build_recovery_requeue"],
    "dashboard/state_parts/injected_turns.py": [
        "build_infra_retry_prompt -> marker REFUSAL_RECOVERY_PREFIX",
        "build_tool_stall_recovery_prompt -> timed_out_call_body",
    ],
    # Fixed wording, queued as recovery entries like the ones above.
    "dashboard/chat_utils_injected_rows.py": [
        "<module> -> marker BUSY_RECOVERY_PREFIX",
        "<module> -> marker COMPACTION_RECOVERY_PREFIX",
        "<module> -> marker CONN_RECOVERY_PREFIX",
        "<module> -> marker EMPTY_RESPONSE_RECOVERY_PREFIX",
        "<module> -> marker EMPTY_RESPONSE_RECOVERY_PREFIX",
        "<module> -> marker EMPTY_RESPONSE_RECOVERY_PREFIX",
        "<module> -> marker EMPTY_RESPONSE_RECOVERY_PREFIX",
        "<module> -> marker POSTTOKEN_RECOVERY_PREFIX",
        "<module> -> marker PROMISE_ONLY_RECOVERY_PREFIX",
    ],
    # A dispatched worker's automatic resume: fixed wording, a reason from a fixed
    # table and the stop's short error detail, queued as a recovery entry like the
    # ones above.
    "dashboard/worker_recovery.py": ["resume_body -> marker POSTTOKEN_RECOVERY_PREFIX"],
    # Fixed text with no quoted call or refusal: the automatic resume's own body.
    "dashboard/transient_resume.py": ["resume_body -> marker POSTTOKEN_RECOVERY_PREFIX"],
    "dashboard/chat_utils_turn_recovery.py": [
        "<module> -> marker AUTO_RESUME_RECOVERY_PREFIX",
        "<module> -> marker MANUAL_RESUME_RECOVERY_PREFIX",
        "<module> -> marker MANUAL_RESUME_RECOVERY_PREFIX",
        "<module> -> marker REFUSAL_FALLBACK_RECOVERY_PREFIX",
    ],
    # Prepended to the dashboard prompt after the context build, so the runner
    # marks them injected under its prefixes (``chat_runner._segment_user_span``).
    "dashboard/chat_turn/prompt_assembly.py": [
        "_checklist_resync -> todo_recovery_prompt",
    ],
    "dashboard/cut_turn.py": ["cut_turn_preamble -> build_interrupted_turn_preamble"],
    # Steers, text only; and the in-band refusal card, a transcript row only.
    "dashboard/chat_turn/deny_chokepoints.py": [
        "_steer_policy_notice -> build_refusal_steer_notice",
        "_steer_policy_notice -> marker REFUSAL_INBAND_RECOVERY_PREFIX",
    ],
    # A steer; the turn queued in its place is enqueued as injected text.
    "dashboard/chat_turn/approval_defer.py": [
        "_pass_on_answer -> steer_notice_into_refused_turn",
    ],
    # The turn, started or queued as injected text, and the notes, which join the next
    # prompt's own injected lines.
    "dashboard/approval_news.py": ["<module> -> marker APPROVAL_ANSWERED_RECOVERY_PREFIX"],
    # The text of both: the turn above, and a sub-agent run's next prompt.
    "dashboard/deferred_approvals.py": [
        "answer_text -> marker APPROVAL_ANSWERED_RECOVERY_PREFIX",
        "answer_text -> marker APPROVAL_ANSWERED_RECOVERY_PREFIX",
        "answer_text -> marker APPROVAL_ANSWERED_RECOVERY_PREFIX",
        "answer_text -> marker APPROVAL_ANSWERED_RECOVERY_PREFIX",
    ],
    # A steer; the run's next prompt is sent as injected context, like its others.
    "late_approvals.py": ["_tell -> steer_notice_into_refused_turn"],
    # A steer of a sub-agent completion: one text block, never built into an image;
    # the completion it stands in for is queued as injected text when it is not taken.
    "dashboard/completion_steer.py": ["steer_completion -> steer_notice_into_refused_turn"],
    "deny_notice.py": [
        "build_refused_turn_resume_prompt -> build_refusal_steer_notice",
        "steer_refusal_notice -> build_refusal_steer_notice",
        "steer_refusal_notice -> steer_notice_into_refused_turn",
    ],
    "acp/batch_guard.py": ["screen_approval -> steer_refusal_notice"],
    "llm_helpers_parts/tool_approval.py": ["_steer_host_deny -> steer_refusal_notice"],
    "slack/handler_runtime/permission_ladder.py": ["_steer_host_deny -> steer_refusal_notice"],
}


def _marker(node: ast.AST) -> str | None:
    """The ``*_RECOVERY_PREFIX`` name *node* reads, if it reads one."""
    name = getattr(node, "id", None) or getattr(node, "attr", None)
    return name if isinstance(name, str) and name.endswith("RECOVERY_PREFIX") else None


def _sites(tree: ast.Module) -> list[str]:
    """Every builder call and recovery-marker prompt in *tree*, by its innermost def."""
    found: list[str] = []

    def visit(node: ast.AST, owner: str) -> None:
        for child in ast.iter_child_nodes(node):
            inner = owner
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                inner = child.name
            elif isinstance(child, ast.Call):
                func = child.func
                callee = getattr(func, "attr", None) or getattr(func, "id", None)
                if callee in _BUILDERS:
                    found.append(f"{owner} -> {callee}")
            elif isinstance(child, ast.JoinedStr):
                for value in child.values:
                    if isinstance(value, ast.FormattedValue) and _marker(value.value):
                        found.append(f"{owner} -> marker {_marker(value.value)}")
            elif isinstance(child, ast.BinOp) and isinstance(child.op, ast.Add):
                if _marker(child.left):
                    found.append(f"{owner} -> marker {_marker(child.left)}")
            visit(child, inner)

    visit(tree, "<module>")
    return sorted(found)


def test_every_runtime_continuation_or_recovery_prompt_is_listed():
    root = source_corpus.src_root()
    found: dict[str, list[str]] = {}
    for path, _text, tree in source_corpus.parsed_candidates(
        require_any=(*sorted(_BUILDERS), "RECOVERY_PREFIX")
    ):
        rel = path.relative_to(root).as_posix()
        if "/tests/" in f"/{rel}":
            continue
        sites = _sites(tree)
        if sites:
            found[rel] = sites
    assert found == {module: sorted(sites) for module, sites in SITES.items()}, (
        "a prompt the runtime writes itself has been added, moved or removed: decide "
        "how it reaches the model. Text that quotes a call's title, a refusal or a "
        "hook's reason goes out as injected context (SegmentedPrompt), so a picture "
        "it names stays a path."
    )


def test_the_scan_reads_a_builder_call_and_a_marker_prompt():
    tree = ast.parse(
        "def resume(event):\n"
        "    nudge = f'{TOOL_STALL_RECOVERY_PREFIX}\\n{body}'\n"
        "    return state.build_refusal_recovery_prompt(event) + nudge\n"
        "X = HOOK_CONTINUATION_RECOVERY_PREFIX + '\\n' + reason\n"
    )

    assert _sites(tree) == [
        "<module> -> marker HOOK_CONTINUATION_RECOVERY_PREFIX",
        "resume -> build_refusal_recovery_prompt",
        "resume -> marker TOOL_STALL_RECOVERY_PREFIX",
    ]
