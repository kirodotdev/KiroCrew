"""A sub-agent run follows its chat's approve-for-me.

Kiro Agent sends its verdict on a sub-agent's call as it does on the chat's own. Crew
approves on it only for a run that a turn the mode answers asked for, while the chat is on
the mode, and only after every check of its own. The run's real permission ladder judges
here (``run_under``, ``test_trust_yolo_rule_table_children.py``).
"""

from __future__ import annotations

import asyncio
import itertools
import json
from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import test_handlers_messaging_coverage as routes
import test_trust_yolo_rule_table_children as harness
from denied_builtins_on import manager_with_builtins_on
from subagent_helpers import _mock_ctx_builder, _mock_sessions
from teammate_caller import enable_teammates
from test_acp_tool_identity import _stub_state
from test_background_approval_routing import _make_gateway
from test_kas_approve_for_me import _FLAG
from test_kas_profile import _run_one_turn, _runtime
from test_slack_approval_requester import _ask as _ask_on_slack
from test_slack_approval_requester import _gateway as _slack_gateway
from test_spawn_followup import _fast, _manager
from test_tool_permission import _low_fidelity_event
from test_trust_yolo_rule_table import CHMOD, shell
from test_trust_yolo_rule_table_children import _an_owner_alone, run_under  # noqa: F401 - fixtures
from test_turn_owner_sent import _one_turn

from kiro_crew import person_ask
from kiro_crew.acp import kas_approve_for_me as engine
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.harness import _HARNESSES
from kiro_crew.acp.types import JsonRpcMessage
from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_CODEX,
    ACP_BACKEND_KAS,
    ACP_BACKENDS_APPROVE_FOR_ME,
    ACP_BACKENDS_KNOWN,
)
from kiro_crew.dashboard import (
    approve_for_me,
    chat_runner,
    deferred_approvals,
    deny_override,
)
from kiro_crew.dashboard.deny_override import (
    SPAWN_APPROVE_FOR_ME,
    SPAWN_ASKERS,
    SPAWN_FOLLOWS_CHAT_MODE,
)
from kiro_crew.dashboard.handlers._shared_member_scope import MemberScope
from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef, execution_for_store
from kiro_crew.hooks import hook_gate_kwargs
from kiro_crew.late_approvals import LateApprovals
from kiro_crew.platform import governance_profiles
from kiro_crew.providers.acp_turns import _to_llm_event
from kiro_crew.providers.base import EVENT_PERMISSION_REQUEST, LLMEvent
from kiro_crew.shared_crew import turn_sender
from kiro_crew.subagent import SubagentInfo, SubagentManager
from kiro_crew.subagent_manager import turn_session
from kiro_crew.subagent_manager.admission.start_rungs import admitting_rung
from kiro_crew.testing.wait import async_wait_until, await_until

pytestmark = [harness.pytestmark, pytest.mark.usefixtures("healthy_host_memory")]

CHAT, CRON = harness.CHAT, harness.CRON
RUN = "subagent:a1"
#: A call Kiro Agent would run without asking, its content carried whole.
_VERDICT = {**harness._ROUTED, "kas_auto_approval": "classifier"}
_AGENT = ExecutionContext(None, MemoryStoreRef("default"), "template", "kirocrew")


@pytest.fixture(autouse=True)
def _the_engine_sends_its_verdict(_floor_monkeypatch):
    _floor_monkeypatch.setattr(engine, "_ENGINE_SUPPORT", [True])
    governance_profiles.poll_profiles_fresh()  # as turning the mode on does


@pytest.fixture
def on_the_mode(run_under):  # noqa: F811
    """Build a run a turn on approve-for-me asked for, under a chat that is on it."""

    def _build(root: str = CHAT, **kwargs: Any) -> harness.Run:
        run = run_under(root, "normal", **kwargs)
        run.state.sessions._fold_key = lambda key: key
        hooks = SimpleNamespace(
            _config=SimpleNamespace(confirm_tools=[], confirm_tools_unknown=False)
        )
        run.state.context_builder = SimpleNamespace(hooks=hooks)
        approve_for_me.approve_for_me_keys(run.state).add(root)
        run.info._approve_for_me = True
        run.info._approve_for_me_askers = ()  # the chat's own turn asked
        return run

    return _build


async def _asks(run: harness.Run, command: str = "ls", **fields: Any) -> bool:
    """Whether *command* with Kiro Agent's verdict on it shows a card."""
    before = len(run.cards)
    settled = await run.call(shell(before + 1, command, **{**_VERDICT, **fields}))
    asked = len(run.cards) > before
    assert settled.approved is not asked
    return asked


# ── What the verdict answers ──


@pytest.mark.asyncio
async def test_a_call_kiro_agent_would_run_shows_no_card_and_is_audited(on_the_mode):
    run = on_the_mode()
    assert not await _asks(run)
    rows = [entry[1] for entry in run.log if isinstance(entry, tuple) and entry[0] == "row"]
    assert [
        {key: row["metadata"].get(key) for key in ("reason", "by", "decided_by", "crew_gate")}
        for row in rows
    ] == [{"reason": "approve_for_me", "by": "classifier", "decided_by": "kas", "crew_gate": "ran"}]


@pytest.mark.asyncio
async def test_a_call_kiro_agent_would_ask_about_shows_the_card(on_the_mode):
    assert await _asks(on_the_mode(), kas_auto_approval="")


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ["computer_get_state", "computer_list_apps"])
async def test_a_look_at_the_screen_asks_nobody_without_a_verdict(
    on_the_mode, _floor_monkeypatch, tool
):
    """Kiro Agent does not judge the two looks (``kas_look_asks``); Crew's gate lets them go."""
    _floor_monkeypatch.setattr(
        "kiro_crew.computer_use.enable_state.is_enabled", lambda *_a, **_k: True
    )
    hooks = manager_with_builtins_on()

    def _gate(event: LLMEvent, **waived: frozenset[str]) -> object:
        call = hook_gate_kwargs(event)
        return hooks.on_tool_call(event.title, pre_tool_hooks_fire=True, **call, **waived)

    run = on_the_mode(gate=_gate)
    settled = await run.call(
        LLMEvent(
            kind=EVENT_PERMISSION_REQUEST,
            title=f"@kirocrew-computer/{tool}",
            tool_name=tool,
            mcp_server_name="kirocrew-computer",
            mcp_identity_trusted=True,
            request_id="req-1",
            tool_call_id="call-1",
        )
    )
    assert settled.approved and run.cards == []


@pytest.mark.asyncio
@pytest.mark.parametrize("command", ["rm -r old", "scp a.csv host:/tmp/"])
async def test_a_call_that_deletes_or_uploads_shows_its_card_whatever_the_verdict(
    on_the_mode, command
):
    run = on_the_mode()
    assert await _asks(run, command)
    assert not await _asks(run, "mkdir out")


@pytest.mark.asyncio
async def test_a_mode_turned_off_while_the_command_is_read_answers_nothing(
    on_the_mode, monkeypatch
):
    run = on_the_mode()

    def _reads(_event: Any, _runs_in: str) -> bool:
        _off(run)
        return False

    monkeypatch.setattr("kiro_crew.subagent_manager.run.asks_a_person", _reads)
    assert await _asks(run)


@pytest.mark.asyncio
async def test_a_call_kiro_agent_finds_unsafe_asks_and_its_card_says_so(on_the_mode):
    assert await _asks(on_the_mode(), kas_auto_approval="", kas_flagged=_FLAG)

    ordinary, unsafe = shell(1, "ls"), shell(2, "ls", kas_flagged=_FLAG)
    gateway = _make_gateway()
    for event in (ordinary, unsafe):
        await gateway._interactive_approval("subagent")(event, CHAT)
    marks = [
        card.kwargs.get("safety_flagged", "")
        for card in gateway.dashboard_state.request_approval.await_args_list
    ]
    assert marks == ["", "1"]

    slack = _slack_gateway()
    await _ask_on_slack(slack, event=unsafe)
    shown = json.dumps(slack.slack.post_blocks.await_args.args[1], ensure_ascii=False)
    assert person_ask.FLAG_NOTICE in shown and _FLAG not in shown, "the reason quotes the call"


@pytest.fixture
def goes_on(on_the_mode, monkeypatch):
    """A run whose cards stay open while it goes on. It makes one call again and again,
    flagged by Kiro Agent or not, and leaves so many cards open."""
    monkeypatch.setattr(deferred_approvals, "APPROVAL_FOREGROUND_SECS", 0)
    run = on_the_mode()
    late = LateApprovals(waiting=lambda _waits: None, authority=lambda: "")
    run.policy = replace(run.policy, late=late)
    waiting, numbers = run.state._pending_approvals, itertools.count(1)

    named = {"raw_tool_params": {"command": "make deploy"}, "child_calls_marked": True}

    async def _runs(flag: str, cards: int, verdict: str = "") -> bool:
        said = {"kas_flagged": flag, "kas_auto_approval": verdict, **named, **harness._ROUTED}
        event = shell(next(numbers), "make deploy", **said)
        settled = await run.call(event, None)
        await async_wait_until(lambda: len(waiting) == cards)
        return settled.approved

    async def _answer(said: str) -> None:
        run.answer(list(waiting)[-1], said)
        await async_wait_until(lambda: not waiting and not late._cards)

    def _flags() -> list[str]:
        return [str(card.get("safety_flagged", "")) for card in waiting.values()]

    yield SimpleNamespace(runs=_runs, answer=_answer, flags=_flags)
    late.close()


@pytest.mark.asyncio
async def test_a_late_yes_to_a_flagged_call_answers_it_unflagged_too_and_only_once(goes_on):
    assert not await goes_on.runs(_FLAG, 1)
    assert not await goes_on.runs("", 1), "one question: no second card"
    assert not await goes_on.runs("", 1, "classifier"), "the person is still to answer"
    await goes_on.answer("approved")
    assert await goes_on.runs("", 0)
    assert not await goes_on.runs(_FLAG, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("answered", [True, False])
async def test_a_flagged_call_takes_the_place_of_its_card_and_yes_that_did_not_say_so(
    goes_on, answered
):
    assert not await goes_on.runs("", 1)
    if answered:
        await goes_on.answer("approved")
    assert not await goes_on.runs(_FLAG, 1), "its one open card is the flagged one"
    await goes_on.answer("rejected")
    assert not await goes_on.runs("", 1), "the no came last"


@pytest.mark.asyncio
async def test_a_flagged_call_takes_that_place_also_when_its_turn_now_waits(goes_on, monkeypatch):
    """The approval timeout was set after the first card opened."""
    assert not await goes_on.runs("", 1)
    monkeypatch.setattr(  # flake-ok: no bound at all, the wait ends with its answer
        deferred_approvals, "foreground_secs", lambda _none: float("inf")
    )
    asks = asyncio.create_task(goes_on.runs(_FLAG, 0))
    await async_wait_until(lambda: goes_on.flags() == ["1"])
    await goes_on.answer("rejected")
    assert not await asks


@pytest.mark.asyncio
async def test_a_denied_command_stays_denied(on_the_mode):
    run = on_the_mode()
    assert not (await run.call(shell(1, CHMOD, **_VERDICT))).approved


@pytest.mark.asyncio
async def test_a_request_whose_content_cannot_be_read_asks(on_the_mode):
    run = on_the_mode()
    event = _low_fidelity_event(identity_verified=False)
    event.kas_auto_approval = "classifier"
    assert not (await run.call(event)).approved and len(run.cards) == 1


@pytest.mark.asyncio
async def test_a_tool_the_operator_confirms_asks(on_the_mode, monkeypatch):
    monkeypatch.setattr("kiro_crew.dashboard.chat_runner._operator_confirms_call", lambda *_a: True)
    assert await _asks(on_the_mode())


def _asked_on(backend: str) -> Any:
    """A shell call as *backend*'s own transport reads it, with a verdict on its request."""
    call: dict[str, Any] = {"toolCallId": "call-1", "title": "Running: ls", "kind": "execute"}
    call["rawInput"] = {"command": "ls"}
    announced = {"sessionId": "sA", "update": {"sessionUpdate": "tool_call", **call}}
    asked = {
        "sessionId": "sA",
        "toolCall": call,
        "options": [{"optionId": k, "name": k, "kind": k} for k in ("allow_once", "reject_once")],
        "_meta": {"kiro": {"autoApproval": {"decision": "allow", "by": "classifier"}}},
    }
    announce = JsonRpcMessage(method="session/update", params=announced)
    ask = JsonRpcMessage(id=7, method="session/request_permission", params=asked)
    if backend in _HARNESSES:
        shared, _rt = _runtime(backend)
        shared._handle_update(announce)
        event = shared._build_permission_event(ask)
    else:
        client = AcpClient(acp_backend=backend)
        client._session_id = "sA"
        client._extract_tool_event(announce)
        event = client._build_permission_event(ask)
    assert event is not None and event.tool_input
    return _to_llm_event(event)


@pytest.mark.parametrize("backend", sorted(ACP_BACKENDS_KNOWN))
@pytest.mark.asyncio
async def test_a_call_on_any_other_harness_still_shows_its_card(on_the_mode, backend):
    """Only the start of a run there is free of a card: Crew reads no verdict of that harness."""
    run = on_the_mode()
    settled = await run.call(_asked_on(backend))
    assert settled.approved is (backend in ACP_BACKENDS_APPROVE_FOR_ME)
    assert len(run.cards) == int(not settled.approved)


# ── Which runs follow ──


def _off(run: harness.Run) -> None:
    approve_for_me.approve_for_me_keys(run.state).clear()


_ENDS = {
    "the turn that asked was not on it": lambda run: setattr(run.info, "_approve_for_me", False),
    "the run follows the chat in nothing": lambda run: setattr(
        run.info, "_deny_follows_chat_mode", False
    ),
    "the chat left it": _off,
    "the chat is an app's": lambda run: setattr(run.slot, "_app", "notes"),
    "the chat is mirrored to Slack": lambda run: setattr(run.slot, "_slack_linked", True),
    "the run is an app's": lambda run: setattr(run.info, "app", "notes"),
    "the chat is gone": lambda run: run.state._slots.clear(),
    "the run is over": lambda run: setattr(run.info, "done", True),
}


@pytest.mark.parametrize("ends", _ENDS.values(), ids=_ENDS.keys())
@pytest.mark.asyncio
async def test_a_run_stops_following_at_its_next_call(on_the_mode, ends):
    run = on_the_mode()
    assert not await _asks(run)
    ends(run)
    assert approve_for_me.owner_allows(run.state, RUN) is False
    assert await _asks(run)


def test_a_teammate_who_may_steer_the_chat_ends_it(on_the_mode, monkeypatch):
    run = on_the_mode()
    monkeypatch.setattr(deny_override, "others_may_steer", lambda _slot: True)
    assert approve_for_me.owner_allows(run.state, RUN) is False


@pytest.mark.parametrize("bound", [CHAT, RUN])
def test_a_governance_profile_on_the_chat_or_the_run_ends_it(on_the_mode, monkeypatch, bound):
    run = on_the_mode()
    monkeypatch.setattr(approve_for_me, "profile_binds", lambda key, _agent="": key == bound)
    assert approve_for_me.owner_allows(run.state, RUN) is False


def test_a_profile_on_the_template_binds_a_run_that_names_no_agent(on_the_mode, monkeypatch):
    run = on_the_mode()
    run.info.execution_context = _AGENT
    asked: list[tuple[str, str]] = []

    def _binds(key: str, agent: str = "") -> bool:
        asked.append((key, agent))
        return (key, agent) == (RUN, "kirocrew")

    monkeypatch.setattr(approve_for_me, "profile_binds", _binds)
    assert run.info.agent == ""
    assert approve_for_me.owner_allows(run.state, RUN) is False, asked


@pytest.mark.parametrize(
    "askers, follows",
    [((), True), (("other",), True), (("lead",), False), (("other", "lead"), False), (None, False)],
)
def test_a_profile_on_a_run_that_asked_for_it_ends_it(on_the_mode, monkeypatch, askers, follows):
    run = on_the_mode()
    run.info._approve_for_me_askers = askers
    monkeypatch.setattr(approve_for_me, "profile_binds", lambda _key, agent="": agent == "lead")
    assert approve_for_me.owner_allows(run.state, RUN) is follows


@pytest.mark.parametrize("bound", [False, True])
@pytest.mark.asyncio
async def test_a_profile_bound_to_a_run_as_it_asks_for_another_holds_the_other_too(
    on_the_mode, monkeypatch, bound
):
    """The first run's mode is read when its request arrives, before the profiles are read again."""
    run = on_the_mode()
    approve_for_me.install(run.state)
    asked = AsyncMock(return_value=False)
    mgr = SubagentManager(
        sessions=_mock_sessions(), ctx_builder=_mock_ctx_builder(), on_spawn_approval=asked
    )
    run.info.agent = "lead"
    mgr._agents["a1"] = run.info
    run.state.subagents = mgr
    monkeypatch.setattr(mgr, "_run", AsyncMock())
    monkeypatch.setattr("kiro_crew.subagent_backend_guards.admission_holds", lambda *_a: ())
    assert approve_for_me.owner_allows(run.state, RUN) is True
    monkeypatch.setattr(
        approve_for_me, "profile_binds", lambda _key, agent="": bound and agent == "lead"
    )
    askers = approve_for_me.asking_agents(_request(RUN), run.state)
    with deny_override.spawn_mode(run.state, True, approve_for_me=True, askers=askers):
        info = mgr.spawn("count the files", parent_session_key=RUN)
    await await_until(mgr._tasks[info.id], what="the start")
    assert info._approve_for_me_askers == ("lead",)
    assert [asked.await_count, mgr._run.await_count] == [int(bound), int(not bound)]


def _request(asker: str) -> Any:
    return SimpleNamespace(headers={"X-Session-Key": asker})


def test_the_agents_of_the_runs_that_asked_are_kept_in_order(on_the_mode):
    run = on_the_mode()
    run.info.agent = "lead"
    second = SubagentInfo(id="b", task="t", parent_session_key=RUN, agent="worker")
    second._approve_for_me_askers = approve_for_me.asking_agents(_request(RUN), run.state)
    run.state.subagents._agents["b"] = second

    def _named(asker: str) -> Any:
        return approve_for_me.asking_agents(_request(asker), run.state)

    assert [_named(asker) for asker in (CHAT, "", "subagent:b")] == [(), (), ("worker", "lead")]
    run.info.done = True
    assert _named(RUN) is None, "over: another run may hold its key next"
    second._approve_for_me_askers = None
    assert _named("subagent:b") is None


@pytest.mark.parametrize("bound, follows", [("lead", False), ("newer", True)])
@pytest.mark.asyncio
async def test_a_queued_run_is_held_by_who_asked_for_it_not_by_who_holds_that_key_later(
    on_the_mode, monkeypatch, bound, follows
):
    """The run that asked ends, and another agent goes on with its conversation meanwhile."""
    run = on_the_mode()
    approve_for_me.install(run.state)
    asked = AsyncMock(return_value=False)
    mgr = SubagentManager(
        sessions=_mock_sessions(), ctx_builder=_mock_ctx_builder(), on_spawn_approval=asked
    )
    run.info.agent = "lead"
    mgr._agents["a1"] = run.info
    run.state.subagents = mgr
    monkeypatch.setattr(mgr, "_run", AsyncMock())
    monkeypatch.setattr("kiro_crew.subagent_backend_guards.admission_holds", lambda *_a: ())
    askers = approve_for_me.asking_agents(_request(RUN), run.state)
    with deny_override.spawn_mode(run.state, True, approve_for_me=True, askers=askers):
        mgr.carry_spawn_follows("waits", run.state)
    run.info.done = True
    mgr._agents["later"] = SubagentInfo(
        id="later", task="t", parent_session_key=CHAT, agent="newer", conversation_key=RUN
    )
    monkeypatch.setattr(approve_for_me, "profile_binds", lambda _key, agent="": agent == bound)
    info = mgr.spawn("count", parent_session_key=RUN, _preassigned_id="waits", _from_queue=True)
    await await_until(mgr._tasks[info.id], what="the start")
    assert info._approve_for_me_askers == ("lead",)
    assert [asked.await_count, mgr._run.await_count] == [int(not follows), int(follows)]


def test_the_owner_check_never_reads_the_profiles_folder(on_the_mode, monkeypatch):
    """It runs on the event loop: it takes the profiles as last loaded."""
    run = on_the_mode()
    monkeypatch.setattr(
        governance_profiles, "_dir_fingerprint", MagicMock(side_effect=AssertionError)
    )
    for key in (CHAT, RUN):
        assert approve_for_me.owner_allows(run.state, key) is True
    monkeypatch.setattr(governance_profiles, "_STORE", governance_profiles.ProfileStore())
    assert approve_for_me.owner_allows(run.state, RUN) is False, "none loaded: it asks"


@pytest.mark.parametrize("root, in_step", [(CRON, False), (CHAT, True)])
def test_a_run_of_a_scheduled_job_or_a_workflows_step_does_not_follow(on_the_mode, root, in_step):
    run = on_the_mode(root, in_step=in_step)
    assert approve_for_me.owner_allows(run.state, RUN) is False


def test_the_turn_that_runs_in_the_chat_now_says_nothing_of_an_earlier_run(on_the_mode):
    run = on_the_mode()
    run.slot._turn_admission_reserved = True
    run.slot._turn_owner_sent = False  # a wake-up's turn
    assert approve_for_me.owner_allows(run.state, CHAT) is False
    assert approve_for_me.owner_allows(run.state, RUN) is True


def test_a_continuation_follows_on_its_first_runs_key(on_the_mode):
    run = on_the_mode()
    run.info.done = True
    later = SubagentInfo(id="b2", task="t", parent_session_key=CHAT, conversation_key=RUN)
    later._deny_follows_chat_mode = True
    run.state.subagents._agents["b2"] = later
    assert approve_for_me.owner_allows(run.state, RUN) is False
    later._approve_for_me, later._approve_for_me_askers = True, ()
    assert approve_for_me.owner_allows(run.state, RUN) is True


def test_kiro_agent_holds_the_runs_session_on_and_starts_its_process_for_it(on_the_mode):
    run = on_the_mode()
    approve_for_me.install(run.state)
    assert engine.may_stay_on(RUN) is True
    switch = engine.session_env(RUN, None)
    _off(run)
    assert engine.may_stay_on(RUN) is False
    assert switch != engine.session_env(RUN, None)


@pytest.mark.parametrize("owners_turn", [True, False])
def test_its_start_shows_no_card_while_it_follows(on_the_mode, owners_turn):
    """As a start under Trust. A non-owner's channel turn takes no grant of the owner's."""
    run = on_the_mode()
    approve_for_me.install(run.state)

    def _rung() -> str:
        return admitting_rung(
            run.state.subagents, CHAT, owner_grants=owners_turn, follows=True, run_key=RUN
        )

    assert _rung() == ("approve_for_me" if owners_turn else "")
    _off(run)
    assert _rung() == ""


@pytest.mark.parametrize("backend", [None, ACP_BACKEND_KAS, ACP_BACKEND_CODEX, ACP_BACKEND_CLAUDE])
@pytest.mark.parametrize("held", [False, True])
@pytest.mark.asyncio
async def test_a_spawn_starts_with_no_card_on_every_harness_unless_a_limit_holds_it(
    on_the_mode, monkeypatch, backend, held
):
    run = on_the_mode()
    approve_for_me.install(run.state)
    asked = AsyncMock(return_value=False)
    mgr = SubagentManager(
        sessions=_mock_sessions(), ctx_builder=_mock_ctx_builder(), on_spawn_approval=asked
    )
    run.state.subagents = mgr
    monkeypatch.setattr(mgr, "_run", AsyncMock())
    monkeypatch.setattr(
        "kiro_crew.subagent_backend_guards.admission_holds",
        lambda *_a: ("its rule to ask before a sub-agent",) if held else (),
    )
    with deny_override.spawn_mode(run.state, True, approve_for_me=True):
        info = mgr.spawn("count the files", parent_session_key=CHAT, backend=backend)
    await await_until(mgr._tasks[info.id], what="the start")
    assert asked.await_count == int(held)
    assert mgr._run.await_count == int(not held)


@pytest.mark.parametrize(
    "founder, follows", [(CHAT, True), ("dashboard:other", False), ("", False)]
)
@pytest.mark.asyncio
async def test_a_run_on_another_sessions_conversation_asks_from_its_start_on(
    on_the_mode, monkeypatch, founder, follows
):
    """Also where nothing says any more which session started the conversation."""
    run = on_the_mode()
    approve_for_me.install(run.state)
    asked = AsyncMock(return_value=False)
    mgr = SubagentManager(
        sessions=_mock_sessions(), ctx_builder=_mock_ctx_builder(), on_spawn_approval=asked
    )
    run.state.subagents = mgr
    monkeypatch.setattr(mgr, "_run", AsyncMock())
    monkeypatch.setattr(mgr, "_check_agent_off_loop", AsyncMock(return_value=None))
    monkeypatch.setattr("kiro_crew.subagent_backend_guards.admission_holds", lambda *_a: ())
    monkeypatch.setattr(turn_session, "_founding_session", lambda _key: founder)
    with deny_override.spawn_mode(run.state, True, approve_for_me=True):
        info = await mgr.spawn_async(
            "go on",
            parent_session_key=CHAT,
            conversation_key="subagent:first",
            _execution_context=_AGENT.to_record(),
        )
    ways = (asked, mgr._run)
    await async_wait_until(lambda: any(way.await_count for way in ways))
    assert [way.await_count for way in ways] == [int(not follows), int(follows)]
    assert info._approve_for_me is follows


# ── Whose words Kiro Agent's check reads ──


@pytest.mark.parametrize(
    "backend, session, read",
    [
        (ACP_BACKEND_KAS, RUN, engine.SUBAGENT_DISPLAY_TEXT),
        (ACP_BACKEND_KAS, CHAT, None),
        (ACP_BACKEND_CLAUDE, RUN, None),
    ],
)
@pytest.mark.asyncio
async def test_a_sub_agents_prompt_is_never_read_as_the_persons_request(backend, session, read):
    """An agent wrote it, whatever it claims. The model still gets the prompt whole."""
    sent, _handle, _events = await _run_one_turn(backend, session_key=session)
    assert [block["text"] for block in sent["params"]["prompt"]] == ["hello"]
    assert sent["params"].get("_meta", {}).get("kiro", {}).get("displayText") == read


# ── Who may ask for a run that follows ──


@pytest.mark.parametrize(
    "caller, internal, holds",
    [(CHAT, True, True), (RUN, True, True), (CHAT, False, False), ("dashboard:other", True, False)],
)
def test_only_a_turn_the_mode_answers_asks_for_one(on_the_mode, caller, internal, holds):
    """A sub-agent that follows passes it on; a header alone proves nothing."""
    run = on_the_mode()
    request = MagicMock(headers={"X-Session-Key": caller})
    request.get = {"internal_auth": internal}.get
    assert approve_for_me.asking_turn_holds(request, run.state) is holds


_GONE, _HERE = ("ssm:gone",), ("ssm:here",)
#: What each opener of a chat's turn passes to the turn's entry (``_run_chat``), and
#: whether approve-for-me answers that turn. The places are the rows of
#: ``test_turn_start_rights_table.SITES``.
_OPENERS: dict[str, tuple[bool, dict[str, Any]]] = {
    "the owner": (True, {"_directive_user_origin": True, "_directive_owner_origin": True}),
    "a teammate": (True, {"_directive_user_origin": True, "_directive_teammate_origin": _HERE}),
    "a teammate removed since": (
        False,
        {"_directive_user_origin": True, "_directive_teammate_origin": _GONE},
    ),
    "a person with no turn rights": (False, {"_directive_user_origin": True}),
    "the owner and a channel": (
        False,
        {
            "_directive_user_origin": True,
            "_directive_owner_origin": True,
            "_directive_channel_origin": True,
        },
    ),
    "a messaging channel": (
        False,
        {"_directive_user_origin": True, "_directive_channel_origin": True},
    ),
    "a dashboard card's reply": (
        False,
        {
            "_directive_user_origin": True,
            "_directive_owner_origin": True,
            "_card_origin": True,
        },
    ),
    "an app": (False, {"_directive_user_origin": True, "_turn_actor": "app"}),
    "a scheduled job": (False, {"_directive_user_origin": False, "_turn_actor": "cron"}),
    "a loop's wake-up": (
        False,
        {
            "_directive_user_origin": False,
            "_directive_self_wake": True,
            "_directive_loop_id": "l1",
            "_text_injected": True,
        },
    ),
    "a background job's wake-up": (
        False,
        {"_synthetic_payload": True, "_text_injected": True, "_job_wake": True},
    ),
    "a sub-agent's result": (
        False,
        {"_directive_user_origin": False, "_turn_actor": "subagent", "_text_injected": True},
    ),
    "a workflow's end": (False, {"_synthetic_payload": True, "_text_injected": True}),
    "a terminal command's end": (
        False,
        {"_turn_actor": "gateway", "_synthetic_payload": True, "_text_injected": True},
    ),
    "a Bot's check-in": (
        False,
        {"_synthetic_payload": True, "_text_injected": True, "_goal_checkin": True},
    ),
    "another session": (
        False,
        {"_directive_user_origin": False, "_live_sender_key": "dashboard:other"},
    ),
    "a webhook": (False, {"_directive_user_origin": False, "_outside_text": True}),
}


@pytest.mark.parametrize("opener", list(_OPENERS))
@pytest.mark.asyncio
async def test_a_run_follows_only_when_the_mode_answers_the_turn_that_asks(
    tmp_path, monkeypatch, started, opener
):
    """A real turn of each opener, in a chat on the mode, starts one through the route."""
    answers, opened = _OPENERS[opener]
    if "_directive_teammate_origin" in opened:
        enable_teammates(monkeypatch)
        monkeypatch.setattr(turn_sender, "still_admitted", lambda who: tuple(who) == _HERE)
    state = _stub_state(tmp_path)
    state.subagents = started["mgr"]
    state.sessions._fold_key = lambda key: key
    slot = state.get_or_create_slot("chat-1")
    slot._titled = True
    chat = "dashboard:chat-1"
    approve_for_me.approve_for_me_keys(state).add(chat)
    _one_turn(state, slot, [])
    client = state.sessions.get_or_create.return_value[0]
    answer = client.stream

    async def _starts_one(message):
        started["status"] = (await _asks_for_a_run(state, chat)).status
        async for event in answer(message):
            yield event

    client.stream = _starts_one
    turn = chat_runner._run_chat(state, slot, "start a sub-agent", **opened)
    slot.task = asyncio.create_task(turn)
    await slot.task
    assert started["status"] == 200
    assert started["follows"][1] is answers


def test_a_queued_start_keeps_it_until_it_runs():
    mgr = SubagentManager(sessions=_mock_sessions(), ctx_builder=_mock_ctx_builder())
    state = object()
    on = {"approve_for_me": True, "askers": ("lead",)}
    with deny_override.spawn_mode(state, True, **on):
        for member in ("m1", "m2"):
            mgr.carry_spawn_follows(member, state)
        assert mgr._take_spawn_approve_for_me("m3", False, RUN) == (True, ("lead",))
    assert mgr._take_spawn_approve_for_me("m1", True, RUN) == (True, ("lead",))
    assert mgr._take_spawn_approve_for_me("m1", True, RUN) == (False, None), "taken once"
    mgr._forget_pending_start("m2")
    assert mgr._take_spawn_approve_for_me("m2", True, RUN) == (False, None)
    assert mgr._take_spawn_approve_for_me("m2", True, CHAT) == (False, ())
    live = mgr._agents["m4"] = SubagentInfo(id="m4", task="t")
    with deny_override.spawn_mode(state, True, **on):
        mgr.carry_spawn_follows("m4", state)
    assert (live._approve_for_me, live._approve_for_me_askers) == (True, ("lead",))


def test_a_run_that_follows_the_chat_in_nothing_never_takes_it():
    with deny_override.spawn_mode(None, False, approve_for_me=True):
        assert SPAWN_APPROVE_FOR_ME.get() is False


@pytest.fixture
def asking(monkeypatch):
    """Every asker follows its chat's mode; the ones in *on* are on approve-for-me."""

    def _set(*on: str) -> None:
        monkeypatch.setattr(deny_override, "spawned_child_follows_chat_mode", lambda *_a: True)
        monkeypatch.setattr(approve_for_me, "owner_allows", lambda _state, key: key in on)

    return _set


@pytest.fixture
def started() -> dict[str, Any]:
    """A manager double whose every start records what the run follows."""
    seen: dict[str, Any] = {}

    def _start(*_args: Any, **_kwargs: Any) -> Any:
        seen["follows"] = (SPAWN_FOLLOWS_CHAT_MODE.get(), SPAWN_APPROVE_FOR_ME.get())
        seen["askers"] = SPAWN_ASKERS.get()
        return routes._info(id="new-run")

    mgr = routes._mgr()
    mgr.continue_conversation.side_effect = mgr.spawn.side_effect = _start
    mgr.recorded_cwd.return_value = ""
    mgr.claim_retry.return_value = ""
    seen["mgr"] = mgr
    return seen


async def _asks_for_a_run(state: Any, asker: str, route: str = "api_spawn") -> Any:
    """The session *asker* asks for a run, or a continuation, through the real route."""
    state.sessions.get_agent_selection = MagicMock(return_value=("template", "kirocrew"))
    request = routes._Req(
        state,
        {"task": "go on", "parent_session": asker},
        match_info={"agent_id": "conv-1"},
        extra={"internal_auth": True},
    )
    request.headers["X-Session-Key"] = asker
    shared = "kiro_crew.dashboard.handlers._shared"
    scope = MemberScope(asker, True, _AGENT)
    with (
        patch(f"{shared}.member_request_scope", AsyncMock(return_value=scope)),
        patch(f"{shared}.resolve_session_memory_mode", AsyncMock(return_value="persistent")),
        patch(f"{shared}.require_owner_for_dashboard_caller", AsyncMock(return_value=None)),
        patch.object(routes.mod, "_spawn_scope_refusal", AsyncMock(return_value=None)),
    ):
        return await getattr(routes.mod, route)(request)


@pytest.mark.parametrize("on", [True, False])
@pytest.mark.parametrize("route", ["api_spawn", "api_spawn_continue"])
@pytest.mark.asyncio
async def test_a_started_or_continued_run_follows_as_the_asking_turn_does(
    started, asking, route, on
):
    asking(*([CHAT] if on else []))
    response = await _asks_for_a_run(routes._state(subagents=started["mgr"]), CHAT, route)
    assert response.status == 200, response.body
    assert started["follows"] == (True, on)


@pytest.mark.parametrize("route", ["api_spawn", "api_spawn_continue"])
@pytest.mark.asyncio
async def test_a_run_that_asks_names_its_agent_and_those_above_it(started, asking, route):
    asking(RUN)
    lead = SubagentInfo(id="a1", task="t", parent_session_key=CHAT, agent="lead")
    lead._approve_for_me_askers = ("top",)
    started["mgr"]._agents = {"a1": lead}
    response = await _asks_for_a_run(routes._state(subagents=started["mgr"]), RUN, route)
    assert response.status == 200, response.body
    assert started["askers"] == ("lead", "top")


@pytest.mark.parametrize(
    "failed_run_on, asker, asker_on, follows",
    [
        (True, CHAT, True, True),
        (False, CHAT, True, False),
        (True, CHAT, False, False),
        # The owner's click in the dashboard.
        (True, "", False, True),
        # Another sub-agent: its agent counts from then on.
        (True, RUN, True, True),
    ],
)
def test_a_retried_run_follows_as_the_failed_one_did(
    started, asking, monkeypatch, failed_run_on, asker, asker_on, follows
):
    asking(*([asker] if asker_on else []))
    monkeypatch.setattr(deny_override, "steer_keeps_following", lambda *_a: True)
    started["mgr"].get.return_value = routes._info(
        done=True,
        outcome="failed",
        _raw_task="do it",
        _deny_follows_chat_mode=True,
        _approve_for_me=failed_run_on,
        _approve_for_me_askers=("lead",),
        execution_context=execution_for_store(""),
    )
    request = routes._Req(
        routes._state(subagents=started["mgr"]),
        {},
        match_info={"agent_id": "a1"},
        extra={"internal_auth": bool(asker)},
    )
    request.headers["X-Session-Key"] = asker
    other = SubagentInfo(id="a1", task="t", parent_session_key=CHAT, agent="other")
    other._approve_for_me_askers = ("top",)
    started["mgr"]._agents = {"a1": other}
    with patch.object(routes.mod, "internal_memory_scope", AsyncMock(return_value=(None, None))):
        response = routes._run(routes.mod.api_spawn_retry, request)
    assert response.status == 200, response.body
    below = ("lead", "other", "top") if asker == RUN else ("lead",)
    assert (started["follows"], started["askers"]) == ((True, follows), below)


def _steer(state: Any, asker: str, mode: str) -> Any:
    request = MagicMock()
    request.app = {"state": state}
    request.match_info = {"agent_id": "r1"}
    request.headers = {"X-Session-Key": asker}
    request.get = {"internal_auth": bool(asker)}.get
    request.json = AsyncMock(return_value={"message": "and then", "mode": mode})
    return request


@pytest.fixture
def steered(monkeypatch):
    """A live run on approve-for-me, and what a continuation of it follows."""
    mgr = _manager()
    _fast(mgr, monkeypatch)
    info = mgr._agents["r1"] = SubagentInfo(id="r1", task="t", parent_session_key=CHAT)
    info._deny_follows_chat_mode = info._approve_for_me = True
    info._approve_for_me_askers = ("lead",)
    seen: list[tuple[bool, bool]] = []
    below: list[tuple[str, ...] | None] = []

    async def _continue(_conversation: str, task: str, **_kw: Any) -> SubagentInfo:
        seen.append((SPAWN_FOLLOWS_CHAT_MODE.get(), SPAWN_APPROVE_FOR_ME.get()))
        below.append(SPAWN_ASKERS.get())
        return SubagentInfo(id="child", task=task)

    monkeypatch.setattr(mgr, "continue_conversation_async", _continue)

    async def _steer_run(_id: str, _message: str, before_delivery: Any = None) -> tuple[bool, str]:
        if before_delivery is not None:
            before_delivery()
        return True, ""

    monkeypatch.setattr(mgr, "steer_run", _steer_run)
    monkeypatch.setattr(deny_override, "steer_keeps_following", lambda *_a: True)
    return SimpleNamespace(state=SimpleNamespace(subagents=mgr), info=info, seen=seen, below=below)


@pytest.mark.parametrize(
    "askers, follows",
    [([CHAT], True), ([""], True), (["dashboard:wake"], False), ([CHAT, "dashboard:wake"], False)],
)
@pytest.mark.asyncio
async def test_a_follow_up_follows_when_every_asker_does(steered, asking, askers, follows):
    from kiro_crew.dashboard.messaging_api.run_control import api_spawn_steer

    asking(CHAT)
    for asker in askers:
        assert (await api_spawn_steer(_steer(steered.state, asker, "follow_up"))).status == 200
    watcher = steered.state.subagents._followup_watchers["r1"]
    steered.info.done = True
    await await_until(watcher, what="the follow-up being dispatched")
    assert (steered.seen, steered.below) == ([(True, follows)], [("lead",)])


@pytest.mark.parametrize("mode", ["follow_up", "interrupt"])
@pytest.mark.parametrize("above, both", [(("top",), ("lead", "other", "top")), (None, None)])
@pytest.mark.asyncio
async def test_a_run_that_sends_more_work_counts_as_who_asked_from_then_on(
    steered, asking, mode, above, both
):
    """Else a profile bound to its agent would hold what it starts, and not what it steers."""
    from kiro_crew.dashboard.messaging_api.run_control import api_spawn_steer

    asking(CHAT, RUN)
    sender = SubagentInfo(id="a1", task="t", parent_session_key=CHAT, agent="other")
    sender._approve_for_me_askers = above
    steered.state.subagents._agents["a1"] = sender
    assert (await api_spawn_steer(_steer(steered.state, RUN, mode))).status == 200
    assert steered.info._approve_for_me_askers == both
    if mode == "follow_up":
        watcher = steered.state.subagents._followup_watchers["r1"]
        steered.info.done = True
        await await_until(watcher, what="the follow-up being dispatched")
        assert steered.below == [both]


@pytest.mark.parametrize("asker", ["", CHAT])
@pytest.mark.asyncio
async def test_a_queued_follow_up_gives_no_mode_back_that_a_steer_took(steered, asking, asker):
    """Whoever asked for it: it goes on in the conversation that holds the steer's words."""
    from kiro_crew.dashboard.messaging_api.run_control import api_spawn_steer

    asking(CHAT)
    for who, mode in ((asker, "follow_up"), ("dashboard:wake", "interrupt")):
        assert (await api_spawn_steer(_steer(steered.state, who, mode))).status == 200
    watcher = steered.state.subagents._followup_watchers["r1"]
    steered.info.done = True
    await await_until(watcher, what="the follow-up being dispatched")
    assert steered.seen == [(True, False)]


@pytest.mark.asyncio
async def test_a_steer_that_waited_gives_no_mode_back_that_another_one_took(steered, asking):
    """Both are on their way at once: the chat's is asked for first and delivered last."""
    from kiro_crew.dashboard.messaging_api.run_control import api_spawn_steer

    asking(CHAT)
    waits, goes_on = asyncio.Event(), asyncio.Event()
    deliver = steered.state.subagents.steer_run

    async def _registers_late(*args: Any, **kwargs: Any) -> tuple[bool, str]:
        waits.set()
        await goes_on.wait()
        return await deliver(*args, **kwargs)

    steered.state.subagents.steer_run = _registers_late
    first = asyncio.create_task(api_spawn_steer(_steer(steered.state, CHAT, "interrupt")))
    await waits.wait()
    steered.state.subagents.steer_run = deliver
    wake = await api_spawn_steer(_steer(steered.state, "dashboard:wake", "interrupt"))
    assert (wake.status, steered.info._approve_for_me) == (200, False)
    goes_on.set()
    assert (await first).status == 200
    assert steered.info._approve_for_me is False


@pytest.mark.asyncio
async def test_a_follow_up_that_comes_too_late_names_nobody(steered, asking):
    from kiro_crew.dashboard.messaging_api.run_control import api_spawn_steer

    asking(CHAT, RUN)
    sender = SubagentInfo(id="a1", task="t", parent_session_key=CHAT, agent="other")
    sender._approve_for_me_askers = ()
    steered.state.subagents._agents["a1"] = sender
    steered.info.done = True
    assert (await api_spawn_steer(_steer(steered.state, RUN, "follow_up"))).status == 409
    assert steered.info._approve_for_me_askers == ("lead",)


@pytest.mark.parametrize("meanwhile, after", [(None, ("lead",)), (("lead", "x"), ("lead", "x"))])
@pytest.mark.asyncio
async def test_a_refused_follow_up_names_nobody(steered, asking, monkeypatch, meanwhile, after):
    """What another request wrote while this one waited stays."""
    from kiro_crew.dashboard.messaging_api.run_control import api_spawn_steer

    asking(CHAT, RUN)
    sender = SubagentInfo(id="a1", task="t", parent_session_key=CHAT, agent="other")
    sender._approve_for_me_askers = ()
    steered.state.subagents._agents["a1"] = sender

    async def _refused(_id: str, _message: str) -> tuple[bool, str]:
        assert steered.info._approve_for_me_askers == ("lead", "other")
        if meanwhile is not None:
            steered.info._approve_for_me_askers = meanwhile
        return False, "not_running: it just ended"

    monkeypatch.setattr(steered.state.subagents, "follow_up_run", _refused)
    assert (await api_spawn_steer(_steer(steered.state, RUN, "follow_up"))).status == 409
    assert steered.info._approve_for_me_askers == after


@pytest.mark.asyncio
async def test_a_steer_that_never_reached_the_run_leaves_it_on_the_mode(steered, asking):
    from kiro_crew.dashboard.messaging_api.run_control import api_spawn_steer

    asking(CHAT)
    steered.state.subagents.steer_run = AsyncMock(return_value=(False, "session_starting: x"))
    response = await api_spawn_steer(_steer(steered.state, "dashboard:wake", "interrupt"))
    assert response.status == 503
    assert steered.info._approve_for_me is True


@pytest.mark.parametrize("asker, follows", [(CHAT, True), ("", True), ("dashboard:wake", False)])
@pytest.mark.asyncio
async def test_a_steer_from_a_turn_the_mode_does_not_answer_ends_it(
    steered, asking, asker, follows
):
    from kiro_crew.dashboard.messaging_api.run_control import api_spawn_steer

    asking(CHAT)
    assert (await api_spawn_steer(_steer(steered.state, asker, "interrupt"))).status == 200
    assert steered.info._approve_for_me is follows
    assert steered.info._deny_follows_chat_mode is True
