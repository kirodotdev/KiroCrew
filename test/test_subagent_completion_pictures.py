"""A sub-agent completion delivered into its parent never attaches a picture its text names.

A completion is the runtime's envelope around a sub-agent's result, so its text is
not the person's words. The prompt builder upgrades a readable picture path into an
image block only inside the person's own text (:mod:`kiro_crew.prompt_segments`), so
the completion's turn goes out as injected context and a picture the result names
stays a path in the text: started at once on an idle tab, queued behind a busy one,
and queued again by a turn that never consumed it, after the backend rejects an
image the session kept or after a sign-in. A parent with no tab (a channel, a
session or a cron run) is sent it as injected context too: the first prompt, the
same prompt again after a backend error, the note to continue after a timeout, and
the full report a reload onto a new session is sent. The person's own words in a
chat still attach their picture.

The tab tests drive the real route (``GatewayOrchestrator._route_completion``) into
the real queue drain and ``_run_chat``, with a client faked at ``stream`` and a real
``ContextBuilder``. The no-tab tests drive the same route into the real
``_inject_with_retry`` and ``stream_and_collect``, with the parent's session faked at
``stream``. Each runs the real prompt builder over the text the turn sent.
"""

from __future__ import annotations

import asyncio
import pathlib
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from chat_runner_coverage_helpers import _async_iter
from chat_runner_coverage_helpers import _complete as _chat_complete
from chat_runner_coverage_helpers import _quiet_sel
from chat_test_helpers import _make_ready_kiro_prerequisite
from test_gateway_prompt_pictures import (
    _blocks,
    _chat,
    _context_builder,
    _drain,
    _picture,
    _sent,
    _sent_as_text,
    _stream_turns,
)
from test_subagent_injection_channel_timeout_resend import _SIGNALLED_TIMEOUT_S, _AttemptDeadline

from kiro_crew import prompt_segments
from kiro_crew.acp.client import AcpAuthRequired, AcpError
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard.chat_utils import SUBAGENT_COMPLETION_KIND
from kiro_crew.slack import gateway
from kiro_crew.slack.gateway import GatewayOrchestrator
from kiro_crew.subagent import SubagentInfo
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

#: The queue entry's meta key, spelled out: a requeue carries it on.
_MARK = "textInjected"


def _tab(tmp_path: pathlib.Path) -> tuple[Any, Any, Any]:
    """An idle chat registered under its key, as the parent's open tab is."""
    state, client, slot = _chat(tmp_path)
    state._slots[slot.key] = slot
    return state, client, slot


def _finished_run(result: str, parent: str = "dashboard:chat-0") -> SubagentInfo:
    info = SubagentInfo(id="a1", task="crop the diff", parent_session_key=parent)
    info.done = True
    info.result = result
    info.elapsed = 12.0
    info.credits = 0.25
    info.tool_count = 1
    return info


async def _deliver(state: Any, slot: Any, info: SubagentInfo) -> None:
    """The completion's delivery into the parent's tab, through the real route."""
    orch = GatewayOrchestrator.__new__(GatewayOrchestrator)
    orch.dashboard_state = state
    orch.subagent_mgr = None
    orch.sessions = None
    report = gateway._compose_subagent_completion(info, _flush_only=False)
    await orch._route_completion(
        info,
        announce=report.announce,
        body=report.body,
        title=report.title,
        sub_meta=report.sub_meta,
        carried=(info.id,),
        flush_only=False,
        parent_key=info.parent_session_key,
        slot_name=slot.key,
        slot=slot,
        event_slot=slot.key,
    )


def _requeued_completion(slot: Any) -> dict:
    """The one entry the failed turn queued again, as the completion it is."""
    assert [entry.get("kind") for entry in slot._queue] == [SUBAGENT_COMPLETION_KIND]
    return slot._queue[0]


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.parametrize("busy", [False, True], ids=["started", "queued"])
@pytest.mark.asyncio
async def test_a_completion_names_its_picture_as_a_path(tmp_path, busy):
    shot = _picture(tmp_path)
    state, client, slot = _tab(tmp_path)
    slot._turn_admission_reserved = busy

    with (
        _quiet_sel(),
        patch.object(chat_runner, "_start_next_queued_turn", new=AsyncMock(return_value=True)),
    ):
        await _deliver(state, slot, _finished_run(f"Cropped to {shot.as_posix()} now."))
        if busy:
            assert slot.task is None and len(slot._queue) == 1
            slot._turn_admission_reserved = False
            await _drain(state, slot)
        else:
            assert slot.task is not None
            await asyncio.wait_for(slot.task, FALLBACK_TIMEOUT_SECS)

    [prompt] = _sent(client)
    _sent_as_text(prompt, shot)


@pytest.mark.usefixtures("close_skills_loaders", "close_subagent_managers")
@pytest.mark.asyncio
async def test_a_completion_requeued_after_a_rejected_kept_image_names_its_picture_as_a_path(
    tmp_path,
):
    """The backend rejects an image the session kept from an earlier turn before the
    completion is consumed. The completion sent no picture of its own, so the session
    restarts without its images and the completion is queued again as a completion,
    carrying the mark, so its replay goes out as injected context too."""
    shot = _picture(tmp_path)
    state, client, slot = _tab(tmp_path)
    rejected = AcpError("The model could not process an image", transient=False)
    rejected.structural_terminal = True
    rejected.image_format_unsupported = True
    _stream_turns(client, rejected, [_chat_complete()])

    with (
        _quiet_sel(),
        patch.object(chat_runner, "_start_next_queued_turn", new=AsyncMock(return_value=True)),
        patch.object(chat_runner, "_recovery_delay", new=AsyncMock()),
    ):
        await _deliver(state, slot, _finished_run(f"Cropped to {shot.as_posix()} now."))
        await asyncio.wait_for(slot.task, FALLBACK_TIMEOUT_SECS)
        _sent_as_text(_sent(client)[0], shot)
        state.sessions.discard_conversation.assert_awaited_once()
        assert (_requeued_completion(slot).get("meta") or {}).get(_MARK) is True
        await _drain(state, slot)

    prompts = _sent(client)
    assert len(prompts) == 2
    _sent_as_text(prompts[1], shot)


@pytest.mark.usefixtures("close_skills_loaders", "close_subagent_managers")
@pytest.mark.asyncio
async def test_a_completion_requeued_for_a_sign_in_names_its_picture_as_a_path(tmp_path):
    """The completion's turn finds the CLI signed out, so the completion goes back to
    the head of the queue for after the sign-in, carrying the mark."""
    shot = _picture(tmp_path)
    state, client, slot = _tab(tmp_path)
    _stream_turns(client, AcpAuthRequired("Kiro CLI is signed out"), [_chat_complete()])

    with (
        _quiet_sel(),
        patch.object(chat_runner, "_start_next_queued_turn", new=AsyncMock(return_value=True)),
    ):
        await _deliver(state, slot, _finished_run(f"Cropped to {shot.as_posix()} now."))
        await asyncio.wait_for(slot.task, FALLBACK_TIMEOUT_SECS)
        _sent_as_text(_sent(client)[0], shot)
        assert (_requeued_completion(slot).get("meta") or {}).get(_MARK) is True
        # The person signs in again.
        state.kiro_prerequisite_service = _make_ready_kiro_prerequisite()
        slot._last_turn_auth_required = False
        await _drain(state, slot)

    prompts = _sent(client)
    assert len(prompts) == 2
    _sent_as_text(prompts[1], shot)


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.asyncio
async def test_the_persons_own_picture_in_that_chat_still_attaches(tmp_path):
    """The control: the person's message queued behind the completion is theirs, so
    the picture it names attaches, and a fix that dropped every picture fails here."""
    shot = _picture(tmp_path)
    state, client, slot = _tab(tmp_path)
    slot._turn_admission_reserved = True

    with (
        _quiet_sel(),
        patch.object(chat_runner, "_start_next_queued_turn", new=AsyncMock(return_value=True)),
    ):
        await _deliver(state, slot, _finished_run("The diff is cropped."))
        slot.queue_append(f"look at {shot.as_posix()}", directive_user_origin=True)
        slot._turn_admission_reserved = False
        await _drain(state, slot)
        await _drain(state, slot)

    prompts = _sent(client)
    assert len(prompts) == 2
    assert _blocks(prompts[1]) == ["text", "image"]


class _ParentSession:
    """The live session of a parent no tab shows, faked at its stream call.

    Each prompt plays the next of *turns* (a list of events, an exception the stream
    raises, or a function that gives the stream), the last one again after that.
    """

    def __init__(self, *turns: Any, session_id: str = "acp-parent") -> None:
        self.session_id = session_id
        # Read by the channel route to tell whether a timed-out prompt went out.
        self.prompts_written = 0
        self.sent: list[str] = []
        self._turns = turns or ([_chat_complete()],)

    def stream(self, message: str, **_kwargs: Any) -> Any:
        self.sent.append(message)
        turn = self._turns[min(len(self.sent), len(self._turns)) - 1]
        if isinstance(turn, BaseException):
            return _raising(turn)
        return turn() if callable(turn) else _async_iter(turn)


async def _raising(exc: BaseException) -> Any:
    raise exc
    yield  # pragma: no cover


def _gateway_without_tab(
    tmp_path: pathlib.Path, *parents: _ParentSession, built: bool = True
) -> Any:
    """A gateway whose parent no tab shows; each claim of its session is the next of
    *parents*. ``built=False`` is a gateway with no context builder."""
    orch = GatewayOrchestrator.__new__(GatewayOrchestrator)
    sessions = MagicMock()
    sessions.get_thread = MagicMock(return_value=None)
    sessions.has_session = MagicMock(return_value=True)
    sessions.get_or_create = AsyncMock(side_effect=[(parent, False, True) for parent in parents])
    sessions.reset = AsyncMock()
    sessions.cancel_current = AsyncMock()
    sessions.release = MagicMock()
    orch.sessions = sessions
    orch.ctx_builder = _context_builder(tmp_path) if built else None
    orch.conv_log = None
    orch.dashboard_state = None
    orch.slack = None
    orch._owner_id = ""
    orch.subagent_mgr = None
    orch._cron_injecting = {}
    orch.cron_svc = None
    orch._channel_reply_link = MagicMock(return_value=None)
    orch._deliver_channel_reply = AsyncMock()
    orch._deliver_cron_response = AsyncMock()
    orch._cron_job_is_silent = MagicMock(return_value=False)
    return orch


async def _deliver_without_tab(orch: Any, info: SubagentInfo) -> str:
    """The completion's delivery to a parent no tab shows, through the real route."""
    report = gateway._compose_subagent_completion(info, _flush_only=False)
    return await asyncio.wait_for(
        orch._route_completion(
            info,
            announce=report.announce,
            body=report.body,
            title=report.title,
            sub_meta=report.sub_meta,
            carried=(info.id,),
            flush_only=False,
            parent_key=info.parent_session_key,
            slot_name="",
            slot=None,
            event_slot="",
        ),
        FALLBACK_TIMEOUT_SECS,
    )


def _sent_as_context(prompt: str) -> None:
    """No part of *prompt* went out as the person's words."""
    sources = {segment.source for segment in prompt_segments.segments_of(prompt)}
    assert sources == {prompt_segments.SOURCE_INJECTED}


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.parametrize("built", [True, False], ids=["built", "no-context-builder"])
@pytest.mark.parametrize(
    ("parent", "route"),
    [("telegram:chat-1", "channel"), ("taskrunner:t1", "channel"), ("cron:job-1", "cron")],
    ids=["channel", "session", "cron"],
)
@pytest.mark.asyncio
async def test_a_completion_to_a_parent_with_no_tab_names_its_picture_as_a_path(
    tmp_path, parent, route, built
):
    shot = _picture(tmp_path)
    session = _ParentSession()
    orch = _gateway_without_tab(tmp_path, session, built=built)

    taken = await _deliver_without_tab(
        orch, _finished_run(f"Cropped to {shot.as_posix()} now.", parent=parent)
    )

    assert taken == route
    [prompt] = session.sent
    _sent_as_text(prompt, shot)


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.asyncio
async def test_a_completion_sent_again_after_a_backend_error_names_its_picture_as_a_path(
    tmp_path,
):
    """The backend fails the first prompt with an error that keeps the session, so the
    same completion is sent to it again, as injected context too."""
    shot = _picture(tmp_path)
    session = _ParentSession(AcpError("backend hiccup"), [_chat_complete()])
    orch = _gateway_without_tab(tmp_path, session)

    await _deliver_without_tab(
        orch, _finished_run(f"Cropped to {shot.as_posix()} now.", parent="cron:job-1")
    )

    assert len(session.sent) == 2
    for prompt in session.sent:
        _sent_as_text(prompt, shot)


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.asyncio
async def test_a_completion_sent_after_a_timeout_and_a_lost_session_names_its_picture_as_a_path(
    tmp_path,
):
    """The first attempt writes the completion and times out, so the retry on the same
    session is sent the runtime's note to continue from it. That session is gone, and
    the one the reload starts never saw the completion, so it is sent the full report.
    All three prompts go out as injected context."""
    shot = _picture(tmp_path)
    deadline = _AttemptDeadline()
    never = asyncio.Event()

    async def _written_then_timed_out() -> Any:
        first.prompts_written += 1
        deadline.expire()
        await never.wait()
        yield  # pragma: no cover

    first = _ParentSession(_written_then_timed_out, session_id="acp-a")
    resumed = _ParentSession(AcpError("Session not found"), session_id="acp-a")
    reloaded = _ParentSession(session_id="acp-b")
    orch = _gateway_without_tab(tmp_path, first, resumed, reloaded)

    with (
        patch("kiro_crew.slack.gateway._MAX_INJECT_ATTEMPTS", 2),
        patch("kiro_crew.slack.gateway.INJECTION_TIMEOUT", _SIGNALLED_TIMEOUT_S),
        patch.object(asyncio, "wait_for", deadline.wait_for),
    ):
        await _deliver_without_tab(
            orch, _finished_run(f"Cropped to {shot.as_posix()} now.", parent="telegram:chat-1")
        )

    [completion], [note], [report] = first.sent, resumed.sent, reloaded.sent
    assert "Continue from it" in note
    for prompt in (completion, note, report):
        _sent_as_context(prompt)
    _sent_as_text(completion, shot)
    _sent_as_text(report, shot)
