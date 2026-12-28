"""``crew.max_credits`` on ``POST /v1/responses``: a soft cap on what one turn is billed.

The engine reports credits when a prompt ends, so the cap keeps a turn from sending its
next prompt and never cuts the running one.
"""

from __future__ import annotations

import asyncio
import functools
import json
import operator
import random
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from test_crew_api_response_stream import _ask_stream
from test_crew_api_response_usage import (  # noqa: F401 -- fixture
    MALFORMED,
    TOKENS,
    TOKENS_GIVEN,
    TRANSIENT,
    _bill,
    _breaks,
    _completes,
    _runs,
    _Stats,
    engine,
)
from test_crew_api_responses import (  # noqa: F401 -- fixtures
    AS_OWNER,
    ASK,
    PATH,
    _ask,
    _contract_error,
    _hermetic_home,
    _Turn,
    _valid,
    client,
)
from test_crew_api_responses_background import BACKGROUND, _ends, _read
from test_crew_api_responses_json_schema import ASKED, GOOD, _ResultTurn, _text

from kiro_crew.acp.client import AcpError
from kiro_crew.acp.types import STOP_REASON_CANCELLED, STOP_REASON_END_TURN, TurnUsage
from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
    ACP_BACKENDS_BILL_CREDITS,
    ACP_BACKENDS_REPORT_USAGE,
)
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.credit_math import add_credits, credits_reached
from kiro_crew.dashboard import crew_api_instance_events as instance_events
from kiro_crew.dashboard import crew_api_responses as responses
from kiro_crew.dashboard import turn_credit_cap
from kiro_crew.dashboard.chat_api.slot_effort import _configured_backend_for_slot
from kiro_crew.dashboard.chat_turn import queue_cycle
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent
from kiro_crew.subagent import SubagentDelivery, SubagentManager
from kiro_crew.subagent_persistence import create_agent_folder, list_orphans, write_result_chunk
from kiro_crew.testing.wait import async_wait_until, await_until

ONE = TurnUsage(credits=1.0)


def _capped(cap: Any, body: dict[str, Any] = ASK) -> dict[str, Any]:
    return {**body, "crew": {"max_credits": cap}}


@pytest.fixture(autouse=True)
def backend(_floor_monkeypatch):
    """The engine a capped turn is judged on; KAS unless a test names another."""
    configured = AsyncMock(return_value=ACP_BACKEND_KAS)
    _floor_monkeypatch.setattr(responses, "_configured_backend_for_slot", configured)
    return configured


def _refuses_before_a_token(engine: Any, usage: TurnUsage) -> Any:  # noqa: F811
    """The engine bills *usage* and fails with nothing said: the retry's own arm."""

    async def play():
        engine.last_prompt_stats = _Stats(usage)
        raise AcpError(TRANSIENT)
        yield  # an async generator

    return play


def _hook_asks(monkeypatch: Any, times: int, hooks: int = 1) -> None:
    """*hooks* Stop hooks that each ask to go on, at the end of the first *times* turns."""
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.hooks import HOOK_EVENT_STOP

    fire = chat_runner._fire
    left = [json.dumps({"decision": "block", "reason": "check the tests"})] * times

    async def _fired(turn: Any, event: str, *args: Any, **kwargs: Any) -> Any:
        if event == HOOK_EVENT_STOP:
            return [left.pop()] * hooks if left else []
        return await fire(turn, event, *args, **kwargs)

    monkeypatch.setattr(chat_runner, "_fire", _fired)


# ── the field ────────────────────────────────────────────────────────────────


def test_the_cap_is_read_and_is_not_an_ignored_parameter() -> None:
    parsed = responses.parse_request(_capped(2))
    assert (parsed.max_credits, type(parsed.max_credits)) == (2.0, float)
    assert parsed.ignored == []
    assert responses.parse_request(ASK).max_credits is None
    assert responses.parse_request({**ASK, "crew": {}}).max_credits is None


@pytest.mark.asyncio
@pytest.mark.parametrize("cap", [0, -1, True, "1", None, [], 10**400])
async def test_a_cap_that_is_not_a_number_above_zero_is_refused(client, cap) -> None:  # noqa: F811
    response, body = await _ask(client, _capped(cap))
    _contract_error(response, body, 400, "invalid_request")
    assert client.turn.entered == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "crew", [None, "x", [], {"workdir": "/x"}, {"max_credits": 1, "workdir": "/x"}]
)
async def test_every_other_crew_field_is_still_refused(client, crew) -> None:  # noqa: F811
    response, body = await _ask(client, {**ASK, "crew": crew})
    _contract_error(response, body, 400, "unsupported_parameter")
    assert client.turn.entered == []


# ── the engine ───────────────────────────────────────────────────────────────


def test_the_engines_that_bill_credits_are_named() -> None:
    assert ACP_BACKENDS_BILL_CREDITS == {ACP_BACKEND_KIRO, ACP_BACKEND_KAS}
    assert ACP_BACKENDS_BILL_CREDITS < ACP_BACKENDS_REPORT_USAGE


@pytest.mark.asyncio
@pytest.mark.parametrize("engine_id", [ACP_BACKEND_CLAUDE, "an-engine-nobody-measured", None])
async def test_an_engine_that_bills_no_credits_refuses_the_cap_and_runs_nothing(
    client, backend, engine_id  # noqa: F811
) -> None:
    if engine_id is None:
        backend.side_effect = RuntimeError("no such engine here")
    else:
        backend.return_value = engine_id
    slots = set(client.state._slots)
    response, body = await _ask(client, _capped(1))
    _contract_error(response, body, 422, "capability_unavailable")
    assert client.turn.entered == [] and set(client.state._slots) == slots
    # Judged on the settings the session would start under.
    assert backend.await_args.args[1] is client.state.sessions._cfg
    # Without a cap the same engine runs the turn, and is not asked about.
    backend.reset_mock()
    _response, body = await _ask(client)
    assert body["status"] == "completed"
    backend.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("settings", ["default", "unknown engine", "unreadable"])
async def test_the_cap_is_judged_on_the_engine_the_settings_name(
    client, backend, settings  # noqa: F811
) -> None:
    """The settings are read as a session start reads them; one that names no engine
    that bills credits refuses the cap, and a request without a cap runs as before."""
    backend.side_effect = _configured_backend_for_slot
    if settings == "unknown engine":
        client.state.sessions._cfg.agent.acp_backend = "an-engine-nobody-knows"
    elif settings == "unreadable":
        client.state.sessions._cfg = SimpleNamespace()
    response, body = await _ask(client, _capped(1))
    if settings == "default":
        assert (response.status, body["status"]) == (200, "completed"), json.dumps(body)
    else:
        _contract_error(response, body, 422, "capability_unavailable")
        assert client.turn.entered == []
    response, body = await _ask(client)
    assert (response.status, body["status"]) == (200, "completed"), json.dumps(body)


# ── the turn ─────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_turn_that_finished_over_its_cap_is_completed(client, engine) -> None:  # noqa: F811
    engine.plays = [_completes(engine, TurnUsage(credits=9.0))]
    _response, body = await _ask(client, _capped(0.5))
    assert (body["status"], body["incomplete_details"]) == ("completed", None), json.dumps(body)
    assert body["usage"] == {"credits": 9.0}


@pytest.mark.asyncio
async def test_a_continuation_past_the_cap_never_runs(
    client, engine, monkeypatch  # noqa: F811
) -> None:
    # Exactly the cap is spent: at it is over it.
    _hook_asks(monkeypatch, 1)
    engine.plays = [_completes(engine, ONE), _completes(engine, ONE)]
    _response, body = await _ask(client, _capped(1))
    assert len(engine.plays) == 1
    assert body["status"] == "incomplete", json.dumps(body)
    assert body["incomplete_details"] == {"reason": "budget_exceeded"}
    assert (body["error"], body["usage"]) == (None, {"credits": 1.0})
    _valid("Response", body)
    read = await (await client.get(f"{PATH}/{body['id']}", headers=AS_OWNER)).json()
    for name in ("status", "incomplete_details", "usage"):
        assert read[name] == body[name]


@pytest.mark.asyncio
@pytest.mark.parametrize("sent", ["first turn", "continuation", "second json_schema"])
@pytest.mark.parametrize("serves", [ACP_BACKEND_CLAUDE, None])
async def test_an_engine_changed_while_waiting_is_sent_nothing(
    client, engine, monkeypatch, sent, serves  # noqa: F811
) -> None:
    """The engine that serves the session is read once it is open; ``None`` names none."""
    changed = None if serves is None else capabilities_for(serves)
    last = _completes(engine, ONE)

    async def changes():
        engine.capabilities = changed
        async for event in last():
            yield event

    if sent == "continuation":
        _hook_asks(monkeypatch, 1)
    if sent == "first turn":
        engine.capabilities = changed
    engine.plays = [last] if sent == "first turn" else [changes, last]
    _response, body = await _ask(client, _capped(5, ASKED if "json" in sent else ASK))
    assert len(engine.plays) == 1
    assert body["status"] == "failed", json.dumps(body)
    assert "reports credits" in body["error"]["message"]
    assert body["usage"] == (None if sent == "first turn" else {"credits": 1.0})


@pytest.mark.asyncio
async def test_the_stream_ends_as_the_answer_does(
    client, engine, monkeypatch  # noqa: F811
) -> None:
    _hook_asks(monkeypatch, 1)
    engine.plays = [_completes(engine, ONE), _completes(engine, ONE)]
    _response, sent = await _ask_stream(client, _capped(1, {**ASK, "stream": True}))
    assert sent[-1]["type"] == "response.incomplete"
    assert sent[-1]["response"]["incomplete_details"] == {"reason": "budget_exceeded"}
    assert len(engine.plays) == 1


@pytest.mark.asyncio
async def test_a_prompt_the_request_named_counts_to_its_cap(
    client, engine, monkeypatch  # noqa: F811
) -> None:
    """``/prompts get`` runs the named prompt in a nested turn: still the request's own."""
    from kiro_crew.dashboard import chat_runner

    monkeypatch.setattr(
        chat_runner, "_resolve_prompt_mention", lambda *_a, **_k: ("the prompt", "ok", "")
    )
    finishes = _completes(engine, ONE)
    held: list[Any] = []

    async def named():
        held.extend(s for key, s in client.state._slots.items() if key.startswith("resp-"))
        async for event in finishes():
            yield event

    engine.plays = [named]
    _response, body = await _ask(client, _capped(1, {**ASK, "input": "/prompts get demo"}))
    assert body["status"] == "completed", json.dumps(body)
    assert turn_credit_cap.reached(held[0]) is True


@pytest.mark.asyncio
async def test_an_attempt_that_failed_before_a_token_is_billed(
    client, engine  # noqa: F811
) -> None:
    engine.plays = [_refuses_before_a_token(engine, ONE)] * 2 + [_completes(engine, ONE)]
    _response, body = await _ask(client)
    assert engine.plays == []
    assert (body["status"], body["usage"]) == ("completed", {"credits": 3.0})


@pytest.mark.asyncio
async def test_a_prompt_the_engine_never_took_adds_nothing(client, engine) -> None:  # noqa: F811
    # The engine still holds the billing of an earlier turn.
    engine.last_prompt_stats = _Stats(TurnUsage(credits=50.0))
    engine.plays = [_breaks(engine, None, TRANSIENT), _completes(engine, ONE)]
    _response, body = await _ask(client, _capped(5))
    assert len(engine.plays) == 1
    assert (body["status"], body["usage"]) == ("failed", None)


@pytest.mark.asyncio
async def test_a_turn_that_failed_over_its_cap_keeps_its_failure(
    client, engine  # noqa: F811
) -> None:
    engine.plays = [_breaks(engine, ONE, MALFORMED)]
    _response, body = await _ask(client, _capped(0.5))
    assert (body["status"], body["incomplete_details"]) == ("failed", None)


@pytest.mark.asyncio
async def test_a_later_turn_of_the_conversation_has_no_cap(client, engine) -> None:  # noqa: F811
    engine.plays = [_completes(engine, ONE)]
    _response, first = await _ask(client, _capped(0.5))
    engine.plays = [_breaks(engine, ONE, TRANSIENT), _completes(engine, ONE)]
    later = {**ASK, "conversation": first["conversation"]["id"]}
    _response, body = await _ask(client, later)
    assert engine.plays == []
    assert (body["status"], body["usage"]) == ("completed", {"credits": 2.0})


# ── the second json_schema attempt ───────────────────────────────────────────


class _Asked(_ResultTurn):
    """Each attempt is billed one credit."""

    async def __call__(self, state: Any, slot: Any, message: str, **kwargs: Any) -> None:
        _bill(slot, ONE)
        own = turn_credit_cap.counts(slot, kwargs.get("_capped_request", False), ())
        turn_credit_cap.note_billed(SimpleNamespace(slot=slot, _counts_to_cap=own), 1.0)
        await super().__call__(state, slot, message, **kwargs)


@pytest.mark.asyncio
async def test_a_turn_over_its_cap_is_not_asked_again_for_its_result(
    client, engine, monkeypatch  # noqa: F811
) -> None:
    engine.plays = [_completes(engine, ONE), _completes(engine, ONE)]
    _response, body = await _ask(client, _capped(1, ASKED))
    assert len(engine.plays) == 1
    assert body["status"] == "incomplete"
    assert body["incomplete_details"] == {"reason": "budget_exceeded"}
    assert body["output"] == []
    turn = _runs(monkeypatch, _Asked([None, GOOD]))
    _response, body = await _ask(client, _capped(1.5, ASKED))
    assert len(turn.entered) == 2 and body["status"] == "completed"


@pytest.mark.asyncio
async def test_a_result_handed_in_over_the_cap_is_given(client, monkeypatch) -> None:  # noqa: F811
    _runs(monkeypatch, _Asked([GOOD]))
    _response, body = await _ask(client, _capped(0.5, ASKED))
    assert body["status"] == "completed" and json.loads(_text(body)) == GOOD


@pytest.mark.asyncio
@pytest.mark.parametrize("ends", ["with no text", "on a transient error"])
@pytest.mark.parametrize("attempt", [1, 2])
@pytest.mark.parametrize("capped", ["at the cap", "under it", "engine changed", None])
async def test_a_result_handed_in_is_given_whatever_the_capped_turn_ended_on(
    client, engine, ends, attempt, capped  # noqa: F811
) -> None:
    """An error is not retried; a turn with no text is asked once more while the cap lasts."""
    from kiro_crew.dashboard import crew_api_structured_output as structured

    async def hands_in():
        (slot,) = [s for key, s in client.state._slots.items() if key.startswith("resp-")]
        turn = structured.turn_of(slot)
        assert turn is not None
        structured.submit(turn, GOOD)
        engine.last_prompt_stats = _Stats(ONE)
        if capped == "engine changed":
            engine.capabilities = capabilities_for(ACP_BACKEND_CLAUDE)
        if ends == "on a transient error":
            raise AcpError(TRANSIENT)
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN, usage=ONE)

    first = [] if attempt == 1 else [_completes(engine, ONE)]
    engine.plays = [*first, hands_in, _completes(engine, ONE)]
    cap = attempt if capped == "at the cap" else 9
    _response, body = await _ask(client, _capped(cap, ASKED) if capped else ASKED)
    sent_again = capped is None or (capped, ends) == ("under it", "with no text")
    assert len(engine.plays) == (0 if sent_again else 1)
    assert (body["status"], body["incomplete_details"]) == ("completed", None), json.dumps(body)
    assert json.loads(_text(body)) == GOOD
    read = await (await client.get(f"{PATH}/{body['id']}", headers=AS_OWNER)).json()
    assert read["status"] == "completed" and json.loads(_text(read)) == GOOD


QUEUED = "also check this"
OTHER = {**GOOD, "reasons": ["the queued message's"]}

#: What the request's own turn does, the cap it is sent with, and what the answer is.
OWN = {
    "succeeds": (["hands in", "ends"], 9, ("completed", None, GOOD)),
    "fails": (["breaks"], 9, ("failed", None, None)),
    "is over its cap": (["ends"], 1, ("incomplete", {"reason": "budget_exceeded"}, None)),
    "hands in on its second attempt": (["ends", "hands in"], 9, ("completed", None, GOOD)),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("queued", ["hands in", "ends", "breaks"])
@pytest.mark.parametrize("own", list(OWN))
async def test_only_the_requests_own_turn_hands_in_its_result(
    client, engine, own, queued  # noqa: F811
) -> None:
    """A message queued behind the request runs on the same session; whatever it hands
    in, the answer is what the request's own turns gave."""
    from kiro_crew.dashboard import crew_api_structured_output as structured

    attempts, cap, (status, details, result) = OWN[own]

    def _slot() -> Any:
        (slot,) = [s for key, s in client.state._slots.items() if key.startswith("resp-")]
        return slot

    async def _play(how: str, hands: Any):
        engine.last_prompt_stats = _Stats(ONE)
        if how == "hands in":
            turn = structured.turn_of(_slot())
            assert turn is not None
            structured.submit(turn, hands)
        if how == "breaks":
            raise AcpError(MALFORMED)
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN, usage=ONE)

    own_left = list(attempts)

    async def _prompt(message: Any):
        if QUEUED in str(message):
            async for event in _play(queued, OTHER):
                yield event
            return
        if len(own_left) == len(attempts):
            _slot().queue_append(QUEUED)
        async for event in _play(own_left.pop(0), GOOD):
            yield event

    engine.stream = engine.stream_command = _prompt
    _response, body = await _ask(client, _capped(cap, ASKED))
    assert (body["status"], body["incomplete_details"]) == (status, details), json.dumps(body)
    if result is not None:
        assert json.loads(_text(body)) == result
    else:
        assert "the queued message's" not in json.dumps(body)


@pytest.mark.asyncio
@pytest.mark.parametrize("error", ["boom", MALFORMED])
async def test_a_queued_messages_error_is_not_the_requests(
    client, engine, error  # noqa: F811
) -> None:
    """The request's first turn gives no result and no error, so its second attempt is
    sent whatever a message queued behind it ended on."""
    from kiro_crew.dashboard import crew_api_structured_output as structured

    own = []

    async def _prompt(message: Any):
        (slot,) = [s for key, s in client.state._slots.items() if key.startswith("resp-")]
        engine.last_prompt_stats = _Stats(ONE)
        if QUEUED in str(message):
            raise AcpError(error)
        own.append(message)
        if len(own) == 1:
            slot.queue_append(QUEUED)
        else:
            turn = structured.turn_of(slot)
            assert turn is not None
            structured.submit(turn, GOOD)
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="Looks fine.")
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN, usage=ONE)

    engine.stream = engine.stream_command = _prompt
    _response, body = await _ask(client, _capped(9, ASKED))
    assert (body["status"], len(own)) == ("completed", 2), json.dumps(body)
    assert json.loads(_text(body)) == GOOD


@pytest.mark.asyncio
async def test_a_second_json_schema_request_waits_for_none_and_gets_a_clear_refusal(
    client, engine  # noqa: F811
) -> None:
    """Only a Crew API request asks for a result, and a second one in the same conversation
    is refused while the first runs, so it never queues behind it without a result."""
    from test_crew_api_conversation_routes import _create

    from kiro_crew.dashboard import crew_api_structured_output as structured

    _response, made = await _create(client)
    entered, release = asyncio.Event(), asyncio.Event()

    async def first():
        (slot,) = [s for key, s in client.state._slots.items() if key.startswith("resp-")]
        entered.set()
        await release.wait()
        turn = structured.turn_of(slot)
        assert turn is not None
        structured.submit(turn, GOOD)
        engine.last_prompt_stats = _Stats(ONE)
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN, usage=ONE)

    engine.plays = [first]
    asked = {**_capped(9, ASKED), "conversation": made["id"]}
    running = asyncio.ensure_future(_ask(client, asked))
    try:
        await await_until(entered, what="the capped request's turn to start")
        response, second = await _ask(client, {**ASKED, "conversation": made["id"]})
        assert (response.status, second["error"]["code"]) == (409, "response_in_progress")
    finally:
        release.set()
    _response, body = await await_until(running, what="the capped request's answer")
    assert body["status"] == "completed" and json.loads(_text(body)) == GOOD


# ── a Stop, and the gate itself ──────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_stop_wins_over_the_cap(client, monkeypatch) -> None:  # noqa: F811
    class _Stopped(_Turn):
        async def __call__(self, state: Any, slot: Any, message: str, **kwargs: Any) -> None:
            slot._credit_stopped = True
            await super().__call__(state, slot, message, **kwargs)

    turn = _runs(monkeypatch, _Stopped())
    turn.stop_reason = STOP_REASON_CANCELLED
    _response, body = await _ask(client, _capped(1))
    assert (body["status"], body["incomplete_details"]) == ("cancelled", None)


def _slot(cap: float | None, spent: float, task: Any = None) -> Any:
    return SimpleNamespace(
        key="resp-stub", _max_credits=cap, _request_credits=spent, _credit_stopped=False, task=task
    )


def _spent(slot: Any, cap: float | None) -> None:
    """The request on *slot* was billed 1 credit, against *cap*; ``None`` is no cap."""
    turn_credit_cap.begin(slot, cap)
    slot._billed_usage, slot._request_credits = ONE, 1.0


def _own_continuation(slot: Any, content: str = "continue") -> str:
    """A continuation that the capped request's own turn queued."""
    meta = {"recoveryTurnId": "t"}
    queue_id = slot.queue_append(content, kind="synthetic_recovery", meta=meta)
    turn_credit_cap.mark_continuation(
        SimpleNamespace(
            slot=slot, _counts_to_cap=True, _reply_flushed=False, _turn_flushed_visible_text=False
        ),
        queue_id,
    )
    return queue_id


@pytest.mark.parametrize(
    ("cap", "spent", "reached"),
    [
        (None, 99.0, False),
        (2.0, 0.0, False),
        (2.0, 1.999999999, False),
        # One step of a float below the cap: the error of a sum, not credit that is left.
        (2.0, 1.9999999999999998, True),
        (2.0, 2.0, True),
        (2.0, 2.0000000000000004, True),
    ],
)
def test_the_cap_is_reached_at_its_amount_to_nine_decimals(cap, spent, reached) -> None:
    assert turn_credit_cap.reached(_slot(cap, spent)) is reached


def test_a_tenth_ten_times_reaches_one() -> None:
    slot = _slot(1.0, 0.0)
    turn = SimpleNamespace(slot=slot, _counts_to_cap=True)
    for _ in range(9):
        turn_credit_cap.note_billed(turn, 0.1)
    assert turn_credit_cap.reached(slot) is False
    turn_credit_cap.note_billed(turn, 0.1)
    assert (slot._request_credits, turn_credit_cap.reached(slot)) == (1.0, True)
    # Added as floats they stay below the cap.
    assert functools.reduce(operator.add, [0.1] * 10) < 1.0


def test_only_an_amount_above_zero_is_counted_and_only_for_the_requests_turn() -> None:
    slot = _slot(1.0, 0.5)
    own = SimpleNamespace(slot=slot, _counts_to_cap=True)
    for amount in (float("nan"), float("inf"), -1.0, 0.0):
        turn_credit_cap.note_billed(own, amount)
    turn_credit_cap.note_billed(SimpleNamespace(slot=slot, _counts_to_cap=False), 9.0)
    turn_credit_cap.note_billed(SimpleNamespace(slot=slot), 9.0)
    assert slot._request_credits == 0.5


def test_a_turn_is_the_requests_when_it_started_it_or_all_it_drained_is_its_own(
    client,  # noqa: F811
) -> None:
    slot = client.state.get_or_create_slot("resp-counts")
    turn_credit_cap.begin(slot, 1.0)
    _own_continuation(slot)
    slot.queue_append("typed by the owner")
    own, typed = slot._queue
    assert turn_credit_cap.counts(slot, True, ()) is True
    assert turn_credit_cap.counts(slot, False, (own,)) is True
    for entries in ((), (typed,), (own, typed)):
        assert turn_credit_cap.counts(slot, False, entries) is False
    turn_credit_cap.begin(slot, None)
    assert turn_credit_cap.counts(slot, True, (own,)) is False


#: Entries that are not the request's own; what another turn queued has no mark.
NOT_OWN = [
    {},
    {"meta": {"recoveryTurnId": "t"}},
    {"kind": "synthetic_recovery", "meta": {"recoveryTurnId": "t"}},
    {"kind": "subagent_completion"},
    {"kind": "workflow_followup"},
    {"kind": "subagent_health_prompt"},
    {"kind": "resource_wake"},
]


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", [*NOT_OWN[:5], None])
async def test_nothing_queued_is_dropped_at_the_cap(
    client, monkeypatch, entry  # noqa: F811
) -> None:
    """The cost that reached the cap came after the entry was queued. ``None`` is the
    request's own continuation; a health prompt and a resource wake have checks of their own."""
    from kiro_crew.dashboard import chat_runner

    ran = AsyncMock()
    monkeypatch.setattr(chat_runner, "_run_chat", ran)
    slot = client.state.get_or_create_slot("resp-queue")
    monkeypatch.setattr(slot, "task", asyncio.current_task())
    if entry is None:
        _own_continuation(slot)
    else:
        slot.queue_append("theirs", **entry)
    _spent(slot, 1.0)
    assert await chat_runner._start_next_queued_turn(client.state, slot) is True
    await async_wait_until(lambda: ran.await_count == 1)
    assert slot._queue == [] and slot._credit_stopped is False


@pytest.mark.asyncio
async def test_a_queued_continuation_the_owner_edited_runs_and_is_not_the_requests(
    client, monkeypatch  # noqa: F811
) -> None:
    from kiro_crew.dashboard import chat_runner

    ran = AsyncMock()
    monkeypatch.setattr(chat_runner, "_run_chat", ran)
    slot = client.state.get_or_create_slot("resp-edited")
    monkeypatch.setattr(slot, "task", asyncio.current_task())
    queue_id = _own_continuation(slot)
    assert turn_credit_cap.counts(slot, False, tuple(slot._queue)) is False  # no cap yet
    _spent(slot, 1.0)
    assert turn_credit_cap.counts(slot, False, tuple(slot._queue)) is True
    assert slot.queue_edit_by_id(queue_id, "what the owner wrote", directive_user_origin=True)
    edited = tuple(slot._queue)
    assert await chat_runner._start_next_queued_turn(client.state, slot) is True
    await async_wait_until(lambda: ran.await_count == 1)
    assert "what the owner wrote" in str(ran.await_args.args[2])
    assert turn_credit_cap.counts(slot, False, edited) is False
    assert slot._credit_stopped is False


@pytest.mark.asyncio
@pytest.mark.parametrize("corrected", [True, False], ids=["corrected", "not corrected"])
@pytest.mark.parametrize("family", ["CONTINUATION", "MODEL_ACCESS", "CONTENT_FILTER"])
async def test_a_continuation_a_correction_replaced_is_no_budget_stop(
    client, monkeypatch, corrected, family  # noqa: F811
) -> None:
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard.chat_utils import _PROMISE_ONLY_CONTINUE_MSG
    from kiro_crew.dashboard.recovery_replays import ReplayFamily

    monkeypatch.setattr(chat_runner, "_run_chat", AsyncMock())
    slot = client.state.get_or_create_slot("resp-corrected")
    _spent(slot, 1.0)
    monkeypatch.setattr(slot, "task", asyncio.current_task())
    queue_id = _own_continuation(slot, _PROMISE_ONLY_CONTINUE_MSG)
    slot.replays.arm(
        ReplayFamily[family],
        entry_id="" if family == "CONTINUATION" else queue_id,
        session_key=slot_history_key(slot),
        stop_gen=slot._stop_generation,
        session_stop_gen=0,
    )
    if corrected:
        slot.queue_append("no, do this instead")
    assert await chat_runner._start_next_queued_turn(client.state, slot) is True
    assert slot._queue == [] and slot._credit_stopped is False
    assert any("cancelled" in m["content"] for m in slot.messages) is corrected


@pytest.mark.asyncio
async def test_tokens_without_credits_never_reach_a_cap(
    client, engine, monkeypatch  # noqa: F811
) -> None:
    _hook_asks(monkeypatch, 1)
    engine.plays = [_completes(engine, TOKENS), _completes(engine, TurnUsage())]
    _response, body = await _ask(client, _capped(0.001))
    assert (body["status"], body["usage"]) == ("completed", TOKENS_GIVEN)


# ── credits add up as decimals ───────────────────────────────────────────────


def test_credits_add_as_the_decimals_the_engine_reports() -> None:
    from kiro_crew.acp._dispatch import sum_credit_values
    from kiro_crew.llm_helpers import _sum_usage

    assert 0.7 + 0.1 < 0.8  # what a float sum would bill
    assert add_credits(0.7, 0.1) == 0.8
    metering = [{"unit": "credit", "value": 0.7}, {"unit": "credit", "value": 0.1}]
    assert sum_credit_values(metering) == 0.8
    assert _sum_usage(TurnUsage(credits=0.7), TurnUsage(credits=0.1)).credits == 0.8
    # A sum past float range keeps the total it had.
    assert add_credits(1e308, 1e308) == 1e308


def test_an_amount_that_is_no_number_neither_raises_nor_reaches_a_cap() -> None:
    inf, nan = float("inf"), float("nan")
    assert add_credits(1.5, nan) == 1.5
    assert add_credits(inf, -inf) == inf  # decimal refuses this sum
    assert credits_reached(nan, 1.0) is False  # and this comparison


#: Three amounts of up to 17 decimals that add up to 0.3, and to less once each sum is a float.
ADD_UP_TO_0_3 = [0.18740028922056384, 0.1, 0.01259971077943616]


def _total(bills: list[float]) -> float:
    return functools.reduce(add_credits, bills, 0.0)


@pytest.mark.parametrize(
    ("bills", "cap", "is_reached"),
    [
        pytest.param(ADD_UP_TO_0_3, 0.3, True, id="exactly-at-the-cap-in-long-decimals"),
        pytest.param([0.1] * 30, 3.0, True, id="exactly-at-the-cap-after-many-sums"),
        pytest.param([0.12345678949999999], 0.1234567895, True, id="across-a-rounding-step"),
        pytest.param([0.299999999], 0.3, False, id="a-billionth-short"),
        pytest.param([0.300000001], 0.3, True, id="a-billionth-over"),
        pytest.param([], 1e-10, False, id="nothing-spent-under-a-tiny-cap"),
        pytest.param([1e-12], 1e-10, True, id="anything-spent-reaches-a-tiny-cap"),
        pytest.param([float("inf")], 1.0, False, id="an-amount-that-is-no-number-is-not-added"),
        pytest.param([5.0], None, False, id="no-cap"),
    ],
)
def test_a_total_is_compared_with_the_cap_to_nine_decimals(bills, cap, is_reached) -> None:
    slot = SimpleNamespace(_max_credits=cap, _request_credits=_total(bills))
    assert turn_credit_cap.reached(slot) is is_reached


def test_any_bills_that_add_up_to_the_cap_reach_it() -> None:
    """The cap is the exact sum in decimal; a millionth more is not reached."""
    rng = random.Random(57541)
    for _ in range(2000):
        bills = [rng.random() * rng.choice((0.01, 1, 50)) for _ in range(rng.randint(2, 12))]
        exact = sum(Decimal(repr(bill)) for bill in bills)
        spent = _total(bills)
        assert credits_reached(spent, float(exact)), bills
        assert not credits_reached(spent, float(exact + Decimal("1e-6"))), bills


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("bills", "cap"),
    [(ADD_UP_TO_0_3, 0.3), ([1e-12], 1e-10)],
    ids=["long-decimals", "a-tiny-cap-runs-its-first-prompt"],
)
async def test_prompts_that_add_up_to_the_cap_are_the_last_ones_sent(
    client, engine, monkeypatch, bills, cap  # noqa: F811
) -> None:
    _hook_asks(monkeypatch, len(bills))
    engine.plays = [_completes(engine, TurnUsage(credits=bill)) for bill in [*bills, 0.1]]
    _response, body = await _ask(client, _capped(cap))
    assert len(engine.plays) == 1, "a prompt was sent past the cap"
    assert (body["status"], body["incomplete_details"]) == (
        "incomplete",
        {"reason": "budget_exceeded"},
    )
    # The amount given back is the sum as it was added, not a rounded one.
    assert body["usage"]["credits"] == _total(bills)


#: The second prompt's credits after 0.7, against a cap of 0.8, and whether that cap is reached.
AROUND_THE_CAP = [(0.1, True), (0.0999999, False), (0.1000001, True)]


@pytest.mark.asyncio
@pytest.mark.parametrize(("more", "reached"), AROUND_THE_CAP)
async def test_a_continuation_after_prompts_that_reach_the_cap_never_runs(
    client, engine, monkeypatch, more, reached  # noqa: F811
) -> None:
    _hook_asks(monkeypatch, 2)
    engine.plays = [
        _completes(engine, TurnUsage(credits=0.7)),
        _completes(engine, TurnUsage(credits=more)),
        _completes(engine, TurnUsage(credits=0.1)),
    ]
    _response, body = await _ask(client, _capped(0.8))
    assert len(engine.plays) == (1 if reached else 0)
    assert body["status"] == ("incomplete" if reached else "completed"), json.dumps(body)


@pytest.mark.asyncio
@pytest.mark.parametrize("others", [0.6, 0.07608271774461028])
@pytest.mark.parametrize(("own", "reached"), [(0.4, False), (1.0, True)])
async def test_what_someone_elses_turn_cost_changes_nothing_for_the_request(
    client, engine, own, reached, others  # noqa: F811
) -> None:
    """The second amount is one whose float sum with 1.0 does not subtract back to 1.0."""
    finishes = _completes(engine, TurnUsage(credits=own))
    held: list[Any] = []

    async def first():
        (slot,) = [s for key, s in client.state._slots.items() if key.startswith("resp-")]
        held.append(slot)
        slot.queue_append("also check this")
        async for event in finishes():
            yield event

    engine.plays = [first, _completes(engine, TurnUsage(credits=others))]
    await _ask(client, _capped(1))
    assert engine.plays == [] and held[0]._request_credits == own
    assert turn_credit_cap.reached(held[0]) is reached


@pytest.mark.asyncio
async def test_what_a_queued_message_costs_never_stops_the_request_at_its_cap(
    client, engine  # noqa: F811
) -> None:
    """The cap and ``budget_exceeded`` read only what the request's own turns were billed:
    the owner's message billed past the cap, and the request's own continuation still runs."""
    finishes = _completes(engine, TurnUsage(credits=0.5))
    held: list[Any] = []

    async def first():
        (slot,) = [s for key, s in client.state._slots.items() if key.startswith("resp-")]
        held.append(slot)
        slot.queue_append(QUEUED)
        _own_continuation(slot)
        async for event in finishes():
            yield event

    owner = _completes(engine, TurnUsage(credits=5.0))
    engine.plays = [first, owner, _completes(engine, TurnUsage(credits=0.25))]
    _response, body = await _ask(client, _capped(1))
    assert engine.plays == [], "the request's own continuation did not run"
    assert (body["status"], body["incomplete_details"]) == ("completed", None), json.dumps(body)
    assert held[0]._request_credits == 0.75 and held[0]._credit_stopped is False


# ── what runs past the cap ───────────────────────────────────────────────────

REPORT = "[Subagent completion event]\nAgent `a-1` completed\n" + "finding\n" * 400


@pytest.fixture
def late_report(client, engine, close_subagent_managers, tmp_path, monkeypatch):  # noqa: F811
    """A capped turn that gets a finished sub-agent's report, then ends at its cap."""
    monkeypatch.setattr("kiro_crew.subagent_persistence._SUBAGENTS_DIR", tmp_path / "subagents")
    create_agent_folder("a-1", task="t", parent_session="dashboard:main")
    write_result_chunk("a-1", "the full transcript\n")
    client.state.subagents = SubagentManager(sessions=MagicMock(), ctx_builder=MagicMock())
    finishes = _completes(engine, ONE)
    held: list[Any] = []

    async def play():
        (slot,) = [s for key, s in client.state._slots.items() if key.startswith("resp-")]
        held.append(slot)
        slot.note_pending_subagent_delivery(REPORT, [SubagentDelivery("a-1", 1.0, 0.1)])
        meta = {"subagentCompletion": {"agent": "a-1"}, "textInjected": True}
        slot.queue_append(REPORT, kind="subagent_completion", meta=meta)
        slot.queue_append("typed by the owner")
        async for event in finishes():
            yield event

    # The second play is the owner's message, the third the report.
    engine.plays = [play, _completes(engine, ONE), _completes(engine, ONE)]
    return held


def _stored_reports(client, slot) -> list[dict[str, Any]]:  # noqa: F811
    path = client.state.conversation_log._path(slot_history_key(slot))
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    return [row for row in rows if "[Subagent completion event]" in str(row.get("content"))]


@pytest.mark.asyncio
@pytest.mark.parametrize("failures", [0, 1, 2])
async def test_a_message_the_owner_queued_runs_and_the_answer_is_completed(
    client, engine, failures  # noqa: F811
) -> None:
    """Its retries run too: they repeat the owner's message, not the capped turn's."""
    finishes = _completes(engine, ONE)

    async def first():
        (slot,) = [s for key, s in client.state._slots.items() if key.startswith("resp-")]
        slot.queue_append("also check this")
        async for event in finishes():
            yield event

    fails = [_refuses_before_a_token(engine, ONE)] * failures
    engine.plays = [first, *fails, _completes(engine, ONE)]
    _response, body = await _ask(client, _capped(1))
    assert engine.plays == []
    assert (body["status"], body["incomplete_details"]) == ("completed", None), json.dumps(body)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["subagent_completion", "workflow_followup"])
async def test_what_the_request_led_to_runs_past_the_cap_once(
    client, engine, kind  # noqa: F811
) -> None:
    finishes = _completes(engine, ONE)
    held: list[Any] = []

    async def first():
        (slot,) = [s for key, s in client.state._slots.items() if key.startswith("resp-")]
        held.append(slot)
        slot.queue_append(REPORT, kind=kind, meta={"textInjected": True})
        async for event in finishes():
            yield event

    engine.plays = [first, _completes(engine, ONE)]
    _response, body = await _ask(client, _capped(1))
    assert engine.plays == []
    assert (body["status"], body["incomplete_details"]) == ("completed", None), json.dumps(body)
    assert held[0]._request_credits == 1.0
    rows = [m["role"] for m in held[0].messages if REPORT in str(m.get("content"))]
    assert rows == ["subagent"]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["monitor", "resource", "health"])
async def test_a_wake_runs_past_the_cap_and_leaves_no_row_of_the_owners(
    client, monkeypatch, kind  # noqa: F811
) -> None:
    slot = client.state.get_or_create_slot(f"resp-wake-{kind}")
    _spent(slot, 1.0)
    offer = _offers(client, monkeypatch, slot, kind)
    for _tick in range(2):
        assert await offer("one") is True
        await async_wait_until(lambda: not slot.running)
    assert slot._queue == [] and slot._credit_stopped is False
    assert [m for m in slot.messages if m.get("role") in ("user", "queued")] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("background", [False, True])
@pytest.mark.parametrize("cap", [1, None])
async def test_a_report_that_waited_for_the_turns_end_is_handled_as_it_is_without_a_cap(
    client, engine, background, cap  # noqa: F811
) -> None:
    """A sub-agent that finishes while the prompt runs waits for the turn's task, then
    queues its report and drains it (``_route_subagent_to_tab``)."""
    from kiro_crew.dashboard import chat_runner

    finishes = _completes(engine, ONE)
    held: list[Any] = []
    waiting: list[asyncio.Task[Any]] = []

    async def reports(slot: Any) -> None:
        await asyncio.shield(slot.task)
        slot.queue_append(REPORT, kind="subagent_completion", meta={"textInjected": True})
        await chat_runner._start_next_queued_turn(client.state, slot)

    async def play():
        (slot,) = [s for key, s in client.state._slots.items() if key.startswith("resp-")]
        held.append(slot)
        waiting.append(asyncio.create_task(reports(slot)))
        await asyncio.sleep(0)  # it waits before the turn's reader does
        async for event in finishes():
            yield event

    engine.plays = [play, _completes(engine, ONE)]
    ask = BACKGROUND if background else ASK
    _response, body = await _ask(client, ask if cap is None else _capped(cap, ask))
    if background:
        await async_wait_until(_ends, off_loop=True)
        assert [event["type"] for event in _ends()] == ["response.completed"]
        body = await _read(client, body["id"])
    await waiting[0]
    assert (body["status"], body["incomplete_details"]) == ("completed", None), json.dumps(body)
    await async_wait_until(lambda: not held[0].running)
    # The request cancels what still runs as it closes the session, so whether the
    # report's turn got to send its prompt is not asserted.
    assert held[0]._queue == []
    assert [m["role"] for m in held[0].messages if m["content"] == REPORT] == ["subagent"]


@pytest.mark.asyncio
async def test_the_synthesis_of_its_sub_agents_runs_past_the_cap(
    client, monkeypatch  # noqa: F811
) -> None:
    from kiro_crew.dashboard import chat_runner

    started = AsyncMock()
    monkeypatch.setattr(
        chat_runner, "synthesis_fire_verdict", AsyncMock(return_value=chat_runner.SYNTHESIS_CLEAR)
    )
    monkeypatch.setattr(chat_runner, "_run_pending_synthesis", started)
    client.state.subagents = MagicMock()
    slot = client.state.get_or_create_slot("resp-synthesis")
    slot._pending_synthesis = True
    slot.task = asyncio.current_task()
    _spent(slot, 1.0)
    await queue_cycle._finish_queue_cycle(client.state, slot, allow_automatic_successor=True)
    started.assert_called_once()
    assert slot._credit_stopped is False


def _fact_holds(monkeypatch, slot: Any) -> dict[str, Any]:
    """The sub-agent a health notice names is this session's and still stalled."""
    from kiro_crew.dashboard.chat_utils_injected_rows import SUBAGENT_HEALTH_META
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    run = SimpleNamespace(parent_session_key=effective_session_key(slot))
    monkeypatch.setattr(
        "kiro_crew.subagent_manager.health_notice.notice_fact_holds", lambda *_a: True
    )
    return {
        "subagents": MagicMock(get=lambda _id: run),
        "meta": {SUBAGENT_HEALTH_META: {"id": "r"}},
    }


def _subscribed(monkeypatch) -> None:
    """Every resource wake's subscription is current and not paused."""
    service = MagicMock(find_subscription=lambda *_a: (SimpleNamespace(server="s"), "u"))
    service.paused.return_value = False
    monkeypatch.setattr(
        "kiro_crew.mcp_gateway.resource_subscriptions.active_service", lambda: service
    )


def _offers(client, monkeypatch, slot: Any, kind: str) -> Any:  # noqa: F811
    """One tick of *kind*'s source on the idle *slot*; answers whether a turn started."""
    from test_autonudge_dashboard_fire import (
        _orchestrator,
        _run_chat_through_monitor_boundary,
        _structured_loop,
    )

    from kiro_crew.dashboard import chat_runner, session_deliver
    from kiro_crew.dashboard.chat_utils_injected_rows import SUBAGENT_HEALTH_PROMPT_KIND
    from kiro_crew.monitoring.models import MonitorDispatchResult
    from kiro_crew.slack import gateway as gw

    monkeypatch.setattr(chat_runner, "_run_chat", AsyncMock())
    _subscribed(monkeypatch)
    fact = _fact_holds(monkeypatch, slot)
    client.state.subagents = fact["subagents"]
    orch = _orchestrator()
    orch.dashboard_state = client.state

    async def monitor(source: str) -> bool:
        turns: list[asyncio.Task] = []
        loop = _structured_loop()
        loop.slot_key, loop.id = slot.key, source

        def spawn(_state, _slot, coro):
            turns.append(asyncio.create_task(coro))
            return turns[-1]

        with (
            patch.object(gw, "spawn_guarded_turn", spawn),
            patch("kiro_crew.dashboard.chat._run_chat", new=_run_chat_through_monitor_boundary),
        ):
            fire = asyncio.create_task(orch._fire_dashboard_nudge(loop, "[Monitor wake]"))
            result = await await_until(fire)
            for turn in turns:
                await await_until(turn)
        assert result is MonitorDispatchResult.DISPATCHED
        return bool(turns)

    async def resource(source: str) -> bool:
        origin = session_deliver.resource("srv", source)
        outcome = await session_deliver.deliver(client.state, slot, "[Webhook wake]", origin)
        return outcome == session_deliver.DELIVERED_TURN

    async def health(source: str) -> bool:
        from kiro_crew.dashboard.chat_utils_injected_rows import SUBAGENT_HEALTH_META

        meta = {SUBAGENT_HEALTH_META: {"id": source}}
        slot.queue_append("stalled", kind=SUBAGENT_HEALTH_PROMPT_KIND, meta=meta)
        return await chat_runner._start_next_queued_turn(client.state, slot)

    return {"monitor": monitor, "resource": resource, "health": health}[kind]


async def _deliver_cron(client, slot: Any) -> None:  # noqa: F811
    from kiro_crew.dashboard import session_deliver

    origin = session_deliver.cron("j")
    await session_deliver.deliver(client.state, slot, "the nightly job ran", origin)


async def _deliver_peer(client, slot: Any) -> None:  # noqa: F811
    from kiro_crew.dashboard import session_deliver

    origin = session_deliver.peer(steer=False, sender="dashboard:other")
    await session_deliver.deliver(client.state, slot, "from another session", origin)


@pytest.mark.asyncio
@pytest.mark.parametrize("send", [_deliver_cron, _deliver_peer], ids=["cron", "peer"])
async def test_what_others_send_runs_past_the_cap(client, engine, send) -> None:  # noqa: F811
    finishes = _completes(engine, ONE)

    async def first():
        (slot,) = [s for key, s in client.state._slots.items() if key.startswith("resp-")]
        await send(client, slot)
        async for event in finishes():
            yield event

    engine.plays = [first, _completes(engine, ONE)]
    _response, body = await _ask(client, _capped(1))
    assert engine.plays == []
    assert (body["status"], body["incomplete_details"]) == ("completed", None), json.dumps(body)


def _dashboard_turn(kind: str) -> Any:
    """How each start that passes no queue entry runs its turn, from its own context."""

    async def start(client, slot: Any) -> None:  # noqa: F811
        from kiro_crew.dashboard import chat_runner

        slot.append("user", "from someone else", "msg msg-u")
        turn = chat_runner._run_chat(client.state, slot, "from someone else", **STARTS[kind])
        slot.task = asyncio.create_task(turn)

    return start


STARTS: dict[str, dict[str, Any]] = {
    "typed": {"_directive_user_origin": True, "_directive_owner_origin": True},
    "regenerated": {"regenerate_hint": "shorter", "_message_is_typed": False},
    "edited or rewound": {"_directive_user_origin": True},
    "from a channel": {"_directive_user_origin": True, "_directive_channel_origin": True},
}


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["another session", *STARTS])
async def test_a_message_sent_straight_to_the_idle_slot_is_no_ones_follow_up(
    client, engine, kind  # noqa: F811
) -> None:
    """Its retry runs too, and neither spends any of the cap."""
    slot = client.state.get_or_create_slot("resp-others-direct")
    _spent(slot, 1.0)
    engine.plays = [_breaks(engine, ONE, TRANSIENT), _completes(engine, ONE)]
    send = _deliver_peer if kind == "another session" else _dashboard_turn(kind)
    await send(client, slot)
    await async_wait_until(lambda: engine.plays == [] and not slot.running and not slot._queue)
    assert [m["content"] for m in slot.messages if m["role"] == "assistant"][-1] == "Done."
    assert slot._billed_usage.credits == 3.0  # the session's total has all three
    assert slot._request_credits == 1.0 and slot._credit_stopped is False


# ── a background turn ────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("cap, plays_left, status", [(1, 1, "incomplete"), (1.5, 0, "completed")])
async def test_a_background_turn_stops_at_its_cap_and_its_end_event_says_so(
    client, engine, monkeypatch, cap, plays_left, status  # noqa: F811
) -> None:
    _hook_asks(monkeypatch, 1)
    engine.plays = [_completes(engine, ONE), _completes(engine, ONE)]
    _response, queued = await _ask(client, _capped(cap, BACKGROUND))
    assert (queued["status"], queued["usage"]) == ("queued", None), json.dumps(queued)
    await async_wait_until(_ends, off_loop=True)
    assert len(engine.plays) == plays_left
    (event,) = _ends()
    assert (event["type"], event["response"]) == (f"response.{status}", queued["id"])
    # The event carries the status alone; the reason is read from the turn.
    assert event["data"] == {"status": status}
    read = await _read(client, queued["id"])
    _valid("Response", read)
    assert read["status"] == status
    if status == "incomplete":
        assert read["incomplete_details"] == {"reason": "budget_exceeded"}
        assert read["usage"] == {"credits": 1.0}


@pytest.mark.asyncio
async def test_an_engine_that_bills_no_credits_refuses_a_background_turn_before_it_is_queued(
    client, backend  # noqa: F811
) -> None:
    backend.return_value = ACP_BACKEND_CLAUDE
    response, body = await _ask(client, _capped(1, BACKGROUND))
    _contract_error(response, body, 422, "capability_unavailable")
    assert client.turn.entered == [] and _ends() == []


@pytest.mark.asyncio
async def test_a_restart_repeats_neither_the_end_nor_the_report_of_a_capped_background_turn(
    client, engine, late_report  # noqa: F811
) -> None:
    _response, queued = await _ask(client, _capped(1, BACKGROUND))
    await async_wait_until(lambda: _ends() and list_orphans() == [], off_loop=True)
    assert engine.plays == []  # the owner's message and the report both ran
    before = _ends()
    assert [event["response"] for event in before] == [queued["id"]]
    (row,) = _stored_reports(client, late_report[0])
    assert (row["role"], row["content"]) == ("subagent", REPORT)

    # The next process reads the same stream from disk: whole, with the one end.
    log = instance_events.gateway_instance_log()
    log.closed_cleanly()
    page = instance_events.InstanceLog(directory=log.directory).events_after(
        instance_events.OWNER_STREAM, 0, 100
    )
    assert [e for e in page["events"] if e["type"] in instance_events.RESPONSE_ENDS] == before
    # And it finds no sub-agent run left to announce.
    assert list_orphans() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("queued_fails", [True, False], ids=["queued-errors", "queued-replies"])
async def test_a_request_refused_admission_stays_failed_whatever_runs_behind_it(
    client, engine, monkeypatch, queued_fails  # noqa: F811
) -> None:
    """Fair admission refuses the request's own turn, so it never runs, and a message
    queued on the session runs next."""
    from kiro_crew.shared_crew import turn_gate
    from kiro_crew.shared_crew.admission import ReasonCode

    asked, ran = [], []

    async def _admit(**kwargs: Any):
        asked.append(kwargs["session_key"])
        if len(asked) > 1:
            return None
        (slot,) = [s for key, s in client.state._slots.items() if key.startswith("resp-")]
        slot.queue_append(QUEUED)
        return SimpleNamespace(rejected=True, reason=ReasonCode.CREW_ACTIVE_LIMIT)

    async def _prompt(message: Any):
        ran.append(message)
        engine.last_prompt_stats = _Stats(ONE)
        if queued_fails:
            raise AcpError("boom")
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="Looks fine.")
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN, usage=ONE)

    monkeypatch.setattr(turn_gate, "admit_turn", _admit)
    engine.stream = engine.stream_command = _prompt
    _response, body = await _ask(client, _capped(9))
    assert body["status"] == "failed", json.dumps(body)
    assert "Crew capacity" in body["error"]["message"], json.dumps(body)


@pytest.mark.asyncio
@pytest.mark.parametrize("refused", ["the queued message", "the second attempt"])
async def test_a_refusal_is_recorded_against_the_turn_it_refused(
    client, engine, monkeypatch, refused  # noqa: F811
) -> None:
    from kiro_crew.shared_crew import turn_gate
    from kiro_crew.shared_crew.admission import ReasonCode

    asked: list[str] = []
    schema = refused == "the second attempt"

    async def _admit(**kwargs: Any):
        asked.append(kwargs["text"])
        theirs = QUEUED in kwargs["text"]
        no = theirs if not schema else len(asked) > 1 and not theirs
        return SimpleNamespace(rejected=True, reason=ReasonCode.CREW_ACTIVE_LIMIT) if no else None

    async def _prompt(message: Any):
        (slot,) = [s for key, s in client.state._slots.items() if key.startswith("resp-")]
        engine.last_prompt_stats = _Stats(ONE)
        if QUEUED not in str(message):
            slot.queue_append(QUEUED)
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="Looks fine.")
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN, usage=ONE)

    monkeypatch.setattr(turn_gate, "admit_turn", _admit)
    engine.stream = engine.stream_command = _prompt
    _response, body = await _ask(client, _capped(9, ASKED) if schema else _capped(9))
    assert len(asked) > 1, "nothing was refused"
    if schema:
        assert body["status"] == "failed", json.dumps(body)
        assert "Crew capacity" in body["error"]["message"], json.dumps(body)
    else:
        assert body["status"] == "completed", json.dumps(body)
        assert _text(body) == "Looks fine."


@pytest.mark.asyncio
async def test_a_local_command_is_not_failed_by_a_refused_message_behind_it(
    client, engine, monkeypatch  # noqa: F811
) -> None:
    """A local command ends before any session is claimed, and its ending is kept too."""
    from kiro_crew.shared_crew import turn_gate
    from kiro_crew.shared_crew.admission import ReasonCode

    asked: list[str] = []

    async def _admit(**kwargs: Any):
        asked.append(kwargs["text"])
        if len(asked) > 1:
            return SimpleNamespace(rejected=True, reason=ReasonCode.CREW_ACTIVE_LIMIT)
        (slot,) = [s for key, s in client.state._slots.items() if key.startswith("resp-")]
        slot.queue_append(QUEUED)
        return None

    monkeypatch.setattr(turn_gate, "admit_turn", _admit)
    _response, body = await _ask(client, {**_capped(9), "input": "/goal status"})
    assert len(asked) > 1, "nothing was refused"
    assert body["status"] == "completed", json.dumps(body)


@pytest.mark.parametrize("cut", [True, False], ids=["time limit", "ended"])
def test_a_turn_the_time_limit_cut_is_not_recorded_as_a_success(monkeypatch, cut) -> None:
    from kiro_crew.dashboard import turn_dispatch

    monkeypatch.setattr(turn_dispatch, "TURN_CUT", SimpleNamespace(get=lambda: lambda: cut))
    slot = SimpleNamespace(messages=[], _request_error=None, _max_credits=9)
    turn_credit_cap.note_ended(slot, SimpleNamespace(capped_from=""))
    assert slot._request_error == (turn_credit_cap.TURN_TIMED_OUT if cut else "")
