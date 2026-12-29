"""The prompt stream's own wait: ``first_event_ms`` in turn stats, and the notice row
a turn gets when its stream sends no event for ``FIRST_EVENT_NOTICE_S``. Also
``first_visible_ms``: ``ttft_ms``'s start, stopped by text or a tool call, never a thought.

Both start at the stream's open, so a slow admission or prompt build is not counted
and never sets the notice off. Every harness reaches the runner through the same
stream loop; they differ in what their first event is. A kiro-cli turn usually opens
with a text, thinking or tool event; a Claude Code turn can open with its own retry
notice (``RetryNotice``), which is an event too and so ends the wait.

No test here sleeps. Durations come from a fake clock the test advances, and the
notice wait is 0 s, so a timer that was not disarmed fires at the turn's very next
suspension; the tests read the armed timer handles or wait on the notice row itself.
"""

import asyncio
from types import SimpleNamespace

import pytest
from test_dashboard_chat import TestRunChatTransientRetry as _Suite

from kiro_crew import platform_compat
from kiro_crew.acp.raw_sdk_tasks import RetryNotice
from kiro_crew.acp.types import EVENT_HARNESS_NOTICE, TurnUsage
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard.chat import _run_chat
from kiro_crew.dashboard.gateway_notice import GATEWAY_NOTICE_FIRST_EVENT_WAIT
from kiro_crew.providers.base import (
    EVENT_COMPLETE,
    EVENT_TEXT_CHUNK,
    EVENT_THINKING_CHUNK,
    EVENT_TOOL_CALL,
    LLMEvent,
)
from kiro_crew.testing.wait import async_wait_until

_DONE = LLMEvent(kind=EVENT_COMPLETE, usage=TurnUsage(duration_ms=0, credits=0.5))


class _FakeClock:
    """The clock both first-output clocks read; the test moves it by hand."""

    def __init__(self) -> None:
        self.now = 1024.0  # steps below are binary-exact, so ms readings are too

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch) -> _FakeClock:
    """Every ``_FirstVisibleClock`` the runner makes starts and reads on one fake clock."""
    fake = _FakeClock()
    real = chat_runner._FirstVisibleClock

    def _clocked(t0, clock=None):
        return real(None if t0 is None else fake(), clock=fake)

    monkeypatch.setattr(chat_runner, "_FirstVisibleClock", _clocked)
    return fake


@pytest.fixture
def zero_wait(monkeypatch) -> None:
    """The notice wait at 0 s: a timer left armed fires at the turn's next suspension."""
    monkeypatch.setattr(chat_runner, "FIRST_EVENT_NOTICE_S", 0.0)


@pytest.fixture
def armed(monkeypatch) -> list:
    """Every timer the runner arms, in order."""
    handles: list = []
    real_arm = chat_runner._arm_first_event_notice

    def _arm(turn):
        real_arm(turn)
        handles.append(turn._first_event_wait)

    monkeypatch.setattr(chat_runner, "_arm_first_event_notice", _arm)
    return handles


async def _run(tmp_path, monkeypatch, stream, *, backend="kiro", before_build=None, holder=None):
    state = _Suite._make_state(tmp_path, monkeypatch)
    slot = state.get_or_create_slot("s1")
    if holder is not None:
        holder.append(slot)
    slot._titled = True
    if before_build is not None:
        real_build = chat_runner._turn_build_prompt

        async def _build(turn):
            before_build()
            return await real_build(turn)

        monkeypatch.setattr(chat_runner, "_turn_build_prompt", _build)
    client = _Suite._client(stream)
    client.backend = backend
    _Suite._wire_sessions(state, client)
    await _run_chat(state, slot, "hi")
    await _Suite._drain_bg(state)
    return slot


def _stats(slot) -> dict:
    found = [
        m["meta"]["turn_stats"] for m in slot.messages if (m.get("meta") or {}).get("turn_stats")
    ]
    assert found, "the turn attached no stats"
    return found[-1]


def _wait_notices(slot) -> list[dict]:
    return [
        m
        for m in slot.messages
        if (m.get("meta") or {}).get("notice") == GATEWAY_NOTICE_FIRST_EVENT_WAIT
    ]


@pytest.mark.asyncio
async def test_first_event_ms_times_only_the_stream(tmp_path, monkeypatch, clock):
    """``ttft_ms`` counts the prompt build; ``first_event_ms`` starts after it."""

    def _slow_build():
        clock.now += 0.5

    async def _stream(msg):
        clock.now += 0.125
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="done. ")
        yield _DONE

    slot = await _run(tmp_path, monkeypatch, _stream, before_build=_slow_build)
    stats = _stats(slot)
    assert stats["first_event_ms"] == 125
    assert stats["ttft_ms"] == 625


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["kiro", "claude_code"])
async def test_a_silent_stream_gets_one_notice_before_the_reply(
    tmp_path, monkeypatch, zero_wait, armed, backend
):
    slot_ref: list = []

    async def _stream(msg):
        # Silent until the notice is on the transcript: waits on that state.
        await async_wait_until(lambda: slot_ref and _wait_notices(slot_ref[0]))
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="done. ")
        yield _DONE

    slot = await _run(tmp_path, monkeypatch, _stream, backend=backend, holder=slot_ref)
    notices = _wait_notices(slot)
    assert len(notices) == 1
    assert notices[0]["role"] == "notice"
    assert notices[0]["meta"]["notice_args"] == {"seconds": 0}
    rows = slot.messages
    assert rows.index(notices[0]) < max(
        i for i, m in enumerate(rows) if m.get("role") == "assistant"
    ), "the notice landed after the reply"


@pytest.mark.asyncio
async def test_an_event_in_time_stops_the_notice(tmp_path, monkeypatch, zero_wait, armed):
    """The first event disarms the wait before the turn can suspend, however quiet
    the stream is after it."""

    async def _stream(msg):
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="working. ")
        assert armed and all(h.cancelled() for h in armed), "the first event left it armed"
        yield _DONE

    slot = await _run(tmp_path, monkeypatch, _stream)
    assert _wait_notices(slot) == []


@pytest.mark.asyncio
async def test_a_slow_start_before_the_stream_opens_is_not_the_models_wait(
    tmp_path, monkeypatch, zero_wait, armed
):
    """Nothing is armed while the prompt is still being built."""
    seen_at_build: list = []

    async def _stream(msg):
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="done. ")
        yield _DONE

    slot = await _run(
        tmp_path, monkeypatch, _stream, before_build=lambda: seen_at_build.append(list(armed))
    )
    assert seen_at_build == [[]]
    assert len(armed) == 1
    assert _wait_notices(slot) == []


@pytest.mark.asyncio
async def test_a_claude_code_retry_notice_ends_the_wait(
    tmp_path, monkeypatch, zero_wait, armed, clock
):
    """Claude Code's own retry row is the stream's first event: it already tells the
    person the harness is alive, so no wait notice follows however long the retry takes."""
    retry = RetryNotice(attempt=1, max_retries=10, reason="overloaded", status=529)

    async def _stream(msg):
        yield LLMEvent(kind=EVENT_HARNESS_NOTICE, harness_notice=retry)
        assert armed and all(h.cancelled() for h in armed), "the retry row left it armed"
        clock.now += 0.25
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="done. ")
        yield _DONE

    slot = await _run(tmp_path, monkeypatch, _stream, backend="claude_code")
    assert _wait_notices(slot) == []
    assert [m for m in slot.messages if (m.get("meta") or {}).get("notice") == "harness_api_retry"]
    stats = _stats(slot)
    # Stopped by the retry row (0 ms, left out), not by the text 0.25 s later.
    assert "first_event_ms" not in stats
    assert stats["ttft_ms"] == 250


async def _raises(msg):
    raise RuntimeError("boom")
    yield  # pragma: no cover - makes this an async generator


async def _ends_empty(msg):
    return
    yield  # pragma: no cover - makes this an async generator


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("stream", "recovery"),
    [(_raises, "_on_error"), (_ends_empty, "_turn_stop_recovery")],
    ids=["raises", "ends_empty"],
)
async def test_a_stream_that_ends_before_any_event_leaves_no_notice_behind(
    tmp_path, monkeypatch, zero_wait, armed, stream, recovery
):
    """A stream that fails or ends before its first event disarms the wait before the
    phase after it runs: that phase can sit in a retry backoff longer than the wait,
    and the stream did not stay silent, it ended."""
    at_recovery: list = []
    real = getattr(chat_runner, recovery)

    async def _recovering(turn, *args):
        at_recovery.append([h.cancelled() for h in armed])
        return await real(turn, *args)

    # Literal names: the composition contract scans which runner names tests rebind.
    if recovery == "_on_error":
        monkeypatch.setattr(chat_runner, "_on_error", _recovering)
    else:
        monkeypatch.setattr(chat_runner, "_turn_stop_recovery", _recovering)
    slot = await _run(tmp_path, monkeypatch, stream)
    assert at_recovery and all(all(seen) and seen for seen in at_recovery), at_recovery
    assert armed, "the stream opened without arming the wait"
    assert all(handle.cancelled() for handle in armed)
    assert _wait_notices(slot) == []


def _think(text: str = "planning the reply, step by step. " * 8) -> LLMEvent:
    # Long enough that the stream redactor releases part of it at once.
    return LLMEvent(kind=EVENT_THINKING_CHUNK, text=text)


@pytest.mark.asyncio
async def test_a_host_sleep_does_not_bring_the_notice_forward(monkeypatch):
    """The loop's timer runs on ``time.monotonic()``, which counts a host sleep on
    Windows; the notice's wait is awake time. An hour's sleep a second into the wait
    fires the timer at wake with a second of the wait gone, and the notice waits out
    the rest."""
    loop = asyncio.get_running_loop()
    clock = SimpleNamespace(now=1024.0, slept=0.0)
    monkeypatch.setattr(loop, "time", lambda: clock.now)
    monkeypatch.setattr(platform_compat, "awake_now", lambda: clock.now - clock.slept)
    # An open reply segment holds the notice on the turn, where the test reads it.
    turn = SimpleNamespace(
        _first_event_wait=None,
        _held_harness_notices=[],
        has_assistant_text=True,
        slot=SimpleNamespace(key="s1", messages=[]),
    )
    chat_runner._arm_first_event_notice(turn)

    clock.now += 1.0 + 3600.0
    clock.slept += 3600.0
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert turn._held_harness_notices == [], "the notice landed at wake"

    clock.now += chat_runner.FIRST_EVENT_NOTICE_S - 1.0
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert len(turn._held_harness_notices) == 1
    assert turn._first_event_wait is None


@pytest.mark.asyncio
async def test_a_long_think_reads_fast_on_ttft_and_slow_on_first_visible(
    tmp_path, monkeypatch, clock
):
    """``ttft_ms`` stops at the first thought; ``first_visible_ms`` waits for text."""

    async def _stream(msg):
        clock.now += 0.5
        yield _think()
        clock.now += 200.0
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="done. ")
        clock.now += 1.0
        yield _think("more")
        yield _DONE

    stats = _stats(await _run(tmp_path, monkeypatch, _stream))
    assert stats["ttft_ms"] == 500
    assert stats["first_visible_ms"] == 200500


@pytest.mark.asyncio
async def test_a_tool_call_stops_first_visible(tmp_path, monkeypatch, clock):
    async def _stream(msg):
        clock.now += 0.25
        yield _think()
        clock.now += 40.0
        yield LLMEvent(kind=EVENT_TOOL_CALL, tool_call_id="t1", title="Reading", tool_name="read")
        clock.now += 10.0
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="done. ")
        yield _DONE

    stats = _stats(await _run(tmp_path, monkeypatch, _stream))
    assert stats["ttft_ms"] == 250
    assert stats["first_visible_ms"] == 40250


@pytest.mark.asyncio
@pytest.mark.parametrize("blank", ["", "  \n\t"])
async def test_a_blank_text_chunk_does_not_stop_first_visible(tmp_path, monkeypatch, clock, blank):
    async def _stream(msg):
        clock.now += 0.5
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text=blank)
        clock.now += 2.0
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="done. ")
        yield _DONE

    stats = _stats(await _run(tmp_path, monkeypatch, _stream))
    assert stats["first_visible_ms"] == 2500


@pytest.mark.asyncio
async def test_a_text_first_turn_reads_the_same_on_both(tmp_path, monkeypatch, clock):
    async def _stream(msg):
        clock.now += 0.75
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="done. ")
        yield _DONE

    stats = _stats(await _run(tmp_path, monkeypatch, _stream))
    assert stats["ttft_ms"] == stats["first_visible_ms"] == 750
