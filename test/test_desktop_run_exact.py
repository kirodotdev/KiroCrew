"""Whose exact orders a fast desktop run does without the consent for the decision model.

"Turn on the hall lamp" sends nothing to a model, so that consent is not asked for in a chat whose
own mode approves ordinary calls. In the other modes it is, and it holds whatever model there is.
The turns are those of
``test_desktop_run_turn.py``, with ``loop.run`` as a stand-in.
"""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest
from test_desktop_run_turn import (  # noqa: F401 -- the fixtures are requested by name
    FRONT,
    WORDS,
    _asked,
    _replies,
    _turn,
    armed,
    held,
    idle,
    runs,
)

from kiro_crew.computer_use.desktop_agent import decide, hold
from kiro_crew.computer_use.types import TOOL_CLICK, TOOL_GET_STATE, TOOL_TYPE_TEXT
from kiro_crew.config import loader
from kiro_crew.dashboard import desktop_run, effective_mode
from kiro_crew.decision_thresholds import REALTIME_LATENCY_MS
from kiro_crew.decisions import capability, consent, gate, local_models, local_runtime
from kiro_crew.platform import context, governance

EXACT = "turn on the hall lamp"
#: The modes of a chat that approve ordinary calls, and those that ask.
APPROVES = (effective_mode.MODE_APPROVE_FOR_ME, effective_mode.MODE_TRUST, effective_mode.MODE_YOLO)
ASKS = (effective_mode.MODE_NORMAL, effective_mode.MODE_TRUST_READS)


@pytest.fixture
def mode(monkeypatch: pytest.MonkeyPatch) -> "dict[str, str]":
    """The mode that the chat is in."""
    now = {"is": effective_mode.MODE_APPROVE_FOR_ME}
    monkeypatch.setattr(
        effective_mode,
        "effective_chat_mode",
        lambda *_a, **_kw: effective_mode.EffectiveMode(now["is"]),
    )
    return now


@pytest.fixture
def may(runs: Any) -> "list[tuple[bool, bool]]":  # noqa: F811
    """Whether each run may ask the decision model, and whether it may go by the words alone."""
    each: "list[tuple[bool, bool]]" = []

    async def look(env: Any) -> None:
        each.append((env.asks, env.orders))

    runs.act = look
    return each


@pytest.mark.asyncio
@pytest.mark.parametrize("name", [*APPROVES, *ASKS])
async def test_an_exact_order_runs_without_the_consent_where_the_mode_approves(
    held, armed, runs, mode, may, name: str  # noqa: F811
) -> None:
    armed.on, mode["is"] = False, name
    record = await _turn(message=EXACT)
    does = name in APPROVES
    assert runs.given == [(EXACT, FRONT)] * does
    assert may == [(False, True)] * does
    assert ("from the agent" in _replies(record)) is not does


@pytest.mark.asyncio
async def test_a_sign_that_nobody_sees_makes_an_order_no_less_exact(
    held, armed, runs, mode, may  # noqa: F811
) -> None:
    """As the run itself reads the words: without it."""
    armed.on, message = False, EXACT.replace("turn", "tu\u200brn")
    await _turn(message=message)
    assert (runs.given, may) == ([(message, FRONT)], [(False, True)])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "why", ["no model", "a slow model", "a model on this computer", "no consent"]
)
@pytest.mark.parametrize("message", [EXACT, WORDS], ids=["an exact order", "any other request"])
async def test_only_an_exact_order_runs_where_no_model_may_be_asked(
    held, armed, runs, mode, may, why: str, message: str  # noqa: F811
) -> None:
    if why == "no model":
        armed.latency_ms = None
    elif why == "a slow model":
        armed.latency_ms = REALTIME_LATENCY_MS + 1
    elif why == "a model on this computer":
        armed.local = True
    else:
        armed.on = False
    await _turn(message=message)
    assert runs.given == [(EXACT, FRONT)] * (message == EXACT)
    assert may == [(False, True)] * (message == EXACT)


@pytest.mark.asyncio
@pytest.mark.parametrize("name", [*APPROVES, *ASKS])
@pytest.mark.parametrize("message", [EXACT, WORDS], ids=["an exact order", "any other request"])
async def test_with_the_consent_each_request_runs_in_each_mode(
    held, armed, runs, mode, may, name: str, message: str  # noqa: F811
) -> None:
    mode["is"] = name
    await _turn(message=message)
    assert (runs.given, may) == ([(message, FRONT)], [(True, message == EXACT)])


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["a slow model", "a model on this computer"])
@pytest.mark.parametrize("on", [True, False], ids=["with the consent", "without it"])
@pytest.mark.parametrize("name", ASKS)
async def test_the_consent_is_for_an_exact_order_also_where_the_model_is_too_slow_for_a_run(
    held, armed, runs, mode, may, name: str, on: bool, why: str  # noqa: F811
) -> None:
    mode["is"], armed.on = name, on
    if why == "a slow model":
        armed.latency_ms = REALTIME_LATENCY_MS + 1
    else:
        armed.local = True
    await _turn(message=EXACT)
    assert (runs.given, may) == ([(EXACT, FRONT)] * on, [(False, True)] * on)


@pytest.mark.parametrize("state", ["running", "starting", "downloading", "error", "idle"])
@pytest.mark.parametrize("on, withdrawn", [(True, False), (False, False), (True, True)])
def test_the_consent_is_for_an_exact_order_also_while_a_model_on_this_computer_is_not_up(
    held, monkeypatch, tmp_path, state: str, on: bool, withdrawn: bool  # noqa: F811
) -> None:
    """Nothing is sent to its server for one. A policy that withdraws the models on this computer
    holds all the same. With a server that nobody has started, the switch says nothing."""
    endpoint = local_models.endpoint_for(8102)
    provider = SimpleNamespace(endpoint=endpoint, model="plumb-4b")
    config = SimpleNamespace(decisions=SimpleNamespace(provider=provider, bucket=100))
    runtime = {"preset": "plumb-4b", "state": state, "port": 8102}
    monkeypatch.setattr(loader, "decisions_consent_path", lambda: tmp_path / "consent.json")
    monkeypatch.setattr(gate, "_snapshot", lambda: config)
    monkeypatch.setattr(
        local_runtime, "get_runtime", lambda: SimpleNamespace(status=lambda: dict(runtime))
    )
    monkeypatch.setattr(
        capability, "is_decisions_denied", lambda *_who, local, provider: local and withdrawn
    )
    consent.save_enabled(True, endpoint=endpoint, desktop_app_text=on)
    on = on and not withdrawn
    assert desktop_run._may("desk-1", False, True, False) == (False, on and state != "idle")
    assert gate.is_enabled(decide.POINT, session_key="desk-1") is (on and state == "running")


@pytest.mark.asyncio
@pytest.mark.parametrize("trust", [True, False])
async def test_the_mode_is_the_one_of_the_chat(
    held, armed, runs, trust: bool  # noqa: F811
) -> None:
    """As the picker of the chat sets it."""
    armed.on = False

    def picks(ctx: Any) -> None:
        ctx.slot._trust = trust

    await _turn(setup=_asked(also=picks), message=EXACT)
    assert runs.given == [(EXACT, FRONT)] * trust


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", [TOOL_GET_STATE, TOOL_CLICK])
@pytest.mark.parametrize("refused", [True, False], ids=["refused", "asked about"])
@pytest.mark.parametrize("on", [True, False], ids=["with the consent", "without it"])
async def test_no_order_goes_by_the_words_alone_where_a_rule_is_about_one_of_its_calls(
    held, armed, runs, mode, may, monkeypatch, tool: str, refused: bool, on: bool  # noqa: F811
) -> None:
    """The gate of the agent's calls knows the operator's rule."""
    armed.on, ruled = on, (f"@{desktop_run.SERVER}/{tool}",)
    lists = ((), ruled) if refused else (ruled, ())
    monkeypatch.setattr(governance, "_operator_tool_lists", lambda: lists)
    record = await _turn(message=EXACT)
    assert may == [(True, False)] * on
    assert ("from the agent" in _replies(record)) is not on


#: Each name that the gate knows a click by, as a rule can have it, and the same of a typed text.
NAMES = ("@{0}/{1}", "Running: @{0}/{1}", "mcp__{0}__{1}", "{1}", "{1}*", "@{0}/{1}*")


def _named(tool: str) -> "list[str]":
    return [name.format(desktop_run.SERVER, tool) for name in NAMES]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name",
    [*_named(TOOL_CLICK), TOOL_CLICK.upper(), "computer_*", "*", f"@{desktop_run.SERVER}"]
    + [f"@{desktop_run.SERVER}/*"],
)
async def test_what_the_operator_wants_to_be_asked_about_is_no_exact_order_by_any_name_of_the_tool(
    held, armed, runs, mode, may, monkeypatch, name: str  # noqa: F811
) -> None:
    armed.on = False
    monkeypatch.setattr(governance, "_operator_tool_lists", lambda: ((name,), ()))
    record = await _turn(message=EXACT)
    assert runs.given == [] and "from the agent" in _replies(record)


@pytest.mark.asyncio
@pytest.mark.parametrize("name", [*_named(TOOL_TYPE_TEXT), "@kirocrew-core", "*bash*"])
async def test_a_rule_about_another_tool_holds_no_exact_order_back(
    held, armed, runs, mode, may, monkeypatch, name: str  # noqa: F811
) -> None:
    """Such as one of the same server. No text is typed for such an order."""
    armed.on = False
    monkeypatch.setattr(governance, "_operator_tool_lists", lambda: ((name,), (name,)))
    await _turn(message=EXACT)
    assert runs.given == [(EXACT, FRONT)]


@pytest.mark.asyncio
@pytest.mark.parametrize("lists", [(None, ()), ((), None)], ids=["asked about", "refused"])
async def test_rules_that_cannot_be_read_may_be_about_it(
    held, armed, runs, mode, may, monkeypatch, lists: Any  # noqa: F811
) -> None:
    armed.on = False
    monkeypatch.setattr(governance, "_operator_tool_lists", lambda: lists)
    record = await _turn(message=EXACT)
    assert runs.given == [] and "from the agent" in _replies(record)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "rules",
    [
        {"tools": {"mode": "deny", "deny": ["computer_click"]}},
        {"tools": {"mode": "allow", "allow": ["fs_read"]}},
        {"mcp": {"mode": "deny", "deny": [f"@{desktop_run.SERVER}/computer_click"]}},
    ],
    ids=["refused", "not allowed", "refused of the server"],
)
async def test_what_an_organisation_says_of_one_of_its_calls_counts(
    held, armed, runs, mode, may, monkeypatch, rules: Any  # noqa: F811
) -> None:
    armed.on = False
    policy = governance.parse_policy({"version": 1, "boot": {}, **rules})
    ruled = replace(context.current_context(), governance=policy)
    monkeypatch.setattr(context, "current_context", lambda: ruled)
    record = await _turn(message=EXACT)
    assert runs.given == [] and "from the agent" in _replies(record)


@pytest.mark.asyncio
@pytest.mark.parametrize("on", [True, False], ids=["with the consent", "without it"])
async def test_none_runs_where_the_persons_own_input_cannot_be_seen(
    held, armed, runs, mode, monkeypatch, on: bool  # noqa: F811
) -> None:
    armed.on = on
    monkeypatch.setattr(hold.Hold, "input_readable", lambda _self: False)
    await _turn(message=EXACT)
    assert runs.given == []
