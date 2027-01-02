"""A channel path answers a KAS plan approval under an approval mode, as an ordinary request.

A KAS workflow plan handoff (``_meta.kiro.toolId: "update_workflow"``) is one of
``person_ask``'s sources. On a channel path every approval-mode rung (a YOLO, the
CLI's ``--approval yolo`` flag or an ``auto`` mode, a Trust whoever set it) answers
it exactly as it answers an ordinary request (``person_ask.held_past_trust``), as on
the dashboard chat path; a hook rule, a spawn rule, a source's auto-approve or a
default approval leaves it to the person, and a path with no approver refuses it.
A chat model's own question is a
``_kiro/userInput`` request answered on the elicitation path, not a hold here.

Each holding test drives a rung that approves an ordinary request and asserts the
KAS one is NOT approved; the paired ordinary request proves the rung itself is
live, so the assertion fails as soon as the hold is removed.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_PERMISSION_REQUEST, AcpEvent
from kiro_crew.messaging import (
    APPROVAL_AUTO,
    APPROVAL_INTERACTIVE,
    APPROVAL_TRUST,
    APPROVAL_TRUST_READS,
    TransportCapabilities,
    TurnDriver,
)
from kiro_crew.messaging.renderer import Renderer
from kiro_crew.safety_override import safety_override


def _plan(request_id: str = "rq1", **extra) -> AcpEvent:
    """A KAS workflow plan handoff (``update_workflow``)."""
    return AcpEvent(
        kind=EVENT_PERMISSION_REQUEST,
        request_id=request_id,
        title="Approve the workflow plan",
        tool_kind="read",
        options=[{"optionId": "ok", "kind": "allow_once", "name": "Approve"}],
        harness_tool_id="update_workflow",
        kas_builtin_ids=True,
        **extra,
    )


def _ordinary(request_id: str = "rq1", *, title: str = "fs_read", **extra) -> AcpEvent:
    return AcpEvent(
        kind=EVENT_PERMISSION_REQUEST,
        request_id=request_id,
        title=title,
        tool_kind="read",
        options=[{"optionId": "allow", "kind": "allow_once", "name": "Allow"}],
        **extra,
    )


_PERSON_ONLY = [pytest.param(_plan, id="plan")]


# ── messaging.driver.TurnDriver (every ChannelTurn channel, Slack/Telegram transport) ──


class _Renderer(Renderer):
    def __init__(self) -> None:
        super().__init__(TransportCapabilities())
        self.prompts: list[str] = []

    async def on_prompt_choice(
        self, options, request_id, tool_title="", tool_purpose="", tool_input=""
    ):
        self.prompts.append(str(request_id))

    async def on_text_chunk(self, text):
        pass

    async def on_thinking(self, text):
        pass

    async def on_tool_call(self, tool_call_id, title, tool_kind="", tool_purpose=""):
        pass

    async def on_compaction(self, pct):
        pass

    async def on_done(self, stop_reason=""):
        pass

    async def on_steer_consumed(self, summary=""):
        pass


class _Provider:
    def __init__(self, event: AcpEvent) -> None:
        self._events = [event, AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")]
        self.approved: list = []
        self.rejected: list = []

    async def stream(self, message):
        for ev in self._events:
            yield ev

    async def approve_tool(self, request_id, *, always=False):
        self.approved.append(request_id)

    async def reject_tool(self, request_id):
        self.rejected.append(request_id)


def _drive(event: AcpEvent, **kw) -> tuple[_Provider, _Renderer]:
    provider, renderer = _Provider(event), _Renderer()
    asyncio.run(TurnDriver(provider, renderer, **kw).run("hello"))
    return provider, renderer


#: The driver rungs a Trust or YOLO grant makes: they answer a plan handoff too.
_DRIVER_GRANT_RUNGS = [
    pytest.param({"approval_mode": APPROVAL_AUTO}, id="mode-auto"),
    pytest.param({"approval_mode": APPROVAL_TRUST}, id="mode-trust"),
    pytest.param(
        {"approval_mode": APPROVAL_INTERACTIVE, "auto_approve_session": lambda: True},
        id="session-trust-or-yolo",
    ),
]

#: The driver rungs that approve an ordinary request by a rule: they leave a plan
#: handoff to the person.
_DRIVER_HOLDING_RUNGS = [
    pytest.param({"approval_mode": APPROVAL_TRUST_READS}, id="mode-trust-reads"),
    pytest.param(
        {"approval_mode": APPROVAL_INTERACTIVE, "auto_approve_tool": lambda event: True},
        id="spawn-hook",
    ),
    pytest.param(
        {"approval_mode": APPROVAL_INTERACTIVE, "tool_gate": lambda event: "auto_approve"},
        id="hook-auto-approve",
    ),
]

_DRIVER_RUNGS = _DRIVER_GRANT_RUNGS + _DRIVER_HOLDING_RUNGS


class TestTurnDriverHoldsForAPerson:
    @pytest.mark.parametrize("rung", _DRIVER_RUNGS)
    def test_the_rung_approves_an_ordinary_request(self, rung):
        provider, _ = _drive(_ordinary(), **rung)
        assert provider.approved == ["rq1"]

    @pytest.mark.parametrize("with_buttons", [False, True])
    @pytest.mark.parametrize("make", _PERSON_ONLY)
    @pytest.mark.parametrize("rung", _DRIVER_GRANT_RUNGS)
    def test_trust_or_yolo_answers_it_unasked(self, rung, make, with_buttons):
        """A channel's ``auto`` or ``trust`` mode, or its session Trust or YOLO, approves
        a plan handoff like any other request, with or without buttons to draw."""
        asked: list = []

        async def decider(event):  # pragma: no cover - must not be reached
            asked.append(event.request_id)
            return False

        # Given: a channel turn under a Trust or YOLO rung
        kw = {"decider": decider} if with_buttons else {}
        # When: KAS asks to approve a workflow plan
        provider, renderer = _drive(make(), **kw, **rung)
        # Then: it goes ahead, and nobody is asked
        assert provider.approved == ["rq1"]
        assert renderer.prompts == [] and asked == []

    @pytest.mark.parametrize("make", _PERSON_ONLY)
    @pytest.mark.parametrize("rung", _DRIVER_HOLDING_RUNGS)
    def test_no_rule_answers_it_and_without_buttons_it_is_refused(self, rung, make):
        provider, renderer = _drive(make(), **rung)
        assert provider.approved == []
        assert provider.rejected == ["rq1"]
        assert renderer.prompts == []

    @pytest.mark.parametrize("make", _PERSON_ONLY)
    @pytest.mark.parametrize("rung", _DRIVER_HOLDING_RUNGS)
    def test_the_person_decides_through_the_buttons_past_every_rule(self, rung, make):
        asked: list = []

        async def decider(event):
            asked.append(event.request_id)
            return True

        provider, renderer = _drive(make(), decider=decider, **rung)
        assert asked == ["rq1"]
        # The buttons were drawn even outside interactive mode, then the
        # person's click (the decider) answered.
        assert renderer.prompts == ["rq1"]
        assert provider.approved == ["rq1"]

    @pytest.mark.parametrize("make", _PERSON_ONLY)
    def test_a_person_saying_no_rejects_it(self, make):
        async def decider(event):
            return False

        provider, _ = _drive(make(), approval_mode=APPROVAL_TRUST_READS, decider=decider)
        assert provider.approved == []
        assert provider.rejected == ["rq1"]

    @pytest.mark.parametrize("make", _PERSON_ONLY)
    def test_a_hook_deny_still_wins(self, make):
        async def decider(event):  # pragma: no cover - must not be reached
            raise AssertionError("a denied request must not reach the person")

        provider, _ = _drive(
            make(), approval_mode=APPROVAL_INTERACTIVE, decider=decider, tool_gate=lambda e: "deny"
        )
        assert provider.approved == []
        assert provider.rejected == ["rq1"]

    @pytest.mark.parametrize("takes_grants", [True, False], ids=["owner", "another-sender"])
    def test_yolo_lifts_a_held_bot_limit_only_where_the_turn_takes_the_owners_grants(
        self, monkeypatch, takes_grants
    ):
        """A sender who is not the channel's owner gets no ``auto_approve_session``, so the
        owner's live YOLO leaves a Bot's held limit to a person on their turn, under a
        channel's ``auto`` mode too."""
        from kiro_crew import mate_held_rules

        monkeypatch.setattr(mate_held_rules, "held_for", lambda *a, **k: ["deny shell"])
        grants = {"auto_approve_session": lambda: True} if takes_grants else {}
        provider, _ = _drive(
            _ordinary(), approval_mode=APPROVAL_AUTO, soft_confirm_yolo=lambda: True, **grants
        )
        assert (provider.approved, provider.rejected) == (
            (["rq1"], []) if takes_grants else ([], ["rq1"])
        )


# ── slack.gateway: background approvals (cron, subagent, autonudge, task) ──


def _gateway(*, approval_mode=None, auto_sources=(), slot=None):
    from kiro_crew.slack.gateway import GatewayOrchestrator

    gateway = GatewayOrchestrator.__new__(GatewayOrchestrator)
    gateway.sessions = MagicMock()
    gateway.slack = None
    gateway._owner_id = ""
    gateway.dashboard_state = MagicMock()
    gateway.dashboard_state._yolo = False
    gateway.dashboard_state._slots = {"chat-1": slot} if slot is not None else {}
    gateway.dashboard_state.dashboard_user_ws_count = MagicMock(return_value=1)
    # The human prompt: the person says no, so an approve can only come from a rung.
    gateway.dashboard_state.request_approval = AsyncMock(return_value=False)
    gateway.dashboard_state.resolve_approval = MagicMock()
    gateway._cfg = MagicMock()
    gateway._cfg.hooks.get = MagicMock(return_value=list(auto_sources))
    gateway._approval_mode = approval_mode
    return gateway


def _gateway_rungs(monkeypatch):
    """Each rung of ``_interactive_approval`` that auto-approves, as a gateway."""
    import kiro_crew.slack.gateway as gw

    # The owner's own Trust, set from their dashboard.
    trusted_slot = SimpleNamespace(_trust=True, _trust_owner_set=True)
    monkeypatch.setattr(gw, "_slot_is_trusted", lambda slot, **_k: slot is trusted_slot)
    monkeypatch.setattr(gw, "_auto_approve_reason", lambda slot, _ro: "session_trust")
    return {
        "auto-approve-source": (lambda: _gateway(auto_sources=["cron"]), ""),
        "approval-yolo": (lambda: _gateway(approval_mode="yolo"), ""),
        "slot-trust": (lambda: _gateway(slot=trusted_slot), "dashboard:chat-1"),
    }


@pytest.fixture()
def _no_override(monkeypatch):
    import kiro_crew.slack.gateway as gw

    monkeypatch.setattr(gw, "safety_override", lambda: SimpleNamespace(is_active=lambda: False))
    monkeypatch.setattr(gw, "dashboard_slot_key", lambda key: key.removeprefix("dashboard:"))
    monkeypatch.setattr(gw, "sel", lambda: MagicMock())


@pytest.mark.usefixtures("_no_override")
class TestGatewayBackgroundApprovalHolds:
    @pytest.mark.parametrize("rung", ["auto-approve-source", "approval-yolo", "slot-trust"])
    @pytest.mark.asyncio
    async def test_the_rung_approves_an_ordinary_request(self, monkeypatch, rung):
        make, parent = _gateway_rungs(monkeypatch)[rung]
        gateway = make()
        approve = gateway._interactive_approval("cron")
        assert await approve(_ordinary(), parent) is True
        gateway.dashboard_state.request_approval.assert_not_awaited()

    @pytest.mark.parametrize("make_event", _PERSON_ONLY)
    @pytest.mark.parametrize("rung", ["auto-approve-source"])
    @pytest.mark.asyncio
    async def test_the_kas_request_goes_to_the_person(self, monkeypatch, rung, make_event):
        """A source's auto-approve rule leaves a plan handoff to the person."""
        make, parent = _gateway_rungs(monkeypatch)[rung]
        gateway = make()
        approve = gateway._interactive_approval("cron")
        assert await approve(make_event(), parent) is False
        gateway.dashboard_state.request_approval.assert_awaited_once()
        # Not marked person-only: a Trust or YOLO switch while it waits answers it.
        assert "person_only" not in gateway.dashboard_state.request_approval.await_args.kwargs

    @pytest.mark.parametrize("make_event", _PERSON_ONLY)
    @pytest.mark.parametrize("mode", ["cli-approval-yolo", "app-turn-auto"])
    @pytest.mark.asyncio
    async def test_an_approval_mode_answers_it_as_an_ordinary_request(self, mode, make_event):
        # Given: a gateway started with ``--approval yolo``, or an app turn under
        # config's ``auto`` mode, read by the gateway's own resolver
        if mode == "cli-approval-yolo":
            gateway = _gateway(approval_mode="yolo")
            approve = gateway._interactive_approval("cron")
        else:
            gateway = _gateway()
            gateway._cfg.agent.approval_mode = "auto"
            approve = gateway._interactive_approval("app", follows_approval_mode=True)
        assert await approve(_ordinary(), "") is True
        # When: KAS asks to approve a workflow plan
        # Then: it goes ahead, and nobody is asked
        assert await approve(make_event(), "") is True
        gateway.dashboard_state.request_approval.assert_not_awaited()

    @pytest.mark.parametrize("make_event", _PERSON_ONLY)
    @pytest.mark.asyncio
    async def test_the_parent_chats_trust_answers_it(self, monkeypatch, make_event):
        # Given: a background request whose parent chat is in Trust
        make, parent = _gateway_rungs(monkeypatch)["slot-trust"]
        gateway = make()
        approve = gateway._interactive_approval("cron")
        # When: KAS asks to approve a workflow plan
        # Then: it goes ahead, and nobody is asked
        assert await approve(make_event(), parent) is True
        gateway.dashboard_state.request_approval.assert_not_awaited()

    @pytest.mark.parametrize("make_event", _PERSON_ONLY)
    @pytest.mark.asyncio
    async def test_a_trust_the_owner_did_not_set_answers_it_too(self, monkeypatch, make_event):
        import kiro_crew.slack.gateway as gw

        monkeypatch.setattr(gw, "_auto_approve_reason", lambda slot, _ro: "session_trust")
        # Given: a parent chat on Trust that an app, a cron, a teammate or a restart set
        gateway = _gateway(slot=SimpleNamespace(_trust=True, _trust_owner_set=False))
        approve = gateway._interactive_approval("cron")
        assert await approve(_ordinary(), "dashboard:chat-1") is True
        # When: KAS asks to approve a workflow plan
        # Then: it goes ahead, and nobody is asked
        assert await approve(make_event(), "dashboard:chat-1") is True
        gateway.dashboard_state.request_approval.assert_not_awaited()

    @pytest.mark.parametrize("make_event", _PERSON_ONLY)
    @pytest.mark.asyncio
    async def test_a_live_yolo_answers_it(self, monkeypatch, make_event):
        import kiro_crew.slack.gateway as gw

        # Given: a live YOLO
        monkeypatch.setattr(gw, "safety_override", lambda: SimpleNamespace(is_active=lambda: True))
        gateway = _gateway()
        approve = gateway._interactive_approval("cron")
        assert await approve(_ordinary(), "") is True
        # When: KAS asks to approve a workflow plan
        # Then: it goes ahead, and nobody is asked
        assert await approve(make_event(), "") is True
        gateway.dashboard_state.request_approval.assert_not_awaited()

    @pytest.mark.parametrize("make_event", _PERSON_ONLY)
    @pytest.mark.asyncio
    async def test_with_no_surface_it_is_refused_not_approved(self, make_event):
        gateway = _gateway()
        gateway.dashboard_state = None
        approve = gateway._interactive_approval("cron")
        # An ordinary request with no UI at all is approved (today's contract).
        assert await approve(_ordinary(), "") is True
        assert await approve(make_event(), "") is False


@pytest.fixture()
def _cli_launch():
    """``gateway --approval yolo``'s grant, turned on as the dashboard does at start."""
    from unittest.mock import patch

    from kiro_crew.dashboard.server import _apply_startup_yolo
    from kiro_crew.safety_override import reset_singleton

    reset_singleton()
    cfg = SimpleNamespace(
        agent=SimpleNamespace(dangerously_skip_permissions=False, yolo_duration="6h")
    )
    with patch("kiro_crew.safety_override.sel"):
        _apply_startup_yolo(MagicMock(), cfg, "yolo")
    assert safety_override().is_active() is True
    assert safety_override().is_cli_launch is True
    yield
    reset_singleton()


def _teams_mode(flag: str | None) -> str:
    """The mode a Teams driver gets from the CLI flag *flag*, over an interactive config."""
    from kiro_crew.teams.gateway import _resolve_approval_mode

    orch = SimpleNamespace(
        _approval_mode=flag,
        _cfg=SimpleNamespace(agent=SimpleNamespace(approval_mode="interactive")),
    )
    return _resolve_approval_mode(orch)


@pytest.mark.usefixtures("_cli_launch")
class TestTheCliLaunchAnswersItAsAnOrdinaryRequest:
    """``gateway --approval yolo`` answers a plan approval wherever it answers any call."""

    @pytest.mark.parametrize("make_event", _PERSON_ONLY)
    @pytest.mark.asyncio
    async def test_on_the_gateway_background_approver(self, monkeypatch, make_event):
        import kiro_crew.slack.gateway as gw

        monkeypatch.setattr(gw, "dashboard_slot_key", lambda key: key.removeprefix("dashboard:"))
        monkeypatch.setattr(gw, "sel", lambda: MagicMock())
        # Given: a gateway started with the flag
        gateway = _gateway(approval_mode="yolo")
        approve = gateway._interactive_approval("cron")
        assert await approve(_ordinary(), "") is True
        # When: KAS asks to approve a workflow plan
        # Then: it goes ahead, and nobody is asked
        assert await approve(make_event(), "") is True
        gateway.dashboard_state.request_approval.assert_not_awaited()

    @pytest.mark.parametrize("make_event", _PERSON_ONLY)
    @pytest.mark.parametrize(
        "rung",
        [
            pytest.param(lambda: {"approval_mode": _teams_mode("yolo")}, id="mode-from-the-flag"),
            pytest.param(
                lambda: {
                    "approval_mode": _teams_mode(None),
                    # Teams' own predicate (``teams/transport_dispatch.py``).
                    "auto_approve_session": lambda: safety_override().is_active(),
                },
                id="session-rung",
            ),
        ],
    )
    def test_on_a_teams_driver(self, rung, make_event):
        asked: list = []

        async def decider(event):
            asked.append(event.request_id)
            return False

        # Given: a Teams turn on a gateway started with the flag
        provider, _ = _drive(_ordinary(), decider=decider, **rung())
        assert provider.approved == ["rq1"] and asked == []
        # When: KAS asks to approve a workflow plan
        provider, renderer = _drive(make_event(), decider=decider, **rung())
        # Then: it goes ahead, and nobody is asked
        assert provider.approved == ["rq1"]
        assert asked == [] and renderer.prompts == []


class TestHeartbeatNeverApprovesIt:
    @pytest.mark.parametrize("make_event", _PERSON_ONLY)
    @pytest.mark.asyncio
    async def test_a_safe_tool_title_does_not_carry_it(self, monkeypatch, make_event):
        import kiro_crew.slack.gateway as gw

        monkeypatch.setattr(gw, "sel", lambda: MagicMock())
        gateway = gw.GatewayOrchestrator.__new__(gw.GatewayOrchestrator)
        # The allowlist keys on the trusted ``server/tool`` identity, so stamp a
        # heartbeat-safe one on both requests: only the hold tells them apart.
        safe = {
            "title": "learn_list",
            "mcp_identity_trusted": True,
            "tool_name": "learn_list",
            "mcp_server_name": "kirocrew-core",
        }
        assert await gateway._heartbeat_approval(_ordinary(**safe)) is True
        event = make_event()
        for name, value in safe.items():
            setattr(event, name, value)
        assert await gateway._heartbeat_approval(event) is False


# ── channel.py: persistent agent channels (YOLO / channel trust) ──


def _agent():
    return SimpleNamespace(
        id="a1",
        role="dev",
        agent_name="dev",
        session_key="channel:test",
        _approval_future=None,
        _trusted_commands=set(),
        _trusted_bases=set(),
        _pending_approval_command="",
    )


def _channel(agent, *, trusted: bool):
    ch = SimpleNamespace(id="c1", trusted=trusted, members={})
    ch._broadcast = MagicMock()

    async def _post(*args, **kw):
        # The person's card: answer "rejected" so only a rung could approve.
        if kw.get("msg_type") == "approval" and agent._approval_future is not None:
            if not agent._approval_future.done():
                agent._approval_future.set_result("rejected")

    ch.post = AsyncMock(side_effect=_post)
    return ch


def _client(event):
    client = SimpleNamespace()

    async def _stream(message):
        yield event
        yield SimpleNamespace(kind=EVENT_COMPLETE)

    client.stream = _stream
    client.approve_tool = AsyncMock()
    client.reject_tool = AsyncMock()
    return client


def _approval_posts(ch):
    return [a for a, kw in ch.post.call_args_list if kw.get("msg_type") == "approval"]


class TestAgentChannelHolds:
    @pytest.fixture(autouse=True)
    def _floor(self, _floor_monkeypatch):
        _floor_monkeypatch.setattr(
            "kiro_crew.permission_floor.refusal_for", lambda event, **kw: None
        )
        _floor_monkeypatch.setattr("kiro_crew.sel.sel", lambda: MagicMock())

    @pytest.mark.parametrize("via", ["channel-trust", "yolo"])
    @pytest.mark.asyncio
    async def test_the_rung_approves_an_ordinary_request(self, via):
        from kiro_crew.channel import _stream_task

        agent = _agent()
        ch = _channel(agent, trusted=via == "channel-trust")
        client = _client(_ordinary())
        await _stream_task(agent, ch, client, "hi", is_yolo=(lambda: via == "yolo"))
        client.approve_tool.assert_awaited_once_with("rq1")
        assert not _approval_posts(ch)

    @pytest.mark.parametrize("make_event", _PERSON_ONLY)
    @pytest.mark.asyncio
    async def test_a_live_yolo_answers_it(self, make_event):
        from kiro_crew.channel import _stream_task

        # Given: an agent channel under a live YOLO
        agent = _agent()
        ch = _channel(agent, trusted=False)
        client = _client(make_event())
        # When: KAS asks to approve a workflow plan
        await _stream_task(agent, ch, client, "hi", is_yolo=(lambda: True))
        # Then: it goes ahead with no card
        client.approve_tool.assert_awaited_once_with("rq1")
        assert not _approval_posts(ch)

    @pytest.mark.parametrize("make_event", _PERSON_ONLY)
    @pytest.mark.asyncio
    async def test_channel_trust_answers_it(self, make_event):
        """A channel's Trust answers it whoever pressed Trust, a teammate included."""
        from kiro_crew.channel import _stream_task

        # Given: an agent channel on Trust
        agent = _agent()
        ch = _channel(agent, trusted=True)
        client = _client(make_event())
        # When: KAS asks to approve a workflow plan
        await _stream_task(agent, ch, client, "hi", is_yolo=(lambda: False))
        # Then: it goes ahead with no card
        client.approve_tool.assert_awaited_once_with("rq1")
        assert not _approval_posts(ch)

    @pytest.mark.parametrize("make_event", _PERSON_ONLY)
    @pytest.mark.asyncio
    async def test_without_trust_or_yolo_it_goes_to_the_card(self, make_event):
        from kiro_crew.channel import _stream_task

        agent = _agent()
        ch = _channel(agent, trusted=False)
        client = _client(make_event())
        await _stream_task(agent, ch, client, "hi", is_yolo=(lambda: False))
        client.approve_tool.assert_not_awaited()
        assert _approval_posts(ch)


# ── messaging.workflow_markers: the marker rows a linked thread is sent ──

_TOKEN = "0123456789abcdef0123456789abcdef"


class TestWorkflowMarkerLines:
    @pytest.mark.parametrize(
        ("row", "line"),
        [
            (
                f"Start workflow `investigate-docs` in `/home/u/repo` (launch {_TOKEN})",
                "Starting workflow investigate-docs",
            ),
            (f"Reconnect workflow runs (reconnect {_TOKEN})", "Reconnecting workflow runs"),
            (
                f"[Workflow `investigate-kiro-docs-crew` completed] Kiro Agent's reply follows "
                f"(observe {_TOKEN})",
                "Workflow investigate-kiro-docs-crew completed",
            ),
            (
                f"[Workflow `w` failed] Kiro Agent's reply follows (observe {_TOKEN})",
                "Workflow w failed",
            ),
            (
                f"[Workflow `w` aborted] Kiro Agent's reply follows (observe {_TOKEN})",
                "Workflow w stopped",
            ),
            (
                f"[Workflow `w` update] Kiro Agent's reply follows (observe {_TOKEN})",
                "Update from workflow w",
            ),
            (
                f"[Workflow `w` waiting] Kiro Agent's reply follows (observe {_TOKEN})",
                "Workflow w is waiting for you",
            ),
            (
                f"[Workflow `w` error] Kiro Agent's reply follows (observe {_TOKEN})",
                "A step in workflow w failed",
            ),
            (
                f"[Workflow `w` something] Kiro Agent's reply follows (observe {_TOKEN})",
                "Workflow w ended",
            ),
        ],
    )
    def test_a_marker_row_becomes_one_human_line_without_its_token(self, row, line):
        from kiro_crew.messaging.workflow_markers import mirror_line, mirror_text

        assert mirror_line(row) == line
        assert mirror_text(row) == line
        assert _TOKEN not in mirror_text(row)
        assert "/home/u/repo" not in mirror_text(row)

    @pytest.mark.parametrize(
        "text",
        [
            "Start workflow `x` in `/p` (launch notahextoken)",
            "Reconnect workflow runs",
            "please start workflow `x` in `/p`",
            f"Start workflow `x` in `/p` (launch {_TOKEN}) and more",
            "",
        ],
    )
    def test_anything_else_is_left_alone(self, text):
        from kiro_crew.messaging.workflow_markers import mirror_line, mirror_text

        assert mirror_line(text) is None
        assert mirror_text(text) == text

    def test_the_rows_the_router_writes_are_recognized(self):
        """Pinned to the router's own patterns, so a reworded row fails here.

        The router writes reconnect and observe rows; a launch row is read only
        from a transcript that holds one, which the cases above cover.
        """
        from kiro_crew.kas_workflows import router
        from kiro_crew.messaging.workflow_markers import mirror_line

        assert router._RECONNECT_RE.match(
            f"Reconnect workflow runs (reconnect {_TOKEN})"
        ) and mirror_line(f"Reconnect workflow runs (reconnect {_TOKEN})")
        row = f"[Workflow `n` completed] Kiro Agent's reply follows (observe {_TOKEN})"
        assert router._OBSERVE_RE.match(row) and mirror_line(row)


class TestLinkedThreadEchoesTheHumanLine:
    """The dashboard's echo of a user row into a linked thread (chat_runner)."""

    _ROW = f"[Workflow `investigate-kiro-docs-crew` completed] Kiro Agent's reply follows (observe {_TOKEN})"
    _LAUNCH = f"Start workflow `investigate-docs` in `/home/u/repo` (launch {_TOKEN})"

    @pytest.mark.parametrize(
        ("row", "line"),
        [
            (_ROW, "Workflow investigate-kiro-docs-crew completed"),
            (_LAUNCH, "Starting workflow investigate-docs"),
        ],
    )
    def test_the_slack_and_channel_echo_text_is_the_human_line(self, row, line):
        """Both echo sinks (Slack thread, non-Slack channel) go through this one helper."""
        from kiro_crew.dashboard.chat_runner import _prepare_mirror_msg

        out = _prepare_mirror_msg(row)
        assert out == line
        assert _TOKEN not in out and "/home/u/repo" not in out

    def test_an_ordinary_message_is_echoed_as_typed(self):
        from kiro_crew.dashboard.chat_runner import _prepare_mirror_msg

        assert _prepare_mirror_msg("start workflow `x` please") == "start workflow `x` please"

    def test_a_linked_channel_receives_the_human_line(self, monkeypatch):
        import kiro_crew.dashboard.chat_runner as cr

        transport = SimpleNamespace(send_message=AsyncMock())
        link = SimpleNamespace(channel_id="C1", thread_id="T1", channel_type="telegram")
        monkeypatch.setattr(cr, "mirror_is_paused", lambda state, key: False)
        monkeypatch.setattr(cr, "_resolve_mirror_target", lambda state, key: (link, transport))

        asyncio.run(cr._deliver_cross_surface_user_message(object(), "dashboard:chat-1", self._ROW))

        transport.send_message.assert_awaited_once()
        sent = transport.send_message.await_args.args[1]
        from kiro_crew.messaging.renderer import MIRROR_ECHO_LABEL

        assert sent == f"{MIRROR_ECHO_LABEL} Workflow investigate-kiro-docs-crew completed"
        assert _TOKEN not in sent
