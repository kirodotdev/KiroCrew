"""A background job that ends while a failed prompt waits for its retry keeps its turn.

KAS starts a turn of its own when a job ends in a session where no turn runs, and a new
prompt cancels that turn. A chat whose prompt was throttled waits some seconds before it
sends the prompt again, so a job that ends in that wait has its turn open with nobody
reading it. The queue lets that turn go first: re-sent, the prompt would cancel it and
the step the agent takes once the job ended would never happen.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from test_dashboard_chat import TestRunChatTransientRetry as _TransientSuite
from test_dashboard_chat_transient_throttle import _THROTTLE_FRAME, _KasHistory

from kiro_crew.acp.client import AcpError
from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.config import KiroCrewConfig
from kiro_crew.dashboard import background_tasks as dash_bt
from kiro_crew.dashboard import chat_handlers, chat_runner, slot_buffers
from kiro_crew.dashboard.chat import _run_chat
from kiro_crew.dashboard.chat_delivery import TURN_ACTOR_META_KEY
from kiro_crew.dashboard.chat_utils import (
    STEER_POSSIBLY_DELIVERED_NOTE,
    SYNTHETIC_RECOVERY_KIND,
    TURN_END_WIRE_CLS,
    effective_session_key,
)
from kiro_crew.dashboard.recovery_replays import ReplayFamily
from kiro_crew.llm_helpers import TRANSIENT_RETRIES
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent
from kiro_crew.session import SessionManager


class _JobEndsInTheWait(_KasHistory):
    """A session whose background job ends as the failed prompt number *attempt* is dropped.

    ``kept``: the job's turn began before the rewind, so the engine keeps the prompt.
    """

    def __init__(self, *, attempt: int, kept: bool, failures: int = 0) -> None:
        super().__init__(failures=failures or attempt, frame=_THROTTLE_FRAME)
        self.attempt, self.kept = attempt, kept
        self.waiting = False
        self.order: list[str] = []
        #: The boundary frames and broadcasts of the chat, with each turn's start.
        self.frames: list[str] = []
        self.models: list[str] = []
        #: The turn the slot says is running, its re-send counts and clock, at each start.
        self.turns: list[tuple[int, dict, object]] = []
        self.slot = None
        self.state = None
        #: The Run now presses, held so that one still waiting is not collected.
        self.presses: list[asyncio.Future] = []
        self.cancelled = False
        self.in_the_wake = lambda: None

    def _note_turn(self) -> None:
        slot = self.slot
        self.turns.append(
            (slot._turn_lineage_generation(), dict(slot._turn_retries), slot._carried_ttft_clock)
        )

    async def stream(self, msg):
        self.cancelled = self.cancelled or self.waiting
        self.waiting = False
        self._note_turn()
        self.order.append("prompt")
        self.frames.append("prompt")
        async for event in super().stream(msg):
            yield event

    async def discard_unanswered_prompt(self) -> bool:
        if self.calls != self.attempt:
            return await super().discard_unanswered_prompt()
        self.waiting = True
        if self.kept:
            raise AcpError("KAS keeps the failed prompt")
        return await super().discard_unanswered_prompt()

    async def wake(self, *_a, **_kw):
        self.waiting = False
        self._note_turn()
        self.order.append("job")
        self.frames.append("job")
        pressed = self.in_the_wake()
        if inspect.isawaitable(pressed):
            await pressed
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="the job is done, next step taken")
        yield LLMEvent(kind=EVENT_COMPLETE)


async def _run(
    tmp_path, monkeypatch, kas: _JobEndsInTheWait, reader=contextlib.nullcontext, sessions=None
):
    state = _TransientSuite._make_state(tmp_path, monkeypatch)
    client = _TransientSuite._client(kas.stream)
    client.discard_unanswered_prompt = AsyncMock(side_effect=kas.discard_unanswered_prompt)
    client.agent_turn_pending = MagicMock(side_effect=lambda: kas.waiting)
    client.stream_unsolicited = MagicMock(side_effect=kas.wake)
    client.set_model = AsyncMock(
        side_effect=lambda model: (kas.models.append(model), setattr(client, "served_model", model))
    )
    client._client = client
    if sessions is not None:
        state.sessions.stop_generation = sessions.stop_generation
        state.sessions.keep_stops_recordable = sessions.keep_stops_recordable
    monkeypatch.setattr(bt, "provider_waiting_turn", lambda _p: kas if kas.waiting else None)
    client.last_prompt_stats = None
    _TransientSuite._wire_sessions(state, client)
    state.sessions.get_provider = MagicMock(return_value=client)
    monkeypatch.setattr(dash_bt, "is_kas_wake_slot", lambda _state, _slot: True)
    monkeypatch.setattr(bt, "provider_session", lambda _provider: ("sess", bt.BACKEND_KAS))
    monkeypatch.setattr(chat_runner, "_agent_fallback_chain", lambda: ("fallback-model",))
    monkeypatch.setattr(chat_runner, "transient_retry_delay", lambda _attempt: 0.0)
    slot = state.get_or_create_slot("s1")
    slot._titled = True
    kas.slot, kas.state = slot, state
    frames, push = kas.frames, slot.push_wire_frame
    monkeypatch.setattr(
        type(slot), "push_wire_frame", lambda _s, cls, text: (frames.append(cls), push(cls, text))
    )
    state.broadcast_ws = MagicMock(side_effect=lambda kind, *_a: frames.append(kind))
    with patch("kiro_crew.dashboard.chat_runner._recovery_delay", new=AsyncMock()), reader(slot):
        await _run_chat(state, slot, "hello")
        await _TransientSuite._drain_bg(state)
    return slot


@pytest.mark.asyncio
@pytest.mark.parametrize("attempt", [1, TRANSIENT_RETRIES + 1], ids=["retry", "fallback-model"])
@pytest.mark.parametrize("kept", [True, False], ids=["prompt-kept", "prompt-dropped"])
async def test_the_jobs_turn_runs_before_the_prompt_is_sent_again(
    tmp_path, monkeypatch, attempt: int, kept: bool
):
    kas = _JobEndsInTheWait(attempt=attempt, kept=kept)
    slot = await _run(tmp_path, monkeypatch, kas)

    assert kas.order == ["prompt"] * attempt + ["job", "prompt"]
    assert not kas.cancelled
    # The retry is the person's own text, whatever became of the first copy: a rewind that
    # timed out may have dropped it. The model is told that it may have acted on it.
    assert kas.history[-1].count("hello") == 1
    assert kas.history[-1].startswith(STEER_POSSIBLY_DELIVERED_NOTE)
    assert kas.copies("hello") == (2 if kept else 1), kas.history
    rows = [m["content"] for m in slot.messages if m.get("role") in ("user", "inject")]
    assert not any(STEER_POSSIBLY_DELIVERED_NOTE.strip() in row for row in rows)
    replies = [m["content"] for m in slot.messages if m.get("role") == "assistant"]
    assert replies == ["the job is done, next step taken", "ok-result"]
    assert slot._queue == []


@pytest.mark.asyncio
async def test_the_failed_turn_goes_on_through_the_jobs_turn(tmp_path, monkeypatch):
    """No turn end is told before the retry's answer. The open reply is closed, or the page
    writes the job's text into it."""
    kas = _JobEndsInTheWait(attempt=1, kept=True)
    await _run(tmp_path, monkeypatch, kas)

    job = kas.frames.index("job")
    retry = kas.frames.index("prompt", job)
    assert "chat_segment" in kas.frames[kas.frames.index("prompt") : job]
    assert TURN_END_WIRE_CLS not in kas.frames[:retry]
    assert TURN_END_WIRE_CLS in kas.frames[retry:]
    # A Stop that names the failed turn reaches both, and the retry has its counts and clock.
    failed, wake, again = kas.turns
    assert failed[0] == wake[0] == again[0] != kas.slot._turn_generation
    assert (failed[1], wake[1], again[1]) == ({}, {}, {"throttle": 1})
    assert failed[2] is again[2] is not wake[2]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reader",
    [
        lambda slot: slot_buffers.stream_reader(slot, slot._stream_epoch),
        lambda s: s.pending_consumer(),
    ],
    ids=["an-apps-stream", "an-api-caller"],
)
async def test_the_jobs_reply_is_not_read_by_who_waits_for_the_retry(tmp_path, monkeypatch, reader):
    """A caller that reads the slot's output for its own answer would get the job's reply
    with it, so the retry goes out at once there."""
    kas = _JobEndsInTheWait(attempt=1, kept=False)
    slot = await _run(tmp_path, monkeypatch, kas, reader)

    assert kas.order == ["prompt", "prompt"]
    assert kas.cancelled
    replies = [m["content"] for m in slot.messages if m.get("role") == "assistant"]
    assert replies == ["ok-result"]


@pytest.mark.asyncio
async def test_the_jobs_turn_leaves_the_retry_budget_and_the_note_to_the_retry(
    tmp_path, monkeypatch
):
    """The job's turn runs before the last same-model retry, which fails too: the next
    attempt is the fallback model's, not a fourth on the same model."""
    kas = _JobEndsInTheWait(attempt=TRANSIENT_RETRIES, kept=False, failures=TRANSIENT_RETRIES + 1)
    await _run(tmp_path, monkeypatch, kas)

    assert kas.order == ["prompt"] * TRANSIENT_RETRIES + ["job", "prompt", "prompt"]
    assert kas.models == ["fallback-model"]
    assert kas.history[-1].startswith(STEER_POSSIBLY_DELIVERED_NOTE)


def _stop(slot, _sessions):
    slot._stopping = True
    slot._stopping = False


def _channel_stop(slot, sessions):
    sessions.note_stop(effective_session_key(slot))


@pytest.mark.asyncio
@pytest.mark.parametrize("press", [_stop, _channel_stop])
@pytest.mark.parametrize("when", ["at-its-start", "during-it", "as-the-retry-starts"])
async def test_a_stop_from_the_jobs_turn_on_ends_the_failed_message_too(
    tmp_path, monkeypatch, when: str, press
):
    """The person stops the chat, and the message that waits is what they wait for. A first
    Stop keeps the queue, so only the replay ledger tells the retry of it: at the drain, and
    once more as the retry's turn starts."""
    kas = _JobEndsInTheWait(attempt=1, kept=True)
    sessions = SessionManager(KiroCrewConfig(), provider_factory=MagicMock())
    sessions.keep_stops_recordable("dashboard:s1")
    if when == "at-its-start":
        spawn = chat_runner._spawn_agent_turn
        monkeypatch.setattr(
            chat_runner,
            "_spawn_agent_turn",
            lambda state, slot: (spawn(state, slot), press(slot, sessions)),
        )
    elif when == "during-it":
        kas.in_the_wake = lambda: press(kas.slot, sessions)
    else:
        refresh = chat_runner._refresh_genuine_turn_allowances

        async def _late(slot, *args, **kwargs):
            if "job" in kas.order:
                press(slot, sessions)
            await refresh(slot, *args, **kwargs)

        monkeypatch.setattr(chat_runner, "_refresh_genuine_turn_allowances", _late)

    slot = await _run(tmp_path, monkeypatch, kas, sessions=sessions)

    assert kas.order.count("prompt") == 1
    assert slot._queue == []
    assert not slot.replays.armed(ReplayFamily.ENGINE_RETRY)
    notices = [m["content"] for m in slot.messages if m.get("role") == "notice"]
    assert notices == ["ℹ️ Auto-continue cancelled — the turn was stopped, nothing was run."]
    # The next message gets the whole retry budget.
    if when == "during-it":
        assert slot._transient_5xx_retries == 0


async def _run_now(kas: _JobEndsInTheWait, sessions, queue_id: str, *, until=None) -> None:
    """A Run now of *queue_id* in the job's turn, through the claim and the stop both doors
    share. The session's stop is answered at once, or only when *until* is set."""
    state, slot = kas.state, kas.slot
    sent = asyncio.Event()

    async def _stop_turn(key, *, on_soft, **_kw):
        sessions.note_stop(key)
        sent.set()
        if until is not None:
            await until.wait()
        await on_soft()
        return "soft"

    state.sessions.stop_turn = _stop_turn
    claim = chat_handlers._claim_run_now(slot)
    assert slot.queue_promote_by_id(queue_id)
    press = asyncio.ensure_future(
        chat_handlers._interrupt_claimed_turn(state, slot, effective_session_key(slot), claim, {})
    )
    kas.presses.append(press)
    await (press if until is None else sent.wait())


@pytest.mark.asyncio
@pytest.mark.parametrize("answered", [True, False], ids=["stop-answered", "stop-still-awaited"])
@pytest.mark.parametrize("card", ["its-own", "another"])
async def test_a_run_now_in_the_jobs_turn_does_not_drop_the_failed_message(
    tmp_path, monkeypatch, card: str, answered: bool
):
    """Run now ends the running turn as a Stop does and moves the same counts, but the person
    asked for a message, not for none. The job's turn can end and drain the queue while the
    session's stop is still awaited."""
    kas = _JobEndsInTheWait(attempt=1, kept=True)
    sessions = SessionManager(KiroCrewConfig(), provider_factory=MagicMock())
    sessions.keep_stops_recordable("dashboard:s1")
    until = None if answered else asyncio.Event()
    if until is not None:
        # Answered only once the queue has gone on past the job's turn.
        prompt = kas._note_turn
        monkeypatch.setattr(
            kas, "_note_turn", lambda: (prompt(), "job" in kas.order and until.set())
        )

    async def _press():
        chosen = kas.slot._queue[0]["id"]
        if card == "another":
            chosen = kas.slot.queue_append("the other message", directive_user_origin=True)
        await _run_now(kas, sessions, chosen, until=until)

    kas.in_the_wake = _press
    slot = await asyncio.wait_for(_run(tmp_path, monkeypatch, kas, sessions=sessions), 30)

    sent = [text for text in kas.history if "hello" in text or "the other message" in text]
    first, *rest = sent[1:]
    if card == "its-own":
        assert "hello" in first and rest == []
    else:
        assert "the other message" in first
        assert len(rest) == 1 and "hello" in rest[0]
    assert slot._queue == []
    assert not [m for m in slot.messages if "Auto-continue cancelled" in str(m.get("content"))]


@pytest.mark.asyncio
@pytest.mark.parametrize("press", [_stop, _channel_stop])
async def test_a_stop_after_a_run_now_still_ends_the_failed_message(tmp_path, monkeypatch, press):
    kas = _JobEndsInTheWait(attempt=1, kept=True)
    sessions = SessionManager(KiroCrewConfig(), provider_factory=MagicMock())
    sessions.keep_stops_recordable("dashboard:s1")

    async def _press():
        await _run_now(kas, sessions, kas.slot._queue[0]["id"])
        press(kas.slot, sessions)

    kas.in_the_wake = _press
    slot = await _run(tmp_path, monkeypatch, kas, sessions=sessions)

    assert kas.order.count("prompt") == 1
    assert slot._queue == []
    notices = [m["content"] for m in slot.messages if m.get("role") == "notice"]
    assert notices == ["ℹ️ Auto-continue cancelled — the turn was stopped, nothing was run."]


def _retry_waits(monkeypatch, state, slot, **marks) -> str:
    """The failed turn's own retry at the head, with a job's turn started before it."""
    qid = slot.queue_insert(
        0,
        "the message",
        kind=SYNTHETIC_RECOVERY_KIND,
        meta={TURN_ACTOR_META_KEY: "user", chat_runner._RECOVERY_TURN_META_KEY: "t1"},
    )
    slot._queue[0].update(marks)
    wake = object()
    monkeypatch.setattr(chat_runner, "_waiting_job_wake", lambda *_a: wake)
    monkeypatch.setattr(chat_runner, "_spawn_agent_turn", lambda *_a: None)
    assert chat_runner._start_waiting_job_wake(state, slot, ("user", "t1")) is True
    return qid


@pytest.mark.parametrize("unread", [True, False])
def test_a_stop_never_drops_a_subagents_result_the_model_has_not_read(
    tmp_path, monkeypatch, unread: bool
):
    state = _TransientSuite._make_state(tmp_path, monkeypatch)
    slot = state.get_or_create_slot("s1")
    marks = {chat_runner._REPLAYS_COMPLETION_KEY: True} if unread else {}
    qid = _retry_waits(monkeypatch, state, slot, **marks)

    assert slot.replays.entry_ids(ReplayFamily.ENGINE_RETRY) == (() if unread else (qid,))


def test_a_retry_that_has_a_record_keeps_what_it_was_charged(tmp_path, monkeypatch):
    state = _TransientSuite._make_state(tmp_path, monkeypatch)
    slot = state.get_or_create_slot("s1")
    arm = slot.replays.arm
    insert = slot.queue_insert

    def _charged(*args, **kwargs):
        qid = insert(*args, **kwargs)
        arm(
            ReplayFamily.ENGINE_RETRY,
            entry_id=qid,
            session_key="",
            stop_gen=0,
            session_stop_gen=0,
            charged="_acp_pipe_death_retries",
        )
        return qid

    monkeypatch.setattr(type(slot), "queue_insert", lambda _s, *a, **kw: _charged(*a, **kw))
    qid = _retry_waits(monkeypatch, state, slot)

    assert slot.replays.take_charge(qid) == "_acp_pipe_death_retries"


def _waiting_slot(monkeypatch, *, kas: bool = True):
    handle = SimpleNamespace(_agent_turn_start=object())
    monkeypatch.setattr(dash_bt, "is_kas_wake_slot", lambda _state, _slot: kas)
    monkeypatch.setattr(bt, "_session_client", lambda provider: provider)
    provider = SimpleNamespace(
        _handle=handle, agent_turn_pending=lambda: handle._agent_turn_start is not None
    )
    state = SimpleNamespace(
        sessions=SimpleNamespace(get_provider=lambda _key: provider),
        broadcast_ws=MagicMock(),
    )
    slot = SimpleNamespace(key="s1", linked_session_key="", _queue=[{"content": "next"}])
    slot._job_wake_read = None
    return state, slot, handle


def test_one_wake_holds_the_queue_once(monkeypatch):
    # A turn that could not be admitted ends with the job's frames unread. Holding the
    # queue for the same wake again would start that turn forever. A session that was
    # loaded again counts its wakes from one, so the frame says which wake it is.
    state, slot, handle = _waiting_slot(monkeypatch)
    started: list[object] = []
    ended: list[object] = []
    monkeypatch.setattr(chat_runner, "_spawn_agent_turn", lambda *a: started.append(a))
    monkeypatch.setattr(chat_runner, "_mark_turn_end", ended.append)

    assert chat_runner._start_waiting_job_wake(state, slot, ("user", "t1")) is True
    assert chat_runner._start_waiting_job_wake(state, slot, ("user", "t1")) is False
    handle._agent_turn_start = object()
    assert chat_runner._start_waiting_job_wake(state, slot, ("", "")) is True
    assert len(started) == 2
    assert ended == [slot]  # the turn that ended had no retry at the head


@pytest.mark.parametrize("case", ["empty-queue", "not-kas", "unreadable", "none-waits"])
def test_the_queue_goes_on_when_no_jobs_turn_waits(monkeypatch, case: str):
    state, slot, handle = _waiting_slot(monkeypatch, kas=case != "not-kas")
    if case == "empty-queue":
        slot._queue = []  # the turn's own watch starts it
    elif case == "none-waits":
        handle._agent_turn_start = None
    elif case == "unreadable":
        monkeypatch.setattr(bt, "_session_client", MagicMock(side_effect=RuntimeError("gone")))
    monkeypatch.setattr(
        chat_runner, "_spawn_agent_turn", MagicMock(side_effect=AssertionError("started"))
    )

    assert chat_runner._start_waiting_job_wake(state, slot, ("user", "t1")) is False


@pytest.mark.asyncio
async def test_a_job_that_ends_during_the_drain_keeps_its_turn(tmp_path, monkeypatch):
    """The drain reads files before it takes an entry, and a job can end meanwhile."""
    from kiro_crew.dashboard import webhook_queue

    state = _TransientSuite._make_state(tmp_path, monkeypatch)
    slot = state.get_or_create_slot("s1")
    slot.queue_append("next")
    wake: list[object] = []

    async def _read(_slot):
        wake.append(object())
        return {}

    started = MagicMock()
    monkeypatch.setattr(webhook_queue, "read_connections", _read)
    monkeypatch.setattr(chat_runner, "_waiting_job_wake", lambda *_a: wake[0] if wake else None)
    monkeypatch.setattr(chat_runner, "_spawn_agent_turn", started)

    assert await chat_runner._start_next_queued_turn(state, slot) is True
    started.assert_called_once()
    assert [item["content"] for item in slot._queue] == ["next"]


@pytest.mark.asyncio
async def test_a_card_a_person_runs_now_does_not_wait_for_the_jobs_turn(tmp_path, monkeypatch):
    state = _TransientSuite._make_state(tmp_path, monkeypatch)
    slot = state.get_or_create_slot("s1")
    card = slot.queue_append("this one now")
    ran: list[str] = []

    async def _turn(_state, _slot, prompt, **_kw):
        ran.append(prompt)

    wake = MagicMock(side_effect=AssertionError("the job's turn was asked for"))
    monkeypatch.setattr(chat_runner, "_run_chat", _turn)
    monkeypatch.setattr(chat_runner, "_start_waiting_job_wake", wake)

    assert await chat_runner._start_next_queued_turn(state, slot, required_queue_id=card) is True
    await slot.task
    assert ran == ["this one now"]


@pytest.mark.asyncio
@pytest.mark.parametrize("waits", [True, False])
async def test_a_synthesis_waits_for_the_jobs_turn(tmp_path, monkeypatch, waits: bool):
    state = _TransientSuite._make_state(tmp_path, monkeypatch)
    slot = state.get_or_create_slot("s1")
    state.subagents = MagicMock()
    slot._pending_synthesis = True
    launched = MagicMock()
    verdict = AsyncMock(return_value=chat_runner.SYNTHESIS_CLEAR)
    monkeypatch.setattr(chat_runner, "synthesis_fire_verdict", verdict)
    monkeypatch.setattr(chat_runner, "_drop_single_turn_synthesis", lambda _slot: False)
    monkeypatch.setattr(chat_runner, "_launch_synthesis", launched)
    monkeypatch.setattr(
        chat_runner, "_waiting_job_wake", lambda _state, _slot: object() if waits else None
    )

    await chat_runner._finish_queue_cycle(state, slot)

    assert launched.called is not waits
    assert slot._pending_synthesis is True  # the job's turn ends with it still armed
