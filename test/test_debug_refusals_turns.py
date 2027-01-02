"""``debug_refusals`` lists the refusals of one tool call in a running turn.

The dashboard chat runner, a workflow step and the eval path check each write one row
under an outcome of their own. These tests drive
the real refusing code into a real SEL log and read it back, so the outcome the reader
takes is the one its refuser writes.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from dashboard_approval_helpers import (
    _answer_approval,
    _async_iter,
    _complete_event,
    _drain,
    _make_slot,
    _make_state,
    _patch_stats,
    _permission_event,
)
from test_deny_audit_first import _Event, _HealthyClient, _Slot
from test_eval_subagent_deny_notice import _Provider, _run_eval_turn
from test_kas_workflows_router import PERM, _moded_start, _perm

from kiro_crew import sel as sel_mod
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard.chat import _run_chat
from kiro_crew.dashboard.chat_turn.deny_chokepoints import _reject_hook_blocked, _reject_hook_error
from kiro_crew.dashboard.handlers import debug as mod
from kiro_crew.testing.wait import async_wait_until

SESSION = "dashboard:chat-caller"


@pytest.fixture
def log(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> sel_mod.SecurityEventLog:
    monkeypatch.setattr(sel_mod.SecurityEventLog, "_instance", None)
    monkeypatch.setattr(sel_mod.SecurityEventLog, "_initialized", False)
    log = sel_mod.SecurityEventLog(base_dir=tmp_path / "sel", sync=True)
    monkeypatch.setattr(sel_mod, "sel", lambda: log)
    monkeypatch.setattr(chat_runner, "sel", lambda: log)
    return log


def _refusals(outcome: str, keys: set[str] | None) -> list[dict[str, Any]]:
    got = mod._read_refusals(keys=keys, since_ts=None, limit=50)
    return [e for e in got["refusals"] if e["outcome"] == outcome]


def _only(outcome: str, keys: set[str] | None) -> dict[str, Any]:
    entries = _refusals(outcome, keys)
    assert len(entries) == 1, entries
    entry = entries[0]
    assert entry["class"] == "unclassified"
    return entry


async def _hook_blocked(session: str) -> None:
    await _reject_hook_blocked(
        _HealthyClient([]),
        _Slot(),
        _Event(),
        session_key=session,
        pre_hook_results=["BLOCKED: unsafe"],
        refusal_reasons=[],
        refusal_notices=None,
    )


async def _hook_error(session: str) -> None:
    await _reject_hook_error(
        _HealthyClient([]),
        _Slot(),
        _Event(),
        session_key=session,
        error="governance hook crashed",
        refusal_reasons=[],
        refusal_notices=None,
    )


@pytest.mark.asyncio
async def test_a_hook_block_is_listed_under_its_session(log: Any) -> None:
    await _hook_blocked(SESSION)
    entry = _only("hook_blocked", {SESSION})
    assert entry["tool"] == "bash"
    assert entry["reason"] == ""


@pytest.mark.asyncio
async def test_a_hook_block_after_an_approval_names_no_reason(log: Any) -> None:
    await _reject_hook_blocked(
        _HealthyClient([]),
        _Slot(),
        _Event(),
        session_key=SESSION,
        pre_hook_results=["BLOCKED: unsafe"],
        refusal_reasons=[],
        refusal_notices=None,
        metadata={"reason": "interactive"},
    )
    assert _only("hook_blocked", {SESSION})["reason"] == ""


def test_one_refused_call_is_counted_once(log: Any) -> None:
    # A click: the approval routes' rows repeat the outcome of the runner's row.
    log.log_api_access(caller="owner", operation="tool_approval:x", outcome="rejected_once")
    log.log_api_access(
        caller="owner",
        operation="crew_api.approvals.decide",
        outcome="denied",
        source="crew-api",
        resources="approval=a1",
    )
    # A late answer: the call is already listed from its ``rejected`` row. A stop:
    # nobody refused the call.
    for outcome, why in (
        ("rejected", "approval_deferred"),
        ("rejected_once", "late_answer"),
        ("rejected_once", "stopped"),
    ):
        log.log_tool_invocation(
            session_key=SESSION, tool_name="bash", outcome=outcome, metadata={"reason": why}
        )
    got = mod._read_refusals(keys=None, since_ts=None, limit=50)
    assert [e["outcome"] for e in got["refusals"]] == ["rejected"]


@pytest.mark.asyncio
async def test_a_hook_failure_is_listed_without_its_exception_text(log: Any) -> None:
    await _hook_error(SESSION)
    assert _only("hook_error", {SESSION})["reason"] == ""


@pytest.mark.asyncio
async def test_reject_once_is_listed(log: Any, tmp_path: Any) -> None:
    state, client = _make_state(tmp_path)
    slot = _make_slot()
    client.context_usage_pct = lambda: 0.0
    client._client = client
    client.last_prompt_stats = None
    turns = iter([[_permission_event(), _complete_event()]])
    client.stream = lambda *a, **kw: _async_iter(next(turns, [_complete_event()]))
    answer = asyncio.get_running_loop().create_task(
        _answer_approval(slot, "req-1", "rejected_once")
    )
    with _patch_stats():
        await _run_chat(state, slot, "hello")
        if slot.task:
            await slot.task
    await _drain(answer)

    assert _only("rejected_once", None)["reason"] == "interactive"


@pytest.mark.asyncio
async def test_a_workflow_steps_refusal_is_listed(log: Any, tmp_path: Any) -> None:
    _router, chat_rt, sink, audited = await _moded_start(
        tmp_path, "trust", screen=lambda _cmd: "denied"
    )
    sink.on_step_request(29, "step-1", PERM, _perm("rm -rf build"))
    await async_wait_until(lambda: chat_rt.responses)
    for record in audited:
        log.log_tool_invocation(**record)

    # The key the owning chat's own read carries, not its slot name.
    assert _only("auto_rejected", {"dashboard:chat-1"})["reason"] == ""


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tool_input, outcome",
    [
        ('{"path": "~/.aws/credentials"}', "rejected_sensitive"),
        ("no-path-here", "rejected_no_path"),
    ],
)
async def test_the_eval_path_check_is_listed(
    log: Any, monkeypatch: pytest.MonkeyPatch, tool_input: str, outcome: str
) -> None:
    provider = _Provider(title="read_file", tool_input=tool_input)
    await _run_eval_turn(provider, monkeypatch, gate_reason=None)
    assert _only(outcome, None)["tool"] == "read_file"
