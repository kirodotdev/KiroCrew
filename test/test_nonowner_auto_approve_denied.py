"""A sender who is not the channel owner never rides the owner's auto-approve grants.

Telegram, Teams and Webex admit an allow-list wider than the operator. Under
``approval_mode = "interactive"`` a non-owner gets no prompt and the tool is denied.
The process-wide /yolo grant, a trusted session and the ``spawn_run`` hook approve
ahead of that ladder, so each must skip a non-owner or arming one for the owner
approves every allow-listed peer's tool calls. Each case drives the real dispatcher, shared pipeline and
``TurnDriver`` with one scripted permission request.

Under ``approval_mode = "auto"`` with no grant armed, the owner's call and a
non-owner's call are both approved: the owner check removes only the grants, never
the configured mode (docs/system-specs/modules/messaging.md, "owner or not").

The last rows drive a shell call through the real PreToolUse gate instead. A
non-owner's mutating command is not approved, while a read-only one still runs
with no prompt: the gate's read-only tier approves ahead of the owner check.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from telegram_helpers import _drop_live_config_snapshot  # noqa: F401
from telegram_helpers import FakeProvider, _dispatcher, _dm
from test_channel_session_trust_parity import (
    _cfg,
    _Client,
    _Ctx,
    _Provider,
    _Renderer,
    _Sessions,
)

from kiro_crew import name_grant
from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_PERMISSION_REQUEST, AcpEvent
from kiro_crew.config import live
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.hooks import HookManager
from kiro_crew.safety_override import safety_override

OWNER = "owner@example.com"
PEER = "peer@example.com"


@pytest.fixture(autouse=True)
def _no_grant_left_behind() -> Any:
    yield
    if safety_override().is_active():
        safety_override().deactivate("test")
    live.reset_for_tests()


def _prime_channel_roster(channel: str, **owner: Any) -> None:
    """Publish a live config whose *channel* allow-list holds the owner and a peer."""
    base = KiroCrewConfig()
    section = dataclasses.replace(getattr(base, channel), allowed_emails=[OWNER, PEER], **owner)
    live.reset_for_tests()
    live.watch().prime(dataclasses.replace(base, **{channel: section}))


def _build_shared_channel(
    channel: str, provider: Any, sender: str, approval_mode: str = "interactive"
) -> tuple[Any, Any, Any, str]:
    """The dispatcher, one inbound from *sender*, its module and its renderer name."""
    cfg = _cfg(channel)
    section = getattr(cfg, channel)
    section.allowed_emails = [OWNER, PEER]
    if channel == "webex":
        section.owner_email = OWNER
        _prime_channel_roster("webex", owner_email=OWNER)
        from kiro_crew.webex import transport_dispatch as mod
        from kiro_crew.webex.client import WebexInbound

        d = mod.WebexDispatcher(
            sessions=_Sessions(provider),
            ctx_builder=_Ctx(),
            cfg=cfg,
            agent=None,
            conv_log=None,
            approval_mode=approval_mode,
        )
        inbound = WebexInbound(person_email=sender, room_id="ROOM", text="hi", room_type="direct")
        renderer_attr = "WebexRenderer"
    else:
        section.owner_id = OWNER
        _prime_channel_roster("teams", owner_id=OWNER)
        from kiro_crew.teams import transport_dispatch as mod
        from kiro_crew.teams.client import TeamsInbound

        d = mod.TeamsDispatcher(
            sessions=_Sessions(provider),
            ctx_builder=_Ctx(),
            cfg=cfg,
            allowed_emails={OWNER, PEER},
            agent=None,
            conv_log=None,
            approval_mode=approval_mode,
        )
        inbound = TeamsInbound(
            conversation_id="CONV",
            conversation_type="personal",
            service_url="https://smba.trafficmanager.net/",
            text="hi",
            user_email=sender,
            activity_id="act-1",
        )
        renderer_attr = "TeamsRenderer"
    d.client = _Client()
    return d, inbound, mod, renderer_attr


def _shell_request(command: str) -> AcpEvent:
    """A shell permission request shaped as the ACP client builds one."""
    params = {"command": command}
    return AcpEvent(
        kind=EVENT_PERMISSION_REQUEST,
        request_id="rq1",
        title=command,
        tool_kind="execute",
        tool_call_id="tc1",
        raw_tool_params=params,
        raw_params_trusted=True,
        tool_input=json.dumps(params),
        is_shell=True,
        shell_classified=True,
        tool_name="execute_bash",
        mcp_identity_trusted=True,
        options=[{"id": "approve"}],
    )


class _ShellProvider(_Provider):
    def __init__(self, command: str) -> None:
        super().__init__()
        self.command = command

    async def stream(self, message: str, *, prompt_gate: Any = None) -> Any:
        if prompt_gate is not None:
            prompt_gate()
        yield _shell_request(self.command)
        yield AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")


def _drive_shared_channel(
    channel: str,
    monkeypatch: pytest.MonkeyPatch,
    *,
    sender: str,
    grant: bool,
    command: str = "",
    approval_mode: str = "interactive",
) -> _Provider:
    monkeypatch.setattr("kiro_crew.teams.approvals.APPROVAL_TIMEOUT_SECS", 0.01)
    monkeypatch.setattr("kiro_crew.messaging.approval.APPROVAL_TIMEOUT_S", 0.01)
    provider = _ShellProvider(command) if command else _Provider()
    d, inbound, mod, renderer_attr = _build_shared_channel(channel, provider, sender, approval_mode)
    if command:
        d.ctx_builder.hooks = HookManager()
    monkeypatch.setattr(mod, renderer_attr, lambda *a, **kw: _Renderer())
    if grant:
        safety_override().activate("test")
    asyncio.run(d.handle_message(inbound))
    return provider


@pytest.mark.parametrize("channel", ["teams", "webex"])
def test_a_non_owner_is_denied_while_the_owner_grant_is_armed(
    channel: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider = _drive_shared_channel(channel, monkeypatch, sender=PEER, grant=True)
    assert provider.approved == []
    assert provider.rejected == ["rq1"]


@pytest.mark.parametrize("channel", ["teams", "webex"])
def test_the_owner_still_rides_the_armed_grant(
    channel: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider = _drive_shared_channel(channel, monkeypatch, sender=OWNER, grant=True)
    assert provider.approved == ["rq1"]
    assert provider.rejected == []


class _PermissionProvider(FakeProvider):
    def __init__(self, command: str = "") -> None:
        super().__init__()
        self.command = command
        self.approved: list[Any] = []
        self.rejected: list[Any] = []

    async def stream(self, message: str, **kw: Any) -> Any:
        if self.command:
            yield _shell_request(self.command)
        else:
            yield AcpEvent(
                kind=EVENT_PERMISSION_REQUEST, request_id="rq1", options=[{"id": "approve"}]
            )
        yield AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")

    async def approve_tool(self, request_id: Any, **kw: Any) -> None:
        self.approved.append(request_id)

    async def reject_tool(self, request_id: Any) -> None:
        self.rejected.append(request_id)


def _drive_telegram(
    *, sender: int, grant: str, command: str = "", approval_mode: str = "interactive"
) -> _PermissionProvider:
    d, _cli, sess = _dispatcher({7, 8})
    d._live_cfg().telegram.owner_user_id = 7
    d.approval_mode = approval_mode
    if command:
        d.ctx_builder.hooks = HookManager()
    provider = _PermissionProvider(command)
    sess._gp = provider
    real_get = sess.get_or_create

    async def _get(key: str, **kw: Any) -> Any:
        _p, is_new, resumed = await real_get(key, **kw)
        return provider, is_new, resumed

    sess.get_or_create = _get  # type: ignore[method-assign]
    if grant == "yolo":
        safety_override().activate("test")
    with contextlib.ExitStack() as stack:
        if grant == "trusted":
            stack.enter_context(
                patch(
                    "kiro_crew.telegram.dispatch.turn_engine.is_session_trusted",
                    lambda *a, **kw: True,
                )
            )
        asyncio.run(d.handle_message(_dm("hi", uid=str(sender))))
    return provider


@pytest.mark.parametrize("grant", ["yolo", "trusted"])
def test_telegram_non_owner_is_denied_under_a_grant(grant: str) -> None:
    provider = _drive_telegram(sender=8, grant=grant)
    assert provider.approved == []
    assert provider.rejected == ["rq1"]


@pytest.mark.parametrize("grant", ["yolo", "trusted"])
def test_telegram_owner_still_rides_the_grant(grant: str) -> None:
    provider = _drive_telegram(sender=7, grant=grant)
    assert provider.approved == ["rq1"]
    assert provider.rejected == []


def _drive_auto(channel: str, monkeypatch: pytest.MonkeyPatch, *, owner: bool) -> Any:
    """One tool call under ``approval_mode = "auto"``, no grant armed."""
    if channel == "telegram":
        return _drive_telegram(sender=7 if owner else 8, grant="", approval_mode="auto")
    return _drive_shared_channel(
        channel, monkeypatch, sender=OWNER if owner else PEER, grant=False, approval_mode="auto"
    )


@pytest.mark.parametrize("channel", ["telegram", "teams", "webex"])
def test_auto_approves_the_owners_call(channel: str, monkeypatch: pytest.MonkeyPatch) -> None:
    provider = _drive_auto(channel, monkeypatch, owner=True)
    assert provider.approved == ["rq1"]
    assert provider.rejected == []


@pytest.mark.parametrize("channel", ["telegram", "teams", "webex"])
def test_auto_approves_a_non_owners_call(channel: str, monkeypatch: pytest.MonkeyPatch) -> None:
    provider = _drive_auto(channel, monkeypatch, owner=False)
    assert provider.approved == ["rq1"]
    assert provider.rejected == []


def _drive_peer_shell(channel: str, command: str, monkeypatch: pytest.MonkeyPatch) -> Any:
    """A non-owner's shell call under interactive, no grant armed, the real gate."""
    # Whether `ls` resolves to the system program depends on the host's PATH.
    monkeypatch.setattr(name_grant, "refusal_for_event", AsyncMock(return_value=None))
    if channel == "telegram":
        return _drive_telegram(sender=8, grant="", command=command)
    return _drive_shared_channel(channel, monkeypatch, sender=PEER, grant=False, command=command)


@pytest.mark.parametrize("command", ["ls -la", "cat README.md", "uname -a"])
@pytest.mark.parametrize("channel", ["telegram", "teams", "webex"])
def test_a_non_owner_read_only_command_still_runs(
    channel: str, command: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider = _drive_peer_shell(channel, command, monkeypatch)
    assert provider.approved == ["rq1"]
    assert provider.rejected == []


@pytest.mark.parametrize("channel", ["telegram", "teams", "webex"])
def test_a_non_owner_mutating_command_is_not_approved(
    channel: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider = _drive_peer_shell(channel, "touch x", monkeypatch)
    assert provider.approved == []
    assert provider.rejected == ["rq1"]


class _SteerableProvider(_Provider):
    supports_steer = True

    def __init__(self) -> None:
        super().__init__()
        self.steered: list[str] = []

    def has_active_turn(self) -> bool:
        return True

    async def steer(self, text: str) -> bool:
        self.steered.append(text)
        return True


class _BusySessions(_Sessions):
    queued: list[str] = []

    def is_busy(self, key: str) -> bool:
        return True

    def enqueue(self, key: str, ts: str, text: str, **kw: Any) -> bool:
        self.queued.append(text)
        return True


def _busy_message(channel: str, sender: str) -> _SteerableProvider:
    provider = _SteerableProvider()
    d, inbound, _mod, _attr = _build_shared_channel(channel, provider, sender)
    d.sessions = _BusySessions(provider)
    d.sessions.queued = []
    # The running turn belongs to the room the message arrives in.
    held = d._turn_rooms if channel == "webex" else d._turn_conversations
    place = inbound.room_id if channel == "webex" else inbound.conversation_id
    held.hold("sk", lambda: True, place, provider)
    asyncio.run(d._handle_busy(inbound, "sk", "do the thing", None))
    provider.queued = list(d.sessions.queued)  # type: ignore[attr-defined]
    return provider


@pytest.mark.parametrize("channel", ["teams", "webex"])
def test_a_non_owner_message_is_not_steered_into_a_running_turn(channel: str) -> None:
    """The running turn may hold the owner's grant, so a peer's text queues instead."""
    provider = _busy_message(channel, PEER)
    assert provider.steered == []
    assert provider.queued == ["do the thing"]  # type: ignore[attr-defined]


@pytest.mark.parametrize("channel", ["teams", "webex"])
def test_the_owner_message_is_still_steered(channel: str) -> None:
    assert _busy_message(channel, OWNER).steered == ["do the thing"]


@pytest.mark.parametrize(("sender", "steered"), [(7, ["hello"]), (8, [])])
def test_telegram_steers_only_the_owners_mid_turn_message(sender: int, steered: list[str]) -> None:
    d, _cli, sess = _dispatcher({7, 8})
    d._live_cfg().telegram.owner_user_id = 7
    sess._busy = True
    asyncio.run(d.handle_message(_dm("hello", uid=str(sender))))
    assert sess._gp.steered == steered
    assert bool(sess.queued) is (not steered)
