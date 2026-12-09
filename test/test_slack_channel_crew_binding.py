"""A Slack channel bound to a Crew agent record runs chat turns as that record.

``slack.channels.<id>.agent`` may name a ``config.agents`` record. Before the
fix both chat call sites -- the messaging transport (``transport_dispatch``) and
the native turn (``handler_runtime/turn.py``) -- handed the record's NAME to
``get_or_create`` as the kiro-cli mode and no ``cwd``, so the session asked for
a mode that does not exist and ran in a per-session scratch directory. The cron
path collapses the name the same way (``cron_fire._resolve_cron_agent``).

The context builder takes the record's TEMPLATE on both call sites, linked
dashboard sessions included (``channel_crew.context_template``), and a linked
session's cold start runs that template as the record's member, passed no cwd,
when that chat runs the record (``channel_crew.chat_runs_bot``).
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from slack_transport_dispatch_helpers import (
    _MSG_TS,
    FakeSessions,
    RecordingSlackClient,
    ScriptedProvider,
    _CapturingCtxBuilder,
    make_event,
)

from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_PERMISSION_REQUEST,
    EVENT_TEXT_CHUNK,
    STOP_REASON_END_TURN,
)
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.config import live, loader
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.sections import KiroCrewAgentConfig, WorkspaceConfig
from kiro_crew.messaging.link import canonical_key
from kiro_crew.providers.base import LLMEvent
from kiro_crew.slack import channel_crew, transport_dispatch
from kiro_crew.slack.channel_crew import ChannelCrew, resolve_channel_crew


@pytest.fixture()
def crew_cfg(monkeypatch, tmp_path):
    """A config with one Crew record, ``web-frontend``, on its own workspace."""
    loader._invalidate_config_cache()
    cfg = KiroCrewConfig.load()
    tree = tmp_path / "web-frontend"
    tree.mkdir()
    cfg.workspaces["web-frontend"] = WorkspaceConfig(dir=str(tree))
    cfg.agents["web-frontend"] = KiroCrewAgentConfig(
        kiro_agent="kirocrew", workspace="web-frontend"
    )
    monkeypatch.setattr(live, "snapshot", lambda: cfg)
    return cfg, tree


class TestResolveChannelCrew:
    def test_crew_record_resolves_to_its_mode_identity_and_workspace(self, crew_cfg):
        _cfg, tree = crew_cfg
        assert resolve_channel_crew("web-frontend") == ChannelCrew(
            kiro_agent="kirocrew", crew_agent="web-frontend", cwd=str(tree)
        )

    def test_plain_kiro_mode_is_not_a_crew_record(self, crew_cfg):
        # A channel naming a kiro-cli mode directly keeps today's pass-through.
        assert resolve_channel_crew("kirocrew-lite") is None

    def test_empty_name_resolves_nothing(self, crew_cfg):
        assert resolve_channel_crew("") is None
        assert resolve_channel_crew(None) is None

    def test_unreadable_config_resolves_nothing(self, monkeypatch):
        def _boom():
            raise OSError("config unreadable")

        monkeypatch.setattr(live, "snapshot", _boom)
        assert resolve_channel_crew("web-frontend") is None


class TestContextTemplate:
    """The context builder's ``agent`` is a template, never a Crew record's name."""

    def test_record_name_collapses_to_its_template(self, crew_cfg):
        assert channel_crew.context_template("web-frontend") == "kirocrew"

    def test_resolved_binding_is_reused(self, crew_cfg):
        crew = ChannelCrew(kiro_agent="kirocrew-lite", crew_agent="web-frontend", cwd="/x")
        assert channel_crew.context_template("web-frontend", crew) == "kirocrew-lite"

    def test_binding_for_another_name_is_not_applied(self, crew_cfg):
        crew = ChannelCrew(kiro_agent="kirocrew-lite", crew_agent="web-frontend", cwd="/x")
        assert channel_crew.context_template("kirocrew-research", crew) == "kirocrew-research"

    def test_plain_mode_and_empty_pass_through(self, crew_cfg):
        assert channel_crew.context_template("kirocrew-lite") == "kirocrew-lite"
        assert channel_crew.context_template(None) is None


class _KwargsSessions(FakeSessions):
    """Records every keyword ``get_or_create`` is called with for the turn."""

    def __init__(self, provider):
        super().__init__(provider)
        self.calls: list[dict] = []

    async def get_or_create(self, session_key, **kwargs):
        from kiro_crew.session import BACKGROUND_KEY

        if session_key != BACKGROUND_KEY:
            self.calls.append(kwargs)
        return await super().get_or_create(
            session_key, agent=kwargs.get("agent"), channel_id=kwargs.get("channel_id")
        )


def _run_transport(monkeypatch, *, agent_override, thread_agent=None, context_builder=None):
    monkeypatch.setattr(transport_dispatch, "_get_default_agent", lambda: "")
    monkeypatch.setattr(
        transport_dispatch, "_hydrate_thread_overrides", AsyncMock(return_value=None)
    )
    monkeypatch.setattr(transport_dispatch, "_hydrate_conv_flags", lambda *a, **k: None)
    thread_map: dict = {}
    if thread_agent is not None:
        thread_map[canonical_key(_MSG_TS)] = thread_agent
    monkeypatch.setattr(transport_dispatch, "_thread_agents", thread_map)
    provider = ScriptedProvider(
        [
            make_event(EVENT_TEXT_CHUNK, text="hi"),
            make_event(EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
        ]
    )
    sessions = _KwargsSessions(provider)
    asyncio.run(
        transport_dispatch.handle_message_transport(
            slack=RecordingSlackClient(),
            sessions=sessions,
            channel="C1",
            text="hello",
            thread_ts=None,
            msg_ts=_MSG_TS,
            user_id="U_OWNER",
            context_builder=context_builder,
            conversation_log=None,
            agent_override=agent_override,
        )
    )
    assert len(sessions.calls) == 1
    return sessions.calls[0]


class TestTransportHonorsChannelCrew:
    def test_crew_bound_channel_runs_the_record(self, monkeypatch, crew_cfg):
        _cfg, tree = crew_cfg
        kw = _run_transport(monkeypatch, agent_override="web-frontend")
        assert kw["agent"] == "kirocrew"
        assert kw["crew_agent"] == "web-frontend"
        assert kw["cwd"] == str(tree)

    def test_plain_mode_channel_is_unchanged(self, monkeypatch, crew_cfg):
        kw = _run_transport(monkeypatch, agent_override="ops-agent")
        assert kw["agent"] == "ops-agent"
        assert "crew_agent" not in kw
        assert "cwd" not in kw

    def test_thread_override_is_not_collapsed(self, monkeypatch, crew_cfg):
        # ``!agent`` chose the agent, not the channel binding: unchanged.
        kw = _run_transport(
            monkeypatch, agent_override="web-frontend", thread_agent="kirocrew-research"
        )
        assert kw["agent"] == "kirocrew-research"
        assert "cwd" not in kw

    def test_binding_restored_from_the_transcript_still_runs_the_record(
        self, monkeypatch, crew_cfg
    ):
        # After a restart ``_hydrate_thread_overrides`` restores the transcript
        # header's agent -- the record's name -- into ``_thread_agents``. That is
        # the channel binding coming back, not a ``!agent`` override.
        _cfg, tree = crew_cfg
        kw = _run_transport(monkeypatch, agent_override="web-frontend", thread_agent="web-frontend")
        assert kw["agent"] == "kirocrew"
        assert kw["crew_agent"] == "web-frontend"
        assert kw["cwd"] == str(tree)

    def test_dashboard_linked_session_runs_the_record_with_no_cwd(self, monkeypatch, crew_cfg):
        # A thread a dashboard session owns runs under that session's key and is
        # passed no cwd: that chat's folder is the dashboard's to set. A cold
        # start there runs the record's template as its member, as the dashboard
        # starts that chat, never a mode named after the record.
        monkeypatch.setattr(transport_dispatch, "is_slack_born", lambda key: False)
        kw = _run_transport(monkeypatch, agent_override="web-frontend")
        assert kw["agent"] == "kirocrew"
        assert kw["crew_agent"] == "web-frontend"
        assert "cwd" not in kw

    def test_dashboard_linked_chat_that_picked_another_agent_keeps_it(self, monkeypatch, crew_cfg):
        # A chat that picked a template named like a Crew Bot runs that template.
        asked: list = []
        monkeypatch.setattr(transport_dispatch, "is_slack_born", lambda key: False)
        monkeypatch.setattr(
            transport_dispatch, "chat_runs_bot", lambda key, bot, log: bool(asked.append(bot))
        )
        kw = _run_transport(monkeypatch, agent_override="web-frontend")
        assert asked == ["web-frontend"]
        assert kw["agent"] == "web-frontend"
        assert "crew_agent" not in kw
        assert "cwd" not in kw


class TestChatRunsBot:
    """Whether a dashboard chat runs a Crew Bot, read as the chat's binder reads its pick."""

    @pytest.mark.parametrize(
        ("record", "header", "runs"),
        [
            (None, {"agent": "web-frontend", "agent_kind": "member"}, True),
            (None, {"agent": "web-frontend"}, True),
            (None, {"agent": "web-frontend", "agent_kind": "template"}, False),
            (SimpleNamespace(selection_kind="member", selection_name="web-frontend"), {}, True),
            (SimpleNamespace(selection_kind="member", selection_name="other-bot"), {}, False),
            (SimpleNamespace(selection_kind="template", selection_name="web-frontend"), {}, False),
        ],
    )
    def test_the_recorded_pick_decides(self, monkeypatch, record, header, runs):
        from kiro_crew import execution_context

        if record is not None:
            record.member_id = None
        monkeypatch.setattr(execution_context, "read_session_execution", lambda key: record)
        log = MagicMock()
        log.get_metadata.return_value = header
        assert channel_crew.chat_runs_bot("dashboard:c1", "web-frontend", log) is runs

    def test_a_member_pick_is_read_by_its_id(self, monkeypatch, crew_cfg):
        # The record's label may be stale; its durable id names the Bot today.
        from kiro_crew import execution_context

        cfg, _tree = crew_cfg
        cfg.agents["web-frontend"].member_id = "m-web"
        record = SimpleNamespace(selection_kind="member", selection_name="old", member_id="m-web")
        monkeypatch.setattr(execution_context, "read_session_execution", lambda key: record)
        assert channel_crew.chat_runs_bot("dashboard:c1", "web-frontend", None) is True

    def test_an_unreadable_pick_is_not_read_as_a_bot(self, monkeypatch):
        from kiro_crew import execution_context

        def _raise(key):
            raise ValueError("malformed")

        monkeypatch.setattr(execution_context, "read_session_execution", _raise)
        assert channel_crew.chat_runs_bot("dashboard:c1", "web-frontend", None) is False


class TestTransportContextTemplate:
    """``build_message`` receives the template the turn runs, not the record's name.

    A dashboard-linked session that carries a private crewmate builds that
    member's essentials from ``agent``; a record name there names no template
    file and aborts every turn with ``Essential template '<record>': not found``.
    """

    def _agent_seen(self, monkeypatch, **kw):
        ctx = _CapturingCtxBuilder()
        _run_transport(monkeypatch, context_builder=ctx, **kw)
        return ctx.captured["agent"]

    def test_dashboard_linked_session_gets_the_record_template(self, monkeypatch, crew_cfg):
        monkeypatch.setattr(transport_dispatch, "is_slack_born", lambda key: False)
        assert self._agent_seen(monkeypatch, agent_override="web-frontend") == "kirocrew"

    def test_crew_bound_channel_gets_the_record_template(self, monkeypatch, crew_cfg):
        assert self._agent_seen(monkeypatch, agent_override="web-frontend") == "kirocrew"

    def test_plain_mode_channel_is_unchanged(self, monkeypatch, crew_cfg):
        assert self._agent_seen(monkeypatch, agent_override="ops-agent") == "ops-agent"

    def test_thread_override_is_unchanged(self, monkeypatch, crew_cfg):
        seen = self._agent_seen(
            monkeypatch, agent_override="web-frontend", thread_agent="kirocrew-research"
        )
        assert seen == "kirocrew-research"


async def _empty_stream(*a, **kw):
    return
    yield  # makes this an async generator


async def _one_permission_request(*a, **kw):
    yield LLMEvent(
        kind=EVENT_PERMISSION_REQUEST, title="Say hi", tool_kind="execute", request_id="r1"
    )


def _native_mocks():
    slack = AsyncMock()
    slack.update_message = AsyncMock(return_value="1234.5678")
    slack.fetch_message = AsyncMock(return_value=None)
    client = AsyncMock()
    client.stream = _empty_stream
    client.context_usage_pct = MagicMock(return_value=0.0)
    client.context_window_tokens = MagicMock(return_value=0)
    sessions = AsyncMock()
    sessions.get_or_create = AsyncMock(return_value=(client, True, False))
    for name in (
        "set_slack_link",
        "get_pid",
        "release",
        "is_cancelled",
        "check_context_usage",
        "record_success",
        "begin_turn",
    ):
        setattr(sessions, name, MagicMock(return_value=None))
    sessions.is_cancelled = MagicMock(return_value=False)
    sessions.check_context_usage = MagicMock(return_value=0.0)
    sessions.get_session_for_thread = MagicMock(return_value=None)
    sessions._sessions = {}
    ctx = MagicMock()
    ctx.build_message = MagicMock(return_value=("hello", MagicMock()))
    ctx.conversation_log = None
    return slack, sessions, ctx


@pytest.fixture()
def _native_agent_cache():
    from kiro_crew.slack import handler

    old_cached = handler._cached_default_agent
    old_thread = dict(handler._thread_agents)
    handler._cached_default_agent = "kirocrew"
    handler._thread_agents.clear()
    yield
    handler._cached_default_agent = old_cached
    handler._thread_agents.clear()
    handler._thread_agents.update(old_thread)


@pytest.mark.usefixtures("_native_agent_cache")
class TestNativeTurnHonorsChannelCrew:
    async def _run(self, channel_agent, thread_agent=None, stream=_empty_stream, backend=None):
        from kiro_crew.slack import handler
        from kiro_crew.slack.handler import handle_message

        if thread_agent is not None:
            handler._thread_agents[canonical_key(_MSG_TS)] = thread_agent
        slack, sessions, ctx = _native_mocks()
        client = sessions.get_or_create.return_value[0]
        client.stream = stream
        if backend is not None:
            client.capabilities = capabilities_for(backend)
        with patch("kiro_crew.slack.handler.publish_turn_identity"):
            await handle_message(
                slack=slack,
                sessions=sessions,
                channel="C123",
                text="hi",
                thread_ts=None,
                # A real Slack timestamp, so the session key is Slack-born.
                msg_ts=_MSG_TS,
                user_id="U1",
                context_builder=ctx,
                channel_agent=channel_agent,
            )
        sessions.get_or_create.assert_called_once()
        return sessions.get_or_create.call_args.kwargs, ctx

    @pytest.mark.asyncio
    async def test_crew_bound_channel_runs_the_record(self, crew_cfg):
        _cfg, tree = crew_cfg
        kw, ctx = await self._run("web-frontend")
        assert kw["agent"] == "kirocrew"
        assert kw["crew_agent"] == "web-frontend"
        assert kw["cwd"] == str(tree)
        # The context builder takes the record's template, not its name.
        assert ctx.build_message.call_args.kwargs.get("agent") == "kirocrew"

    @pytest.mark.asyncio
    async def test_crew_bound_channel_gates_on_the_spec_of_the_agent_the_record_runs(
        self, crew_cfg, monkeypatch
    ):
        """A record's name has no agent spec: the turn reads its template's.

        Once when the turn starts, for the spec's agentSpawn and userPromptSubmit
        hooks, and once in the permission step, for its PreToolUse gate.
        """
        from kiro_crew.agent_sdk.spec_hooks import TurnSpecHooks
        from kiro_crew.slack import handler

        asked: list[str] = []

        async def spec_turn(_client, agent_name):
            asked.append(agent_name)
            return TurnSpecHooks([], None, False, False)

        monkeypatch.setattr(handler, "spec_turn", spec_turn)
        await self._run("web-frontend", stream=_one_permission_request, backend=ACP_BACKEND_KAS)
        assert asked == ["kirocrew", "kirocrew"]

    @pytest.mark.asyncio
    async def test_dashboard_linked_session_gives_the_builder_the_template(self, crew_cfg):
        # A linked session is not Slack-born, so it is passed no cwd; it starts on
        # the record's template as its member, and its context is built for that
        # template.
        with patch("kiro_crew.slack.handler.is_slack_born", lambda key: False):
            kw, ctx = await self._run("web-frontend")
        assert kw["agent"] == "kirocrew"
        assert kw["crew_agent"] == "web-frontend"
        assert "cwd" not in kw
        assert ctx.build_message.call_args.kwargs.get("agent") == "kirocrew"

    @pytest.mark.asyncio
    async def test_dashboard_linked_chat_that_picked_another_agent_keeps_it(self, crew_cfg):
        asked: list = []
        with (
            patch("kiro_crew.slack.handler.is_slack_born", lambda key: False),
            patch(
                "kiro_crew.slack.handler.chat_runs_bot",
                lambda key, bot, log: bool(asked.append(bot)),
            ),
        ):
            kw, _ctx = await self._run("web-frontend")
        assert asked == ["web-frontend"]
        assert kw["agent"] == "web-frontend"
        assert "crew_agent" not in kw
        assert "cwd" not in kw

    @pytest.mark.asyncio
    async def test_binding_restored_from_the_transcript_still_runs_the_record(self, crew_cfg):
        _cfg, tree = crew_cfg
        kw, _ctx = await self._run("web-frontend", thread_agent="web-frontend")
        assert kw["agent"] == "kirocrew"
        assert kw["cwd"] == str(tree)

    @pytest.mark.asyncio
    async def test_thread_override_is_not_collapsed(self, crew_cfg):
        kw, _ctx = await self._run("web-frontend", thread_agent="kirocrew-research")
        assert kw["agent"] == "kirocrew-research"
        assert "cwd" not in kw

    @pytest.mark.asyncio
    async def test_thread_bot_runs_the_record_with_or_without_a_channel_pin(self, crew_cfg):
        # ``!bot web-frontend`` stores the record's name as the thread's agent.
        _cfg, tree = crew_cfg
        for channel_agent in (None, "siads-etl-test"):
            kw, ctx = await self._run(channel_agent, thread_agent="web-frontend")
            assert kw["agent"] == "kirocrew"
            assert kw["crew_agent"] == "web-frontend"
            assert kw["cwd"] == str(tree)
            assert ctx.build_message.call_args.kwargs.get("agent") == "kirocrew"

    @pytest.mark.asyncio
    async def test_plain_mode_channel_is_unchanged(self, crew_cfg):
        kw, _ctx = await self._run("siads-etl-test")
        assert kw["agent"] == "siads-etl-test"
        assert "cwd" not in kw
