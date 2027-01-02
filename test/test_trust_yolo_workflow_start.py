"""Who is asked before a workflow the model starts, and what Trust and YOLO answer.

A chat that asks before a command asks in every gateway mode. Under the gateway's ``interactive`` and ``reads`` approval modes a start of any session asks one
person (``dashboard/handlers/workflow_start_ask``). A start whose session is on Trust or
YOLO shows no card, whether the session's own turn, a sub-agent or a workflow's step makes
it, and a start no mode answers for still asks. The gateway's real approver decides.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from dashboard_approval_helpers import _make_slot
from test_cron_owner_grant import _bot_named_by_member, _BotJob, _config  # noqa: F401
from test_trust_yolo_rule_table_children import (  # noqa: F401 - fixtures
    CHAT,
    CRON,
    STEP,
    _an_owner_alone,
    both_modes,
    run_under,
)
from test_workflow_start_ask import (  # noqa: F401 - fixtures
    BODY,
    _cards,
    _no_slice,
    _parked,
    _real_callback,
    _Req,
)
from test_workflow_start_ask_routes import SOURCE

from kiro_crew import cron_turn_agents, mate_held_rules, members
from kiro_crew.dashboard.handlers import workflow_start_ask as start_ask
from kiro_crew.hooks import HookManager, HooksConfig
from kiro_crew.messaging import owner_grants
from kiro_crew.messaging.link import driving
from kiro_crew.testing.wait import async_wait_until

pytestmark = pytest.mark.usefixtures(
    "_an_owner_alone",
    "_no_slice",
    "close_subagent_managers",
    "healthy_host_memory",
    "ample_host_free_memory",
)


async def _starts_unasked(run, session: str, gateway_mode: str = "interactive") -> bool:
    """Whether the start *session* asks for goes ahead; one that waits must show a card."""
    if run.slot is not None:
        run.slot.task = asyncio.get_running_loop().create_future()  # its turn is running
    run.state.subagents._on_spawn_approval = _real_callback(run.state, attached=True)
    run.state.gateway_approval_mode = gateway_mode
    request = _Req(run.state, session=session)
    arrival = start_ask.read_arrival(request)
    reply = await start_ask.model_start_refusal(request, SOURCE, BODY, arrival)
    if reply is None:
        return True
    [parked] = start_ask._PARKED.values()
    await async_wait_until(
        lambda: parked.decision.done() or bool(_cards(run.state)),
        describe=lambda: "the start was neither answered nor asked about",
    )
    return parked.decision.done() and parked.decision.result() == ""


@pytest.mark.parametrize("gateway_mode", ["auto", "yolo", "interactive", "reads"])
@pytest.mark.parametrize("session", [CHAT, "subagent:a1", STEP])
@both_modes
@pytest.mark.asyncio
async def test_a_chats_start_asks_nobody(run_under, session, mode, gateway_mode):  # noqa: F811
    run = run_under(CHAT, mode, in_step=session == STEP)
    assert await _starts_unasked(run, session, gateway_mode)


@pytest.mark.parametrize("follows", [True, False])
@pytest.mark.asyncio
async def test_a_chats_own_yolo_answers_its_steps_start(
    monkeypatch, run_under, follows  # noqa: F811
):
    """Where YOLO is per chat; a run another turn started there still asks."""
    monkeypatch.setattr("kiro_crew.dashboard.chat_yolo.live", lambda session: session == CHAT)
    run = run_under(CHAT, "normal", follows=follows, in_step=True)
    assert await _starts_unasked(run, STEP) is follows


@pytest.mark.parametrize("session", [CRON, STEP])
@both_modes
@pytest.mark.asyncio
async def test_a_scheduled_jobs_workflow_start_asks_nobody(run_under, session, mode):  # noqa: F811
    run = run_under(CRON, mode, in_step=session == STEP)
    with cron_turn_agents.cron_turn_agent(CRON, ""):
        assert await _starts_unasked(run, session)


@pytest.mark.asyncio
async def test_a_bots_job_starts_a_workflow_on_its_bots_trust(tmp_path, run_under):  # noqa: F811
    """No stored policy carries that Trust, and lowering the Bot ends it."""
    bot = _BotJob(tmp_path / "store")
    run = run_under(bot.session, "normal")
    with cron_turn_agents.cron_turn_agent(bot.session, ""):
        assert await _starts_unasked(run, bot.session)
        bot.config = _config("normal")
        assert not await _starts_unasked(run, bot.session)


@pytest.mark.asyncio
async def test_a_reply_under_a_bots_job_asks(tmp_path, run_under):  # noqa: F811
    bot = _BotJob(tmp_path / "store")
    assert not await _starts_unasked(run_under(bot.session, "normal"), bot.session)


@pytest.mark.parametrize(
    ("mode", "follows"), [("normal", True), ("trust", False)], ids=["normal", "not-followed"]
)
@pytest.mark.asyncio
async def test_a_step_no_mode_answers_for_asks(run_under, mode, follows):  # noqa: F811
    run = run_under(CHAT, mode, follows=follows, in_step=True)
    run.state.sessions.get_approval_policy.return_value = ""
    assert not await _starts_unasked(run, STEP)


@both_modes
@pytest.mark.asyncio
async def test_another_senders_start_asks_on_either_mode(run_under, mode):  # noqa: F811
    run = run_under(CHAT, mode)
    with owner_grants.withheld_turn(CHAT, honored=False):
        assert not await _starts_unasked(run, CHAT)


# --- the default gateway mode, where the chat's own setting decides ------------------


@pytest.mark.parametrize("reads", [False, True], ids=["normal", "reads"])
@pytest.mark.parametrize("session", [CHAT, "subagent:a1"])
@pytest.mark.parametrize("gateway_mode", ["auto", "yolo"])
@pytest.mark.asyncio
async def test_a_chat_that_asks_first_asks_under_every_gateway_mode(
    run_under, session, reads, gateway_mode  # noqa: F811
):
    """``yolo`` is the launch flag alone here: its grant ended, or was refused."""
    run = run_under(CHAT, "normal")
    run.slot._trust_reads = reads
    assert not await _starts_unasked(run, session, gateway_mode)
    assert _cards(run.state)


@pytest.mark.parametrize(
    ("root", "session"),
    [(CHAT, STEP), (CRON, CRON), (CRON, STEP), (CRON, "subagent:a1"), ("slack:1.2", "slack:1.2")],
)
@pytest.mark.asyncio
async def test_a_start_outside_a_chats_turn_asks_nobody_in_the_default_mode(
    run_under, root, session  # noqa: F811
):
    """A running workflow's step, a scheduled job and a channel's own turn go on as they did."""
    run = run_under(root, "normal", in_step=session == STEP)
    assert await _starts_unasked(run, session, "auto")
    assert not _cards(run.state)


@pytest.mark.asyncio
async def test_a_tabs_turn_on_a_channels_session_asks(run_under):  # noqa: F811
    run = run_under("slack:1.2", "normal")
    tab = run.state._slots["chat-9"] = _make_slot("chat-9")
    tab.linked_session_key = tab._active_turn_session_key = "slack:1.2"
    assert not await _starts_unasked(run, "slack:1.2", "auto")


@pytest.mark.parametrize("in_step", [False, True], ids=["its own", "of a run it started"])
@pytest.mark.parametrize("root", ["slack:1.2", "telegram:9", "discord:9"])
@pytest.mark.asyncio
async def test_a_channels_sub_agent_asks_nobody_in_the_default_mode(
    run_under, root, in_step  # noqa: F811
):
    """Whoever opened it: a tab's turn on that conversation leaves nothing on the run."""
    run = run_under(root, "normal", in_step=in_step)
    tab = run.state._slots["chat-9"] = _make_slot("chat-9")
    tab.linked_session_key = tab._active_turn_session_key = root
    assert await _starts_unasked(run, "subagent:a1", "auto")
    assert not _cards(run.state)
    assert not await _starts_unasked(run, "subagent:a1", "interactive")


@pytest.mark.parametrize(
    ("root", "asks"),
    [("taskrunner:t1:chat:ab12", True), ("taskrunner:t1", False), ("secretary:x", False)],
    ids=["a task's result chat", "the task's own run", "another unattended session"],
)
@pytest.mark.asyncio
async def test_a_sub_agent_asks_only_under_a_chat_the_dashboard_shows(
    run_under, root, asks  # noqa: F811
):
    assert await _starts_unasked(run_under(root, "normal"), "subagent:a1", "auto") is not asks


@pytest.mark.parametrize("bound", ["", "child", "above", "unknown"])
def test_a_profile_on_a_run_keeps_the_chats_later_approve_for_me_off(
    run_under, monkeypatch, bound  # noqa: F811
):
    from kiro_crew.dashboard import approve_for_me

    monkeypatch.setattr("kiro_crew.agent_sdk.kas_approve_for_me.engine_supported", lambda: True)
    monkeypatch.setattr(approve_for_me, "_picked_slots", lambda _state, key: [1] * (key == CHAT))
    monkeypatch.setattr(approve_for_me, "profile_binds", lambda _key, agent="": agent == bound)
    run = run_under(CHAT, "normal")
    run.info.agent = "child"
    run.info._approve_for_me_askers = None if bound == "unknown" else ("above",)
    request = _Req(run.state, session="subagent:a1")
    assert start_ask.read_arrival(request).chat_asks is bool(bound)


@pytest.mark.parametrize("late", [False, True], ids=["before", "after"])
@pytest.mark.parametrize("session", ["subagent:a1", "subagent:a2"], ids=["child", "nested"])
@pytest.mark.parametrize("mode", ["trust", "yolo", "approve_for_me"])
@pytest.mark.asyncio
async def test_a_mode_answers_a_chats_sub_agents_also_when_it_comes_on_later(
    run_under, monkeypatch, mode, session, late  # noqa: F811
):
    """*late*: the chat was on Normal when the sub-agents started."""
    from kiro_crew.dashboard import approve_for_me
    from kiro_crew.platform import governance_profiles
    from kiro_crew.subagent import SubagentInfo

    monkeypatch.setattr("kiro_crew.agent_sdk.kas_approve_for_me.engine_supported", lambda: True)
    governance_profiles.poll_profiles_fresh()
    by_slot = mode == "approve_for_me" or late
    run = run_under(CHAT, "normal" if by_slot else mode)
    run.state.sessions._fold_key = lambda key: key
    child = SubagentInfo(
        id="a2", task="nested", parent_session_key="subagent:a1", root_session_key=CHAT
    )
    child._deny_follows_chat_mode = True
    child._approval_lineage = run.info._approval_lineage
    run.state.subagents._agents[child.id] = child
    run.info._approve_for_me_askers = child._approve_for_me_askers = ()  # as admission notes
    if late:
        assert not await _starts_unasked(run, session, "auto")
        for card in _cards(run.state):
            run.state.resolve_approval(card, False)
        await async_wait_until(lambda: not _cards(run.state), describe=lambda: "a card stays")
        start_ask._PARKED.clear()
    if mode == "approve_for_me":
        approve_for_me.approve_for_me_keys(run.state).add(CHAT)
        if not late:
            for info in (run.info, child):
                info._approve_for_me = True
    elif late and mode == "trust":
        run.slot._trust = True
    elif late:
        run.state.enable_yolo()
    assert await _starts_unasked(run, session, "auto")
    assert not _cards(run.state)


@pytest.mark.parametrize(
    ("lineage", "owners", "asks"),
    [(None, False, True), ((), False, False), ((), True, True)],
    ids=["its commands ask", "the config or a hook answers them", "the owner's own auto"],
)
def test_a_sub_agent_asks_only_where_its_own_commands_do(
    run_under, lineage, owners, asks  # noqa: F811
):
    run = run_under(CHAT, "normal")
    run.info._approval_lineage, run.info._auto_rests_on_owner_grant = lineage, owners
    request = _Req(run.state, session="subagent:a1")
    assert start_ask.read_arrival(request).chat_asks is asks


@pytest.mark.parametrize("operators", [True, False])
def test_a_config_auto_ends_when_a_policy_denies_trust(
    run_under, monkeypatch, operators  # noqa: F811
):
    """As its commands then ask; the operator's own sub-agent setting does not end."""
    run = run_under(CHAT, "normal")
    run.info._approval_lineage, run.info._auto_rests_on_owner_grant = (), False
    hooks = HookManager(HooksConfig(auto_approve_subagent_tools=operators))
    run.state.subagents._ctx_builder = SimpleNamespace(hooks=hooks)
    monkeypatch.setattr(
        "kiro_crew.approval_mode_policy.stored_auto_permitted", lambda session="": False
    )
    request = _Req(run.state, session="subagent:a1")
    assert start_ask.read_arrival(request).chat_asks is not operators


def test_a_confirm_list_that_cannot_be_read_ends_the_wildcard(monkeypatch):
    hooks = HookManager(HooksConfig(auto_approve_tools=["*"]))
    for unknown in (False, True):
        monkeypatch.setattr(
            "kiro_crew.platform.governance.confirm_tools_unknown_now", lambda u=unknown: u
        )
        assert hooks.approves_every_tool() is not unknown


@pytest.mark.asyncio
async def test_a_sub_agent_of_a_step_of_a_scheduled_jobs_run_asks_nobody(run_under):  # noqa: F811
    assert await _starts_unasked(run_under(CRON, "normal", in_step=True), "subagent:a1", "auto")


@pytest.mark.parametrize("mode", ["normal", "trust"])
@pytest.mark.asyncio
async def test_a_jobs_own_children_start_without_a_card(run_under, mode):  # noqa: F811
    from kiro_crew.cron_service import run_mode
    from kiro_crew.dashboard.deny_override import spawned_child_follows_chat_mode
    from kiro_crew.dashboard.workflow_step_mode import launch_read
    from kiro_crew.subagent import SubagentInfo
    from kiro_crew.subagent_manager.turn_session import mark_jobs_own

    run = run_under(CRON, mode)
    manager = run.state.subagents
    assert run_mode.own_turn(CRON)
    assert await _starts_unasked(run, CRON, "auto")
    run.info._deny_follows_chat_mode = spawned_child_follows_chat_mode(run.state, CRON)
    mark_jobs_own(manager, run.info)
    assert run.info._jobs_own
    assert await _starts_unasked(run, "subagent:a1", "auto")
    child = SubagentInfo(
        id="a2", task="nested", parent_session_key="subagent:a1", root_session_key=CRON
    )
    manager._agents[child.id] = child
    child._deny_follows_chat_mode = spawned_child_follows_chat_mode(run.state, "subagent:a1")
    mark_jobs_own(manager, child)
    assert child._jobs_own
    assert await _starts_unasked(run, "subagent:a2", "auto")
    run.state.workflow_service._session_port.launches.bind(
        "run-1", launch_read(run.state, CRON), lambda: None
    )
    child.parent_session_key = child.root_session_key = STEP
    child._deny_follows_chat_mode = spawned_child_follows_chat_mode(run.state, STEP)
    mark_jobs_own(manager, child)
    assert await _starts_unasked(run, "subagent:a2", "auto")
    assert not _cards(run.state)


@pytest.mark.parametrize("in_step", [False, True])
@pytest.mark.asyncio
async def test_a_child_started_by_a_person_in_a_jobs_tab_asks(run_under, in_step):  # noqa: F811
    from kiro_crew.cron_service import run_mode
    from kiro_crew.dashboard.deny_override import spawned_child_follows_chat_mode
    from kiro_crew.dashboard.workflow_step_mode import launch_read
    from kiro_crew.subagent_manager.turn_session import mark_jobs_own

    run = run_under(CRON, "normal", in_step=in_step)
    run_mode.end(CRON, run_mode._RUNS[CRON])
    assert not run_mode.own_turn(CRON)
    run.state.workflow_service._session_port.launches.bind(
        "run-1", launch_read(run.state, CRON), lambda: None
    )
    parent = run.info.parent_session_key
    run.info._deny_follows_chat_mode = spawned_child_follows_chat_mode(run.state, parent)
    mark_jobs_own(run.state.subagents, run.info)
    assert not await _starts_unasked(run, "subagent:a1", "auto")


@pytest.mark.asyncio
async def test_a_restored_queued_child_with_no_answerer_is_refused(run_under):  # noqa: F811
    from kiro_crew.subagent_manager.turn_session import mark_jobs_own

    run = run_under(CRON, "normal")
    manager = run.state.subagents
    run.info._deny_follows_chat_mode = manager._take_spawn_follows(run.info.id, queued=True)
    mark_jobs_own(manager, run.info)
    assert not run.info._jobs_own
    manager._on_spawn_approval = _real_callback(run.state, attached=False)
    run.state.gateway_approval_mode = "auto"
    request = _Req(run.state, session="subagent:a1")
    arrival = start_ask.read_arrival(request)
    assert arrival.chat_asks
    reply = await start_ask.model_start_refusal(request, SOURCE, BODY, arrival)
    if reply is not None and reply.status == 202:
        [key] = start_ask._PARKED
        await async_wait_until(start_ask._PARKED[key].decision.done, describe=lambda: "no refusal")
        reply = await start_ask.model_start_refusal(
            request, SOURCE, {**BODY, "approval": key}, arrival
        )
    assert reply is not None and reply.status == 403
    assert b"no surface could show the approval prompt" in reply.body


@pytest.mark.parametrize("record", [None, SimpleNamespace(root_session_key=CRON)])
def test_a_child_without_a_job_origin_mark_asks(record):
    assert start_ask._sub_agent_asks(None, record)


@pytest.mark.asyncio
async def test_a_channels_turn_on_a_chat_it_resumed_asks_nobody(run_under):  # noqa: F811
    run = run_under(CHAT, "normal")
    with driving(CHAT, "telegram:7"):
        assert await _starts_unasked(run, CHAT, "auto")
    assert not await _starts_unasked(run, CHAT, "auto")


@pytest.mark.parametrize("session", [CHAT, "subagent:a1"])
@pytest.mark.parametrize("supported", [False, True])
@pytest.mark.asyncio
async def test_approve_for_me_starts_it_only_on_a_supported_engine(
    monkeypatch, run_under, supported, session  # noqa: F811
):
    monkeypatch.setattr(
        "kiro_crew.agent_sdk.kas_approve_for_me.engine_supported", lambda: supported
    )
    monkeypatch.setattr(
        "kiro_crew.dashboard.approve_for_me.owner_allows", lambda _state, key: key == CHAT
    )
    run = run_under(CHAT, "normal")
    assert await _starts_unasked(run, session, "auto") is (session == CHAT and supported)


@pytest.mark.parametrize(
    ("hooks", "unasked"),
    [
        ({"auto_approve_tools": ["*"]}, {CHAT, "subagent:a1"}),
        ({"auto_approve_tools": ["*"], "confirm_tools": ["@kirocrew-core"]}, set()),
        ({"auto_approve_tools": ["ls *"]}, set()),
    ],
)
@pytest.mark.parametrize("session", [CHAT, "subagent:a1"])
@pytest.mark.asyncio
async def test_hooks_that_approve_every_call_add_no_prompt(
    run_under, session, hooks, unasked  # noqa: F811
):
    run = run_under(CHAT, "normal")
    run.state.subagents._ctx_builder = SimpleNamespace(hooks=HookManager(HooksConfig(**hooks)))
    assert await _starts_unasked(run, session, "auto") is (session in unasked)


@pytest.mark.parametrize(
    ("mode", "sources", "held", "starts"),
    [
        ("normal", (), None, False),
        ("trust", (), None, True),
        ("normal", ("subagent",), None, True),
        ("normal", ("subagent",), "fs_write", True),
        ("normal", ("subagent",), "subagent", False),
        ("normal", ("subagent",), "unreadable", False),
    ],
)
@pytest.mark.asyncio
async def test_a_jobs_wake_in_a_bots_chat_shows_no_card(
    run_under, monkeypatch, mode, sources, held, starts  # noqa: F811
):
    """Where the chat asks, its start is refused with a reason, as its other asks are declined."""
    run = run_under(CHAT, mode)
    run.slot.mode = members.DM_SLOT_MODE
    run.slot.task = asyncio.get_running_loop().create_future()
    run.slot._turn_job_wake = True
    run.slot._active_turn_session_key = CHAT
    rules = [{"capability": held, "text": "limit"}] if held else []
    if held == "unreadable":
        rules = [{"capability": mate_held_rules.ANY, "text": mate_held_rules.UNREADABLE}]
    monkeypatch.setattr(mate_held_rules, "_bot_rules_or_held", lambda *_: rules)
    run.state.subagents._ctx_builder = SimpleNamespace(
        hooks=HookManager(HooksConfig(auto_approve_sources=list(sources)))
    )
    run.state.subagents._on_spawn_approval = _real_callback(run.state, attached=True)
    run.state.gateway_approval_mode = "auto"
    request = _Req(run.state, session=CHAT)
    arrival = start_ask.read_arrival(request)
    reply = await start_ask.model_start_refusal(request, SOURCE, BODY, arrival)
    assert (reply is None) is starts
    assert starts or b"asks nobody" in reply.body
    assert not _cards(run.state)
