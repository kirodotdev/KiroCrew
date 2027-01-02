"""``work.size``: which requests are asked about, how long a turn waits, how the answer reads.

Every refusal leaves the size to the agent, so each one here is ``None`` with nothing sent.
Where the answer is written into the turn is ``test_turn_sizing.py``.
"""

from __future__ import annotations

import asyncio
import inspect
import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import AsyncMock

import pytest

from kiro_crew import decisions as core
from kiro_crew.decisions import provider
from kiro_crew.decisions.points import work_size
from kiro_crew.decisions.types import Answer
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

REQUEST = "Translate the three guides into German"
SESSION = "dashboard:chat-1"


@pytest.fixture
def bg_loop():
    """Run the target loop off the test thread, with a bounded startup wait."""
    loop = asyncio.new_event_loop()
    ready = threading.Event()
    loop.call_soon(ready.set)
    thread = threading.Thread(target=loop.run_forever, name="work-size-test-loop", daemon=True)
    thread.start()
    try:
        assert ready.wait(10), "background loop did not start"
        yield loop
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=10)
        assert not thread.is_alive(), "background loop did not stop"
        loop.close()


def _answers(p_parts: float, *, value: str | None = None) -> dict[str, Answer]:
    """The model's answer with *p_parts* on "several parts" and the rest on the other two."""
    rest = (1.0 - p_parts) / 2
    chosen = value or (work_size.PARTS if p_parts >= rest else work_size.SMALL)
    shares = (rest, rest, p_parts)
    p = shares[work_size.SIZES.index(chosen)]
    return {"size": Answer(id="size", value=chosen, p=p, confidence=None, probabilities=shares)}


@pytest.fixture
def waits(monkeypatch):
    """The bounds each wait was asked for with. Every one is granted a long wait: what is under
    test is which bound is chosen, never how fast a loaded host answers."""
    asked: list[dict[str, float]] = []

    def budget(**bounds: float) -> float:
        asked.append(bounds)
        return FALLBACK_TIMEOUT_SECS

    monkeypatch.setattr(work_size, "wait_budget", budget)
    return asked


@pytest.fixture
def decide(monkeypatch, waits):
    """An enabled point whose model is sure that the request has parts."""
    spy = AsyncMock(return_value=_answers(1.0))
    monkeypatch.setattr(core, "decide", spy)
    monkeypatch.setattr(core, "is_enabled", lambda *_a, **_kw: True)
    monkeypatch.setattr(core, "history_budget_chars", lambda *_a, **_kw: 0)
    monkeypatch.setattr(work_size, "capabilities", lambda: None)
    return spy


def _estimate(loop, text: str = REQUEST, **kwargs) -> str | None:
    kwargs.setdefault("session_key", SESSION)
    kwargs.setdefault("person_waits", False)
    return work_size.estimate(text, loop=loop, **kwargs)


# What the answer says


@pytest.mark.parametrize(
    ("p_parts", "expected"),
    [
        (1.0, work_size.SPLIT),
        (work_size.SPLIT_MIN_P, work_size.SPLIT),
        (work_size.SPLIT_MIN_P - 0.01, None),
        (work_size.WHOLE_MAX_P + 0.01, None),
        (work_size.WHOLE_MAX_P, work_size.WHOLE),
        (0.0, work_size.WHOLE),
    ],
)
def test_only_a_clear_answer_says_anything(p_parts, expected):
    assert work_size.read_answer(_answers(p_parts)) == expected


def test_the_bars_leave_room_for_silence():
    assert 0.0 < work_size.WHOLE_MAX_P < work_size.SPLIT_MIN_P < 1.0


@pytest.mark.parametrize("value", [work_size.SMALL, work_size.ONE_LINE])
def test_the_two_sizes_that_do_not_split_share_the_rest(value):
    """Either of them chosen by a hair is still "not several parts" when both are added up."""
    assert work_size.read_answer(_answers(work_size.WHOLE_MAX_P, value=value)) == work_size.WHOLE


@pytest.mark.parametrize(
    ("value", "p", "expected"),
    [
        (work_size.PARTS, 0.97, work_size.SPLIT),
        (work_size.SMALL, 0.97, work_size.WHOLE),
        (work_size.ONE_LINE, 0.97, work_size.WHOLE),
        # Chosen by a hair: "several parts" was passed over, so it has no more than that.
        (work_size.SMALL, 0.35, None),
        (work_size.ONE_LINE, 0.40, None),
        (work_size.PARTS, 0.40, None),
    ],
)
def test_a_provider_that_gives_no_distribution_is_read_by_its_own_number(value, p, expected):
    answer = Answer(id="size", value=value, p=p, confidence=None)
    assert work_size.read_answer({"size": answer}) == expected


@pytest.mark.parametrize(
    "answers",
    [
        None,
        {},
        "several parts",
        {"size": "several parts"},
        {"other": Answer(id="other", value=work_size.PARTS, p=1.0, confidence=None)},
        {"size": Answer(id="size", value="huge", p=1.0, confidence=None)},
    ],
)
def test_an_unusable_answer_says_nothing(answers):
    assert work_size.read_answer(answers) is None


# What is sent


def test_the_request_is_sent_with_one_question(bg_loop, decide):
    assert _estimate(bg_loop) == work_size.SPLIT
    (point, state, questions), kwargs = decide.await_args
    assert (point, state) == ("work.size", {"message": REQUEST})
    (question,) = questions
    assert question.options == list(work_size.SIZES)
    assert set(question.criteria) == set(work_size.SIZES)
    assert kwargs["session_key"] == SESSION
    assert kwargs["unclipped"] == REQUEST


def test_prior_turns_go_with_it_under_their_own_budget(bg_loop, decide, monkeypatch):
    reads = []

    def history():
        reads.append(1)
        return [{"role": "user", "content": "here are the guides"}]

    assert _estimate(bg_loop, history_source=history) == work_size.SPLIT
    assert reads == [] and "history" not in decide.await_args.args[1]
    monkeypatch.setattr(core, "history_budget_chars", lambda *_a, **_kw: 2000)
    assert _estimate(bg_loop, history_source=history) == work_size.SPLIT
    assert decide.await_args.args[1]["history"] == [{"role": "user", "text": "here are the guides"}]
    assert reads == [1]


# Who is not asked about


@pytest.mark.parametrize(
    ("text", "session_key"),
    [
        (REQUEST, None),
        (REQUEST, ""),
        (REQUEST, "subagent:run-1"),
        ("go ahead", SESSION),
        ("  继续  \n\n\n\n\n\n\n\n", SESSION),
        ("", SESSION),
    ],
)
def test_a_turn_with_no_request_of_its_own_is_not_asked_about(bg_loop, decide, text, session_key):
    assert _estimate(bg_loop, text, session_key=session_key) is None
    decide.assert_not_awaited()


@pytest.mark.parametrize("session_key", ["cron:job-1", "slack:C1:1.1", SESSION, "wf:run-1:0"])
def test_every_kind_of_session_that_gets_a_request_is_asked_about(bg_loop, decide, session_key):
    assert _estimate(bg_loop, session_key=session_key) == work_size.SPLIT


def test_a_point_that_is_off_sends_nothing(bg_loop, decide, monkeypatch):
    monkeypatch.setattr(core, "is_enabled", lambda *_a, **_kw: False)
    assert _estimate(bg_loop) is None
    decide.assert_not_awaited()


def test_a_loop_that_cannot_run_it_is_not_waited_for(decide):
    idle, closed = asyncio.new_event_loop(), asyncio.new_event_loop()
    closed.close()
    try:
        assert [_estimate(loop) for loop in (None, closed, idle)] == [None] * 3
    finally:
        idle.close()
    decide.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_caller_on_the_loop_does_not_block_it(decide):
    assert _estimate(asyncio.get_running_loop()) is None
    decide.assert_not_awaited()


# How long a turn waits


@pytest.mark.parametrize(
    ("latency_ms", "person_waits", "asked"),
    [(150, True, True), (1500, True, True), (1501, True, False), (2400, False, True)],
)
def test_a_person_is_not_held_for_a_model_that_answers_too_late(
    bg_loop, decide, monkeypatch, latency_ms, person_waits, asked
):
    caps = provider.Capabilities(max_in_flight=1, latency_ms=latency_ms)
    monkeypatch.setattr(work_size, "capabilities", lambda: caps)
    assert (_estimate(bg_loop, person_waits=person_waits) is not None) is asked
    assert decide.await_count == int(asked)


@pytest.mark.parametrize(("person_waits", "ceiling"), [(True, 1.5), (False, 5.5)])
def test_the_wait_is_bounded_by_who_waits(bg_loop, decide, waits, person_waits, ceiling):
    """Fails if a person's turn can be held for as long as a job's."""
    assert _estimate(bg_loop, person_waits=person_waits) == work_size.SPLIT
    assert [bounds["ceiling"] for bounds in waits] == [ceiling]


def test_a_few_turns_wait_at_a_time_whoever_sent_them(bg_loop, decide, monkeypatch):
    """Fails if slow answers can keep every thread that builds a message: for a broadcast to
    many sessions, or for many messages of a busy channel."""
    asked: list[str] = []
    answer = asyncio.Event()

    async def _slow(*_args, session_key=None, **_kwargs):
        asked.append(session_key)
        await answer.wait()
        return _answers(1.0)

    monkeypatch.setattr(core, "decide", _slow)
    # A worker's first message and a person's, in turn.
    turns = [(f"dashboard:chat-{n}", bool(n % 2)) for n in range(work_size.WAITS_AT_ONCE)]
    with ThreadPoolExecutor(len(turns)) as threads:
        held = [
            threads.submit(_estimate, bg_loop, session_key=key, person_waits=person)
            for key, person in turns
        ]
        try:
            wait_until(lambda: len(asked) == len(turns), describe=lambda: asked)
            for person in (True, False):
                assert _estimate(bg_loop, session_key="late", person_waits=person) is None
        finally:
            bg_loop.call_soon_threadsafe(answer.set)
        done = [job.result(timeout=FALLBACK_TIMEOUT_SECS) for job in held]
    assert done == [work_size.SPLIT] * len(turns)
    assert sorted(asked) == [key for key, _ in turns]
    # A wait that ended makes room for the next one.
    assert _estimate(bg_loop, session_key="next", person_waits=True) == work_size.SPLIT


def test_a_late_answer_is_dropped_and_its_call_cancelled(bg_loop, decide, monkeypatch):
    seen: dict[str, bool] = {}

    async def _slow(*_args, **_kwargs):
        seen["started"] = True
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            seen["cancelled"] = True
            raise

    def budget(**_kwargs):
        wait_until(lambda: seen.get("started"), describe=lambda: "the call never started")
        return 0.0

    monkeypatch.setattr(core, "decide", _slow)
    monkeypatch.setattr(work_size, "wait_budget", budget)
    assert _estimate(bg_loop) is None
    wait_until(lambda: seen.get("cancelled"), describe=lambda: seen)


def test_a_failing_call_leaves_the_size_to_the_agent(bg_loop, decide, monkeypatch):
    monkeypatch.setattr(core, "decide", AsyncMock(side_effect=RuntimeError("transport died")))
    assert _estimate(bg_loop) is None


def test_a_call_that_is_never_scheduled_is_closed(bg_loop, decide, monkeypatch):
    created = []

    def _refuse(coro, _loop):
        created.append(coro)
        raise RuntimeError("event loop is closed")

    monkeypatch.setattr(asyncio, "run_coroutine_threadsafe", _refuse)
    assert _estimate(bg_loop) is None
    (coro,) = created
    assert inspect.getcoroutinestate(coro) == inspect.CORO_CLOSED
