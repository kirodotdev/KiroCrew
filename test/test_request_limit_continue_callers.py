"""A turn that Kiro's per-user limit refuses after output goes on, whoever started it.

Each test drives one caller's real code and the real ``stream_and_collect`` over a scripted
session that is refused after a tool call, and reads what the caller hands on. The backoff
is 0, and no clock is read.

Mutation: drop ``request_limit_continue`` at one call site and that caller's tests go red.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import test_app_agent_turn_sdk as app_turns
import test_chat_threads as threads
from chat_test_helpers import _make_state
from side_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _capture_broadcasts,
    _published_readonly_spec_fixture,
)
from slack_gateway_coverage_helpers import _loop, _slack_nudge_orchestrator
from test_app_agent_turn_sdk import (  # noqa: F401 -- fixtures register by import
    _every_agent_is_the_apps_own,
    _every_key_is_a_new_conversation,
    _host_default,
    admitted,
)
from test_gateway_subagent_wiring import _RecordingAsyncio
from test_workflow_step_request_limit import _END, _refused, _Session, _text, _tools
from test_workflows_service import GOOD_SCRIPT

from kiro_crew import llm_helpers
from kiro_crew.acp.client import AcpError
from kiro_crew.acp.types import STOP_REASON_TOOL_STALL
from kiro_crew.agent_sdk.drivers.acp_vocab import EVENT_COMPLETE, EVENT_TOOL_RESULT
from kiro_crew.dashboard import chat_threads
from kiro_crew.dashboard.handlers.side import _run_side_turn
from kiro_crew.dashboard.side_state import SideState
from kiro_crew.llm_helpers import TRANSIENT_RETRIES, stream_and_collect
from kiro_crew.messaging import privacy_mode
from kiro_crew.messaging.alternation_echo import OPENER
from kiro_crew.providers import LLMEvent
from kiro_crew.slack import gateway as gw
from kiro_crew.subagent import _TRANSIENT_CONTINUE_MSG
from kiro_crew.workflows.service import WorkflowService

#: A comment, so the author's reply is a script; no heading, so Slack shows it as it is.
_BEFORE = "#Let me look."
_REPLY = f"{_BEFORE}\n\n{GOOD_SCRIPT}".strip()


class _Scripted(_Session):
    """The scripted session, asked through each caller's own ``stream`` keywords."""

    async def stream(self, message: Any, *, prompt_gate: Any = None, **_kw: Any):
        if prompt_gate is not None:
            prompt_gate()
        async for event in super().stream(str(message)):
            yield event


@dataclass
class _Ran:
    """What one caller handed on: its reply, and the text it streamed on the way."""

    reply: str
    live: str | None = None


@dataclass
class _Env:
    tmp_path: Any
    monkeypatch: pytest.MonkeyPatch
    #: Posts of a nudge wake, kept for the tests that expect none.
    posted: list[str] = field(default_factory=list)


async def _app_turn(session: _Scripted, env: _Env) -> _Ran:
    manager = app_turns._Manager(session)  # type: ignore[arg-type]
    return _Ran(await app_turns._sdk(manager).run(f"{app_turns.APP}-l-1", "count the files"))


async def _nudge(session: _Scripted, env: _Env) -> _Ran:
    orch = _slack_nudge_orchestrator()
    orch.sessions.get_or_create = AsyncMock(return_value=(session, True, False))
    fired = await orch._fire_slack_nudge(_loop())
    env.posted = [call.args[1] for call in orch.slack.post_message.await_args_list]
    if not fired:
        raise AcpError("the wake failed")
    return _Ran("".join(env.posted))


async def _report(session: _Scripted, env: _Env) -> _Ran:
    orch = SimpleNamespace(sessions=MagicMock())
    return _Ran(
        await gw.GatewayOrchestrator._inject_with_retry(
            orch,  # type: ignore[arg-type]
            SimpleNamespace(id="sa-1"),
            session,
            "the report",
            "C1:ts.1",
            "slack",
        )
    )


def _shown(events: list[tuple[str, Any]], kind: str) -> _Ran:
    """The final frame's text, and the text of the frames streamed before it."""
    frames = [data for name, data in events if name == kind]
    final = next(frame for frame in frames if frame.get("final"))
    if final.get("is_error"):
        raise AcpError(final["content"])
    return _Ran(
        final["content"], "".join(f.get("content") or "" for f in frames if not f.get("final"))
    )


async def _side_chat(session: _Scripted, env: _Env) -> _Ran:
    state = _make_state(env.tmp_path)
    events = _capture_broadcasts(state)
    slot = state.get_or_create_slot("parent")
    slot.agent = "kirocrew"
    slot._side = SideState(open=True, created_at="2026-01-01T00:00:00Z")
    slot._side.append_user("count the files", run_id="run-1")
    slot._side.last_run_id = "run-1"
    slot._side.is_complete = False
    state.sessions.get_or_create = AsyncMock(return_value=(session, True, False))
    state.sessions.release = MagicMock()
    state.sessions.destroy = AsyncMock()
    await _run_side_turn(state, slot, "run-1", "count the files", is_first_turn=True)
    return _shown(events, "chat.side_result")


async def _thread(session: _Scripted, env: _Env) -> _Ran:
    state = _make_state(env.tmp_path)
    events = threads._capture_broadcasts(state)
    threads._prime_threads_flag(True)
    slot, mid = threads._member_slot(state)
    threads._arm_turn(state, env.monkeypatch, answer="")
    env.monkeypatch.setattr(chat_threads, "stream_and_collect", stream_and_collect)
    state.sessions.get_or_create = AsyncMock(return_value=(session, True, False))
    state.sessions.destroy = AsyncMock()
    assert threads._seed_reply(state, slot, mid, "user", "count the files") == "ok"
    await chat_threads._run_thread_turn(
        state,
        slot,
        mid,
        "run-1",
        "count the files",
        threads._parent(),
        [],
        f"{slot.key}:{mid}",
        threads._identity(state, slot),
    )
    return _shown(events, "chat.thread_reply")


async def _author(session: _Scripted, env: _Env) -> _Ran:
    sessions = MagicMock()
    sessions.get_or_create = AsyncMock(return_value=(session, True, False))
    sessions.destroy = AsyncMock()
    out = await WorkflowService(sessions=sessions).author("count the files")
    return _Ran(out["source"])


_Caller = Callable[[_Scripted, _Env], Awaitable[_Ran]]
_CALLERS: dict[str, _Caller] = {
    "app": _app_turn,
    "nudge": _nudge,
    "report": _report,
    "side-chat": _side_chat,
    "thread": _thread,
    "author": _author,
}


@pytest.fixture
def env(tmp_path, monkeypatch, admitted):  # noqa: F811 -- the fixture
    """The gate paces Kiro's limit, no wait is real, and nothing leaves the test."""
    monkeypatch.setattr(
        "kiro_crew.agent_sdk.request_limit.paces",
        lambda exc: getattr(exc, "user_rate_limit", False),
    )
    for name in ("throttle_retry_delay", "transient_retry_delay"):
        monkeypatch.setattr(llm_helpers, name, lambda *_a: 0.0)
    monkeypatch.setattr(gw, "asyncio", _RecordingAsyncio([]))
    monkeypatch.setattr(gw, "is_thread_temporary", lambda _key: False)
    monkeypatch.setattr(gw, "is_thread_incognito", lambda _key: False)
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.usage.persist_token_record_async", AsyncMock()
    )
    turn_stream = "kiro_crew.llm_helpers_parts.turn_stream"
    with (
        patch("kiro_crew.llm_helpers._sel", return_value=MagicMock()),
        patch(f"{turn_stream}.fire_tool_hooks", AsyncMock()),
        patch(f"{turn_stream}.get_global_hook_store", MagicMock()),
    ):
        yield _Env(tmp_path, monkeypatch)


@pytest.fixture(params=list(_CALLERS.values()), ids=list(_CALLERS))
def caller(request) -> _Caller:
    return request.param


@pytest.mark.asyncio
async def test_a_turn_refused_after_a_tool_call_goes_on(caller: _Caller, env: _Env) -> None:
    session = _Scripted([_text(_BEFORE), *_tools(1), _refused()], [_text(GOOD_SCRIPT), _END])

    ran = await caller(session, env)

    # The work is asked for once: the second prompt only says to go on.
    assert session.prompts[1:] == [_TRANSIENT_CONTINUE_MSG]
    # What was said before the tool call is a paragraph of its own, live and at the end.
    assert ran.reply.strip() == _REPLY
    assert ran.live is None or ran.live.strip() == _REPLY


@pytest.mark.asyncio
async def test_a_turn_whose_continues_bring_nothing_ends(caller: _Caller, env: _Env) -> None:
    """Bounded: the refusals in a row are spent, and the error ends the turn as before."""
    session = _Scripted(
        [_text(_BEFORE), *_tools(1), _refused()], *[[_refused()] for _ in range(99)]
    )

    with pytest.raises(AcpError):
        await caller(session, env)
    first = session.prompts[0]
    continues = [_TRANSIENT_CONTINUE_MSG] * (1 + TRANSIENT_RETRIES)
    assert session.prompts[: 2 + TRANSIENT_RETRIES] == [first, *continues]


@pytest.mark.asyncio
async def test_a_nudge_wake_is_not_continued_in_a_thread_turned_private(env: _Env) -> None:
    """The continue is a prompt of the wake, so the thread's privacy is asked before it."""
    private: list[bool] = []
    env.monkeypatch.setattr(privacy_mode, "is_restricted", lambda _key: bool(private))
    env.monkeypatch.setattr(
        llm_helpers, "transient_retry_delay", lambda *_a: private.append(True) or 0.0
    )
    session = _Scripted([_text(_BEFORE), *_tools(1), _refused()], [_text("no"), _END])

    with pytest.raises(AcpError, match="the wake failed"):
        await _nudge(session, env)
    assert private and len(session.prompts) == 1
    assert env.posted == []


async def _collect(*scripts: list[Any], **kwargs: Any) -> tuple[str, str]:
    """The reply of a turn over *scripts*, and what it streamed."""
    live: list[str] = []
    reply = await stream_and_collect(
        _Scripted(*scripts),  # type: ignore[arg-type]
        "count the files",
        on_chunk=live.append,
        request_limit_continue=_TRANSIENT_CONTINUE_MSG,
        **kwargs,
    )
    return reply, "".join(live)


#: A prompt that is cut after a tool call.
_LOOK = [_text("Let me look."), *_tools(1), _refused()]
_THREE = [_text("Three."), _END]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("scripts", "reply"),
    [
        # Cut inside a sentence: it goes on where it stopped.
        ([[_text("There are "), _refused()], [_text("three."), _END]], "There are three."),
        # After a tool call, with a continue that only ran a tool and one that brought
        # nothing, and then inside the next sentence.
        (
            [
                _LOOK,
                [*_tools(1), _refused()],
                [_refused()],
                [_text("There are "), _refused()],
                [_text("three."), _END],
            ],
            "Let me look.\n\nThere are three.",
        ),
        # A line that already ended, and a turn with no text before its tool call.
        ([[_text("Let me look.\n"), *_tools(1), _refused()], _THREE], "Let me look.\nThree."),
        ([[*_tools(1), _refused()], _THREE], "Three."),
        # An empty first chunk opens no paragraph, and the break comes once.
        (
            [_LOOK, [_text(""), _text("Three "), _text("files."), _END]],
            "Let me look.\n\nThree files.",
        ),
        # The backend's placeholder is dropped, and a start that only looked like it is not.
        (
            [_LOOK, [_text(f"{OPENER} for the preceding turn.)Three."), _END]],
            "Let me look.\n\nThree.",
        ),
        ([_LOOK, [_text("("), _END]], "Let me look.\n\n("),
    ],
    ids="mid-text tool-then-mid-text line-ended no-text empty-chunk placeholder held".split(),
)
async def test_the_text_of_a_continued_turn_reads_as_one_reply(env, scripts, reply) -> None:
    # Live and returned text are the same, so a stop midway keeps what the final would show.
    assert await _collect(*scripts) == (reply, reply)


@pytest.mark.asyncio
async def test_a_call_that_times_out_after_a_continue_opens_one_paragraph(env) -> None:
    stall = LLMEvent(
        kind=EVENT_COMPLETE,
        stop_reason=STOP_REASON_TOOL_STALL,
        title="Editing notes.md",
        text="silence_timer=builtin: no frame for this call in 301s (bound 300s)",
    )
    reply, _live = await _collect(_LOOK, [_text("Editing."), *_tools(1), stall], _THREE)
    assert reply == "Let me look.\n\nEditing.\n\nThree."


@pytest.mark.asyncio
async def test_a_reply_restarted_in_a_continued_turn_opens_on_its_own_text(env) -> None:
    """A nudge wake's job notice drops what was said before it, the refused prompt's too."""
    notice = LLMEvent(kind=EVENT_TOOL_RESULT, tool_call_id="t0", text="the job ended")
    reply, _live = await _collect(
        _LOOK, [*_tools(1), notice, *_THREE], restart_reply=lambda event: event is notice
    )
    assert reply == "Three."
