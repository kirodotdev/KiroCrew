"""What ``crew.max_credits`` does to each thing the chat runner recovers from on its own.

With no cap the second prompt always goes out. With one, an error or a refusal ends the
turn: no retry is announced, waited for or queued, and the answer carries the error and
what was billed. A turn the engine ended normally with its work unfinished did not fail:
it is continued as with no cap, until the cap is spent (``budget_exceeded``).
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from test_crew_api_response_reads import _get, _replayed, _store
from test_crew_api_response_stream import _ask_stream
from test_crew_api_response_usage import (  # noqa: F401 -- fixture
    TRANSIENT,
    _completes,
    _Stats,
    engine,
)
from test_crew_api_responses import (  # noqa: F401 -- fixtures
    ASK,
    PATH,
    SECRET,
    _ask,
    _hermetic_home,
    client,
)
from test_crew_api_turn_credit_cap import _hook_asks

from kiro_crew import redaction_seams
from kiro_crew.acp.client import (
    AcpAuthRequired,
    AcpError,
    AcpProcessDied,
    AcpPromptBusy,
)
from kiro_crew.acp.session_handle_runtime_contract import AcpRequestTimeout
from kiro_crew.acp.transport_errors import AcpConversationBindingMismatch
from kiro_crew.acp.types import (
    STOP_REASON_COMPACTION_FAILED,
    STOP_REASON_END_TURN,
    STOP_REASON_REFUSAL,
    STOP_REASON_STALE_RECOVER,
    STOP_REASON_TOOL_STALL,
    TurnUsage,
)
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
from kiro_crew.config import KiroCrewConfig
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard import crew_api_responses as responses
from kiro_crew.dashboard import turn_credit_cap
from kiro_crew.dashboard.chat_turn.queue_cycle import TURN_FAILED_META
from kiro_crew.dashboard.chat_utils import HOST_DECLINE_CAUSE_META_KEY, TRANSIENT_RETRY_KIND
from kiro_crew.dashboard.gateway_notice import GATEWAY_NOTICE_META_KEY
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.llm_helpers import TRANSIENT_RETRIES, PromptBusyExhaustedError
from kiro_crew.log_redaction import SecretRedactionFilter
from kiro_crew.providers.base import (
    EVENT_COMPACTION_STATUS,
    EVENT_COMPLETE,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
    EVENT_TOOL_RESULT,
    LLMEvent,
)
from kiro_crew.recovery.ladder import InfraError
from kiro_crew.testing.wait import async_wait_until

ONE = TurnUsage(credits=1.0)
CAPPED = {**ASK, "crew": {"max_credits": 100}}


@pytest.fixture(autouse=True)
def backend(_floor_monkeypatch):
    configured = AsyncMock(return_value=ACP_BACKEND_KAS)
    _floor_monkeypatch.setattr(responses, "_configured_backend_for_slot", configured)


def _slot_of(client: Any) -> Any:  # noqa: F811
    (slot,) = [s for key, s in client.state._slots.items() if key.startswith("resp-")]
    return slot


def _error(**facts: Any) -> AcpError:
    exc = AcpError("Prompt error: refused", transient=facts.pop("transient", False))
    for name, value in facts.items():
        setattr(exc, name, value)
    return exc


def _text(text: str) -> LLMEvent:
    return LLMEvent(kind=EVENT_TEXT_CHUNK, text=text)


def _end(reason: str = STOP_REASON_END_TURN, **facts: Any) -> LLMEvent:
    return LLMEvent(kind=EVENT_COMPLETE, stop_reason=reason, usage=ONE, **facts)


@dataclass(frozen=True)
class Recovery:
    """What the first prompt yields, then raises."""

    name: str
    events: tuple[LLMEvent, ...] = ()
    raises: Callable[[], BaseException] | None = None
    #: Set on the slot, and on the engine, as the prompt runs.
    on_slot: tuple[tuple[str, Any], ...] = ()
    on_engine: tuple[tuple[str, Any], ...] = ()
    #: The conversation is still discarded, so the next message starts a fresh one.
    discards: bool = False
    #: The engine is Kiro's, whose built-in tool names are trusted; read at admission.
    kiro: bool = False


#: Errors and refusals: a capped request is not sent again after one.
FAILURES = [
    Recovery("transient before a token", raises=lambda: AcpError(TRANSIENT)),
    Recovery(
        "fallback model",
        raises=lambda: AcpError(TRANSIENT),
        on_slot=(("_transient_5xx_retries", TRANSIENT_RETRIES),),
    ),
    Recovery("request timeout", raises=lambda: AcpRequestTimeout("session/new timed out")),
    Recovery("transient after output", (_text("Half. "),), lambda: AcpError(TRANSIENT)),
    Recovery(
        "fallback model after output",
        (_text("Half. "),),
        lambda: _error(transient=True, model_unavailable=True),
        on_slot=(("_posttoken_retry_used", True),),
    ),
    Recovery(
        "model access",
        raises=lambda: _error(rejected_model="m1", advertised=["m2"], unentitled=True),
    ),
    Recovery("process died", raises=lambda: AcpProcessDied("ACP process exited (code=1)")),
    Recovery("pipe death", raises=lambda: AcpError("ACP process exited (code=1)")),
    Recovery("prompt busy", raises=lambda: AcpPromptBusy("still working")),
    Recovery("prompt busy exhausted", raises=lambda: PromptBusyExhaustedError("busy")),
    Recovery("session not found", raises=lambda: AcpError("Session not found")),
    Recovery(
        "thinking binding",
        raises=lambda: AcpConversationBindingMismatch("Prompt error: bound elsewhere"),
        discards=True,
    ),
    Recovery(
        "image history",
        raises=lambda: _error(image_format_unsupported=True),
        discards=True,
    ),
    Recovery("stalled turn", (_end(STOP_REASON_STALE_RECOVER),)),
    Recovery("stalled tool", (_end(STOP_REASON_TOOL_STALL),)),
    Recovery(
        "compaction failed",
        (_end(STOP_REASON_COMPACTION_FAILED),),
        on_engine=(("last_compaction_transient", True),),
    ),
    Recovery("error stop reason", (_end("error: process exited"),)),
    Recovery("refusal", (_text("I can't help."), _end(STOP_REASON_REFUSAL))),
]

#: Turns the engine ended normally with the work unfinished: the request goes on.
UNFINISHED = [
    Recovery("empty reply", (_end(),)),
    Recovery("empty reply again", (_end(),), on_slot=(("_empty_response_retries", 1),)),
    Recovery(
        "compacted and stopped",
        (
            LLMEvent(kind=EVENT_COMPACTION_STATUS, text="started"),
            LLMEvent(kind=EVENT_COMPACTION_STATUS, text="completed"),
            _end(),
        ),
    ),
    Recovery(
        "budget banner",
        (
            _text("Three issues."),
            LLMEvent(kind=EVENT_TOOL_CALL, title="read_file", tool_kind="read", tool_call_id="t1"),
            _text("You have 8154 weighted tokens left"),
            _end(),
        ),
    ),
    Recovery(
        "gateway capacity",
        (_text("The tool was busy."), _end()),
        on_engine=(("last_infra_error", InfraError("capacity", 1.0)),),
    ),
    Recovery("promise only", (_text("I'll do that now."), _end())),
    Recovery(
        "false tool blocker",
        (
            LLMEvent(
                kind=EVENT_TOOL_CALL,
                title="Reading the workflow",
                tool_kind="read",
                tool_input="{}",
                tool_call_id="t1",
                tool_name="fs_read",
                tool_identity_trusted=True,
            ),
            LLMEvent(
                kind=EVENT_TOOL_RESULT, tool_call_id="t1", tool_output="loaded", tool_final=True
            ),
            _text(
                "I'm proceeding, but this turn's tool budget was exhausted immediately after "
                "loading the workflow. No publish or deployment has happened yet."
            ),
            _end(),
        ),
        kiro=True,
    ),
]


def _case(name: str) -> Recovery:
    return next(case for case in FAILURES + UNFINISHED if case.name == name)


@pytest.fixture
def seams(client, engine, monkeypatch):  # noqa: F811
    """What a recovery does before the resend: waits, rewinds, swaps and queue entries."""
    did = SimpleNamespace(
        waited=AsyncMock(),
        rewound=AsyncMock(),
        swapped=AsyncMock(return_value="m2"),
        queued=[],
        slot=None,
    )
    insert = _ChatSlot.queue_insert

    def _insert(slot: Any, index: int, content: str, **kwargs: Any) -> Any:
        did.queued.append(content)
        did.slot = slot
        return insert(slot, index, content, **kwargs)

    monkeypatch.setattr(_ChatSlot, "queue_insert", _insert)
    monkeypatch.setattr(chat_runner, "_recovery_delay", did.waited)
    monkeypatch.setattr(chat_runner, "_discard_unanswered_attempt", did.rewound)
    monkeypatch.setattr(chat_runner, "_fallback_swap_for_turn", did.swapped)
    monkeypatch.setattr(chat_runner, "_agent_fallback_chain", lambda: ("m2",))
    monkeypatch.setattr(chat_runner, "_resolve_refusal_fallback_target", lambda *_a: "m2")
    monkeypatch.setattr(chat_runner, "_refusal_fallback_swap", did.swapped)
    monkeypatch.setattr(chat_runner, "transient_retry_delay", lambda *_a: 0.0)
    engine.set_model = AsyncMock()
    engine.last_infra_error = engine.last_compaction_transient = None
    client.state.sessions.discard_conversation = AsyncMock()
    client.state.sessions.consume_first_turn_history_owed = MagicMock()
    return did


def _plays(client: Any, engine: Any, seams: Any, case: Recovery) -> Any:  # noqa: F811
    if case.kiro:
        engine.is_kiro_backend = True

    async def play():
        slot = seams.slot = _slot_of(client)
        for name, value in case.on_slot:
            setattr(slot, name, value)
        for name, value in case.on_engine:
            setattr(engine, name, value)
        engine.last_prompt_stats = _Stats(ONE)
        for event in case.events:
            yield event
        if case.raises is not None:
            raise case.raises()

    async def answers():
        engine.last_infra_error = engine.last_compaction_transient = None
        async for event in _completes(engine, ONE)():
            yield event

    return [play, answers]


def _notices(slot: Any) -> list[str]:
    """The rows that say the turn is being tried again."""
    rows = [m for m in slot.messages if m.get("role") in ("error", "notice")]
    return [
        str(row["content"])
        for row in rows
        if (row.get("meta") or {}).get("kind") == TRANSIENT_RETRY_KIND
        or "ing once" in str(row["content"])
        or "retrying" in str(row["content"])
        or "continuing" in str(row["content"])
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("case", FAILURES, ids=lambda case: case.name)
async def test_a_capped_turn_that_fails_is_sent_once(
    client, engine, seams, case  # noqa: F811
) -> None:
    engine.plays = _plays(client, engine, seams, case)
    _response, body = await _ask(client, CAPPED)
    slot = seams.slot
    assert len(engine.plays) == 1, "the request was sent again"
    assert (seams.queued, slot._queue, _notices(slot)) == ([], [], [])
    for did in (seams.waited, seams.rewound, seams.swapped, engine.set_model):
        did.assert_not_awaited()
    assert body["status"] == "failed" and body["error"]["message"], json.dumps(body)
    assert body["usage"] == {"credits": 1.0}
    assert body["incomplete_details"] is None
    assert client.state.sessions.discard_conversation.await_count == int(case.discards)


def _with_secret(case: Recovery) -> Recovery:
    """*case* with a credential in every text its engine gives: said, reported or raised."""

    def raises() -> BaseException:
        assert case.raises is not None
        exc = case.raises()
        exc.args = (f"{exc} {SECRET}",)
        return exc

    events = tuple(
        replace(
            event,
            text=f"{event.text} {SECRET}",
            stop_reason=(
                f"{event.stop_reason} {SECRET}"
                if event.stop_reason.startswith("error: process")
                else event.stop_reason
            ),
        )
        for event in case.events
    )
    return replace(case, events=events, raises=raises if case.raises else None)


@pytest.mark.asyncio
@pytest.mark.parametrize("masking", [True, False], ids=["mask_on", "mask_off"])
@pytest.mark.parametrize("capped", [True, False], ids=["cap", "no_cap"])
@pytest.mark.parametrize("streamed", [False, True], ids=["json", "stream"])
@pytest.mark.parametrize(
    "case",
    [
        *FAILURES,
        Recovery("signed out", raises=lambda: AcpAuthRequired("sign in")),
        Recovery("any other error", raises=lambda: RuntimeError("the engine fell over")),
    ],
    ids=lambda case: case.name,
)
async def test_the_error_of_a_turn_shows_no_credential(
    client, engine, seams, caplog, monkeypatch, case, streamed, capped, masking  # noqa: F811
) -> None:
    """Not in the answer, its stream, or the kept record, on disk, read back or replayed.

    The owner's redaction setting (*masking*) governs what the owner alone reads: the chat's
    own rows and the gateway's log. A caller's answer is redacted whatever it is.
    """
    monkeypatch.setattr(redaction_seams, "_redaction_off", not masking)
    caplog.set_level(logging.DEBUG)
    asked = CAPPED if capped else ASK
    engine.plays = _plays(client, engine, seams, _with_secret(case))
    if streamed:
        _response, sent = await _ask_stream(client, {**asked, "stream": True})
        answered = sent[-1]["response"]
        assert SECRET not in json.dumps(sent)
    else:
        _response, answered = await _ask(client, asked)
    # With no cap most of these are sent again, and the second prompt answers.
    if capped:
        assert answered["status"] == "failed" and answered["error"]["message"]
    _response, read = await _get(client, f"{PATH}/{answered['id']}")
    assert read["error"] == answered["error"]
    replayed = await _replayed(client, answered["id"])
    kept = [path for path in _store(client).directory.rglob("*") if path.is_file()]
    assert any(answered["id"] in path.name for path in kept), kept
    records = [path.read_text(encoding="utf-8") for path in kept]
    for shown in (*map(json.dumps, (answered, read, replayed)), *records):
        assert SECRET not in shown
    # The route's own lines name an error's type alone.
    own = [r for r in caplog.records if r.name.startswith("kiro_crew.dashboard.crew_api")]
    assert not [r for r in own if SECRET in r.getMessage()]
    if masking:
        assert SECRET not in SecretRedactionFilter([]).redact(caplog.text)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", FAILURES + UNFINISHED, ids=lambda case: case.name)
async def test_a_turn_with_no_cap_is_sent_again(client, engine, seams, case) -> None:  # noqa: F811
    engine.plays = _plays(client, engine, seams, case)
    _response, body = await _ask(client)
    assert engine.plays == [] and len(seams.queued) == 1
    assert body["status"] == "completed", json.dumps(body)
    assert body["usage"] == {"credits": 2.0}


@pytest.mark.asyncio
@pytest.mark.parametrize(("cap", "runs"), [(1, False), (1.5, True), (100, True)])
@pytest.mark.parametrize("case", UNFINISHED, ids=lambda case: case.name)
async def test_unfinished_work_goes_on_until_the_cap_is_spent(
    client, engine, seams, case, cap, runs  # noqa: F811
) -> None:
    """The caller is never told ``completed`` while the cap is what kept the work undone."""
    engine.plays = _plays(client, engine, seams, case)
    _response, body = await _ask(client, {**ASK, "crew": {"max_credits": cap}})
    assert (len(engine.plays), len(seams.queued)) == (0 if runs else 1, 1)
    assert seams.slot._queue == []
    assert body["status"] == ("completed" if runs else "incomplete"), json.dumps(body)
    assert body["incomplete_details"] == (None if runs else {"reason": "budget_exceeded"})
    assert body["usage"] == {"credits": 2.0 if runs else 1.0}
    assert body["error"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("cap", [2, 100, None])
@pytest.mark.parametrize("case", UNFINISHED, ids=lambda case: case.name)
async def test_a_continuation_that_leaves_the_work_unfinished_is_counted_and_gated_too(
    client, engine, seams, case, cap  # noqa: F811
) -> None:
    first, answers = _plays(client, engine, seams, case)
    # Not the same kind twice: each has a limit of its own.
    other = _case("promise only" if case.name.startswith("empty") else "empty reply")
    second = _plays(client, engine, seams, replace(other, on_engine=(("last_infra_error", None),)))
    engine.plays = [first, second[0], answers]
    _response, body = await _ask(client, {**ASK, "crew": {"max_credits": cap}} if cap else ASK)
    spent = cap == 2
    assert (len(engine.plays), len(seams.queued)) == (1 if spent else 0, 2)
    assert body["status"] == ("incomplete" if spent else "completed"), json.dumps(body)
    assert body["usage"] == {"credits": 2.0 if spent else 3.0}


@pytest.mark.asyncio
@pytest.mark.parametrize("cap", [2, 100, None])
@pytest.mark.parametrize("name", ["empty reply again", "promise only"])
async def test_the_runners_own_limit_ends_the_request_as_it_does_with_no_cap(
    client, engine, seams, name, cap  # noqa: F811
) -> None:
    """Nothing is left to send after the second one, so the cap kept nothing from running."""
    first, answers = _plays(client, engine, seams, _case(name))
    again = _plays(client, engine, seams, replace(_case(name), on_slot=()))[0]
    engine.plays = [first, again, answers]
    _response, body = await _ask(client, {**ASK, "crew": {"max_credits": cap}} if cap else ASK)
    assert (len(engine.plays), len(seams.queued)) == (1, 1)
    assert (body["status"], body["incomplete_details"]) == ("completed", None), json.dumps(body)
    assert body["usage"] == {"credits": 2.0}


@pytest.mark.asyncio
@pytest.mark.parametrize("cap", [1, 100, None])
@pytest.mark.parametrize("case", UNFINISHED, ids=lambda case: case.name)
async def test_the_owners_message_runs_instead_of_a_continuation(
    client, engine, seams, case, cap  # noqa: F811
) -> None:
    """It waits as the turn ends, so nothing is queued ahead of it, whatever is left."""
    unfinished, answers = _plays(client, engine, seams, case)

    async def play():
        _slot_of(client).queue_append("typed by the owner")
        async for event in unfinished():
            yield event

    engine.plays = [play, answers, answers]
    _response, body = await _ask(client, {**ASK, "crew": {"max_credits": cap}} if cap else ASK)
    slot = seams.slot
    said = [m["content"] for m in slot.messages if m["role"] == "user"]
    assert "typed by the owner" in said and slot._queue == []
    # Only a first empty turn is asked again even then, and that prompt passes the gate.
    asked_again = case.name == "empty reply"
    refused = asked_again and cap == 1
    assert len(seams.queued) == int(asked_again)
    assert len(engine.plays) == (0 if asked_again and not refused else 1)
    assert body["status"] == ("incomplete" if refused else "completed"), json.dumps(body)


@pytest.mark.asyncio
@pytest.mark.parametrize("cap", [100, None])
async def test_a_promise_made_under_auto_approve_is_noted_and_not_continued(
    client, engine, seams, monkeypatch, cap  # noqa: F811
) -> None:
    monkeypatch.setattr(chat_runner, "_slot_is_trusted", lambda _slot, **_kwargs: True)
    engine.plays = _plays(client, engine, seams, _case("promise only"))
    _response, body = await _ask(client, {**ASK, "crew": {"max_credits": cap}} if cap else ASK)
    assert (len(engine.plays), seams.queued) == (1, [])
    assert body["status"] == "completed", json.dumps(body)
    assert "Auto-continue is skipped" in json.dumps(list(seams.slot.messages), default=str)


@pytest.mark.asyncio
@pytest.mark.parametrize("cap", [1, 2])
async def test_a_failure_at_the_cap_announces_and_waits_for_no_retry(
    client, engine, seams, cap  # noqa: F811
) -> None:
    """At its cap or under it, the answer is the failure, never ``budget_exceeded``."""
    engine.plays = _plays(client, engine, seams, FAILURES[0])
    _response, body = await _ask(client, {**ASK, "crew": {"max_credits": cap}})
    assert (body["status"], body["incomplete_details"]) == ("failed", None), json.dumps(body)
    assert "Internal server error" in body["error"]["message"]
    assert _notices(seams.slot) == [] and seams.waited.await_count == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("capped", [True, False])
async def test_a_sign_in_that_ran_out_keeps_the_owners_words(
    client, engine, seams, capped  # noqa: F811
) -> None:
    async def play():
        seams.slot = _slot_of(client)
        seams.slot.queue_append("typed by the owner")
        engine.last_prompt_stats = _Stats(ONE)
        raise AcpAuthRequired("Sign in again")
        yield  # an async generator

    engine.plays = [play]
    _response, body = await _ask(client, CAPPED if capped else ASK)
    assert (body["status"], body["usage"]) == ("failed", {"credits": 1.0}), json.dumps(body)
    assert "Sign in again" in body["error"]["message"]
    assert [item["content"] for item in seams.slot._queue] == ["typed by the owner"]


@pytest.mark.asyncio
@pytest.mark.parametrize("answers", [True, False], ids=["canary answers", "canary fails"])
async def test_a_conversation_the_engine_keeps_refusing_is_replaced_and_not_resent(
    client, engine, seams, monkeypatch, answers  # noqa: F811
) -> None:
    """It takes the failed prompts two whole ladders take, one per capped request."""
    canary = AsyncMock(return_value="OK" if answers else "")
    monkeypatch.setattr(chat_runner, "run_bg_oneliner", canary)
    engine.served_model = "m1"
    discard = client.state.sessions.discard_conversation
    tries = 2 * (TRANSIENT_RETRIES + 1)
    slot = client.state.get_or_create_slot("resp-refused")
    for nth in range(1, tries + 1):
        turn_credit_cap.begin(slot, 100.0)
        engine.plays = _plays(client, engine, seams, FAILURES[0])
        await chat_runner._run_chat(client.state, slot, f"ask {nth}", _capped_request=True)
        assert len(engine.plays) == 1 and slot._queue == [] and _notices(slot) == []
        assert canary.await_count == (1 if nth == tries else 0)
        assert slot.messages[-1]["role"] in ("error", "done", "status")
    assert discard.await_count == int(answers)


# ── what is no retry after an error ──────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(("cap", "runs"), [(1, False), (1.5, True)])
@pytest.mark.parametrize("asked_by", ["stop hook", "refused tool"])
async def test_a_continuation_is_decided_by_the_cap_before_it_is_sent(
    client, engine, seams, monkeypatch, cap, runs, asked_by  # noqa: F811
) -> None:
    if asked_by == "stop hook":
        _hook_asks(monkeypatch, 1)
    else:
        owed = [[("shell", "the owner said no")]]
        monkeypatch.setattr(
            chat_runner, "_owed_refusal_reasons", lambda _turn: owed.pop() if owed else []
        )
    engine.plays = [_completes(engine, ONE), _completes(engine, ONE)]
    _response, body = await _ask(client, {**ASK, "crew": {"max_credits": cap}})
    assert (len(engine.plays), len(seams.queued)) == (0 if runs else 1, 1)
    assert seams.slot._queue == []
    assert body["status"] == ("completed" if runs else "incomplete"), json.dumps(body)
    assert body["incomplete_details"] == (None if runs else {"reason": "budget_exceeded"})
    assert body["usage"] == {"credits": 2.0 if runs else 1.0}


@pytest.mark.asyncio
@pytest.mark.parametrize("cap", [2, None])
async def test_the_second_of_two_continuations_is_not_sent_once_the_first_spent_the_cap(
    client, engine, seams, monkeypatch, cap  # noqa: F811
) -> None:
    """Both are queued by one Stop, before the first is billed; the owner's words still run."""
    _hook_asks(monkeypatch, 1, hooks=2)

    async def spends():
        _slot_of(client).queue_append("typed by the owner")
        async for event in _completes(engine, ONE)():
            yield event

    engine.plays = [_completes(engine, ONE), spends, *[_completes(engine, ONE)] * 2]
    _response, body = await _ask(client, {**ASK, "crew": {"max_credits": cap}} if cap else ASK)
    slot = seams.slot
    assert (len(engine.plays), len(seams.queued), slot._queue) == (1 if cap else 0, 2, [])
    assert body["status"] == ("incomplete" if cap else "completed"), json.dumps(body)
    assert body["incomplete_details"] == ({"reason": "budget_exceeded"} if cap else None)
    assert "typed by the owner" in [m["content"] for m in slot.messages if m["role"] == "user"]


@pytest.mark.asyncio
@pytest.mark.parametrize("capped", [True, False])
async def test_a_hook_limit_reached_with_the_cap_is_no_budget_stop(
    client, engine, seams, monkeypatch, capped  # noqa: F811
) -> None:
    """The limit stops the turn, so nothing is left to send and its card stays."""
    _hook_asks(monkeypatch, 2)
    config = KiroCrewConfig.load()
    config.agent.max_stop_hook_nudges = 1
    monkeypatch.setattr(KiroCrewConfig, "load", lambda *_a, **_k: config)
    engine.plays = [_completes(engine, ONE)] * 3
    _response, body = await _ask(client, {**ASK, "crew": {"max_credits": 2}} if capped else ASK)
    assert (len(engine.plays), len(seams.queued)) == (1, 1)
    assert (body["status"], body["incomplete_details"]) == ("completed", None), json.dumps(body)
    said = [str(m["content"]) for m in seams.slot.messages]
    assert len([text for text in said if "max_stop_hook_nudges = 1" in text]) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("cap", [1, None])
async def test_a_continuation_asked_after_a_compaction_is_not_sent_past_the_cap(
    client, engine, seams, monkeypatch, cap  # noqa: F811
) -> None:
    _hook_asks(monkeypatch, 1)

    async def compacts():
        engine.last_prompt_stats = _Stats(ONE)
        yield LLMEvent(kind=EVENT_COMPACTION_STATUS, text="started")
        yield LLMEvent(kind=EVENT_COMPACTION_STATUS, text="completed")
        yield _text("All done.")
        yield _end()

    engine.plays = [compacts, _completes(engine, ONE)]
    _response, body = await _ask(client, {**ASK, "crew": {"max_credits": cap}} if cap else ASK)
    assert (len(engine.plays), len(seams.queued)) == (1 if cap else 0, 1)
    assert body["status"] == ("incomplete" if cap else "completed"), json.dumps(body)


def _token_roles() -> dict[str, str]:
    """The row role each notice token means something on, from the page's own table."""
    page = Path(__file__).resolve().parents[1] / "website/src/pages/chat/gatewayNotice.ts"
    found = re.findall(r"^  (\w+): \{ role: '(\w+)'", page.read_text(encoding="utf-8"), re.M)
    assert found
    return dict(found)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", FAILURES + UNFINISHED, ids=lambda case: case.name)
async def test_every_status_row_of_a_capped_turn_has_its_translation(
    client, engine, seams, case  # noqa: F811
) -> None:
    """The page translates a row by its notice token, and only in the role the token names."""
    engine.plays = _plays(client, engine, seams, case)
    await _ask(client, CAPPED)
    roles = _token_roles()
    for row in seams.slot.messages:
        token = (row.get("meta") or {}).get(GATEWAY_NOTICE_META_KEY)
        assert token is None or roles[token] == row["role"], row


@pytest.mark.asyncio
async def test_a_capped_turn_whose_compaction_failed_shows_one_translated_row(
    client, engine, seams  # noqa: F811
) -> None:
    """The row that says the turn ended carries a notice token, so the page translates it."""
    engine.plays = _plays(client, engine, seams, _case("compaction failed"))
    _response, body = await _ask(client, CAPPED)
    assert body["error"]["message"] == "Compaction failed before the turn finished."
    rows = [row for row in seams.slot.messages if row["role"] in ("error", "notice")]
    assert [row["meta"]["notice"] for row in rows] == ["compaction_failed_turn_ended"]


@pytest.mark.asyncio
async def test_the_refusal_of_an_engine_without_credits_has_its_translation(
    client, engine, seams, monkeypatch  # noqa: F811
) -> None:
    _hook_asks(monkeypatch, 1)

    async def changes():
        engine.capabilities = None
        async for event in _completes(engine, ONE)():
            yield event

    engine.plays = [changes, _completes(engine, ONE)]
    _response, body = await _ask(client, CAPPED)
    assert "reports credits" in body["error"]["message"]
    (row,) = [m for m in seams.slot.messages if m["role"] == "error"]
    assert _token_roles()[row["meta"][GATEWAY_NOTICE_META_KEY]] == "error"


@pytest.mark.asyncio
@pytest.mark.parametrize("cap", [1, 100])
async def test_a_hook_does_not_continue_a_turn_that_failed(
    client, engine, seams, monkeypatch, cap  # noqa: F811
) -> None:
    """The first failure is the answer: at the cap it is no ``budget_exceeded``."""
    _hook_asks(monkeypatch, 1)
    engine.plays = _plays(client, engine, seams, _case("refusal"))
    _response, body = await _ask(client, {**ASK, "crew": {"max_credits": cap}})
    assert (len(engine.plays), seams.slot._queue) == (1, [])
    assert (body["status"], body["incomplete_details"]) == ("failed", None), json.dumps(body)
    assert body["error"]["message"] and body["usage"] == {"credits": 1.0}


@pytest.mark.asyncio
async def test_an_empty_continuation_at_the_cap_keeps_the_reply_already_given(
    client, engine, seams, monkeypatch  # noqa: F811
) -> None:
    _hook_asks(monkeypatch, 1)
    empty = _case("empty reply")

    async def replies():
        engine.last_prompt_stats = _Stats(ONE)
        yield _text("All done.")
        yield _end()

    engine.plays = [replies, *_plays(client, engine, seams, empty)]
    _response, body = await _ask(client, {**ASK, "crew": {"max_credits": 2}})
    assert len(engine.plays) == 1 and len(seams.queued) == 2
    assert (body["status"], body["usage"]) == ("incomplete", {"credits": 2.0}), json.dumps(body)
    assert "All done." in json.dumps(body["output"])


@pytest.mark.asyncio
async def test_a_reply_given_before_a_compaction_at_the_cap_is_kept(
    client, engine, seams  # noqa: F811
) -> None:
    async def compacts():
        engine.last_prompt_stats = _Stats(ONE)
        yield _text("All done.")
        yield LLMEvent(kind=EVENT_COMPACTION_STATUS, text="started")
        yield LLMEvent(kind=EVENT_COMPACTION_STATUS, text="completed")
        yield _end()

    engine.plays = [compacts, _completes(engine, ONE)]
    _response, body = await _ask(client, {**ASK, "crew": {"max_credits": 1}})
    assert (len(engine.plays), len(seams.queued)) == (1, 1)
    assert (body["status"], body["usage"]) == ("incomplete", {"credits": 1.0}), json.dumps(body)
    assert "All done." in json.dumps(body["output"])


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["transient before a token", "refusal"])
async def test_a_reply_to_a_waiting_message_does_not_hide_the_failure(
    client, engine, seams, name  # noqa: F811
) -> None:
    """The owner's message runs next, and the request is still answered with its error."""
    fails, _ = _plays(client, engine, seams, _case(name))

    async def play():
        _slot_of(client).queue_append("typed by the owner")
        async for event in fails():
            yield event

    async def replies():
        engine.last_prompt_stats = _Stats(ONE)
        yield _text("An answer for the owner.")
        yield _end()

    engine.plays = [play, replies]
    _response, body = await _ask(client, CAPPED)
    assert engine.plays == [] and seams.slot._queue == []
    assert body["status"] == "failed" and body["error"]["message"], json.dumps(body)
    assert "An answer for the owner." not in json.dumps(body)


@pytest.mark.asyncio
@pytest.mark.parametrize("cap", [1, 100])
async def test_a_declined_tool_call_is_no_failure_of_the_turn(
    client, engine, seams, cap  # noqa: F811
) -> None:
    """The approval nobody answered leaves a card; the turn is asked for its closing reply."""

    async def declined():
        engine.last_prompt_stats = _Stats(ONE)
        meta = {HOST_DECLINE_CAUSE_META_KEY: "approval_timeout"}
        yield _text("Running it.")
        yield LLMEvent(kind=EVENT_TOOL_CALL, title="shell", tool_kind="execute", tool_call_id="t1")
        _slot_of(client).append("error", "The approval timed out", "msg msg-err", meta=meta)
        yield _end()

    engine.plays = [declined, _completes(engine, ONE)]
    _response, body = await _ask(client, {**ASK, "crew": {"max_credits": cap}})
    runs = cap == 100
    assert (len(engine.plays), len(seams.queued)) == (0 if runs else 1, 1)
    assert body["status"] == ("completed" if runs else "incomplete"), json.dumps(body)
    assert body["usage"] == {"credits": 2.0 if runs else 1.0}
    assert "Running it." in json.dumps(body["output"])


@pytest.mark.asyncio
async def test_a_failure_of_an_earlier_turn_does_not_stop_a_continuation(
    client, engine, seams, monkeypatch  # noqa: F811
) -> None:
    _hook_asks(monkeypatch, 1)
    slot = client.state.get_or_create_slot("resp-again")
    # A reply that follows does not clear this error, so only the turn's own start does.
    slot.append("error", "an earlier turn failed", "msg msg-err", meta={TURN_FAILED_META: True})
    turn_credit_cap.begin(slot, 100.0)
    engine.plays = [_completes(engine, ONE), _completes(engine, ONE)]
    await chat_runner._run_chat(client.state, slot, "ask", _capped_request=True)
    await async_wait_until(lambda: not engine.plays)  # the continuation reached the engine
    assert len(seams.queued) == 1 and slot._credit_stopped is False


@pytest.mark.asyncio
async def test_a_continuation_that_fails_is_not_sent_again(
    client, engine, seams, monkeypatch  # noqa: F811
) -> None:
    _hook_asks(monkeypatch, 1)
    engine.plays = [_completes(engine, ONE), *_plays(client, engine, seams, FAILURES[0])]
    _response, body = await _ask(client, CAPPED)
    assert len(engine.plays) == 1 and len(seams.queued) == 1
    assert (body["status"], body["usage"]) == ("failed", {"credits": 2.0}), json.dumps(body)


@pytest.mark.asyncio
@pytest.mark.parametrize("capped", [True, False], ids=["cap", "no_cap"])
@pytest.mark.parametrize("images", [True, False], ids=["images", "no_images"])
async def test_a_capped_turn_too_big_to_send_is_not_compacted_or_resent(
    client, engine, seams, monkeypatch, images, capped  # noqa: F811
) -> None:
    case = Recovery("context overflow", raises=lambda: _error(context_overflow=True))
    strip = AsyncMock()
    real_capabilities = chat_runner.capabilities_of

    def _capabilities(of: Any) -> Any:
        caps = real_capabilities(of)
        if of is not engine:
            return caps
        return replace(caps, keeps_session_across_compaction=True, compacts_inline=True)

    monkeypatch.setattr(chat_runner, "capabilities_of", _capabilities)
    monkeypatch.setattr(chat_runner, "_has_strippable_images", lambda _sid: images)
    monkeypatch.setattr(chat_runner, "_strip_session_images", strip)
    client.state.sessions.mapped_sid = MagicMock(return_value="native-1")
    client.state.sessions.compact_wait_budget_secs = MagicMock(return_value=5.0)
    engine.compact = AsyncMock()
    engine.wait_for_compaction = AsyncMock(return_value={"type": "completed"})
    engine.plays = _plays(client, engine, seams, case)
    _response, body = await _ask(client, CAPPED if capped else ASK)
    assert strip.await_count == int(images)
    if capped:
        assert len(engine.plays) == 1 and seams.queued == []
        engine.compact.assert_not_awaited()
        assert body["status"] == "failed" and body["usage"] == {"credits": 1.0}
    else:
        assert engine.plays == [] and len(seams.queued) == 1
        assert engine.compact.await_count == int(not images)
