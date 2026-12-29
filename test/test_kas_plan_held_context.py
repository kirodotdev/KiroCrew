"""An approver asked inside ``mate_held_rules.held_call`` answers a plan alone by its mode.

``llm_helpers._resolve_permission`` asks its approver inside
``mate_held_rules.held_call`` with a plan approval's own phrase
(``person_ask.PLAN_HELD_PHRASE``) among the held limits. An approval mode that
approver applies reads those limits past that phrase (``person_ask.held_past_trust``),
so it answers a plan held for nothing else exactly as it answers any other request.
Two approvers do this: the Slack gateway's background approver (a Slack AutoNudge
turn continuing a dashboard chat, under the live YOLO or ``--approval yolo``) and a
cron job's ``auto`` approver. A real Bot limit held beside the plan leaves it to a
person under ``auto``; YOLO answers the limit too, but not a sub-agent start's backend
guard, which is no limit of the Bot. A sub-agent's pass of an unlocked deny rule
(``tool_permission._deny_rule_pass``) reads the held limits the same way: with a Bot
limit beside the plan it passes under YOLO, and otherwise the deny rule refuses the
call and nobody is asked.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import kiro_crew.slack.gateway  # noqa: F401  (binds ``sel`` before any patch; see deny_notice)
from kiro_crew import mate_held_rules
from kiro_crew.acp.types import EVENT_PERMISSION_REQUEST, AcpEvent
from kiro_crew.constants import DENY_CAUSE_POLICY, DENY_CAUSE_SURFACE_POLICY
from kiro_crew.hooks import ToolHookResult
from kiro_crew.llm_helpers import ToolApprovalPolicy, _resolve_permission
from kiro_crew.tool_permission import Ask, Policy, Refusal, settle

#: A Bot limit its worker could not carry exactly, held beside the plan.
_BOT_LIMIT = "this Bot may not run shell commands"


def _plan() -> AcpEvent:
    """A KAS workflow plan approval (``update_workflow``)."""
    return AcpEvent(
        kind=EVENT_PERMISSION_REQUEST,
        request_id="rq1",
        title="Approve the workflow plan",
        tool_kind="read",
        options=[{"optionId": "ok", "kind": "allow_once", "name": "Approve"}],
        harness_tool_id="update_workflow",
        kas_builtin_ids=True,
    )


def _ordinary() -> AcpEvent:
    return AcpEvent(
        kind=EVENT_PERMISSION_REQUEST,
        request_id="rq1",
        title="fs_read",
        tool_kind="read",
        options=[{"optionId": "allow", "kind": "allow_once", "name": "Allow"}],
    )


class _Provider:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.supports_steer = True
        self.supports_refusal_steer = True

    async def steer(self, message: str, *, origin: str = "user") -> bool:
        return True

    async def approve_tool(self, request_id) -> None:
        self.calls.append("approve")

    async def reject_tool(self, request_id, **kwargs) -> None:
        self.calls.append("reject")


def _hooks() -> MagicMock:
    """A hook gate with no verdict: the call asks."""
    hooks = MagicMock()
    hooks.effective_denied_regexes = MagicMock(return_value=[])
    hooks.on_tool_call = MagicMock(return_value=ToolHookResult.allow())
    return hooks


@pytest.fixture(autouse=True)
def _no_floor(_floor_monkeypatch):
    _floor_monkeypatch.setattr(
        "kiro_crew.permission_floor.refusal_for", lambda *a, **k: None, raising=False
    )


@pytest.fixture()
def guard_hold(monkeypatch):
    """A backend guard's hold, which no approval mode answers, held beside the plan."""
    from kiro_crew.subagent_backend_guards import GUARD_HOOK, BackendGuardHold

    hold = BackendGuardHold("reviewer", "codex", (GUARD_HOOK,))
    monkeypatch.setattr(mate_held_rules, "held_for", lambda *a, **k: [hold])


@pytest.fixture()
def bot_limit(monkeypatch):
    """A moved Bot's limit that covers every call, held beside the plan."""
    monkeypatch.setattr(mate_held_rules, "held_for", lambda *a, **k: [_BOT_LIMIT])


# ── the Slack gateway's background approver ─────────────────────────────────


def _gateway(monkeypatch, mode: str):
    """A gateway whose person says no, under the live YOLO or ``--approval yolo``."""
    import kiro_crew.slack.gateway as gw

    yolo = mode == "live-yolo"
    monkeypatch.setattr(gw, "safety_override", lambda: SimpleNamespace(is_active=lambda: yolo))
    monkeypatch.setattr(gw, "dashboard_slot_key", lambda key: key.removeprefix("dashboard:"))
    monkeypatch.setattr(gw, "sel", lambda: MagicMock())
    gateway = gw.GatewayOrchestrator.__new__(gw.GatewayOrchestrator)
    gateway.sessions = MagicMock()
    gateway.slack = None
    gateway._owner_id = ""
    gateway.dashboard_state = MagicMock()
    gateway.dashboard_state._yolo = False
    gateway.dashboard_state._slots = {}
    gateway.dashboard_state.dashboard_user_ws_count = MagicMock(return_value=1)
    gateway.dashboard_state.request_approval = AsyncMock(return_value=False)
    gateway.dashboard_state.resolve_approval = MagicMock()
    gateway._cfg = MagicMock()
    gateway._cfg.hooks.get = MagicMock(return_value=[])
    gateway._approval_mode = "yolo" if mode == "cli-approval-yolo" else None
    return gateway


async def _autonudge_turn(gateway, event) -> list[str]:
    """What the backend is told when an AutoNudge turn's request reaches the gateway."""
    provider = _Provider()
    await _resolve_permission(
        provider,
        event,
        ToolApprovalPolicy.HOOK_BASED,
        _hooks(),
        on_tool_approval=gateway._interactive_approval("autonudge"),
    )
    return provider.calls


_MODES = ["live-yolo", "cli-approval-yolo"]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", _MODES)
async def test_the_gateway_approver_answers_a_plan_by_its_yolo(monkeypatch, mode):
    # Given: a gateway under the live YOLO, or started with ``--approval yolo``
    gateway = _gateway(monkeypatch, mode)
    assert await _autonudge_turn(gateway, _ordinary()) == ["approve"]
    # When: an AutoNudge turn on a dashboard chat asks to approve a workflow plan
    calls = await _autonudge_turn(gateway, _plan())
    # Then: the plan goes ahead, and nobody is asked
    assert calls == ["approve"]
    gateway.dashboard_state.request_approval.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", _MODES)
async def test_the_gateway_approver_answers_a_plan_under_a_bot_limit_by_its_yolo(
    monkeypatch, mode, bot_limit
):
    # Given: the same YOLO, and a Bot limit that also covers the call
    gateway = _gateway(monkeypatch, mode)
    # When: the turn asks to approve a workflow plan, or for any other call
    # Then: both go ahead, and nobody is asked
    assert await _autonudge_turn(gateway, _plan()) == ["approve"]
    assert await _autonudge_turn(gateway, _ordinary()) == ["approve"]
    gateway.dashboard_state.request_approval.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", _MODES)
async def test_the_gateway_approver_leaves_a_plan_under_a_guard_hold_to_a_person(
    monkeypatch, mode, guard_hold
):
    # Given: the same YOLO, and a backend guard's hold that also covers the call
    gateway = _gateway(monkeypatch, mode)
    # When: the turn asks to approve a workflow plan
    calls = await _autonudge_turn(gateway, _plan())
    # Then: the person is asked, and their no rejects it
    gateway.dashboard_state.request_approval.assert_awaited_once()
    assert calls == ["reject"]


# ── a cron job's ``auto`` approver ──────────────────────────────────────────


async def _auto_cron_turn(event, fallback) -> list[str]:
    from kiro_crew.cron_service.fields import auto_job_approver

    provider = _Provider()
    await _resolve_permission(
        provider,
        event,
        ToolApprovalPolicy.AUTO_APPROVE,
        None,
        on_tool_approval=auto_job_approver(fallback, holds=lambda: True),
    )
    return provider.calls


@pytest.mark.asyncio
async def test_a_cron_jobs_auto_mode_answers_a_plan_as_any_other_request():
    # Given: a cron job in ``auto`` whose person would say no
    fallback = AsyncMock(return_value=False)
    assert await _auto_cron_turn(_ordinary(), fallback) == ["approve"]
    # When: its turn asks to approve a workflow plan
    calls = await _auto_cron_turn(_plan(), fallback)
    # Then: ``auto`` approves it, and nobody is asked
    assert calls == ["approve"]
    fallback.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_cron_jobs_auto_mode_leaves_a_plan_under_a_bot_limit_to_a_person(bot_limit):
    # Given: a cron job in ``auto``, and a Bot limit that also covers the call
    fallback = AsyncMock(return_value=False)
    # When: its turn asks to approve a workflow plan
    calls = await _auto_cron_turn(_plan(), fallback)
    # Then: the person is asked, and their no rejects it
    fallback.assert_awaited_once()
    assert calls == ["reject"]


# ── a sub-agent's YOLO pass of an unlocked deny rule ────────────────────────


class _Wire:
    def __init__(self) -> None:
        self.answers: list[str] = []

    async def allow(self, ask, stopping=None) -> bool:
        self.answers.append("allow")
        return True

    async def refuse(self, ask, notice) -> None:
        self.answers.append("reject")


class _DenyRuleGate:
    """Refuses by an unlocked deny rule until a pass waived it."""

    def judge(self, ask):
        if ask.deny_waivers:
            return None
        return Refusal.host("hook_deny", "a deny rule names this tool", DENY_CAUSE_POLICY)


class _Audit:
    def refused(self, ask, refusal) -> None:
        pass

    def approved(self, ask, settled) -> None:
        pass

    def declined(self, ask, refusal, tier) -> None:
        pass


async def _yolo_pass(ask, refusal) -> frozenset[str]:
    return frozenset({"deny-rule-1"})


def _settle(event, mode: str) -> list[str]:
    """What a sub-agent's wire is told when its chat is on *mode*."""
    wire = _Wire()
    policy = Policy(
        gate=_DenyRuleGate(),
        audit=_Audit(),
        otherwise=Refusal.host("headless", "nothing here can answer", DENY_CAUSE_SURFACE_POLICY),
        deny_pass=_yolo_pass,
        mode=lambda: mode,
    )
    asyncio.run(settle(Ask(event, wire, "subagent:a1"), policy))
    return wire.answers


def test_the_yolo_deny_pass_answers_a_plan_as_any_other_request():
    # Given: a sub-agent whose chat's live YOLO passes an unlocked deny rule
    assert _settle(_ordinary(), "yolo") == ["allow"]
    # When: a plan approval meets the same deny rule
    # Then: the pass lets it go ahead
    assert _settle(_plan(), "yolo") == ["allow"]


def test_the_yolo_deny_pass_answers_a_plan_under_a_bot_limit_too(bot_limit):
    # Given: the same pass, and a Bot limit that also covers the call
    # When: a plan approval, or any other call, meets the deny rule
    # Then: the pass lets it go ahead, as YOLO answers the limit
    assert _settle(_plan(), "yolo") == ["allow"]
    assert _settle(_ordinary(), "yolo") == ["allow"]


@pytest.mark.parametrize("mode", ["trust", ""], ids=["trust", "normal"])
def test_a_deny_pass_leaves_a_plan_under_a_bot_limit_refused_without_yolo(bot_limit, mode):
    # Given: a chat on Trust, or on no mode, and a Bot limit that also covers the call
    # When: a plan approval meets the deny rule
    # Then: the deny rule refuses it
    assert _settle(_plan(), mode) == ["reject"]


def test_the_yolo_deny_pass_leaves_a_plan_under_a_guard_hold_refused(guard_hold):
    # Given: a live YOLO, and a backend guard's hold that also covers the call
    # When: a plan approval meets the deny rule
    # Then: the deny rule refuses it
    assert _settle(_plan(), "yolo") == ["reject"]
