"""A cron run goes on from a turn its background job's end started and that failed.

KAS starts no turn again for that end (a rate limit, a short network cut), so the run
sends ``background_settle.FAILED_WAKE_PROMPT`` in the same session, as a chat, a
``spawn_run`` run and a native Slack thread do, and its outcome is the run's. These tests
drive the real cron callback with the engine's stream scripted.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from cron_gateway_integration_helpers import _make_llm_job
from test_gateway_cron_turn import _Fire

from kiro_crew.acp.types import EVENT_TEXT_CHUNK, AcpEvent
from kiro_crew.agent_sdk import background_settle as settle
from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.agent_sdk import held_job_notices
from kiro_crew.slack import gateway as gw_mod

_FAILED = held_job_notices.STOP_FAILED


class _Run:
    """One cron run whose session has background jobs on, its turns read from *script*.

    A row of *script* is ``(text, stop reason)``, or an exception the turn raises; the
    first is the job's own prompt. ``turns`` keeps what each turn was: ``None`` for one
    the engine started, else the prompt sent.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch, script: list[Any], wakes: int = 1) -> None:
        self.fire = _Fire(monkeypatch)
        self.turns: list[str | None] = []
        self.owed = False
        rows = iter(script)
        left = [wakes]

        async def _stream(_client: Any, msg: str, *, on_chunk: Any, on_complete: Any, **kw: Any):
            self.turns.append(None if kw.get("agent_started") else msg)
            row = next(rows)
            if isinstance(row, BaseException):
                raise row
            text, stop = row
            on_chunk(text)
            on_complete(SimpleNamespace(stop_reason=stop))
            return text

        async def _next_wake(*_a: Any) -> str:
            if not left[0]:
                return settle.IDLE
            left[0] -= 1
            return settle.WAKE

        async def _stop_running(*_a: Any, **_kw: Any) -> tuple[list[str], list[str]]:
            return [], []

        monkeypatch.setattr(gw_mod, "stream_and_collect", _stream)
        monkeypatch.setattr(settle, "track", lambda *_a: True)
        monkeypatch.setattr(settle, "has_work", lambda *_a: True)
        monkeypatch.setattr(settle, "lost_note", lambda *_a: "")
        monkeypatch.setattr(settle, "begin_wake", lambda *_a: None)
        monkeypatch.setattr(settle, "next_wake", _next_wake)
        monkeypatch.setattr(settle, "stop_running", _stop_running)
        monkeypatch.setattr(settle, "FAILED_WAKE_SETTLE_SECS", 0.0)
        monkeypatch.setattr(bt, "provider_session", lambda _p: ("sid-cron", bt.BACKEND_KAS))
        monkeypatch.setattr(held_job_notices, "has_owed", lambda _sid: self.owed)

    async def go(self) -> Any:
        self.job = _make_llm_job()
        try:
            return await self.fire.fire(self.job)
        except Exception as exc:  # noqa: BLE001 -- a failed run raises its verdict
            return exc


@pytest.mark.asyncio
async def test_a_failed_job_turn_is_gone_on_from_and_the_run_ends_well(monkeypatch) -> None:
    run = _Run(monkeypatch, [("started", "end_turn"), ("half", _FAILED), ("all done", "end_turn")])

    result = await run.go()

    assert run.turns[1:] == [None, settle.FAILED_WAKE_PROMPT]
    assert result == "started\n\nhalf\n\nall done"


@pytest.mark.asyncio
@pytest.mark.parametrize("last", [("cut again", _FAILED), RuntimeError("the engine exited")])
async def test_when_the_prompt_that_goes_on_fails_too_the_run_fails_and_keeps_its_text(
    monkeypatch, last
) -> None:
    run = _Run(monkeypatch, [("started", "end_turn"), ("half", _FAILED), last])

    result = await run.go()

    assert run.turns[1:] == [None, settle.FAILED_WAKE_PROMPT]
    said = f"{result} {run.job.last_result}"
    assert "Stopped early" in said and "half" in said
    assert last[0] in said if isinstance(last, tuple) else "the engine exited" in said


@pytest.mark.asyncio
async def test_another_jobs_waiting_turn_is_read_before_any_prompt_is_sent(monkeypatch) -> None:
    run = _Run(
        monkeypatch,
        [("started", "end_turn"), ("half", _FAILED), ("both told", "end_turn")],
        wakes=2,
    )
    run.fire.client.agent_turn_pending = lambda: len(run.turns) == 2

    result = await run.go()

    assert run.turns[1:] == [None, None]
    assert result == "started\n\nhalf\n\nboth told"


@pytest.mark.asyncio
async def test_a_job_turn_that_ends_well_with_a_notice_still_owed_is_gone_on_from(
    monkeypatch,
) -> None:
    run = _Run(
        monkeypatch, [("started", "end_turn"), ("one told", "end_turn"), ("both", "end_turn")]
    )
    run.owed = True

    assert await run.go() == "started\n\none told\n\nboth"
    assert run.turns[1:] == [None, settle.FAILED_WAKE_PROMPT]


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", ["end_turn", "cancelled", "max_tokens"])
async def test_a_job_turn_that_ends_any_other_way_sends_no_prompt(monkeypatch, stop) -> None:
    run = _Run(monkeypatch, [("started", "end_turn"), ("told", stop)])

    await run.go()

    assert run.turns[1:] == [None]


@pytest.mark.asyncio
async def test_a_prompt_that_goes_on_keeps_what_it_streamed_when_the_deadline_cuts_it() -> None:
    stall, seen = asyncio.Event(), asyncio.Event()

    class _Provider:
        async def stream(self, _message: str, **_kw: Any):
            yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="the build passed")
            seen.set()
            await stall.wait()

    read = asyncio.ensure_future(
        gw_mod._cron_stream_with_posttoken_resume(
            _Provider(), "go on", job_name="t1", directive_refusals=[], in_wait=True
        )
    )
    await asyncio.wait_for(seen.wait(), 30)
    read.cancel()
    with pytest.raises(asyncio.CancelledError) as cut:
        await read
    assert getattr(cut.value, "partial_output", "") == "the build passed"
