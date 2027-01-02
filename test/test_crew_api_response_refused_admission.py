"""A ``POST /v1/responses`` turn that fair admission refuses, with a message queued behind it.

The request's turn never ran, so the request is ``failed`` with the capacity note. The
queued message runs on the same session, and its reply stays there.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import re
import time
from types import SimpleNamespace
from typing import Any

import pytest
from test_crew_api_response_cancel import _cancel
from test_crew_api_response_stream import _ask_stream
from test_crew_api_response_usage import _Stats, engine  # noqa: F401 -- fixture
from test_crew_api_responses import AS_OWNER, ASK, PATH, _ask, _hermetic_home, client  # noqa: F401
from test_crew_api_responses_background import BACKGROUND, _ends, _read
from test_crew_api_responses_json_schema import ASKED, GOOD, _text, _turn

from kiro_crew.acp.client import AcpError
from kiro_crew.acp.types import STOP_REASON_END_TURN, TurnUsage
from kiro_crew.dashboard import crew_api_response_answer as answer
from kiro_crew.dashboard import crew_api_response_cancel as cancel
from kiro_crew.dashboard import crew_api_responses as responses
from kiro_crew.dashboard import turn_credit_cap
from kiro_crew.dashboard.crew_api_approvals import gateway_approval_index
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent
from kiro_crew.shared_crew import turn_gate
from kiro_crew.shared_crew.admission import ReasonCode
from kiro_crew.testing.wait import async_wait_until

QUEUED = "and the owner's other question"
THEIRS = "the answer to the other question"
#: A wait that is always used up, or only makes a look come sooner: no result depends on it.
_SHORT = 0.05  # flake-ok: nothing is asserted on elapsed time


def _refuse_the_request(
    client,  # noqa: F811
    engine,  # noqa: F811
    monkeypatch,
    *,
    fails: bool = False,
    gate: asyncio.Event | None = None,  # noqa: F811
):
    """Refuse the request's own turn, with a message queued meanwhile; admit that one.

    A *gate* holds the queued message's turn until it is set.
    """
    seen = SimpleNamespace(slot=None, ran=[])

    async def _admit(**kwargs: Any):
        if QUEUED in kwargs["text"]:
            return None
        (seen.slot,) = [s for k, s in client.state._slots.items() if k.startswith("resp-")]
        seen.slot.queue_append(QUEUED)
        return SimpleNamespace(rejected=True, reason=ReasonCode.CREW_ACTIVE_LIMIT)

    async def _prompt(message: Any):
        seen.ran.append(str(message))
        if gate is not None:
            await asyncio.wait_for(gate.wait(), 30)
        engine.last_prompt_stats = _Stats(TurnUsage(credits=1.0))
        if fails:
            raise AcpError("the other message's error")
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text=THEIRS)
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN)

    monkeypatch.setattr(turn_gate, "admit_turn", _admit)
    engine.stream = engine.stream_command = _prompt
    return seen


def _assert_refused(response: dict[str, Any], seen: Any, *, fails: bool) -> None:
    assert response["status"] == "failed", json.dumps(response)
    assert "Crew capacity" in response["error"]["message"], json.dumps(response)
    assert "other" not in json.dumps([response["output"], response["error"]])
    # The queued message ran, once, and what it ended on stayed in the session.
    assert sum(QUEUED in sent for sent in seen.ran) >= 1
    rows = json.dumps([row.get("content") for row in seen.slot.messages])
    assert ("the other message's error" if fails else THEIRS) in rows


@pytest.mark.asyncio
@pytest.mark.parametrize("fails", [False, True], ids=["replies", "errors"])
async def test_the_answer_is_the_refusal(client, engine, monkeypatch, fails) -> None:  # noqa: F811
    seen = _refuse_the_request(client, engine, monkeypatch, fails=fails)
    _response, body = await _ask(client, ASK)
    _assert_refused(body, seen, fails=fails)


@pytest.mark.asyncio
@pytest.mark.parametrize("fails", [False, True], ids=["replies", "errors"])
async def test_the_stream_sends_nothing_of_the_queued_turn(
    client, engine, monkeypatch, fails  # noqa: F811
) -> None:
    seen = _refuse_the_request(client, engine, monkeypatch, fails=fails)
    _response, sent = await _ask_stream(client, {**ASK, "stream": True})
    assert sent[-1]["type"] == "response.failed"
    _assert_refused(sent[-1]["response"], seen, fails=fails)
    assert "other" not in json.dumps(sent)


@pytest.mark.asyncio
async def test_a_background_turn_is_read_back_as_the_refusal(
    client, engine, monkeypatch  # noqa: F811
) -> None:
    seen = _refuse_the_request(client, engine, monkeypatch)
    _response, queued = await _ask(client, BACKGROUND)
    await async_wait_until(_ends, off_loop=True)
    body = await _read(client, queued["id"])
    _assert_refused(body, seen, fails=False)


@pytest.mark.asyncio
async def test_a_caller_who_leaves_does_not_stop_the_queued_message(
    client, engine, monkeypatch  # noqa: F811
) -> None:
    """The request's turn never ran, so there is nothing of the caller's left to stop."""
    seen = _refuse_the_request(client, engine, monkeypatch)
    monkeypatch.setattr(answer, "_client_gone", lambda request: seen.slot is not None)
    _response, body = await _ask(client, ASK)
    _assert_refused(body, seen, fails=False)


@pytest.mark.asyncio
async def test_a_stream_reader_who_leaves_does_not_stop_the_queued_message(
    client, engine, monkeypatch  # noqa: F811
) -> None:
    gate = asyncio.Event()
    seen = _refuse_the_request(client, engine, monkeypatch, gate=gate)
    write = responses.write_sse_or_abort

    async def _lost(request: Any, resp: Any, frame: bytes) -> None:
        # The opening events leave; the reader is gone by the first keepalive.
        if not frame.startswith(b": keepalive"):
            return await write(request, resp, frame)
        gate.set()
        raise ConnectionResetError

    monkeypatch.setattr(responses, "write_sse_or_abort", _lost)
    monkeypatch.setattr(answer, "WAKE_SECS", _SHORT)  # flake-ok: no time assert
    response = await client.post(PATH, json={**ASK, "stream": True}, headers=AS_OWNER)
    sent = await response.text()
    response_id = next(iter(re.findall(r"resp_[0-9a-f]{32}", sent)))
    _assert_refused(await _read(client, response_id), seen, fails=False)


@pytest.mark.asyncio
async def test_a_cancel_does_not_stop_the_queued_message(
    client, engine, monkeypatch  # noqa: F811
) -> None:
    gate = asyncio.Event()
    seen = _refuse_the_request(client, engine, monkeypatch, gate=gate)
    monkeypatch.setattr(
        cancel, "native_cancel_ack_timeout_secs", lambda: _SHORT
    )  # flake-ok: no time assert
    _response, queued = await _ask(client, BACKGROUND)
    await async_wait_until(lambda: bool(seen.ran), off_loop=False)
    await _cancel(client, queued["id"])
    gate.set()
    await async_wait_until(_ends, off_loop=True)
    _assert_refused(await _read(client, queued["id"]), seen, fails=False)


@pytest.mark.asyncio
async def test_a_result_handed_in_before_the_refused_continuation_is_given(
    client, monkeypatch  # noqa: F811
) -> None:
    turn = _turn(client, monkeypatch, [GOOD])

    async def _then_refused(state: Any, slot: Any, message: str, **kwargs: Any) -> None:
        turn_credit_cap.note_not_started(slot, {"_capped_request": True}, "not admitted")
        await turn(state, slot, message, **kwargs)

    monkeypatch.setattr(responses, "_run_chat", _then_refused)
    _response, body = await _ask(client, {**ASKED, "crew": {"max_credits": 5}})
    assert body["status"] == "completed", json.dumps(body)
    assert json.loads(_text(body)) == GOOD


@pytest.mark.asyncio
async def test_a_refusal_while_the_cancel_reads_its_file_stops_nothing(
    client, engine, monkeypatch  # noqa: F811
) -> None:
    gate, refuse, ran = asyncio.Event(), asyncio.Event(), asyncio.Event()
    seen = _refuse_the_request(client, engine, monkeypatch, gate=gate)
    refusing, prompt = turn_gate.admit_turn, engine.stream

    async def _later(**kwargs: Any):
        if QUEUED not in kwargs["text"]:
            await asyncio.wait_for(refuse.wait(), 30)
        return await refusing(**kwargs)

    async def _prompt(message: Any):
        ran.set()
        async for event in prompt(message):
            yield event

    monkeypatch.setattr(turn_gate, "admit_turn", _later)
    engine.stream = engine.stream_command = _prompt
    monkeypatch.setattr(
        cancel, "native_cancel_ack_timeout_secs", lambda: _SHORT
    )  # flake-ok: no time assert
    _response, queued = await _ask(client, BACKGROUND)
    index = gateway_approval_index(client.state)
    load, loop = index.load, asyncio.get_running_loop()

    async def _load() -> None:
        loop.call_soon(refuse.set)
        await async_wait_until(ran.is_set, off_loop=False)
        await load()

    monkeypatch.setattr(index, "load", _load)
    await _cancel(client, queued["id"])
    gate.set()
    await async_wait_until(_ends, off_loop=True)
    _assert_refused(await _read(client, queued["id"]), seen, fails=False)


@pytest.mark.asyncio
async def test_a_stream_is_kept_alive_while_the_queued_message_runs(
    client, engine, monkeypatch  # noqa: F811
) -> None:
    gate = asyncio.Event()
    seen = _refuse_the_request(client, engine, monkeypatch, gate=gate)
    write = responses.write_sse_or_abort

    async def _watched(request: Any, resp: Any, frame: bytes) -> None:
        if frame.startswith(b": keepalive"):
            gate.set()
        await write(request, resp, frame)

    monkeypatch.setattr(responses, "write_sse_or_abort", _watched)
    # Longer than the gate waits, on a clock that passes it at each look: only the
    # clock can send the keepalive that lets the queued message go on.
    monkeypatch.setattr(answer, "WAKE_SECS", 600)  # flake-ok: no time assert
    clock = itertools.count(1000, 1000)
    fake = SimpleNamespace(**{**vars(time), "monotonic": lambda: next(clock)})
    monkeypatch.setattr(responses, "time", fake)
    _response, sent = await _ask_stream(client, {**ASK, "stream": True})
    _assert_refused(sent[-1]["response"], seen, fails=False)


@pytest.mark.asyncio
async def test_a_result_given_after_the_refusal_still_says_the_output_was_cut(
    client, monkeypatch  # noqa: F811
) -> None:
    turn = _turn(client, monkeypatch, [GOOD])
    monkeypatch.setattr(answer.Feed, "bounded", property(lambda self: "max_output_tokens"))

    async def _then_refused(state: Any, slot: Any, message: str, **kwargs: Any) -> None:
        turn_credit_cap.note_not_started(slot, {"_capped_request": True}, "not admitted")
        await turn(state, slot, message, **kwargs)

    monkeypatch.setattr(responses, "_run_chat", _then_refused)
    _response, body = await _ask(client, {**ASKED, "crew": {"max_credits": 5}})
    assert body["status"] == "incomplete", json.dumps(body)


@pytest.mark.parametrize(
    ("told", "now", "left"),
    [(None, 100.0, 15.0), (100.0, 114.0, 1.0), (100.0, 140.0, 0.0)],
    ids=["no-keepalive-yet", "one-second-before-due", "overdue"],
)
def test_no_wait_outlasts_the_next_keepalive(told, now, left) -> None:
    assert answer.WAKE_SECS == 15
    assert answer._look_secs(told, now) == left
