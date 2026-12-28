"""``usage`` of a ``POST /v1/responses`` turn: what the engine billed that turn, and null
when it reported nothing.

The first part runs the route over a stand-in turn that bills through the runner's own
``_note_turn_billed``. The second runs the real ``_run_chat`` over a stand-in engine that
keeps its billing between turns, as a reused engine session does.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from test_crew_api_response_stream import _ask_stream, _events
from test_crew_api_responses import (  # noqa: F401 -- fixtures
    AS_OWNER,
    ASK,
    MODEL,
    PATH,
    _ask,
    _hermetic_home,
    _Turn,
    _valid,
    client,
)
from test_crew_api_responses_json_schema import ASKED, GOOD, _ResultTurn

from kiro_crew.acp.client import AcpError
from kiro_crew.acp.types import STOP_REASON_CANCELLED, STOP_REASON_END_TURN, TurnUsage
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard import crew_api_idempotency as idem
from kiro_crew.dashboard import crew_api_responses as responses
from kiro_crew.dashboard.chat_turn.queue_cycle import _TurnExit
from kiro_crew.dashboard.chat_utils import TRANSIENT_RETRY_KIND
from kiro_crew.dashboard.handlers import usage as usage_mod
from kiro_crew.dashboard.turn_billed import _note_turn_billed
from kiro_crew.dashboard.turn_dispatch import TurnTimeoutError, spawn_guarded_turn
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent
from kiro_crew.shared_crew import turn_gate
from kiro_crew.testing.wait import async_wait_until, await_until

TOKENS = TurnUsage(
    input_tokens=3, cache_read_tokens=40, cache_creation_tokens=7, output_tokens=5, cost_usd=0.2
)
TOKENS_GIVEN = {"input_tokens": 50, "output_tokens": 5, "total_tokens": 55}
CREDITS = TurnUsage(credits=1.5)


def _bill(slot: Any, usage: TurnUsage | None) -> None:
    if usage is not None:
        _note_turn_billed(
            SimpleNamespace(slot=slot, _turn_usage_noted=False, turn_exit=_TurnExit()), usage
        )


class _Billed(_Turn):
    """A stand-in turn the engine bills *usages* for, one per turn the route starts."""

    def __init__(self, *usages: TurnUsage | None, rows: Any = None) -> None:
        super().__init__(rows)
        self.usages = list(usages)

    async def __call__(self, state: Any, slot: Any, message: str, **kwargs: Any) -> None:
        _bill(slot, self.usages.pop(0))
        await super().__call__(state, slot, message, **kwargs)


def _runs(monkeypatch, turn: Any) -> Any:
    monkeypatch.setattr(responses, "_run_chat", turn)
    return turn


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("billed", "given"),
    [
        pytest.param(TOKENS, TOKENS_GIVEN, id="tokens, cache included, no dollar cost"),
        pytest.param(CREDITS, {"credits": 1.5}, id="credits alone"),
        pytest.param(TurnUsage(cost_usd=0.2), None, id="a dollar cost alone"),
        pytest.param(None, None, id="nothing"),
    ],
)
@pytest.mark.parametrize("stream", [False, True])
async def test_the_answer_the_read_and_the_retry_give_one_usage(
    client, monkeypatch, billed, given, stream  # noqa: F811
) -> None:
    turn = _runs(monkeypatch, _Billed(billed))
    headers = {**AS_OWNER, idem.HEADER: "one-key"}

    async def _post() -> tuple[dict[str, Any], list[dict[str, Any]]]:
        response = await client.post(PATH, json={**ASK, "stream": stream}, headers=headers)
        assert response.status == 200
        events = _events(await response.text()) if stream else []
        return (events[-1]["response"] if stream else await response.json()), events

    answered, sent = await _post()
    assert answered["usage"] == given
    _valid("Response", answered)
    read = await client.get(f"{PATH}/{answered['id']}", headers=AS_OWNER)
    assert (await read.json())["usage"] == given
    replay = await client.get(f"{PATH}/{answered['id']}?stream=true", headers=AS_OWNER)
    events = _events(await replay.text())
    assert events[-1]["response"]["usage"] == given
    again, resent = await _post()
    assert again == answered
    assert len(turn.entered) == 1
    if stream:
        # A response still running gives no usage, sent and sent again.
        assert sent[0]["response"]["usage"] is None
        assert events == resent == sent


COUNTED = {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("billed", "given"),
    [
        pytest.param(
            TurnUsage(input_tokens=-1, output_tokens=5, credits=1.5),
            {"credits": 1.5},
            id="negative tokens",
        ),
        pytest.param(
            TurnUsage(input_tokens=10, output_tokens=1.5, credits=1.5),  # type: ignore[arg-type]
            {"credits": 1.5},
            id="non-integer tokens",
        ),
        pytest.param(
            TurnUsage(cache_read_tokens=float("inf"), credits=1.5),  # type: ignore[arg-type]
            {"credits": 1.5},
            id="infinite tokens",
        ),
        pytest.param(
            TurnUsage(input_tokens=True, output_tokens=5, credits=1.5),
            {"credits": 1.5},
            id="bool tokens",
        ),
        pytest.param(
            TurnUsage(input_tokens=10, output_tokens=5, credits=-1.0),
            COUNTED,
            id="negative credits",
        ),
        pytest.param(
            TurnUsage(input_tokens=10, output_tokens=5, credits=float("nan")),
            COUNTED,
            id="NaN credits",
        ),
        pytest.param(
            TurnUsage(input_tokens=10, output_tokens=5, credits=float("inf")),
            COUNTED,
            id="infinite credits",
        ),
        pytest.param(
            TurnUsage(input_tokens=10, output_tokens=5, credits=True),
            COUNTED,
            id="bool credits",
        ),
        pytest.param(TurnUsage(input_tokens=-1, credits=-1.0), None, id="everything bad, negative"),
        pytest.param(
            TurnUsage(output_tokens=True, credits=float("nan")),
            None,
            id="everything bad, bool and NaN",
        ),
    ],
)
async def test_a_bad_item_the_engine_reported_is_dropped_alike_everywhere(
    client, monkeypatch, billed, given  # noqa: F811
) -> None:
    from kiro_crew.apps.app_members_sdk import _usage_of

    turn = _runs(monkeypatch, _Billed(billed, billed))
    headers = {**AS_OWNER, idem.HEADER: "one-key"}
    answered = await client.post(PATH, json=ASK, headers=headers)
    body = await answered.json()
    _valid("Response", body)
    read = await client.get(f"{PATH}/{body['id']}", headers=AS_OWNER)
    replayed = await client.post(PATH, json=ASK, headers=headers)
    _response, sent = await _ask_stream(client)
    assert len(turn.entered) == 2
    # The POST answer, the stream's closing event, the read, the replay, ctx.members.run.
    assert [
        body["usage"],
        sent[-1]["response"]["usage"],
        (await read.json())["usage"],
        (await replayed.json())["usage"],
        _usage_of(billed),
    ] == [given] * 5


@pytest.mark.asyncio
@pytest.mark.parametrize("billed", [TOKENS, None])
@pytest.mark.parametrize("status", ["failed", "cancelled", "incomplete"])
async def test_a_turn_that_did_not_complete_gives_what_it_was_billed(
    client, monkeypatch, status, billed  # noqa: F811
) -> None:
    turn = _runs(monkeypatch, _Billed(billed, billed))
    if status == "failed":
        turn.rows = [("error", "backend failed", None)]
    elif status == "cancelled":
        turn.stop_reason = STOP_REASON_CANCELLED
    else:
        turn.raises = TurnTimeoutError(60)
    given = None if billed is None else TOKENS_GIVEN
    _response, body = await _ask(client)
    assert (body["status"], body["usage"]) == (status, given)
    read = await client.get(f"{PATH}/{body['id']}", headers=AS_OWNER)
    assert (await read.json())["usage"] == given
    _response, sent = await _ask_stream(client)
    assert (sent[-1]["response"]["status"], sent[-1]["response"]["usage"]) == (status, given)


@pytest.mark.asyncio
async def test_a_turn_asked_once_more_for_its_result_gives_both_attempts(
    client, monkeypatch  # noqa: F811
) -> None:
    class _Asked(_ResultTurn):
        usages = [TOKENS, CREDITS]

        async def __call__(self, state: Any, slot: Any, message: str, **kwargs: Any) -> None:
            _bill(slot, self.usages.pop(0))
            await super().__call__(state, slot, message, **kwargs)

    turn = _runs(monkeypatch, _Asked([None, GOOD]))
    _response, body = await _ask(client, ASKED)
    assert body["status"] == "completed" and len(turn.entered) == 2
    assert body["usage"] == {**TOKENS_GIVEN, "credits": 1.5}


@pytest.mark.asyncio
async def test_a_recovered_turn_gives_both_attempts(client, monkeypatch) -> None:  # noqa: F811
    successor = _Billed(TOKENS)

    async def _hands_off(state: Any, slot: Any, message: str, **kwargs: Any) -> None:
        _bill(slot, TOKENS)
        slot.append("error", "retrying", "msg msg-err", meta={"kind": TRANSIENT_RETRY_KIND})
        slot.task = spawn_guarded_turn(state, slot, successor(state, slot, message, **kwargs))

    _runs(monkeypatch, _hands_off)
    _response, body = await _ask(client)
    assert body["status"] == "completed"
    assert body["usage"] == {"input_tokens": 100, "output_tokens": 10, "total_tokens": 110}


# ── a background turn ────────────────────────────────────────────────────────


BACKGROUND = {**ASK, "background": True}


async def _ended(client, response_id: str) -> dict[str, Any]:  # noqa: F811
    store = client.app[responses.STORE_KEY]
    await async_wait_until(lambda: response_id not in store.live)
    read = await client.get(f"{PATH}/{response_id}", headers=AS_OWNER)
    assert read.status == 200, await read.text()
    body = await read.json()
    _valid("Response", body)
    return body


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("billed", "given"), [(TOKENS, TOKENS_GIVEN), (CREDITS, {"credits": 1.5}), (None, None)]
)
@pytest.mark.parametrize("cancelled", [False, True])
async def test_a_background_turn_is_read_back_with_what_it_used(
    client, monkeypatch, billed, given, cancelled  # noqa: F811
) -> None:
    turn = _runs(monkeypatch, _Billed(billed))
    turn.release = asyncio.Event()

    async def _stop_turn(_key: str, **_kwargs: Any) -> str:
        turn.entered[0]["slot"].task.cancel()
        return "soft"

    client.state.sessions.stop_turn = _stop_turn
    client.state.sessions.compaction_in_flight = lambda _key: False
    _response, body = await _ask(client, BACKGROUND)
    # Billed before the answer: neither it nor a read of the running turn says so.
    assert (body["status"], body["usage"]) == ("queued", None)
    running = await client.get(f"{PATH}/{body['id']}", headers=AS_OWNER)
    running = await running.json()
    assert (running["status"], running["usage"]) == ("in_progress", None)
    if cancelled:
        stopped = await client.post(f"{PATH}/{body['id']}/cancel", headers=AS_OWNER)
        assert (await stopped.json())["usage"] == given
    else:
        turn.release.set()
    ended = await _ended(client, body["id"])
    assert (ended["status"], ended["usage"]) == ("cancelled" if cancelled else "completed", given)


@pytest.mark.asyncio
async def test_a_background_turn_that_failed_is_read_back_with_what_it_used(
    client, monkeypatch  # noqa: F811
) -> None:
    turn = _runs(monkeypatch, _Billed(TOKENS))
    turn.raises = RuntimeError("engine gone")
    _response, body = await _ask(client, BACKGROUND)
    ended = await _ended(client, body["id"])
    assert (ended["status"], ended["usage"]) == ("failed", TOKENS_GIVEN)


# ── the real turn ────────────────────────────────────────────────────────────


class _Stats:
    """An engine's billing for one prompt, as ``last_prompt_stats`` holds it."""

    def __init__(self, usage: TurnUsage) -> None:
        self.usage = usage

    def to_turn_usage(self) -> TurnUsage:
        return self.usage


@pytest.fixture
def engine(client, monkeypatch, tmp_path):  # noqa: F811
    """One engine session every turn reuses. Each prompt plays the next of ``plays``."""
    config = KiroCrewConfig.load()
    config.agents[MODEL] = KiroCrewAgentConfig(kiro_agent="kirocrew")
    config.save()
    monkeypatch.setattr(usage_mod, "_TOKEN_USAGE_DIR", tmp_path)
    monkeypatch.setattr(chat_runner, "read_turn_model", lambda _client: "served-model")
    monkeypatch.setattr(chat_runner, "_recovery_delay", AsyncMock())
    provider = MagicMock()
    provider.client = provider
    provider.capabilities = capabilities_for(ACP_BACKEND_KAS)
    provider.shutdown = AsyncMock()
    provider.context_usage_pct = MagicMock(return_value=1.0)
    provider.last_prompt_stats = _Stats(TurnUsage())
    provider.plays = []

    async def _prompt(_message: Any):
        async for event in provider.plays.pop(0)():
            yield event

    provider.stream = provider.stream_command = _prompt
    sessions = client.state.sessions
    sessions.get_or_create = AsyncMock(return_value=(provider, False, False))
    sessions.release = MagicMock()
    sessions.reset = AsyncMock()
    sessions.set_approval_policy = MagicMock()
    sessions.check_context_usage = MagicMock()
    sessions.get_slack_link = MagicMock(return_value=(None, None))
    sessions.record_failure = AsyncMock()
    client.state.is_yolo_active = MagicMock(return_value=False)
    monkeypatch.setattr(responses, "_run_chat", chat_runner._run_chat)
    # A turn that overlaps its continuation leaves its finished task in this registry, and
    # the task holds the test's whole gateway: about 12 MB a test for the life of the worker.
    monkeypatch.setattr(turn_gate, "_UNADMITTED_RUNNING", {})
    return provider


def _completes(engine: Any, usage: TurnUsage) -> Any:
    async def play():
        engine.last_prompt_stats = _Stats(usage)
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="Done.")
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN, usage=usage)

    return play


def _breaks(engine: Any, usage: TurnUsage | None, error: str) -> Any:
    """The engine fails: after it billed *usage*, or before it took the prompt."""

    async def play():
        if usage is not None:
            engine.last_prompt_stats = _Stats(usage)
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="Half. ")
        raise AcpError(error)
        yield  # an async generator

    return play


MALFORMED = "Prompt error: the request was malformed"
TRANSIENT = "Prompt error: {'message': 'Internal error: API Error: Internal server error'}"


@pytest.mark.asyncio
async def test_each_turn_of_a_conversation_gives_its_own_usage_alone(
    client, engine  # noqa: F811
) -> None:
    engine.plays = [
        _completes(engine, TOKENS),
        _completes(engine, CREDITS),
        _completes(engine, TurnUsage()),
        _breaks(engine, TOKENS, MALFORMED),
        # The engine still holds the billing of the turn before this one.
        _breaks(engine, None, MALFORMED),
    ]
    _response, first = await _ask(client)
    given = [(first["status"], first["usage"])]
    for _turn in range(4):
        _response, body = await _ask(client, {**ASK, "conversation": first["conversation"]["id"]})
        assert body["conversation"] == first["conversation"], body
        given.append((body["status"], body["usage"]))
    assert given == [
        ("completed", TOKENS_GIVEN),
        ("completed", {"credits": 1.5}),
        ("completed", None),
        ("failed", TOKENS_GIVEN),
        ("failed", None),
    ]


@pytest.mark.asyncio
async def test_a_real_recovery_adds_each_attempt_once(client, engine) -> None:  # noqa: F811
    engine.plays = [_breaks(engine, TOKENS, TRANSIENT), _completes(engine, TOKENS)]
    _response, body = await _ask(client)
    assert engine.plays == []
    assert body["status"] == "completed", json.dumps(body)
    assert body["usage"] == {"input_tokens": 100, "output_tokens": 10, "total_tokens": 110}


@pytest.mark.asyncio
async def test_a_usage_row_that_cannot_be_written_still_counts_once(
    client, engine, monkeypatch  # noqa: F811
) -> None:
    monkeypatch.setattr(
        chat_runner, "persist_token_record_async", AsyncMock(side_effect=OSError("disk full"))
    )
    engine.plays = [_breaks(engine, CREDITS, MALFORMED)]
    _response, body = await _ask(client)
    assert (body["status"], body["usage"]) == ("failed", {"credits": 1.5})


@pytest.mark.asyncio
async def test_a_real_background_turn_stopped_midway_keeps_what_it_was_billed(
    client, engine  # noqa: F811
) -> None:
    billed = asyncio.Event()

    async def _never_ends():
        engine.last_prompt_stats = _Stats(CREDITS)
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="Half. ")
        billed.set()
        await asyncio.Event().wait()

    async def _stop_turn(key: str, **_kwargs: Any) -> str:
        (slot,) = [s for s in client.state._slots.values() if s.key.startswith("resp-")]
        slot.task.cancel()
        return "soft"

    client.state.sessions.stop_turn = _stop_turn
    client.state.sessions.compaction_in_flight = lambda _key: False
    engine.plays = [_never_ends]
    _response, body = await _ask(client, BACKGROUND)
    assert body["status"] == "queued"
    await await_until(billed, what="the engine to bill the turn")
    stopped = await client.post(f"{PATH}/{body['id']}/cancel", headers=AS_OWNER)
    assert stopped.status == 200, await stopped.text()
    ended = await _ended(client, body["id"])
    assert (ended["status"], ended["usage"]) == ("cancelled", {"credits": 1.5})
