"""``/agent <name>`` is Crew's agent switch on every surface, never kiro-cli's.

With the native skill projection on (the default), kiro-cli is refused any
``/agent <name>`` before it sees it, so Crew handles the command itself. The
main composer routes it to the agent picker's endpoint; these tests cover the
other doors: the chat runner (the split pane, and a Slack thread linked to a
dashboard chat) and a Slack thread of its own.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app_with_agent_routes, drain_background_tasks
from dashboard_owner_helpers import as_owner
from named_cases_helpers import named_cases
from redaction_structured_cases import github_classic
from test_chat_agent_selection import TEMPLATE, _template_chat

from kiro_crew import redaction_seams
from kiro_crew.agent_switch_command import agent_switch_target, switch_announcement
from kiro_crew.dashboard import chat_handlers, chat_runner
from kiro_crew.dashboard.chat_handlers import SlotAgentSwitchCaller, _switch_target_busy
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.execution_context import read_session_execution
from kiro_crew.testing.wait import await_until

WORKER = "kirocrew-worker"


# ── The parser ──


@pytest.mark.parametrize(
    ("text", "agent"),
    [
        *named_cases(
            "test_a_single_agent_name_is_a_switch",
            ("text", "agent"),
            [
                ("/agent fable", "fable"),
                ("  /agent kiro_planner  ", "kiro_planner"),
                ("/agent team.reviewer", "team.reviewer"),
                ("/agent\tamzn-builder", "amzn-builder"),
            ],
        ),
        *named_cases(
            "test_slack_parser_reads_as_before",
            ("text", "agent"),
            [
                ("/agent beta", "beta"),
                ("/agent list", None),
                ("/agent", None),
                ("/agent a b", None),
            ],
        ),
    ],
)
def test_the_parser_reads_the_agent_switch(text, agent):
    assert agent_switch_target(text) == agent


@pytest.mark.parametrize(
    "text",
    [
        "/agent",
        "/agent list",
        "/agent LIST",
        "/agent schema",
        "/agent create",
        "/agent create mine",
        "/agent set-default fable",
        "/agent fable please",
        "/agents fable",
        "/agentx fable",
        "switch /agent fable",
        "/agent -fable",
        "/agent fable;rm",
    ],
)
def test_anything_else_is_not_a_switch(text):
    assert agent_switch_target(text) is None


# ── The busy probe the in-turn switch relies on ──


def _state_with(*slots: _ChatSlot) -> MagicMock:
    state = MagicMock()
    state._slots = {slot.key: slot for slot in slots}
    return state


def test_own_turn_ignores_only_its_own_reservation():
    slot = _ChatSlot("own")
    slot._turn_admission_reserved = True
    state = _state_with(slot)
    key = "dashboard:own"
    assert _switch_target_busy(state, slot, key, None) is True
    assert _switch_target_busy(state, slot, key, None, own_turn=True) is False


def test_own_turn_still_refuses_a_live_provider_turn():
    slot = _ChatSlot("own")
    provider = MagicMock(spec=chat_handlers.LLMProvider)
    provider.has_active_turn.return_value = True
    assert _switch_target_busy(_state_with(slot), slot, "dashboard:own", provider, own_turn=True)


def test_own_turn_still_refuses_another_slot_on_the_same_session():
    slot = _ChatSlot("own")
    sibling = _ChatSlot("sibling")
    sibling.linked_session_key = "dashboard:own"
    sibling._turn_admission_reserved = True
    state = _state_with(slot, sibling)
    assert _switch_target_busy(state, slot, "dashboard:own", None, own_turn=True) is True


def test_a_turns_caller_is_never_the_owner_and_keeps_its_app_scope():
    slot = _ChatSlot("own")
    slot._app = "notes"
    caller = SlotAgentSwitchCaller.for_turn(slot)
    assert caller.owner is False
    assert caller.own_turn is True
    assert caller.request is None
    assert caller.scope == {"app": "notes"}


@pytest.mark.asyncio
async def test_a_turns_caller_is_refused_an_owner_only_choice():
    denial = await SlotAgentSwitchCaller.for_turn(_ChatSlot("own")).require_owner("op")
    assert denial is not None and denial.status == 403


# ── The chat runner: split pane and linked channel threads ──


async def _chat_with_worker(tmp_path, monkeypatch):
    state, slot, _ = await await_until(asyncio.ensure_future(_template_chat(tmp_path, monkeypatch)))
    monkeypatch.setattr(
        "kiro_crew.config.loader._materialized_kiro_agent",
        lambda name, project_dir=None: name if name in (TEMPLATE, WORKER) else "",
    )
    state.sessions.reset = AsyncMock(return_value=True)
    state.sessions.get_or_create.reset_mock()
    return state, slot


async def _run_command(state, slot, text, **run_kwargs):
    # Dispatch reserves the slot before the runner starts; the switch must
    # read that reservation as its own turn, not as a turn in flight.
    slot._turn_admission_reserved = True
    try:
        await await_until(
            asyncio.ensure_future(chat_runner._run_chat(state, slot, text, **run_kwargs))
        )
    finally:
        slot._turn_admission_reserved = False
    await await_until(asyncio.ensure_future(drain_background_tasks(state)))


def _last_assistant(slot) -> str:
    return next(row["content"] for row in reversed(slot.messages) if row["role"] == "assistant")


@pytest.mark.asyncio
async def test_agent_command_switches_through_the_pickers_transaction(tmp_path, monkeypatch):
    state, slot = await _chat_with_worker(tmp_path, monkeypatch)
    await _run_command(state, slot, f"/agent {WORKER}")

    # Handled by Crew: the provider is never asked to run the words.
    state.sessions.get_or_create.assert_not_awaited()
    state.sessions.reset.assert_awaited()
    assert slot.agent == WORKER
    assert slot.agent_kind == "template"
    assert _last_assistant(slot) == f"Switched to agent: {WORKER}"
    execution = read_session_execution("dashboard:template-chat")
    assert execution is not None and execution.selection_kind == "template"

    # And the next turn starts on the new agent instead of being refused.
    await await_until(asyncio.ensure_future(chat_runner._run_chat(state, slot, "Continue.")))
    await await_until(asyncio.ensure_future(drain_background_tasks(state)))
    state.sessions.record_failure.assert_not_awaited()
    state.sessions.get_or_create.assert_awaited_once()
    assert not any(row["role"] == "error" for row in slot.messages)


@pytest.mark.asyncio
async def test_a_caller_whose_gate_closes_before_the_commit_is_refused(tmp_path, monkeypatch):
    """``still_permitted`` is read at the commit, after the transaction's awaits."""
    state, slot = await _chat_with_worker(tmp_path, monkeypatch)
    before = slot.agent
    checks: list[str] = []

    def closed() -> bool:
        checks.append(str(slot.agent))
        return False

    caller = SlotAgentSwitchCaller(
        app="", remote="test", owner=False, notice=False, still_permitted=closed
    )
    resp = await chat_handlers.switch_slot_agent(state, slot, slot.key, WORKER, "template", caller)
    ok, body = chat_handlers.agent_switch_outcome(resp)
    assert not ok and resp.status == 403 and body["code"] == "caller_not_permitted"
    assert slot.agent == before and checks == [before]
    state.sessions.reset.assert_not_awaited()

    # Open, it commits as before.
    resp = await chat_handlers.switch_slot_agent(
        state, slot, slot.key, WORKER, "template", caller._replace(still_permitted=lambda: True)
    )
    assert chat_handlers.agent_switch_outcome(resp)[0] and slot.agent == WORKER


@pytest.mark.asyncio
async def test_a_code_channel_pick_leaves_one_agent_row(tmp_path, monkeypatch):
    """The code channel's picker runs the real switch transaction with
    ``notice=False`` and writes its own line: one pick, one row (iamwhatever r113)."""
    from kiro_crew.slack.code_channels import agent_picker

    state, slot = await _chat_with_worker(tmp_path, monkeypatch)
    before = len(slot.messages)
    ok, _body = await agent_picker._switch(state, slot, WORKER, lambda: True)
    assert ok and slot.agent == WORKER
    assert slot.messages[before:] == []  # the transaction itself adds no boundary row
    await agent_picker._announce(state, slot, WORKER, "")
    added = slot.messages[before:]
    assert len(added) == 1 and WORKER in added[0]["content"]


@pytest.mark.asyncio
async def test_unknown_agent_is_refused_and_changes_nothing(tmp_path, monkeypatch):
    state, slot = await _chat_with_worker(tmp_path, monkeypatch)
    before = (slot.agent, slot.agent_kind, slot.workspace, slot.memory_store)
    await _run_command(state, slot, "/agent no-such-agent")

    state.sessions.get_or_create.assert_not_awaited()
    state.sessions.reset.assert_not_awaited()
    assert (slot.agent, slot.agent_kind, slot.workspace, slot.memory_store) == before
    reply = _last_assistant(slot)
    assert reply.startswith("Warning: Could not switch to agent `no-such-agent`:")
    assert "not available" in reply


@pytest.mark.asyncio
async def test_a_switch_typed_in_a_linked_thread_is_answered_there(tmp_path, monkeypatch):
    state, slot = await _chat_with_worker(tmp_path, monkeypatch)
    posted: list[str] = []

    async def deliver(_state, _slot, _sessions, _key, text: str) -> None:
        posted.append(text)

    monkeypatch.setattr(chat_runner, "_deliver_linked_slack_message", deliver)
    # Typed in the dashboard: the linked thread hears nothing.
    await _run_command(state, slot, "/agent no-such-agent")
    assert posted == []
    for name in ("no-such-agent", WORKER):
        await _run_command(state, slot, f"/agent {name}", _directive_channel_origin=True)
        assert posted.pop() == _last_assistant(slot) and not posted
    # With the owner's redaction off the chat shows what was typed, the thread does not.
    monkeypatch.setattr(redaction_seams, "_redaction_off", True)
    token = github_classic(seed=61)
    await _run_command(state, slot, f"/agent {token}", _directive_channel_origin=True)
    assert token in _last_assistant(slot)
    assert token not in posted[0] and "Could not switch to agent `" in posted[0]


@pytest.mark.asyncio
async def test_a_live_provider_turn_refuses_the_in_turn_switch(tmp_path, monkeypatch):
    state, slot = await _chat_with_worker(tmp_path, monkeypatch)
    busy = MagicMock(spec=chat_handlers.LLMProvider)
    busy.has_active_turn.return_value = True
    state.sessions.get_provider = MagicMock(return_value=busy)
    before = slot.agent
    await _run_command(state, slot, f"/agent {WORKER}")

    state.sessions.reset.assert_not_awaited()
    assert slot.agent == before
    assert "a turn is in flight" in _last_assistant(slot)


@pytest.mark.asyncio
async def test_agent_subcommands_still_reach_the_harness(tmp_path, monkeypatch):
    state, slot = await _chat_with_worker(tmp_path, monkeypatch)
    switch = AsyncMock()
    monkeypatch.setattr(chat_runner, "_handle_agent_command", switch)
    done_before = sum(row["role"] == "done" for row in slot.messages)
    for text in ("/agent list", "/agent", "/agent create mine"):
        await _run_command(state, slot, text)
    switch.assert_not_awaited()
    # Each command ran a turn of its own, and none was answered as a switch.
    assert sum(row["role"] == "done" for row in slot.messages) == done_before + 3
    assert not any("Switched to agent" in row for row in _assistant_rows(slot))


# ── The route's `announce` flag: the main composer's switch line ──


async def _post_switch(state, body):
    async with TestClient(TestServer(as_owner(_make_app_with_agent_routes(state)))) as client:
        response = await await_until(
            asyncio.ensure_future(client.post("/api/chat/slots/template-chat/agent", json=body))
        )
        return response.status, await response.json()


def _assistant_rows(slot) -> list[str]:
    return [row["content"] for row in slot.messages if row["role"] == "assistant"]


@pytest.mark.asyncio
async def test_announce_appends_the_same_line_the_in_turn_command_does(tmp_path, monkeypatch):
    state, slot = await _chat_with_worker(tmp_path, monkeypatch)
    before = _assistant_rows(slot)
    status, body = await _post_switch(
        state, {"agent": WORKER, "agent_kind": "template", "announce": True}
    )
    assert status == 200 and body["ok"], body
    assert slot.agent == WORKER
    assert _assistant_rows(slot) == [*before, switch_announcement(WORKER)]
    assert switch_announcement(WORKER) == f"Switched to agent: {WORKER}"


@pytest.mark.asyncio
async def test_the_picker_without_announce_appends_only_the_boundary_notice(tmp_path, monkeypatch):
    """The picker writes no ``/agent`` line, only the session-switch notice."""
    state, slot = await _chat_with_worker(tmp_path, monkeypatch)
    before = list(slot.messages)
    status, body = await _post_switch(state, {"agent": WORKER, "agent_kind": "template"})
    assert status == 200 and body["ok"], body
    assert slot.agent == WORKER
    assert slot.messages[: len(before)] == before
    added = slot.messages[len(before) :]
    assert [row["meta"]["kind"] for row in added] == ["session_switch"]
    assert added[0]["content"] == switch_announcement(WORKER)


@pytest.mark.asyncio
async def test_a_re_pick_of_the_bound_agent_appends_no_boundary_row(tmp_path, monkeypatch):
    state, slot = await _chat_with_worker(tmp_path, monkeypatch)
    status, body = await _post_switch(state, {"agent": WORKER, "agent_kind": "template"})
    assert status == 200 and body["ok"], body
    before = list(slot.messages)
    status, body = await _post_switch(state, {"agent": WORKER, "agent_kind": "template"})
    assert status == 200 and body["ok"], body
    assert slot.messages == before


@pytest.mark.asyncio
async def test_an_announced_switch_appends_no_second_boundary_row(tmp_path, monkeypatch):
    state, slot = await _chat_with_worker(tmp_path, monkeypatch)
    status, body = await _post_switch(
        state, {"agent": WORKER, "agent_kind": "template", "announce": True}
    )
    assert status == 200 and body["ok"], body
    # The announced line is the switch's one boundary row.
    switch_rows = [
        row for row in slot.messages if (row.get("meta") or {}).get("kind") == "session_switch"
    ]
    assert [row["content"] for row in switch_rows] == [switch_announcement(WORKER)]


@pytest.mark.asyncio
async def test_a_refused_announced_switch_appends_nothing(tmp_path, monkeypatch):
    state, slot = await _chat_with_worker(tmp_path, monkeypatch)
    before = (list(slot.messages), slot.agent)
    status, body = await _post_switch(
        state, {"agent": "no-such-agent", "agent_kind": "template", "announce": True}
    )
    assert status == 409, body
    assert (slot.messages, slot.agent) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("announce", ["yes", 1, None])
async def test_a_non_boolean_announce_is_refused_before_the_switch(tmp_path, monkeypatch, announce):
    state, slot = await _chat_with_worker(tmp_path, monkeypatch)
    before = (list(slot.messages), slot.agent)
    status, body = await _post_switch(
        state, {"agent": WORKER, "agent_kind": "template", "announce": announce}
    )
    assert status == 400 and body["code"] == "invalid_announce", body
    state.sessions.reset.assert_not_awaited()
    assert (slot.messages, slot.agent) == before


# ── Slack ──


def _slack():
    client = MagicMock()
    client.post_message = AsyncMock()
    client.post_blocks = AsyncMock()
    return client


@pytest.mark.asyncio
async def test_slack_thread_agent_command_switches_the_thread_agent():
    from kiro_crew.slack import handler

    thread_agent = AsyncMock(return_value="")
    with (
        patch.object(handler, "is_owner", return_value=True),
        patch.object(handler, "_bang_thread_agent", thread_agent),
    ):
        handled = await handler._route_bang_command(
            "/agent fable", _slack(), MagicMock(), "C1", "t1", "m1", "slack:t1", "U1", None
        )
    assert handled is True
    thread_agent.assert_awaited_once()
    assert thread_agent.await_args.args[0] == "!ta fable"


@pytest.mark.asyncio
async def test_slack_agent_command_is_owner_only():
    from kiro_crew.slack import handler

    slack = _slack()
    thread_agent = AsyncMock(return_value="")
    with (
        patch.object(handler, "is_owner", return_value=False),
        patch.object(handler, "_bang_thread_agent", thread_agent),
        patch.object(handler, "sel", return_value=MagicMock()),
    ):
        handled = await handler._route_bang_command(
            "/agent fable", slack, MagicMock(), "C1", "t1", "m1", "slack:t1", "U2", None
        )
    assert handled is True
    thread_agent.assert_not_awaited()
    slack.post_message.assert_awaited_once_with("C1", "⛔ Owner-only command.", "t1")


@pytest.mark.asyncio
async def test_slack_agent_subcommands_fall_through():
    from kiro_crew.slack import handler

    thread_agent = AsyncMock(return_value="")
    with patch.object(handler, "_bang_thread_agent", thread_agent):
        for text in ("/agent list", "/agent", "/agent fable please"):
            handled = await handler._route_bang_command(
                text, _slack(), MagicMock(), "C1", "t1", "m1", "slack:t1", "U1", None
            )
            assert handled is False
    thread_agent.assert_not_awaited()


def test_slack_thread_agent_accepts_kiro_cli_builtins(tmp_path):
    from kiro_crew.slack import handler

    with (
        patch.object(handler, "kiro_agents_dir", return_value=tmp_path / "agents"),
        patch.object(handler, "_resolve_cc_agent_name", return_value=None),
    ):
        assert handler._resolve_agent_name("kiro_planner") == "kiro_planner"
        assert handler._resolve_agent_name("kiro_help") is None


def _linked_ds():
    slot = MagicMock()
    type(slot).running = PropertyMock(return_value=False)
    slot.key = "slot1"
    slot.linked_session_key = ""
    slot._queue = []
    ds = MagicMock()
    ds.get_linked_slot = MagicMock(return_value=slot)
    ds._background_tasks = set()
    ds.broadcast_ws = MagicMock()
    ds.push_slots_update = MagicMock()
    return ds, slot


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("text", "delivered"),
    [
        ("<@UBOT|kirocrew> /agent fable", "/agent fable"),
        ("/agent fable", "/agent fable"),
        # Only the command loses its mention; ordinary speech is delivered as typed.
        ("<@UBOT|kirocrew> hello", "<@UBOT|kirocrew> hello"),
    ],
)
async def test_linked_thread_delivers_the_agent_command_to_the_chat_runner(text, delivered):
    from kiro_crew.slack import handler

    ds, _slot = _linked_ds()
    run_chat = AsyncMock()
    with (
        patch.object(handler, "_dashboard_state", ds),
        patch.object(handler, "is_allowed_user", return_value=True),
        patch("kiro_crew.dashboard.chat._run_chat", run_chat),
    ):
        handled = await handler.maybe_route_linked_thread(
            text, "slack:t1", "U1", "C1", _slack(), "t1"
        )
        await asyncio.gather(*list(ds._background_tasks), return_exceptions=True)
    assert handled is True
    run_chat.assert_awaited_once()
    assert run_chat.await_args.args[2] == delivered


# ── The text-command channels (Webex, Discord, Teams, Feishu) ──


def _channel_roster():
    from kiro_crew.agent_discovery import AgentInfo

    return [
        AgentInfo(name="beta", filename="beta.json", description="", model=""),
        AgentInfo(name="gamma", filename="gamma.json", description="", model=""),
        AgentInfo(
            name="kirocrew-worker",
            filename="kirocrew-worker.json",
            description="",
            model="",
            kirocrew_owned=True,
        ),
        AgentInfo(name="tool", filename="someapp--tool.json", description="", model=""),
    ]


class _ChannelSessions:
    """``live`` names the one session key that exists, like the real manager."""

    def __init__(self, *, busy: bool = False, live: str = "") -> None:
        self.busy = busy
        self.live = live

    def is_busy(self, key: str) -> bool:
        return self.busy

    def has_session(self, key: str) -> bool:
        return bool(self.live) and key == self.live


async def _channel_agent(picks, arg: str, sessions=None, conv=None) -> str:
    from kiro_crew.agent_switch_command import handle_channel_agent_command
    from kiro_crew.messaging.conversation import ConversationState

    return await handle_channel_agent_command(
        picks,
        "route",
        arg,
        conv=conv or ConversationState(),
        configured="kirocrew",
        sessions=sessions or _ChannelSessions(),
        session_key=lambda: f"k:{picks.resolve('route', 'kirocrew')}",
    )


class TestChannelAgentCommand:
    @pytest.fixture(autouse=True)
    def _roster(self, _floor_monkeypatch):
        _floor_monkeypatch.setattr(
            "kiro_crew.telegram.transport_dispatch.list_agents", _channel_roster
        )

    @pytest.mark.asyncio
    async def test_switch_then_back_to_default(self) -> None:
        from kiro_crew.agent_switch_command import ChannelAgentPicks

        picks = ChannelAgentPicks()
        assert "Agent set to `beta`" in await _channel_agent(picks, "beta")
        assert picks.resolve("route", "kirocrew") == "beta"
        assert picks.resolve("other", "kirocrew") == "kirocrew"
        assert "Already using `beta`" in await _channel_agent(picks, "beta")
        assert "default (kirocrew)" in await _channel_agent(picks, "default")
        assert picks.resolve("route", "kirocrew") == "kirocrew"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("name", ["kirocrew-worker", "tool", "missing"])
    async def test_only_pickable_agents_are_accepted(self, name: str) -> None:
        from kiro_crew.agent_switch_command import ChannelAgentPicks

        picks = ChannelAgentPicks()
        assert "No agent named" in await _channel_agent(picks, name)
        assert picks.get("route") == ""

    @pytest.mark.asyncio
    async def test_bad_name_shape_answers_with_usage(self) -> None:
        from kiro_crew.agent_switch_command import ChannelAgentPicks

        picks = ChannelAgentPicks()
        assert "not an agent name" in await _channel_agent(picks, "two words")
        assert picks.get("route") == ""

    @pytest.mark.asyncio
    async def test_naming_the_default_agent_is_not_a_switch(self) -> None:
        from kiro_crew.agent_switch_command import ChannelAgentPicks, handle_channel_agent_command
        from kiro_crew.messaging.conversation import ConversationState

        picks = ChannelAgentPicks()
        reply = await handle_channel_agent_command(
            picks,
            "route",
            "beta",
            conv=ConversationState(),
            configured="beta",
            sessions=_ChannelSessions(live="k"),
            session_key=lambda: "k",
        )
        assert "Already using" in reply
        assert picks.get("route") == ""

    @pytest.mark.asyncio
    async def test_a_running_reply_refuses_the_switch(self) -> None:
        from kiro_crew.agent_switch_command import ChannelAgentPicks

        picks = ChannelAgentPicks()
        reply = await _channel_agent(picks, "beta", _ChannelSessions(busy=True))
        assert "Still working" in reply
        assert "`/agent beta`" in reply  # the hint repeats the full command
        assert picks.get("route") == ""

    @pytest.mark.asyncio
    async def test_a_live_conversation_is_told_the_switch_starts_fresh(self) -> None:
        from kiro_crew.agent_switch_command import ChannelAgentPicks

        # The live session is the DEFAULT agent's; the switch leaves it behind.
        reply = await _channel_agent(
            ChannelAgentPicks(), "beta", _ChannelSessions(live="k:kirocrew")
        )
        assert "leaves the current conversation" in reply

    @pytest.mark.asyncio
    async def test_a_switch_follows_the_new_agents_own_generations(self) -> None:
        # After a restart the route's counter was seeded from the default
        # agent's bucket (gen 0) while beta's bucket already holds gen 2. The
        # switch must move the counter to beta's latest, so /new goes past it.
        from kiro_crew.agent_switch_command import ChannelAgentPicks
        from kiro_crew.messaging.conversation import ConversationState

        picks = ChannelAgentPicks()
        persisted = {"kirocrew": 0, "beta": 2}
        conv = ConversationState(seed_fn=lambda r: persisted[picks.resolve(r, "kirocrew")])
        assert conv.current_gen("route") == 0
        await _channel_agent(picks, "beta", conv=conv)
        assert conv.current_gen("route") == 2
        assert conv.bump_gen("route") == 3  # /new is fresh, never beta's gen 1 or 2
        await _channel_agent(picks, "default", conv=conv)
        assert conv.current_gen("route") == 0  # back to the default agent's latest

    @pytest.mark.asyncio
    async def test_show_lists_the_pickable_agents(self) -> None:
        from kiro_crew.agent_switch_command import ChannelAgentPicks

        reply = await _channel_agent(ChannelAgentPicks(), "")
        assert "`beta`" in reply and "`gamma`" in reply
        assert "kirocrew-worker" not in reply and "`tool`" not in reply


class TestTelegramAndSlackUnchanged:
    def test_channels_offer_the_same_agents_as_the_telegram_picker(self, monkeypatch) -> None:
        from kiro_crew.agent_switch_command import pickable_agent_names
        from kiro_crew.telegram import transport_dispatch as td

        monkeypatch.setattr(td, "list_agents", _channel_roster)
        assert pickable_agent_names() == td.TelegramDispatcher._installed_agent_names()
        assert pickable_agent_names() == ["beta", "gamma"]

    def test_telegram_keeps_its_picker_command(self) -> None:
        from kiro_crew.telegram.commands import parse_command

        assert parse_command("/agent") == "agent"
        assert parse_command("/agent beta") == "agent"
