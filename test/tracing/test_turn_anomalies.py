"""The anomaly-only turn timing log: what writes a line, and what bounds the lines."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.acp.types import (
    EVENT_AGENT_SWITCHED,
    EVENT_CLEAR_STATUS,
    EVENT_COMPACTION_STATUS,
    EVENT_COMPLETE,
    EVENT_MCP_OAUTH_REQUEST,
    EVENT_MCP_SERVER_INIT_FAILURE,
    EVENT_MCP_SERVER_INITIALIZED,
    EVENT_PERMISSION_REQUEST,
    EVENT_STEER_CLEARED,
    EVENT_STEER_CONSUMED,
    EVENT_STEER_DROPPED,
    EVENT_STEER_QUEUED,
    EVENT_SUBAGENT_LIST,
    EVENT_TEXT_CHUNK,
    EVENT_THINKING_CHUNK,
    EVENT_TOOL_CALL,
    EVENT_TOOL_RESULT,
    AcpEvent,
)
from kiro_crew.tracing import surfaces, turn_anomalies

PROMPT_TEXT = "please summarise my private notes"


class _Source:
    backend = "kas"

    def __init__(self, session_key="dashboard_chat-7"):
        self._session_key = session_key
        self._model = "claude-sonnet"
        self._resolved_model_id = ""


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class _Captured:
    """The anomaly lines this test logged, read like the file they land in."""

    def __init__(self, caplog):
        self._caplog = caplog

    def records(self):
        return [r for r in self._caplog.records if r.name == turn_anomalies.__name__]

    def exists(self):
        return bool(self.records())

    def read_text(self):
        return "\n".join(r.getMessage() for r in self.records())


@pytest.fixture
def log(caplog, monkeypatch):
    caplog.set_level(logging.WARNING, logger=turn_anomalies.__name__)
    clock = _Clock()
    monkeypatch.setattr(turn_anomalies, "_clock", clock)
    turn_anomalies.reset_for_testing()
    yield _Captured(caplog), clock
    turn_anomalies.reset_for_testing()


def _lines(path):
    prefix = turn_anomalies.TAG + " "
    out = []
    for line in path.read_text().splitlines():
        assert line.startswith(prefix), line
        out.append(json.loads(line[len(prefix) :]))
    return out


async def _timed(clock, steps, raise_exc=None):
    """Yield each ``(seconds_later, event)`` after moving the fake clock on."""
    for delay, event in steps:
        clock.now += delay
        yield event
    if raise_exc is not None:
        raise raise_exc


def _run(source, clock, steps, raise_exc=None):
    async def go():
        seen = []
        async for event in turn_anomalies.watched(source, _timed(clock, steps, raise_exc)):
            seen.append(event)
        return seen

    return asyncio.run(go())


def _text(text=PROMPT_TEXT):
    return AcpEvent(kind=EVENT_TEXT_CHUNK, text=text)


def _think(text="weighing it"):
    return AcpEvent(kind=EVENT_THINKING_CHUNK, text=text)


def _thinking_for(seconds, every=10):
    """Thoughts every *every* seconds for *seconds*: no model gap, nothing visible."""
    return [(every, _think()) for _ in range(seconds // every)]


def _done(reason="end_turn"):
    return AcpEvent(kind=EVENT_COMPLETE, stop_reason=reason)


def test_a_normal_turn_writes_nothing(log):
    path, clock = log
    events = [(2, _text()), (1, _text()), (1, _done())]
    seen = _run(_Source(), clock, events)
    assert [e for _, e in events] == seen  # handed on unchanged
    assert not path.exists()


def test_a_slow_first_output_writes_one_line_without_content(log):
    path, clock = log
    _run(_Source(), clock, [(45, _text()), (1, _done())])
    (line,) = _lines(path)
    assert line["reasons"] == ["slow_first_output"]
    assert line["first_output_s"] == 45.0
    assert line["total_s"] == 46.0
    assert line["session_key"] == "dashboard_chat-7"
    assert line["backend"] == "kas"
    assert line["model"] == "claude-sonnet"
    assert line["stop_reason"] == "end_turn"
    assert PROMPT_TEXT not in path.read_text()


def test_a_long_tool_or_user_wait_is_not_a_model_gap(log):
    path, clock = log
    call = AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="t1")
    result = AcpEvent(kind=EVENT_TOOL_RESULT, tool_call_id="t1", tool_final=True)
    ask = AcpEvent(kind=EVENT_PERMISSION_REQUEST, tool_call_id="t2")
    _run(
        _Source(),
        clock,
        [(1, call), (300, result), (2, ask), (500, _text()), (1, _done())],
    )
    assert not path.exists()


def test_a_long_model_silence_mid_turn_is_logged(log):
    path, clock = log
    call = AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="t1")
    result = AcpEvent(kind=EVENT_TOOL_RESULT, tool_call_id="t1", tool_final=True)
    _run(_Source(), clock, [(1, call), (5, result), (240, _text()), (1, _done())])
    (line,) = _lines(path)
    assert line["reasons"] == ["slow_model_gap"]
    assert line["max_model_gap_s"] == 240.0
    assert line["tool_calls"] == 1


@pytest.mark.parametrize("idle_secs", [None, 95.0])
def test_watchdog_end_is_distinct_from_a_slow_normal_end(log, idle_secs):
    path, clock = log
    event = _done()
    event.stale_idle_secs = idle_secs
    _run(_Source(), clock, [(1, _text()), (95, event)])
    (line,) = _lines(path)
    assert line["reasons"] == (
        ["slow_model_gap"] if idle_secs is None else ["slow_model_gap", "stale_turn_end"]
    )
    assert line["stale_idle_secs"] == idle_secs
    assert line["stop_reason"] == "end_turn"


def test_an_error_stop_and_a_raised_stream_are_logged_by_class_name(log):
    path, clock = log
    _run(_Source("a"), clock, [(1, _text()), (1, _done("error: boom"))])
    with pytest.raises(RuntimeError):
        _run(_Source("b"), clock, [(1, _text())], raise_exc=RuntimeError("secret detail"))
    first, second = _lines(path)
    assert first["reasons"] == ["bad_stop"]
    assert second["reasons"] == ["exception"]
    assert second["error"] == "RuntimeError"
    assert "secret detail" not in path.read_text()


def test_the_terminal_tool_statuses_match_the_acp_set():
    from kiro_crew.acp.types import TERMINAL_TOOL_STATUSES

    assert turn_anomalies._TOOL_TERMINAL == TERMINAL_TOOL_STATUSES


def test_a_refused_tool_ends_the_tool_wait(log):
    path, clock = log
    call = AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="t1")
    refused = AcpEvent(kind=EVENT_TOOL_RESULT, tool_call_id="t1", tool_status="refused")
    _run(_Source(), clock, [(1, call), (1, refused), (120, _text()), (1, _done())])
    (line,) = _lines(path)
    assert line["reasons"] == ["slow_model_gap"]


def test_a_status_frame_does_not_end_a_pending_user_ask(log):
    path, clock = log
    ask = AcpEvent(kind=EVENT_PERMISSION_REQUEST, tool_call_id="t2")
    status = AcpEvent(kind="structured_status")
    _run(_Source(), clock, [(1, _text()), (1, ask), (1, status), (300, _text()), (1, _done())])
    assert not path.exists()


def test_an_mcp_server_start_ends_the_sign_in_wait(log):
    path, clock = log
    ask = AcpEvent(kind="mcp_oauth_request")
    started = AcpEvent(kind="mcp_server_initialized")
    _run(_Source(), clock, [(1, _text()), (1, ask), (300, started), (180, _text()), (1, _done())])
    (line,) = _lines(path)
    assert line["reasons"] == ["slow_model_gap"]


#: Each kind the session handle marks ``runtime_global`` when the runtime fanned an
#: ownerless frame out to every session on one process.
_FANNED_OUT = {
    "roster": {"kind": EVENT_SUBAGENT_LIST, "subagents": []},
    "compaction": {"kind": EVENT_COMPACTION_STATUS, "text": "started"},
    "clear": {"kind": EVENT_CLEAR_STATUS},
    "agent_switch": {"kind": EVENT_AGENT_SWITCHED, "text": "reviewer"},
    "steer_queued": {"kind": EVENT_STEER_QUEUED},
    "steer_consumed": {"kind": EVENT_STEER_CONSUMED},
    "steer_cleared": {"kind": EVENT_STEER_CLEARED},
    "steer_dropped": {"kind": EVENT_STEER_DROPPED},
}


def _frames_every_20s(seconds, frame, *, cotenant):
    fields = _FANNED_OUT[frame]
    return [(20, AcpEvent(**fields, runtime_global=cotenant)) for _ in range(seconds // 20)]


@pytest.mark.parametrize("frame", sorted(_FANNED_OUT))
@pytest.mark.parametrize("silence", [120, 600])
def test_a_cotenant_frame_does_not_end_the_model_silence(log, frame, silence):
    path, clock = log
    stall = _frames_every_20s(silence, frame, cotenant=True)
    _run(_Source(), clock, [(1, _text()), *stall, (0, _text()), (1, _done())])
    lines = _lines(path)
    assert len(lines) == 1, f"{len(lines)} lines for a {silence} s model stall"
    assert lines[0]["reasons"] == ["slow_model_gap"]
    assert lines[0]["max_model_gap_s"] == float(silence)
    assert lines[0]["events"] == 3


@pytest.mark.parametrize("frame", sorted(_FANNED_OUT))
def test_this_sessions_own_frame_still_ends_the_silence(log, frame):
    path, clock = log
    own = _frames_every_20s(240, frame, cotenant=False)
    _run(_Source(), clock, [(1, _text()), *own, (0, _text()), (1, _done())])
    assert not path.exists()


def test_a_cotenant_frame_is_not_the_turns_first_event(log):
    path, clock = log
    roster = AcpEvent(kind=EVENT_SUBAGENT_LIST, subagents=[], runtime_global=True)
    _run(_Source(), clock, [(2, roster), (43, _text()), (1, _done())])
    (line,) = _lines(path)
    assert line["reasons"] == ["slow_first_output"]
    assert line["first_event_s"] == 45.0
    assert line["events"] == 2


def test_a_flagged_mcp_registration_frame_still_moves_the_sign_in_wait(log):
    # Their flag also marks a lone session's own sessionless frame.
    path, clock = log
    ask = AcpEvent(kind=EVENT_MCP_OAUTH_REQUEST, runtime_global=True)
    started = AcpEvent(kind=EVENT_MCP_SERVER_INITIALIZED, runtime_global=True)
    _run(_Source(), clock, [(1, _text()), (1, ask), (300, started), (180, _text()), (1, _done())])
    (line,) = _lines(path)
    assert line["reasons"] == ["slow_model_gap"]
    assert line["max_model_gap_s"] == 180.0


def test_a_flagged_mcp_start_failure_still_ends_the_wait_and_counts(log):
    path, clock = log
    ask = AcpEvent(kind=EVENT_MCP_OAUTH_REQUEST, runtime_global=True)
    failed = AcpEvent(kind=EVENT_MCP_SERVER_INIT_FAILURE, runtime_global=True)
    _run(_Source(), clock, [(1, _text()), (1, ask), (300, failed), (180, _text()), (1, _done())])
    (line,) = _lines(path)
    assert line["reasons"] == ["slow_model_gap", "notices"]
    assert line["max_model_gap_s"] == 180.0
    assert line["notices"] == {"mcp_server_init_failure": 1}
    assert line["events"] == 5


def test_the_mcp_registration_kinds_match_the_acp_names():
    assert turn_anomalies._MCP_REGISTRATION_KINDS == {
        EVENT_MCP_OAUTH_REQUEST,
        EVENT_MCP_SERVER_INITIALIZED,
        EVENT_MCP_SERVER_INIT_FAILURE,
    }


def test_an_oversized_tool_call_id_is_not_tracked(log):
    path, clock = log
    huge = "x" * 10_000
    call = AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id=huge)
    timer = turn_anomalies.TurnTimer(_Source())
    timer.observe(call)
    assert timer.tool_calls == 1 and not timer._open_tools


def test_a_line_is_one_tagged_warning(log):
    path, clock = log
    turn_anomalies.write({"session_key": "s", "reasons": ["x"]})
    (record,) = path.records()
    assert record.levelno == logging.WARNING
    assert record.getMessage() == 'turn-anomaly {"reasons": ["x"], "session_key": "s"}'


def test_the_rate_limit_drops_extra_lines_then_counts_them(log):
    path, clock = log
    record = {"session_key": "s", "reasons": ["x"]}
    for _ in range(turn_anomalies.RATE_LIMIT_LINES + 3):
        turn_anomalies.write(dict(record))
    assert len(_lines(path)) == turn_anomalies.RATE_LIMIT_LINES
    turn_anomalies.write({"session_key": "other", "reasons": ["x"]})  # its own budget
    clock.now += turn_anomalies.RATE_LIMIT_WINDOW_SECS
    turn_anomalies.write(dict(record))
    lines = _lines(path)
    assert len(lines) == turn_anomalies.RATE_LIMIT_LINES + 2
    assert lines[-1]["suppressed"] == 3
    # The count is reported once: the next line in the window carries none.
    turn_anomalies.write(dict(record))
    assert "suppressed" not in _lines(path)[-1]


def test_a_record_naming_only_its_slot_is_limited_per_slot(log):
    # turn_timing's slow_preparation line names a chat slot, not a session key.
    path, _clock = log
    for _ in range(turn_anomalies.RATE_LIMIT_LINES + 2):
        turn_anomalies.write({"slot": "chat-a", "reasons": ["slow_preparation"]})
    turn_anomalies.write({"slot": "chat-b", "reasons": ["slow_preparation"]})
    slots = [line["slot"] for line in _lines(path)]
    assert slots == ["chat-a"] * turn_anomalies.RATE_LIMIT_LINES + ["chat-b"]


def _run_breaking_on_complete(source, clock, steps, after_complete):
    """Consume like the dashboard runner: break on complete, close later."""

    async def go():
        stream = turn_anomalies.watched(source, _timed(clock, steps))
        async for event in stream:
            if event.kind == EVENT_COMPLETE:
                break
        clock.now += after_complete  # settle, persist, Stop hook ...
        await stream.aclose()

    asyncio.run(go())


def test_post_turn_work_after_complete_is_not_counted(log):
    path, clock = log
    after = turn_anomalies.MODEL_GAP_SLOW_SECS + 30
    _run_breaking_on_complete(_Source(), clock, [(2, _text()), (1, _done())], after)
    assert not path.exists()


def test_a_slow_turn_broken_on_complete_ends_at_complete(log):
    path, clock = log
    _run_breaking_on_complete(_Source(), clock, [(45, _text()), (1, _done())], 90)
    (line,) = _lines(path)
    assert line["reasons"] == ["slow_first_output"]
    assert line["total_s"] == 46.0
    assert line["error"] == ""


def test_a_stream_closed_before_complete_is_not_an_error(log):
    path, clock = log

    async def go():
        stream = turn_anomalies.watched(_Source(), _timed(clock, [(45, _text()), (1, _done())]))
        async for _ in stream:
            break
        await stream.aclose()

    asyncio.run(go())
    (line,) = _lines(path)
    assert line["reasons"] == ["slow_first_output"]
    assert line["error"] == ""


def test_a_long_think_before_text_is_a_slow_first_visible(log):
    path, clock = log
    _run(_Source(), clock, [(2, _think()), *_thinking_for(200), (1, _text()), (1, _done())])
    (line,) = _lines(path)
    assert line["reasons"] == ["slow_first_visible"]
    assert line["first_output_s"] == 2.0
    assert line["first_visible_s"] == 203.0


def test_a_tool_call_is_visible_output(log):
    path, clock = log
    call = AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="t1")
    result = AcpEvent(kind=EVENT_TOOL_RESULT, tool_call_id="t1", tool_final=True)
    _run(
        _Source(), clock, [(2, _think()), *_thinking_for(40), (1, call), (1, result), (1, _done())]
    )
    (line,) = _lines(path)
    assert line["reasons"] == ["slow_first_visible"]
    assert line["first_visible_s"] == 43.0


@pytest.mark.parametrize("blank", ["", " \n\t "])
def test_a_blank_text_chunk_is_not_visible_output(log, blank):
    path, clock = log
    _run(_Source(), clock, [(2, _text(blank)), *_thinking_for(40), (1, _text()), (1, _done())])
    (line,) = _lines(path)
    assert line["reasons"] == ["slow_first_visible"]
    assert line["first_output_s"] == 2.0
    assert line["first_visible_s"] == 43.0


def test_a_turn_that_only_thinks_fires_slow_first_visible(log):
    path, clock = log
    _run(_Source(), clock, [(2, _think()), *_thinking_for(40), (1, _done())])
    (line,) = _lines(path)
    assert line["reasons"] == ["slow_first_visible"]
    assert line["first_visible_s"] is None


def test_thinking_after_text_keeps_a_normal_turn_quiet(log):
    path, clock = log
    _run(_Source(), clock, [(2, _text()), *_thinking_for(40), (1, _text()), (1, _done())])
    assert not path.exists()


def test_a_short_think_only_turn_writes_nothing(log):
    path, clock = log
    _run(_Source(), clock, [(2, _think()), (5, _done())])
    assert not path.exists()


def _consolidation_turn(reply="{}"):
    """The 12-22 sample: a thought at 4.8 s, the JSON reply at 97.7 s, no tool call."""
    return [(4.8, _think()), *_thinking_for(90), (2.9, _text(reply)), (51.6, _done())]


#: Turns that each trip one reason other than ``slow_first_visible``; the second
#: one's text also comes after 30 s, so it would trip that reason as well.
_OTHER_REASONS = [
    ([(45, _text()), (1, _done())], ["slow_first_output"]),
    ([(2, _think()), (70, _text()), (1, _done())], ["slow_model_gap"]),
    ([(45, _done())], ["no_output"]),
]


class _Collected:
    """A provider whose stream wraps its events as ``AcpSessionProvider.stream`` does."""

    last_prompt_stats = None

    def __init__(self, clock, turns):
        self._session_key = ""
        self._clock = clock
        self._turns = list(turns)

    def stream(self, _message, **_kw):
        return turn_anomalies.watched(self, _timed(self._clock, self._turns.pop(0)))

    def prompt(self, message, **kw):
        return self.stream(message, **kw)

    async def destroy(self):
        pass


class _Sessions:
    """The session manager ``background_turn`` takes its one session from."""

    def __init__(self, client):
        self._client = client

    async def get_or_create(self, key, **_kw):
        self._client._session_key = key
        return self._client, False, False

    def release(self, key):
        pass

    async def recycle_background(self, **_kw):
        pass

    async def reset(self, key, **_kw):
        pass


@pytest.fixture
def consolidator(monkeypatch, ample_host_free_memory):
    """A real ``HistoryConsolidator`` whose session streams *turns* on the fake clock."""
    from kiro_crew.dashboard.handlers import usage
    from kiro_crew.history_consolidation import HistoryConsolidator

    monkeypatch.setattr(usage, "persist_token_record_async", AsyncMock())

    def build(clock, turns):
        found = HistoryConsolidator.__new__(HistoryConsolidator)
        found._sessions = _Sessions(_Collected(clock, turns))
        return found

    return build


def _reasons(path):
    return [line["reasons"] for line in _lines(path)]


def test_a_memory_pass_turn_drops_only_slow_first_visible(log, consolidator):
    from kiro_crew.history_consolidation import (
        _ConsolidationNotDispatched,
        _ConsolidationReplyUnusable,
    )

    path, clock = log
    turns = [_consolidation_turn('{"history_entry": "x"}')] + [t for t, _ in _OTHER_REASONS]
    found = consolidator(clock, turns)

    async def go():
        assert await found._call_llm("extract") == {"history_entry": "x"}
        for _ in _OTHER_REASONS:
            # Their prose or empty replies are unusable; the timings are the point.
            with contextlib.suppress(_ConsolidationNotDispatched, _ConsolidationReplyUnusable):
                await found._call_llm("extract")

    asyncio.run(go())
    assert _reasons(path) == [reasons for _, reasons in _OTHER_REASONS]
    assert {line["session_key"] for line in _lines(path)} == {"_consolidate"}


def test_a_consolidation_judge_drops_only_slow_first_visible(log, consolidator):
    path, clock = log
    turns = [_consolidation_turn("DUP")] + [t for t, _ in _OTHER_REASONS]
    found = consolidator(clock, turns)

    async def go():
        for _ in turns:
            await found._dedupe_judge("judge")

    asyncio.run(go())
    assert _reasons(path) == [reasons for _, reasons in _OTHER_REASONS]
    assert {line["session_key"] for line in _lines(path)} == {"_bg"}


@pytest.mark.usefixtures("ample_host_free_memory")
def test_a_background_one_liner_keeps_slow_first_visible(log):
    from kiro_crew.llm_helpers import run_bg_oneliner

    path, clock = log
    session = _Collected(clock, [_consolidation_turn("a title")])
    session._session_key = "_bg"
    sessions = MagicMock()
    sessions.get_bg_session = AsyncMock(return_value=session)
    assert asyncio.run(run_bg_oneliner(sessions, "summarise this session")) == "a title"
    (line,) = _lines(path)
    assert line["reasons"] == ["slow_first_visible"]
    assert line["first_visible_s"] == 97.7


def test_the_mark_holds_for_a_turn_that_ends_after_the_block(log, consolidator):
    from kiro_crew.llm_helpers import background_turn

    path, clock = log
    found = consolidator(clock, [_consolidation_turn()])

    async def go():
        async with background_turn(found._sessions, task="consolidation") as client:
            events = client.stream("extract")
            await events.__anext__()
        async for _ in events:
            pass

    asyncio.run(go())
    assert not path.exists()


def test_a_task_started_inside_the_block_keeps_slow_first_visible(log):
    path, clock = log

    async def stream():
        async for _ in turn_anomalies.watched(_Source(), _timed(clock, _consolidation_turn())):
            pass

    async def go():
        with turn_anomalies.nobody_waits():
            await asyncio.create_task(stream())

    asyncio.run(go())
    (line,) = _lines(path)
    assert line["reasons"] == ["slow_first_visible"]


def test_a_channel_turn_still_reports_a_slow_first_visible(log):
    path, clock = log

    async def go():
        with surfaces.root(surfaces.TRIGGER_CHANNEL, channel="slack"):
            async for _ in turn_anomalies.watched(
                _Source("slack:C1:1.2"), _timed(clock, _consolidation_turn())
            ):
                pass

    asyncio.run(go())
    (line,) = _lines(path)
    assert line["reasons"] == ["slow_first_visible"]
    assert line["first_visible_s"] == 97.7


def test_slow_first_output_and_no_output_are_not_also_slow_first_visible(log):
    path, clock = log
    _run(_Source("a"), clock, [(45, _think()), (1, _text()), (1, _done())])
    _run(_Source("b"), clock, [(45, _done())])
    slow, silent = _lines(path)
    assert slow["reasons"] == ["slow_first_output"]
    assert slow["first_visible_s"] == 46.0
    assert silent["reasons"] == ["no_output"]
    assert silent["first_visible_s"] is None
