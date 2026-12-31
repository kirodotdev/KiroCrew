"""A background job's notice read after a quiet end is new input for the turn.

KAS holds the end of a job that finishes while a turn runs and gives it to that turn's
next model call. A model that called ``nothing_to_do`` for the first job then reads the
next one in the same turn, and what it writes is the result the person waits for: it is
shown, not dropped as late text of the quiet end.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from test_kas_display_mapping import _handle, _update
from test_nothing_to_do_directive import (
    _core_call,
    _drive_turn,
    _RecordingRenderer,
    _result,
    _ScriptedProvider,
    _stub_state,
)
from test_slack_nudge_wake_directives import _armed, _OneToolProvider, _orchestrator

from kiro_crew import session_directive
from kiro_crew.acp.engine_fallback import ModelFallbackNotice
from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_MODEL_FALLBACK,
    EVENT_STEER_CONSUMED,
    EVENT_TEXT_CHUNK,
    AcpEvent,
)
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
from kiro_crew.messaging import TurnDriver
from kiro_crew.providers.acp_turns import _to_llm_event
from kiro_crew.slack import gateway as gw

pytestmark = pytest.mark.xdist_group("nothing_to_do_directive")

_NOTICE = "[notification/success] [JOB NOTIFICATION]\n\nA background job has ended."
_REPORT = "All 3 jobs ended: A, B, C."
_FILLER = "(No assistant response was recorded.)"


def _notice() -> AcpEvent:
    return AcpEvent(kind=EVENT_STEER_CONSUMED, text=_NOTICE, job_notice=True)


def _text(text: str) -> AcpEvent:
    return AcpEvent(kind=EVENT_TEXT_CHUNK, text=text)


def _quiet(tcid: str = "tc-quiet") -> list[AcpEvent]:
    marker = session_directive.encode("nothing_to_do", {}, "Quiet end requested.")
    return [_core_call("nothing_to_do", tcid), _result(marker, tcid)]


_END = AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")


async def _run(tmp_path, monkeypatch, events, *, steer: str = ""):
    """Drive a wake turn; ``None`` in *events* is where a person's *steer* is sent."""
    state = _stub_state(tmp_path)
    slot = state.get_or_create_slot("jobs")
    slot._titled = True

    def _stream():
        for event in events:
            if event is None:
                slot._pending_steers.append(steer)
                continue
            yield event

    queued = await _drive_turn(state, slot, _stream(), monkeypatch)
    replies = [m["content"] for m in slot.messages if m.get("role") == "assistant"]
    return replies, queued


@pytest.mark.parametrize(
    ("kind", "message_id", "expected"),
    [
        ("steering_injected", "notify-job-toolu_01", True),
        ("steering_injected", "notify-job-toolu_01-check-in-2", True),
        ("steering_injected", "notify-crew-stop-ab12", True),
        ("steering_injected", "steer-2", False),
        ("steering_injected", None, False),
        ("steering_queued", "notify-job-toolu_01", False),
    ],
)
def test_a_turn_is_told_of_a_job_notice_it_read(kind, message_id, expected):
    kiro = {"kind": kind, "messageId": message_id, "content": _NOTICE}
    frame = {"sessionUpdate": "session_info_update", "_meta": {"kiro": kiro}}
    (read,) = _update(_handle(ACP_BACKEND_KAS), frame)
    event = _to_llm_event(read)  # what the turn's runner is given
    assert event.job_notice is expected


@pytest.mark.asyncio
async def test_a_report_after_a_job_notice_is_shown(tmp_path, monkeypatch, caplog):
    events = [*_quiet(), _text(_FILLER), _notice(), _notice(), _text(_REPORT), _END]
    with caplog.at_level("WARNING", logger="kiro_crew.dashboard.chat_runner"):
        replies, queued = await _run(tmp_path, monkeypatch, events)
    assert replies == [_REPORT]
    assert queued == []
    assert not [r for r in caplog.records if "Turn-end contract violation" in r.getMessage()]


@pytest.mark.asyncio
async def test_a_later_quiet_end_drops_late_text_again(tmp_path, monkeypatch):
    events = [*_quiet("q1"), _notice(), *_quiet("q2"), _text(_FILLER), _END]
    assert await _run(tmp_path, monkeypatch, events) == ([], [])


@pytest.mark.asyncio
async def test_the_quiet_end_stands_when_nothing_follows_the_notice(tmp_path, monkeypatch):
    # The model read the notice and wrote only the quiet-end token, which never gets here.
    assert await _run(tmp_path, monkeypatch, [*_quiet(), _notice(), _END]) == ([], [])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "late", [[_FILLER], [_FILLER[:9], _FILLER[9:]], [_FILLER, _FILLER], ["  "]]
)
async def test_only_a_placeholder_after_the_notice_is_no_reply(tmp_path, monkeypatch, late):
    events = [*_quiet(), _notice(), *map(_text, late), _END]
    assert await _run(tmp_path, monkeypatch, events) == ([], [])


@pytest.mark.asyncio
async def test_a_report_keeps_its_leading_spaces(tmp_path, monkeypatch):
    events = [*_quiet(), _notice(), _text("    "), _text("result = 47"), _END]
    assert (await _run(tmp_path, monkeypatch, events))[0] == ["    result = 47"]


@pytest.mark.asyncio
async def test_a_report_that_only_opens_like_the_placeholder_is_shown(tmp_path, monkeypatch):
    events = [*_quiet(), _notice(), _text("("), _END]
    assert await _run(tmp_path, monkeypatch, events) == (["("], [])


@pytest.mark.asyncio
async def test_a_second_notice_keeps_the_reply_to_the_first(tmp_path, monkeypatch):
    events = [*_quiet(), _notice(), _text("("), _notice(), _text(_REPORT), _END]
    assert await _run(tmp_path, monkeypatch, events) == (["(", _REPORT], [])


@pytest.mark.asyncio
async def test_a_person_s_steer_keeps_the_reply_to_the_notice(tmp_path, monkeypatch):
    steer = "are you there?"
    echo = AcpEvent(kind=EVENT_STEER_CONSUMED, text=steer)
    events = [*_quiet(), _notice(), _text("("), None, echo, _text("Yes."), _END]
    replies, _queued = await _run(tmp_path, monkeypatch, events, steer=steer)
    assert replies == ["(", "Yes."]


@pytest.mark.asyncio
async def test_work_on_the_notice_with_no_reply_is_recovered(tmp_path, monkeypatch):
    events = [*_quiet(), _notice(), _core_call("read", "r1"), _result("body", "r1"), _END]
    replies, queued = await _run(tmp_path, monkeypatch, events)
    assert replies == []
    assert queued, "the turn worked on the notice and ended with no reply"


@pytest.mark.asyncio
async def test_text_held_for_a_steer_stays_before_the_report(tmp_path, monkeypatch):
    steer = "are you there?"
    echo = AcpEvent(kind=EVENT_STEER_CONSUMED, text=steer)
    events = [
        *_quiet(),
        None,
        _text("Held."),
        _notice(),
        _text(_REPORT),
        echo,
        _text("Yes."),
        _END,
    ]
    replies, _queued = await _run(tmp_path, monkeypatch, events, steer=steer)
    assert replies == ["Held.", _REPORT, "Yes."]


def test_a_channel_turn_sends_the_report_after_a_job_notice():
    async def _consumer(kind, args):
        return True

    renderer = _RecordingRenderer()
    events = [*_quiet(), _notice(), _text(_REPORT), _END]
    driver = TurnDriver(_ScriptedProvider(events), renderer, directive_consumer=_consumer)
    assert asyncio.run(driver.run("patrol")) == _REPORT
    assert "".join(renderer.text) == _REPORT


_REFUSED = AcpEvent(
    kind=EVENT_MODEL_FALLBACK,
    model_fallback=ModelFallbackNotice("a", "b", cause="refused"),
)
_WORK = [_core_call("read", "r1"), _result("body", "r1")]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("after", "posted"),
    [
        ([_text(_REPORT)], [_REPORT]),
        ([_text(_FILLER), _text(_REPORT)], [_REPORT]),
        ([_text("(")], ["("]),
        ([_text("Refused."), _REFUSED, _text(_REPORT)], [_REPORT]),
        ([_text(_REPORT), *_quiet("q2"), _text(" ")], []),
        ([*_WORK, _text(_REPORT)], [_REPORT]),
        (_WORK, []),
        ([_text(_FILLER)], []),
        ([_text(" ")], []),
        ([], []),
    ],
)
async def test_a_slack_wake_posts_only_the_report_after_a_job_notice(
    tmp_path, monkeypatch, after, posted
):
    class _JobEndsProvider(_OneToolProvider):
        async def stream(self, message, **kwargs):
            async for event in super().stream(message, **kwargs):
                if event.kind == EVENT_COMPLETE:
                    for late in (_text("Still waiting."), _notice(), *after):
                        yield late
                yield event

    service, loop = await _armed(tmp_path, monkeypatch)
    orch = _orchestrator(_JobEndsProvider("nothing_to_do", {}))
    orch.autonudge_svc = service
    orch.conv_log = MagicMock()
    monkeypatch.setattr(gw, "save_conversation_turn_off_loop", AsyncMock())
    monkeypatch.setattr(gw, "is_thread_temporary", lambda _key: False)
    monkeypatch.setattr(gw, "is_thread_incognito", lambda _key: False)

    assert await orch._fire_slack_nudge(loop) is True

    assert [call.args[1] for call in orch.slack.post_message.await_args_list] == posted
