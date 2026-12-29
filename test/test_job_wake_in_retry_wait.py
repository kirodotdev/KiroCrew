"""A background job that ends while a failed prompt waits for its retry keeps its turn.

KAS starts a turn of its own when a job ends in a session where no turn runs, and a new
prompt cancels that turn. A chat whose prompt was throttled waits some seconds before it
sends the prompt again, so a job that ends in that wait has its turn open with nobody
reading it. The queue lets that turn go first: re-sent, the prompt would cancel it and
the step the agent takes once the job ended would never happen.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from test_dashboard_chat import TestRunChatTransientRetry as _TransientSuite
from test_dashboard_chat_transient_throttle import _THROTTLE_FRAME, _KasHistory

from kiro_crew.acp.client import AcpError
from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.dashboard import background_tasks as dash_bt
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard.chat import _run_chat
from kiro_crew.dashboard.chat_utils import _POSTTOKEN_RECOVER_MSG
from kiro_crew.llm_helpers import TRANSIENT_RETRIES
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent

#: The continuation's body: its marker line is the runner's own and is not sent as is.
_CONTINUATION = _POSTTOKEN_RECOVER_MSG.split("\n", 1)[1]


class _JobEndsInTheWait(_KasHistory):
    """A session whose background job ends as the failed prompt number *attempt* is dropped.

    ``kept``: the job's turn began before the rewind, so the engine keeps the prompt.
    """

    def __init__(self, *, attempt: int, kept: bool) -> None:
        super().__init__(failures=attempt, frame=_THROTTLE_FRAME)
        self.attempt, self.kept = attempt, kept
        self.waiting = False
        self.order: list[str] = []

    async def stream(self, msg):
        assert not self.waiting, "a prompt was sent over the job's turn, which cancels it"
        self.order.append("prompt")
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
        self.order.append("job")
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="the job is done, next step taken")
        yield LLMEvent(kind=EVENT_COMPLETE)


async def _run(tmp_path, monkeypatch, kas: _JobEndsInTheWait):
    state = _TransientSuite._make_state(tmp_path, monkeypatch)
    client = _TransientSuite._client(kas.stream)
    client.discard_unanswered_prompt = AsyncMock(side_effect=kas.discard_unanswered_prompt)
    client.agent_turn_pending = MagicMock(side_effect=lambda: kas.waiting)
    client.stream_unsolicited = MagicMock(side_effect=kas.wake)
    client.set_model = AsyncMock(side_effect=lambda model: setattr(client, "served_model", model))
    client._client = client
    client.last_prompt_stats = None
    _TransientSuite._wire_sessions(state, client)
    state.sessions.get_provider = MagicMock(return_value=client)
    monkeypatch.setattr(dash_bt, "is_kas_wake_slot", lambda _state, _slot: True)
    monkeypatch.setattr(bt, "provider_session", lambda _provider: ("sess", bt.BACKEND_KAS))
    monkeypatch.setattr(bt, "provider_job_wake_seq", lambda _provider: (1, 0))
    monkeypatch.setattr(chat_runner, "_agent_fallback_chain", lambda: ("fallback-model",))
    monkeypatch.setattr(chat_runner, "transient_retry_delay", lambda _attempt: 0.0)
    slot = state.get_or_create_slot("s1")
    slot._titled = True
    with patch("kiro_crew.dashboard.chat_runner._recovery_delay", new=AsyncMock()):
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
    # One copy of the prompt either way. The engine still held it when the job's turn
    # read the history: the model is told to go on, not asked the same thing again.
    assert kas.copies("hello") == 1, kas.history
    assert (_CONTINUATION in kas.history[-1]) is kept
    replies = [m["content"] for m in slot.messages if m.get("role") == "assistant"]
    assert replies == ["the job is done, next step taken", "ok-result"]
    assert slot._queue == []


def _waiting_slot(monkeypatch, *, wake: tuple[int, int] = (1, 0), kas: bool = True):
    seq = [wake]
    monkeypatch.setattr(dash_bt, "is_kas_wake_slot", lambda _state, _slot: kas)
    monkeypatch.setattr(bt, "provider_session", lambda _provider: ("sess", bt.BACKEND_KAS))
    monkeypatch.setattr(bt, "provider_job_wake_seq", lambda _provider: seq[0])
    provider = SimpleNamespace(agent_turn_pending=lambda: True)
    state = SimpleNamespace(sessions=SimpleNamespace(get_provider=lambda _key: provider))
    slot = SimpleNamespace(key="s1", linked_session_key="", _queue=[{"content": "next"}])
    slot._job_wake_read = None
    return state, slot, seq


def test_one_wake_holds_the_queue_once(monkeypatch):
    # A turn that could not be admitted ends with the job's frames unread. Holding the
    # queue for the same wake again would start that turn forever.
    state, slot, seq = _waiting_slot(monkeypatch)
    started: list[object] = []
    monkeypatch.setattr(chat_runner, "_spawn_agent_turn", lambda *a: started.append(a))
    monkeypatch.setattr(chat_runner, "_mark_turn_end", lambda _slot: None)

    assert chat_runner._start_waiting_job_wake(state, slot, "user") is True
    assert chat_runner._start_waiting_job_wake(state, slot, "user") is False
    seq[0] = (2, 1)
    assert chat_runner._start_waiting_job_wake(state, slot, "") is True
    assert len(started) == 2


@pytest.mark.parametrize("case", ["empty-queue", "not-kas", "unreadable"])
def test_the_queue_goes_on_when_no_jobs_turn_waits(monkeypatch, case: str):
    state, slot, _seq = _waiting_slot(monkeypatch, kas=case != "not-kas")
    if case == "empty-queue":
        slot._queue = []  # the turn's own watch starts it
    elif case == "unreadable":
        monkeypatch.setattr(bt, "provider_session", MagicMock(side_effect=RuntimeError("gone")))
    monkeypatch.setattr(
        chat_runner, "_spawn_agent_turn", MagicMock(side_effect=AssertionError("started"))
    )

    assert chat_runner._start_waiting_job_wake(state, slot, "user") is False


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
        chat_runner, "_waiting_job_wake", lambda _state, _slot: ("sess", 1) if waits else None
    )

    await chat_runner._finish_queue_cycle(state, slot)

    assert launched.called is not waits
    assert slot._pending_synthesis is True  # the job's turn ends with it still armed
