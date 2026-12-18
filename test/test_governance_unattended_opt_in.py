"""``hooks.fail_closed_unattended``: workflow steps and report turns, judged unattended on opt-in.

A cron or heartbeat turn always refuses a call whose governance evaluation raised. A
native workflow step (per-call and pooled) and a sub-agent's report injected into its
parent's session run with the same automatic approval but, by default, keep the
attended answer (no governance opinion). With the switch on they are refused like a
cron turn's call, and the degrade audit records the refusal as failed closed. A call
the evaluation judges gets the same answer either way, and an attended turn under the
same fault is unchanged.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import kiro_crew.slack.gateway as gw
from kiro_crew.config import config_path
from kiro_crew.hooks import HookManager, HooksConfig
from kiro_crew.llm_helpers import ToolApprovalPolicy, stream_and_collect
from kiro_crew.platform import governance, governance_profiles
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_PERMISSION_REQUEST, LLMEvent
from kiro_crew.workflows import agent_exec, agent_pool

try:
    from kiro_crew import unattended_fail_closed
except ImportError:  # a tree without the switch: each test fails on its own assertion
    unattended_fail_closed = None  # type: ignore[assignment]


class _Provider:
    """Asks to run one benign tool and records whether the host approved it."""

    def __init__(self) -> None:
        self.approved: list[str] = []
        self.rejected: list[str] = []

    async def stream(self, message: object, **_kw: object) -> AsyncIterator[LLMEvent]:
        yield LLMEvent(kind=EVENT_PERMISSION_REQUEST, title="Read README.md", request_id="r1")
        yield LLMEvent(kind=EVENT_COMPLETE, text="", stop_reason="end_turn")

    async def approve_tool(self, request_id: str, **_kw: object) -> None:
        self.approved.append(request_id)

    async def reject_tool(self, request_id: str, **_kw: object) -> None:
        self.rejected.append(request_id)


def _switch(value: object) -> None:
    """Write ``config.json`` with ``hooks.fail_closed_unattended`` set to *value*, or unset."""
    hooks = {} if value is None else {"fail_closed_unattended": value}
    config_path().parent.mkdir(parents=True, exist_ok=True)
    config_path().write_text(json.dumps({"hooks": hooks}), encoding="utf-8")


def _evaluation(monkeypatch: pytest.MonkeyPatch, outcome: str) -> list[bool]:
    """Make the governance evaluation raise, permit or deny; return ``failed_closed`` of
    each degrade the tool gate records (a step's spawn vetting records its own)."""

    def _resolve(*_a: object, **_k: object) -> object:
        if outcome == "raise":
            raise RuntimeError("profile store unreadable")
        return object() if outcome == "deny" else None

    audited: list[bool] = []
    monkeypatch.setattr(governance_profiles, "resolve_active_scope", _resolve)
    monkeypatch.setattr(
        governance_profiles,
        "audit_governance_degraded",
        lambda where, *, failed_closed=False, **_k: (
            audited.append(failed_closed) if where == "hooks.on_tool_call" else None
        ),
    )
    monkeypatch.setattr(
        governance,
        "gate_decision",
        lambda *_a, **_k: SimpleNamespace(permitted=False, reason="tools: denied", item=""),
    )
    return audited


async def _cold_step(provider: _Provider) -> None:
    sessions = MagicMock()
    sessions.get_or_create = AsyncMock(return_value=(provider, True, False))
    await agent_exec.build_agent_fn(sessions, run_id="wf_r1")("go", {})


async def _pooled_step(provider: _Provider) -> None:
    await agent_pool._run_step(provider, "go", key="wf-pool:wf_r1:0")


async def _report_turn(provider: _Provider) -> None:
    orch = SimpleNamespace(sessions=MagicMock())
    await gw.GatewayOrchestrator._inject_with_retry(
        orch, SimpleNamespace(id="sa-1"), provider, "report", "C1:ts.1", "slack"  # type: ignore[arg-type]
    )


_TURNS = {
    "cold workflow step": _cold_step,
    "pooled workflow step": _pooled_step,
    "sub-agent report": _report_turn,
}


@pytest.mark.parametrize(
    ("stored", "on"),
    [(None, False), (False, False), ("true", False), (1, False), (True, True)],
)
def test_only_the_json_true_turns_the_switch_on(stored, on):
    _switch(stored)
    assert unattended_fail_closed is not None
    assert unattended_fail_closed.fail_closed_unattended() is on


@pytest.mark.asyncio
@pytest.mark.parametrize("turn", list(_TURNS))
@pytest.mark.parametrize(
    ("switch", "outcome", "approved", "audited"),
    [
        # Off (the default): a raising evaluation keeps no opinion, as before.
        (None, "raise", True, [False]),
        # On: the same fault refuses the call, recorded as failed closed.
        (True, "raise", False, [True]),
        # An evaluation that answers is the same answer either way.
        (None, "permit", True, []),
        (True, "permit", True, []),
        (None, "deny", False, []),
        (True, "deny", False, []),
    ],
)
async def test_a_workflow_step_or_report_turn_fails_closed_only_on_opt_in(
    monkeypatch, turn, switch, outcome, approved, audited
):
    _switch(switch)
    seen = _evaluation(monkeypatch, outcome)
    provider = _Provider()
    await _TURNS[turn](provider)
    assert (provider.approved, provider.rejected) == ((["r1"], []) if approved else ([], ["r1"]))
    assert seen == audited


@pytest.mark.asyncio
async def test_an_attended_turn_keeps_its_answer_with_the_switch_on(monkeypatch):
    _switch(True)
    seen = _evaluation(monkeypatch, "raise")
    provider = _Provider()
    await stream_and_collect(
        provider,  # type: ignore[arg-type]
        "q",
        approval_policy=ToolApprovalPolicy.HOOK_BASED,
        hooks=HookManager(HooksConfig()),
        on_tool_approval=AsyncMock(return_value=True),
        retry_transient=False,
        session_key="dashboard:s1",
    )
    assert (provider.approved, provider.rejected) == (["r1"], [])
    assert seen == [False]
