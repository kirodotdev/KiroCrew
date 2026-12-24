"""A chat whose shared engine died gets its Kiro workflow run back.

Pins kas-workflows.md, "The dashboard": another chat's new engine claims the run first, so
the reconnect aims the chat at the claimer and is tried once more when the claim lapses.
Both are the runtime fabric's; with the switch off the pass is main's.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from kas_workflow_helpers import driven, make_router, name_chat_session

from kiro_crew import runtime_death
from kiro_crew import runtime_recovery_fabric as recovery
from kiro_crew.dashboard import kas_workflow_reconnect_fabric as reconnect
from kiro_crew.dashboard import kas_workflow_triggers as triggers
from kiro_crew.kas_workflows import chat as kas_chat
from kiro_crew.kas_workflows import router as router_mod
from kiro_crew.testing.wait import async_wait_until


def _beat(kiro_home, wid: str, **fields: object) -> None:
    path = kiro_home / "sessions" / "0123456789abcdef" / "workflows" / wid / "run.beat"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(fields), encoding="utf-8")


@pytest.fixture
def kiro_home(tmp_path, monkeypatch):
    monkeypatch.setattr(reconnect, "kiro_home", lambda: tmp_path)
    return tmp_path


def test_rf_row_62_the_claimer_is_read_from_the_runs_beat(kiro_home):
    _beat(kiro_home, "wf_a", pid=501, parentPid=500, instanceId="x")
    _beat(kiro_home, "wf_b", pid="502", parentPid=1)
    assert reconnect.claimers_of(["wf_a", "wf_b", "wf_gone", "../wf_a"]) == {500, 501}


def _crashed_run(monkeypatch):
    """Chat-1's run ``wf_a``, whose process is dead, and its gateway."""
    router = make_router()
    monkeypatch.setattr(router_mod, "_ROUTER", router)
    monkeypatch.setattr(kas_chat, "chat_workflows_enabled", lambda: True)
    name_chat_session(router)
    state = {"status": "running", "workflowName": "x", "parentSessionId": "acp-parent"}
    process = driven(router, state, wid="wf_a")
    sent: list[str] = []
    slot = SimpleNamespace(
        key="chat-1",
        running=False,
        task=None,
        enqueue_or_run_prompt=lambda m, *a, **k: sent.append(m),
    )
    gateway = SimpleNamespace(
        get_slot=lambda key: slot if key == "chat-1" else None,
        push_slots_update=lambda: None,
        workflow_startup_stopping=False,
        sessions=SimpleNamespace(admission_closed=False),
        _background_tasks=set(),
    )
    return router, process, gateway, sent


@pytest.mark.asyncio
@pytest.mark.parametrize("on", [True, False])
async def test_rf_row_62_the_reconnect_aims_at_the_claimer(monkeypatch, kiro_home, on):
    if on:
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    else:
        monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC", raising=False)
    _router, process, gateway, sent = _crashed_run(monkeypatch)
    process.alive = False
    _beat(kiro_home, "wf_a", pid=501, parentPid=500)
    assert await triggers.reconnect_after_process_exit(gateway, {"chat-1"}) == ["chat-1"]
    assert len(sent) == 1
    assert recovery._aimed == ({"dashboard:chat-1": frozenset({500, 501})} if on else {})


@pytest.mark.asyncio
@pytest.mark.parametrize("on", [True, False])
async def test_rf_row_62_a_refused_reconnect_is_tried_once_more(monkeypatch, on):
    if on:
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
        # KAS counts a claim nothing renews as stale after 135 s; it was made at the crash.
        assert triggers.EXIT_RECONNECT_WAIT_SECS + reconnect.CLAIM_LAPSE_SECS > 135 + 15
        # The first pass records its try late when its reads are slow.
        assert reconnect.CLAIM_LAPSE_SECS >= router_mod.RECONNECT_INTERVAL_SECS + 60
    else:
        monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC", raising=False)
    monkeypatch.setattr(router_mod, "_HOOKS", None)
    monkeypatch.setattr(triggers, "EXIT_RECONNECT_WAIT_SECS", 0.0)
    monkeypatch.setattr(reconnect, "CLAIM_LAPSE_SECS", 0.0)
    _router, process, gateway, _sent = _crashed_run(monkeypatch)
    passes: list[set[str]] = []

    async def recorder(_state, chats):
        passes.append(set(chats))
        return []

    monkeypatch.setattr(triggers, "reconnect_after_process_exit", recorder)
    process.alive = False
    before = len(runtime_death._listeners)
    triggers.install_kas_workflow_triggers(gateway)
    try:
        assert len(runtime_death._listeners) - before == 1
        runtime_death.announce(process, reason="exit", expected=False, leases=2, acp_sessions=2)
        await async_wait_until(lambda: len(passes) == (2 if on else 1))
        assert passes == [{"chat-1"}] * len(passes)
        await async_wait_until(lambda: not gateway._background_tasks)
    finally:
        triggers.uninstall_kas_workflow_triggers()
    assert len(runtime_death._listeners) == before
