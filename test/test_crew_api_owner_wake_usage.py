# SPDX-License-Identifier: Apache-2.0
"""What a wake of the owner's program says its turn used: the refs one turn took, what the
engine billed it, and the model, engine and engine version that served it.

The first section drives the registered route on a real data home; the second reads what
served a turn off a stand-in session; the third reads back what is kept beside the stream.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from test_crew_api_owner_bot_wake import BOT, _ends, _events, world  # noqa: F401
from test_crew_api_responses import _hermetic_home  # noqa: F401 -- autouse fixture
from turn_harness import ScriptedProvider, TurnScript, run_turn

from kiro_crew import platform_compat
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, AcpEvent
from kiro_crew.acp.types_stop import (
    STOP_REASON_CANCEL_UNACKED,
    STOP_REASON_COMPACTION_FAILED,
    STOP_REASON_STALE_RECOVER,
    STOP_REASON_TIMEOUT,
    STOP_REASON_TOOL_STALL,
)
from kiro_crew.agent_sdk.drivers.acp_turn_vocab import TurnUsage
from kiro_crew.dashboard import app_bot_wake, chat_runner
from kiro_crew.dashboard import crew_api_event_records as records
from kiro_crew.dashboard import crew_api_instance_events as instance_events
from kiro_crew.dashboard import crew_api_owner_bot_wake as owner_wake
from kiro_crew.dashboard import turn_end_event as tee
from kiro_crew.dashboard.chat_turn.queue_cycle import _TurnExit
from kiro_crew.dashboard.chat_turn.turn_stats import _MAX_MODEL_ID_LEN
from kiro_crew.providers.acp import AcpProvider

RAN_ON = {"model": "model-a", "engine": "kiro", "engine_version": "2.13.0"}
LATER = {"model": "model-b", "engine": "kiro", "engine_version": "2.13.0"}
#: The fields a wake's event had before it said what the turn used.
OLD = {"bot": BOT, "wake_ref": "a", "result": "completed"}


def _turn_ends(
    world: Any,  # noqa: F811
    billed: TurnUsage | None,
    ran_on: dict[str, str],
    *,
    actor: str = "gateway",
    turn_id: str = "last",
    result: str | None = "completed",
) -> None:
    owner_wake.note_turn_end(
        world.state, world.slot, result, actor=actor, turn_id=turn_id, billed=billed, ran_on=ran_on
    )


async def _ended(world: Any) -> list[dict[str, Any]]:  # noqa: F811
    await world.over()
    return _events()


# ── one wake ──


@pytest.mark.asyncio
async def test_two_refs_of_one_turn_are_billed_once(world) -> None:  # noqa: F811
    await world.wake("first")
    await world.started()
    await world.wake("b")
    await world.wake("c")
    world.end()
    await world.started(2)
    _turn_ends(world, TurnUsage(credits=0.25), RAN_ON)
    first, b, c = await _ended(world)
    # The turn before it was billed nothing that was read: no field, and not 0.
    assert first == {**OLD, "wake_ref": "first", "turn_refs": ["first"]}
    both = {**OLD, "turn_refs": ["b", "c"], **RAN_ON}
    assert b == {**both, "wake_ref": "b", "usage": {"credits": 0.25}}
    assert c == {**both, "wake_ref": "c"}


@pytest.mark.asyncio
async def test_tokens_are_given_as_the_responses_api_gives_them(world) -> None:  # noqa: F811
    await world.wake()
    await world.started()
    billed = TurnUsage(input_tokens=3, cache_read_tokens=40, output_tokens=5, cost_usd=0.2)
    _turn_ends(world, billed, RAN_ON)
    (event,) = await _ended(world)
    assert event["usage"] == {"input_tokens": 43, "output_tokens": 5, "total_tokens": 48}


@pytest.mark.asyncio
@pytest.mark.parametrize("billed", [None, TurnUsage(), TurnUsage(cost_usd=0.2)])
async def test_what_was_not_read_is_left_out(world, billed) -> None:  # noqa: F811
    await world.wake()
    await world.started()
    _turn_ends(world, billed, {})
    assert await _ended(world) == [{**OLD, "turn_refs": ["a"]}]


@pytest.mark.asyncio
async def test_a_continuation_adds_its_cost_and_the_last_model_is_named(
    world,  # noqa: F811
) -> None:
    await world.wake()
    await world.started()
    more = world.queue_a_continuation()
    _turn_ends(world, TurnUsage(credits=0.25), RAN_ON, turn_id="first")
    assert _ends() == []
    world.drop(more)
    _turn_ends(world, TurnUsage(credits=0.5), LATER)
    (event,) = await _ended(world)
    assert event == {**OLD, "turn_refs": ["a"], **LATER, "usage": {"credits": 0.75}}


@pytest.mark.asyncio
async def test_the_owners_own_turn_in_between_is_not_the_wakes(world) -> None:  # noqa: F811
    await world.wake()
    await world.started()
    more = world.queue_a_continuation()
    mine = world.slot.queue_insert(0, "the owner's message")
    _turn_ends(world, TurnUsage(credits=0.25), RAN_ON, turn_id="first")
    world.drop(mine)
    _turn_ends(world, TurnUsage(credits=8.0), LATER, actor="user", turn_id="u")
    world.drop(more)
    _turn_ends(world, TurnUsage(credits=0.5), RAN_ON)
    (event,) = await _ended(world)
    assert event["usage"] == {"credits": 0.75}
    assert event["model"] == "model-a"


TOKENS = TurnUsage(input_tokens=3, output_tokens=5)
COUNTED = {"input_tokens": 3, "output_tokens": 5, "total_tokens": 8}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("first", "then", "result", "usage"),
    [
        pytest.param(None, TurnUsage(credits=0.5), "completed", None, id="first unread"),
        pytest.param(TurnUsage(credits=0.5), None, "completed", None, id="continuation unread"),
        pytest.param(TurnUsage(credits=0.5), None, "failed", None, id="continuation failed"),
        pytest.param(TOKENS, TurnUsage(cost_usd=0.2), "completed", None, id="a price alone"),
        pytest.param(
            TOKENS,
            TurnUsage(input_tokens=3, output_tokens=5, unbilled_answers=1),
            "completed",
            None,
            id="a message typed into the continuation had no figure",
        ),
        pytest.param(TOKENS, TurnUsage(credits=0.5), "completed", None, id="nothing in common"),
        pytest.param(
            TOKENS,
            TurnUsage(input_tokens=1, output_tokens=1, credits=0.5),
            "completed",
            {"input_tokens": 4, "output_tokens": 6, "total_tokens": 10},
            id="credits of one turn only",
        ),
        pytest.param(TOKENS, None, None, COUNTED, id="a continuation that never ran used nothing"),
    ],
)
async def test_a_figure_one_turn_did_not_give_is_not_given_for_the_wake(
    world, first, then, result, usage  # noqa: F811
) -> None:
    """A sum with a turn missing reads as the whole cost and is too low."""
    await world.wake()
    await world.started()
    more = world.queue_a_continuation()
    _turn_ends(world, first, RAN_ON, turn_id="first")
    world.drop(more)
    _turn_ends(world, then, LATER, result=result)
    (event,) = await _ended(world)
    assert event.get("usage") == usage
    assert event["turn_refs"] == ["a"]


@pytest.mark.asyncio
@pytest.mark.parametrize("second_runs", [True, False])
async def test_a_stop_while_a_continuation_runs_gives_no_partial_cost(
    world, monkeypatch, second_runs  # noqa: F811
) -> None:
    """The wake ends at the Stop, before what runs then is billed."""
    from kiro_crew.dashboard.chat_api import turn_stop

    monkeypatch.setattr(world.state.sessions, "stop_turn", AsyncMock(return_value="soft"))
    await world.wake()
    await world.started()
    second = world.queue_a_continuation()
    world.queue_a_continuation()
    _turn_ends(world, TurnUsage(credits=0.25), RAN_ON, turn_id="first")
    if second_runs:
        world.drop(second)
    await turn_stop.stop_slot_turn_for_person(world.state, world.slot, person=True)
    _turn_ends(world, TurnUsage(credits=0.5), LATER, turn_id="2", result="cancelled")
    (event,) = await _ended(world)
    known = {**OLD, "result": "cancelled", "turn_refs": ["a"], **RAN_ON}
    if second_runs:
        del known["model"]
        assert event == known
    else:
        assert event == {**known, "usage": {"credits": 0.25}}


@pytest.mark.asyncio
async def test_a_wake_whose_turn_never_ran_says_nothing_of_one(world) -> None:  # noqa: F811
    await world.wake()
    await world.started()
    _turn_ends(world, None, {}, result=None)
    (event,) = await _ended(world)
    assert set(event) == set(OLD)


@pytest.mark.asyncio
@pytest.mark.parametrize("engine_ended", [True, False])
async def test_the_turns_real_tail_hands_over_what_it_used(
    world, monkeypatch, engine_ended  # noqa: F811
) -> None:
    """What the turn's end recorded reaches the wake's event through ``_end_turn_tail``."""
    monkeypatch.setattr("kiro_crew.metrics.harness.harness_of", lambda _client: "kiro")
    await world.wake()
    await world.started()
    turn = _closed_turn("end_turn" if engine_ended else STOP_REASON_TIMEOUT)
    turn.turn_exit.reached_provider = turn.turn_exit.landed = True
    await chat_runner._end_turn_tail(world.state, world.slot, turn.turn_exit)
    (event,) = await _ended(world)
    if engine_ended:
        assert event == {**OLD, "turn_refs": ["a"], **RAN_ON, "usage": {"credits": 0.25}}
    else:
        # What was read of a prompt the gateway gave up on may not be all of it.
        assert "usage" not in event and "model" not in event


@pytest.mark.asyncio
@pytest.mark.parametrize("waits_in", ["persist_token_record_async", "_settle_echo_hold"])
async def test_a_stop_while_the_cost_is_saved_loses_neither_cost_nor_model(
    world, monkeypatch, waits_in  # noqa: F811
) -> None:
    """A real turn, cancelled inside a wait that comes after the engine's end: the save of
    its usage, or the one before it that can save the session."""
    from kiro_crew.dashboard.chat_api import turn_stop

    saving: list[str] = []

    async def cancelled_save(*_args: Any, **_kwargs: Any) -> None:
        saving.append("reached")
        raise asyncio.CancelledError()

    monkeypatch.setattr("kiro_crew.metrics.harness.harness_of", lambda _client: "kiro")
    monkeypatch.setattr(ScriptedProvider, "served_model", "model-a", raising=False)
    monkeypatch.setattr(ScriptedProvider, "agent_version", "2.13.0", raising=False)
    monkeypatch.setattr(
        ScriptedProvider, "available_models", lambda _self: [{"modelId": "model-a"}], raising=False
    )
    ended: list[dict[str, Any]] = []
    with monkeypatch.context() as during:
        during.setattr(chat_runner, waits_in, cancelled_save)
        during.setattr(
            owner_wake,
            "note_turn_end",
            lambda _state, _slot, result, **kwargs: ended.append({"result": result, **kwargs}),
        )
        text = AcpEvent(kind=EVENT_TEXT_CHUNK, text="Done.")
        end = AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn", usage=TurnUsage(credits=0.25))
        await run_turn(TurnScript(events=[text, end]))
    assert saving
    (last,) = ended
    monkeypatch.setattr(world.state.sessions, "stop_turn", AsyncMock(return_value="soft"))
    await world.wake()
    await world.started()
    await turn_stop.stop_slot_turn_for_person(world.state, world.slot, person=True)
    _turn_ends(world, last["billed"], last["ran_on"], result=last["result"])
    (event,) = await _ended(world)
    assert event == {
        **OLD,
        "result": "cancelled",
        "turn_refs": ["a"],
        **RAN_ON,
        "usage": {"credits": 0.25},
    }


# ── what served it ──


def _session(**fields: Any) -> Any:
    base = {
        "backend": "",
        "served_model": "model-a",
        "agent_version": "2.13.0",
        "available_models": lambda: [{"modelId": "model-a"}],
    }
    return SimpleNamespace(**{**base, **fields})


def test_the_engines_own_words_are_given(monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.metrics.harness.harness_of", lambda _client: "kiro")
    assert tee.served_by(_session()) == RAN_ON


@pytest.mark.parametrize("harness", ["unknown", "other"])
def test_an_engine_with_no_name_of_its_own_is_left_out(monkeypatch, harness) -> None:
    monkeypatch.setattr("kiro_crew.metrics.harness.harness_of", lambda _client: harness)
    assert "engine" not in tee.served_by(_session())


def test_a_model_that_was_only_asked_for_is_not_given() -> None:
    asked = _session(served_model="", _model="model-asked", model="model-asked")
    assert "model" not in tee.served_by(asked)


def test_a_model_given_as_a_launch_argument_is_not_named(monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.metrics.harness.harness_of", lambda _client: "strands")
    given = tee.served_by(_session(backend="strands", available_models=lambda: []))
    assert given == {"engine": "strands", "engine_version": "2.13.0"}


@pytest.mark.parametrize("backend", ["kas", "codex"])
@pytest.mark.parametrize("on", ["model-b", "auto"])
def test_a_model_told_only_in_the_sessions_option_is_given(backend, on) -> None:
    """The real session classes: KAS sends no list, so ``available_models()`` stays empty."""
    runtime = SimpleNamespace(acp_backend=backend, agent_version="2.13.0")
    handle = AcpSessionHandle("sid-1", asyncio.Queue(), runtime)
    session = AcpSessionProvider.__new__(AcpSessionProvider)
    session._handle, session._runtime = handle, runtime
    provider = AcpProvider.__new__(AcpProvider)
    provider._client = session
    assert "model" not in tee.served_by(provider)
    options = [{"value": "auto"}, {"value": "model-b"}]
    select = {"id": "model", "type": "select", "currentValue": on, "options": options}
    handle.store_config_options({"configOptions": [select]})
    assert bool(provider.available_models()) is (backend == "codex")
    assert tee.served_by(provider).get("model") == (None if on == "auto" else on)


def test_the_model_the_engine_moved_the_prompt_onto_is_given(monkeypatch) -> None:
    monkeypatch.setattr(
        "kiro_crew.dashboard.engine_fallback.engine_served_model", lambda _client: "model-b"
    )
    assert tee.served_by(_session())["model"] == "model-b"


def test_auto_is_no_model() -> None:
    assert "model" not in tee.served_by(_session(served_model="auto"))


def _claude_session(option: Any, *, wrapped: bool) -> Any:
    """A Claude Code session pinned to ``model-a`` whose adapter's select shows *option*."""
    options = [{"id": "mode", "currentValue": "plan"}, {"id": "model", "currentValue": option}]
    if wrapped:
        return _session(backend="claude", client=SimpleNamespace(acp_config_options=options))
    return _session(backend="claude", acp_config_options=options)


@pytest.mark.parametrize("harness", ["claude", "claude_code"])
def test_claudes_name_for_no_model_is_not_given(monkeypatch, harness) -> None:
    monkeypatch.setattr("kiro_crew.metrics.harness.harness_of", lambda _client: harness)
    options = [{"id": "model", "currentValue": "default"}]
    session = _session(served_model="default", acp_config_options=options)
    assert "model" not in tee.served_by(session)


@pytest.mark.parametrize("wrapped", [True, False])
@pytest.mark.parametrize(
    ("harness", "option", "model"),
    [
        ("claude", "Model-A", "model-a"),
        ("claude", "model-b", None),  # Claude Code moved it, and served_model kept the old one
        ("claude_code", "model-b", None),
        ("claude", None, "model-a"),
        ("codex", "model-b", "model-a"),  # its select spells a model another way
    ],
)
def test_a_model_claude_code_moved_off_is_not_named(
    monkeypatch, harness, option, model, wrapped
) -> None:
    monkeypatch.setattr("kiro_crew.metrics.harness.harness_of", lambda _client: harness)
    assert tee.served_by(_claude_session(option, wrapped=wrapped)).get("model") == model


@pytest.mark.parametrize("wrapped", [True, False])
@pytest.mark.parametrize(
    ("setting", "option", "answered", "model"),
    [
        ("opus", "opus", "claude-opus-5-5", "opus"),  # the setting's own name is kept
        ("haiku", "haiku", "claude-3-5-haiku-20241022", None),
        ("claude-opus-5-5[1m]", None, "claude-opus-5-5", None),
        ("claude-opus-5-5", None, "claude-opus-5-5-20261101", None),
        ("global.anthropic.claude-opus-5-5-v1:0", None, "claude-opus-5-5", None),
        ("us.anthropic.claude-opus-5-5[1m]", None, "claude-opus-5", "claude-opus-5"),
        # One dated release answered in place of another; a date or revision only one gives.
        ("claude-opus-5-5-20261101", None, "claude-opus-5-5-20260915", "claude-opus-5-5-20260915"),
        ("claude-opus-5-5-20261101", None, "claude-opus-5-5", None),
        ("us.anthropic.claude-opus-5-5-20261101-v1:0", None, "claude-opus-5-5-20261101", None),
        ("default", "default", "claude-opus-5-5", "claude-opus-5-5"),
        ("opus", "claude-opus-4-8", "claude-opus-4-8", "claude-opus-4-8"),  # it moved the session
        ("opus", "opus", "claude-sonnet-5", "claude-sonnet-5"),  # it moved this answer alone
        ("opus", "opus", None, "opus"),  # an adapter that names no model
        ("claude-opus-5-5", None, "claude-opus-5", "claude-opus-5"),
        ("default", "default", "", ""),
        ("opus", "opus", "", ""),  # it named one that is no usable name: not known
        ("default", "default", None, ""),
    ],
)
def test_a_claude_turn_names_the_model_that_answered(
    monkeypatch, setting, option, answered, model, wrapped
) -> None:
    """*model* is None where the setting names what answered, so its own name is kept."""
    monkeypatch.setattr("kiro_crew.metrics.harness.harness_of", lambda _client: "claude")
    held = {
        "acp_config_options": [{"id": "model", "currentValue": option or setting}],
        "last_prompt_stats": SimpleNamespace(answered_by=answered),
    }
    fields = {"client": SimpleNamespace(**held)} if wrapped else held
    given = tee.served_by(_session(served_model=setting, **fields)).get("model", "")
    assert given == (setting if model is None else model)


def test_only_claude_code_is_named_by_what_answered(monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.metrics.harness.harness_of", lambda _client: "codex")
    session = _session(last_prompt_stats=SimpleNamespace(answered_by="model-b"))
    assert tee.served_by(session)["model"] == "model-a"


def _closed_turn(ended_as: str | None, *, stopped: str = "", synthetic: bool = False) -> Any:
    """A turn whose terminal said *ended_as* (None: none came), through both of its notes."""
    turn = SimpleNamespace(
        _crew_log_terminal=None if ended_as is None else {"stop_reason": ended_as},
        _crew_log_turn_open=True,
        _stop_reason=stopped or ended_as or "",
        client=_session(),
        turn_exit=_TurnExit(),
    )
    if ended_as is not None:
        end = AcpEvent(
            kind=EVENT_COMPLETE,
            stop_reason=ended_as,
            synthetic_completion=synthetic,
            usage=TurnUsage(credits=0.25),
        )
        tee.note_engine_end(turn, end)  # type: ignore[arg-type]
    tee.note_turn_closed(turn)  # type: ignore[arg-type]
    return turn


@pytest.mark.parametrize(
    ("ended_as", "model"),
    [
        *[(r, "model-a") for r in ("end_turn", "cancelled", "max_tokens")],
        # It broke off or the gateway gave up on it: a recovery may have moved the session.
        (None, None),
        *[
            (r, None)
            for r in (
                STOP_REASON_STALE_RECOVER,
                STOP_REASON_TIMEOUT,
                STOP_REASON_TOOL_STALL,
                STOP_REASON_COMPACTION_FAILED,
                STOP_REASON_CANCEL_UNACKED,
                "",  # the gateway's end of a turn whose tools the engine interrupted
            )
        ],
    ],
)
@pytest.mark.parametrize("stopped", ["", "cancelled"])  # a cancel can land as it settles
def test_cost_and_model_are_given_only_when_the_engine_ended_the_prompt(
    ended_as, model, stopped
) -> None:
    turn_exit = _closed_turn(ended_as, stopped=stopped).turn_exit
    assert turn_exit.ran_on.get("model") == model
    assert turn_exit.billed == (TurnUsage(credits=0.25) if model else None)
    assert turn_exit.ran_on["engine_version"] == "2.13.0"


def test_a_silent_turn_the_gateway_ended_as_done_is_not_the_engines_end() -> None:
    turn_exit = _closed_turn("end_turn", synthetic=True).turn_exit
    assert turn_exit.ended == "completed"
    assert turn_exit.billed is None and "model" not in turn_exit.ran_on


def test_the_model_is_read_as_the_prompt_ends_not_as_the_turn_closes() -> None:
    """What runs in between can move the session onto another model."""
    turn = _closed_turn("end_turn")
    turn.client.served_model = "model-b"
    tee.note_turn_closed(turn)
    assert turn.turn_exit.ran_on["model"] == "model-a"


def test_an_engine_that_names_no_version_gives_its_bundles() -> None:
    kas = _session(agent_version="", kas_bundle_engine_version="1.4.2")
    assert tee.served_by(kas)["engine_version"] == "1.4.2"


@pytest.mark.parametrize(
    "bad",
    [
        pytest.param("m" * (tee.MAX_NAME_CHARS + 1), id="too long"),
        pytest.param("password=" + "tR7kPq2LmZx9Wv", id="the redactor changes it"),
        pytest.param(7, id="not a string"),
    ],
)
def test_a_name_that_cannot_be_given_whole_is_left_out(bad) -> None:
    given = tee.served_by(_session(served_model=bad, agent_version=bad))
    assert "model" not in given and "engine_version" not in given


def test_a_name_the_active_policy_would_redact_is_left_out(monkeypatch) -> None:
    monkeypatch.setattr(
        "kiro_crew.platform.context.redact_via_context", lambda text: text.replace("model-a", "[x]")
    )
    given = tee.served_by(_session())
    assert "model" not in given and given["engine_version"] == "2.13.0"


def test_the_longest_name_is_given_whole() -> None:
    assert tee.MAX_NAME_CHARS == _MAX_MODEL_ID_LEN
    longest = "m" * tee.MAX_NAME_CHARS
    assert tee.served_by(_session(served_model=longest))["model"] == longest


def test_a_session_that_cannot_be_read_gives_nothing() -> None:
    class Broken:
        @property
        def served_model(self) -> str:
            raise RuntimeError("gone")

    assert tee.served_by(Broken()) == {}
    assert "model" not in tee.served_by(None)


# ── what is kept beside the stream ──

OWNER = instance_events.OWNER_STREAM
USED = {"turn_refs": ["a"], **RAN_ON, "usage": {"credits": 0.25}}


@pytest.fixture
def log(tmp_path) -> instance_events.InstanceLog:
    return instance_events.InstanceLog(directory=tmp_path / "instance")


def _wake(log: instance_events.InstanceLog, ref: str, used: dict[str, Any] | None = None) -> None:
    event_id = instance_events.new_event_id()
    log.keep_used(OWNER, [event_id], {**USED, "turn_refs": [ref]} if used is None else used)
    log.announce(
        instance_events.BOT_TURN_COMPLETED,
        None,
        bot=BOT,
        wake_ref=ref,
        result="completed",
        event_id=event_id,
    )


def _read(log: instance_events.InstanceLog, since: int = 0) -> list[dict[str, Any]]:
    return [e["data"] for e in log.events_after(OWNER, since, 100)["events"]]


def _whole(ref: str) -> dict[str, Any]:
    return {**OLD, "wake_ref": ref, **USED, "turn_refs": [ref]}


def _beside(log: instance_events.InstanceLog) -> list[str]:
    return [one for one in log._used_path(OWNER).read_text().split("\n") if one]


def test_the_events_own_line_holds_what_an_older_build_reads(log) -> None:
    """An older build takes a line with any other field as a bad stream, and drops it whole."""
    _wake(log, "a")
    (line,) = log._path(OWNER).read_text().splitlines()
    assert json.loads(line)["data"] == OLD
    assert _read(log) == [_whole("a")]


@pytest.mark.parametrize(
    ("kept", "read"),
    [
        pytest.param({"later_field": {"x": 1}, "engine": "kiro"}, {"engine": "kiro"}, id="newer"),
        pytest.param({"model": 7, "engine": "kiro"}, {"engine": "kiro"}, id="a bad word"),
        pytest.param({"turn_refs": []}, {}, id="no refs"),
        pytest.param({"turn_refs": ["a", 1]}, {}, id="a bad ref"),
        pytest.param({"usage": {"credits": -1}}, {}, id="a bad cost"),
        pytest.param({"wake_ref": "x", "result": "failed"}, {}, id="an old field"),
        pytest.param(USED, USED, id="a whole one"),
    ],
)
def test_a_field_that_cannot_be_read_is_left_out_alone(log, kept, read) -> None:
    _wake(log, "a", kept)
    assert _read(log) == [{**OLD, **read}]


@pytest.mark.parametrize(
    "bad", ["{", "7", "[]", "{}", '{"event_ids": 7}', '{"event_ids": [7]}', "\u0000", "[" * 9999]
)
def test_a_bad_line_costs_its_own_events_the_fields_and_nothing_else(log, bad) -> None:
    for ref in "abc":
        _wake(log, ref)
    first, _bad, last = _beside(log)
    log._used_path(OWNER).write_text("\n".join([first, bad, last]) + "\n")
    assert _read(log) == [_whole("a"), {**OLD, "wake_ref": "b"}, _whole("c")]


def test_a_line_a_power_loss_cut_short_does_not_spoil_the_next(log) -> None:
    _wake(log, "a")
    path = log._used_path(OWNER)
    path.write_text(path.read_text() + '{"event_ids": ["evt')
    _wake(log, "b")
    assert _read(log) == [_whole("a"), _whole("b")]


@pytest.mark.parametrize("how", ["gone", "a directory"])
def test_a_file_that_cannot_be_read_costs_the_fields_and_no_resync(log, how) -> None:
    _wake(log, "a")
    log._used_path(OWNER).unlink()
    if how == "a directory":
        log._used_path(OWNER).mkdir()
    assert _read(log) == [OLD]
    _wake(log, "b")
    assert _read(log, 1) == [_whole("b") if how == "gone" else {**OLD, "wake_ref": "b"}]


def test_the_next_gateway_reads_the_same_events(log) -> None:
    _wake(log, "a")
    log.closed_cleanly()
    again = instance_events.InstanceLog(directory=log.directory)
    _wake(again, "b")
    assert _read(again) == [_whole("a"), _whole("b")]


def test_what_a_turn_used_goes_with_its_events(log, monkeypatch) -> None:
    monkeypatch.setattr(records, "MAX_FILE_BYTES", 4096)
    for n in range(60):
        _wake(log, f"r{n}")
    held = [json.loads(one) for one in log._path(OWNER).read_text().splitlines()]
    beside = [json.loads(one)["event_ids"][0] for one in _beside(log)]
    # The file is full and was written whole more than once; both hold the same turns.
    assert held[0]["seq"] > 1
    assert beside == [one["event_id"] for one in held]
    assert _read(log, held[0]["seq"] - 1)[0] == _whole(held[0]["data"]["wake_ref"])


def test_the_file_beside_has_a_limit_of_its_own_and_keeps_the_newest(log, monkeypatch) -> None:
    monkeypatch.setattr(instance_events, "MAX_USED_BYTES", 4096)
    sizes = []
    for n in range(60):
        _wake(log, f"r{n}")
        sizes.append(log._used_path(OWNER).stat().st_size)
    assert max(sizes) <= 4096
    read = _read(log)
    assert len(read) == 60 and read[0] == {**OLD, "wake_ref": "r0"} and read[-1] == _whole("r59")


def test_figures_dropped_for_the_files_size_are_said_once_each_time(
    log, monkeypatch, caplog
) -> None:
    monkeypatch.setattr(instance_events, "MAX_USED_BYTES", 4096)
    for n in range(60):
        _wake(log, f"r{n}")
    said = [r for r in caplog.records if "old turns' figures were dropped" in r.message]
    without = [e for e in log.events_after(OWNER, 0, 100)["events"] if "usage" not in e["data"]]
    # Each event without its figures is in one line of the log, and in no other.
    assert len(said) > 1 and sum(r.args[0] for r in said) == len(without)
    assert said[0].args[1] == without[0]["event_id"]
    assert said[-1].args[2] == without[-1]["event_id"]


def test_the_turn_that_finds_the_stream_bad_keeps_what_it_used(log) -> None:
    _wake(log, "a")
    with open(log._path(OWNER), "ab") as stream:
        stream.write(b"not a line\n")
    _wake(log, "b")
    held = [json.loads(one) for one in log._path(OWNER).read_text().splitlines()]
    assert "gap" in held[0] and len(held) == 2
    assert _read(log, held[0]["gap"]) == [_whole("b")]
    # The turn whose event the gap took is gone from the file beside too.
    assert len(_beside(log)) == 1


def test_a_line_that_cannot_be_read_stays_so_when_the_file_is_written_whole(
    log, monkeypatch
) -> None:
    _wake(log, "a")
    path = log._used_path(OWNER)
    path.write_bytes(path.read_bytes().replace(b"model-a", b"model-\xff"))
    monkeypatch.setattr(instance_events, "MAX_USED_BYTES", 2 * path.stat().st_size)
    _wake(log, "b")
    assert _read(log) == [OLD, _whole("b")]


def test_what_cannot_be_written_down_costs_the_fields_and_not_the_event(log) -> None:
    _wake(log, "a", {"turn_refs": ["a"], "usage": {"credits": 10**5000}})
    assert _read(log) == [OLD]


def test_a_removed_stream_takes_the_file_beside_it(log) -> None:
    grant = "grt_" + "a" * 16
    for remove in (lambda: log.remove(grant), lambda: log.remove_ended(lambda: ())):
        log.keep_used(grant, [instance_events.new_event_id()], USED)
        _wake(log, "a")
        remove()
        assert not log._used_path(grant).exists()
        assert log._used_path(OWNER).exists()


@pytest.mark.skipif(platform_compat.IS_WINDOWS, reason="POSIX modes")
def test_the_file_beside_is_the_owners_alone(log) -> None:
    _wake(log, "a")
    _wake(log, "b")
    assert log._used_path(OWNER).stat().st_mode == log._path(OWNER).stat().st_mode
    assert log._used_path(OWNER).stat().st_mode & 0o077 == 0


@pytest.mark.asyncio
async def test_what_was_used_is_kept_before_the_event_is_written(
    world,  # noqa: F811
    monkeypatch,
) -> None:
    log = instance_events.gateway_instance_log()
    real, found = log.announce, []

    def announce(*args: Any, **data: Any) -> None:
        found.append(data["event_id"] in log._used_path(OWNER).read_text())
        real(*args, **data)

    monkeypatch.setattr(log, "announce", announce)
    owner_wake._write_ends(BOT, ["a", "b"], "completed", {"turn_refs": ["a", "b"]})
    assert found == [True, True]


@pytest.mark.asyncio
async def test_the_largest_turn_a_wake_can_write_is_read_back(world) -> None:  # noqa: F811
    """A turn takes the refs that waited, so at most ``MAX_PENDING_REFS`` of 64 characters."""
    refs = [f"{n:02d}" + "r" * 62 for n in range(app_bot_wake.MAX_PENDING_REFS)]
    longest = {name: "m" * tee.MAX_NAME_CHARS for name in RAN_ON}
    used = {"turn_refs": refs, **longest, "usage": {"credits": 0.25}}
    owner_wake._write_ends(BOT, refs, "completed", used)
    events = _events()
    assert [e["wake_ref"] for e in events] == refs
    assert all(e["turn_refs"] == refs for e in events)
    assert ["usage" in e for e in events] == [True] + [False] * (len(refs) - 1)
    (line,) = _beside(instance_events.gateway_instance_log())
    assert len(line) < 4096
