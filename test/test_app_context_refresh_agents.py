"""``ctx.refresh_agents``: an app rewrites its own agents only while its owner's enable stands.

What is pinned: the rewrite is the registration's own for the context's name, and
another app's agents are untouched; the enable is read from the sandbox-sealed marker,
never ``installed.json``, so a disabled app and an unreadable marker are refused before
anything is written; a disable that lands during the rewrite takes the rewritten
agents back; and a rewrite still running at the caller's deadline keeps the app's
lifecycle lock until its worker returns, so a disable runs only after it. Each refusal
writes exactly one app-scoped ``app_execution_admission`` denial, and a refresh that ran
writes none.
"""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from app_bridges_helpers import _stub_venv_probe  # noqa: F401
from app_bridges_helpers import app_env_fixture  # noqa: F401
from app_bridges_helpers import _make_app_source

from kiro_crew.apps import agent_refresh_sdk, bridges, host_exec_grants
from kiro_crew.apps.agent_refresh_sdk import NOT_ENABLED, AgentRefresh
from kiro_crew.apps.context import AppContext
from kiro_crew.apps.manager import install_app
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

APP = "test-app"
OTHER = "other-app"


def _refresh(name: str = APP) -> AgentRefresh:
    ctx = AppContext(name=name, data_dir=Path("unused"))
    return asyncio.run(asyncio.wait_for(ctx.refresh_agents(), timeout=FALLBACK_TIMEOUT_SECS))


def _specs(kiro_agents: Path, name: str) -> dict[str, bytes]:
    prefix = bridges._safe_link_name(name + "/")
    return {p.name: p.read_bytes() for p in kiro_agents.glob("*.json") if p.name.startswith(prefix)}


@pytest.fixture(autouse=True)
def refusals(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """The agent refresh's own denial rows, as the Security Event Log receives them."""
    rows: list[dict[str, Any]] = []

    def record(**row: Any) -> None:
        if row.get("operation") == "app_execution_admission" and row.get("resources") == (
            "action='agent_refresh'"
        ):
            rows.append(row)

    monkeypatch.setattr("kiro_crew.sel.sel", lambda: SimpleNamespace(log_api_access=record))
    return rows


def _one_denial(rows: list[dict[str, Any]], error: str) -> None:
    assert [(r["caller"], r["outcome"], r["source"], r["error"]) for r in rows] == [
        (APP, "denied", "app_context", error)
    ]


@pytest.fixture
def two_apps(tmp_path, app_env):
    for name in (APP, OTHER):
        install_app(_make_app_source(tmp_path, name=name))
    assert bridges.refresh_app_agents(OTHER) == [f"{OTHER}/my-agent"]
    for name in (APP, OTHER):
        host_exec_grants.revoke_host_exec(name)
    for spec in _specs(app_env["kiro_agents"], APP):
        (app_env["kiro_agents"] / spec).unlink()
    return app_env


def test_an_enabled_app_rewrites_its_own_declared_agents_only(two_apps, refusals) -> None:
    kiro_agents = two_apps["kiro_agents"]
    other_before = _specs(kiro_agents, OTHER)
    assert other_before
    assert host_exec_grants.grant_host_exec(APP)

    result = _refresh()

    assert result == AgentRefresh(refreshed=(f"{APP}/my-agent",), declared=1)
    assert list(_specs(kiro_agents, APP)) == [bridges._safe_link_name(f"{APP}/my-agent") + ".json"]
    assert _specs(kiro_agents, OTHER) == other_before
    assert refusals == []


def test_the_rewrite_names_only_the_contexts_own_app(monkeypatch, two_apps) -> None:
    asked: list[str] = []
    monkeypatch.setattr(bridges, "refresh_app_agents", lambda name: asked.append(name) or [])
    assert host_exec_grants.grant_host_exec(APP)
    _refresh()
    assert asked == [APP]


def test_a_disabled_app_is_refused_and_nothing_is_written(two_apps, refusals) -> None:
    kiro_agents = two_apps["kiro_agents"]
    assert host_exec_grants.grant_host_exec(APP)
    assert _refresh().refused == ""
    for spec in _specs(kiro_agents, APP):
        (kiro_agents / spec).unlink()
    # The disable: the sealed marker goes, whatever installed.json still says.
    assert host_exec_grants.revoke_host_exec(APP)

    assert refusals == []  # the enabled refresh above wrote no denial

    assert _refresh() == AgentRefresh(refused=NOT_ENABLED)
    assert _specs(kiro_agents, APP) == {}
    _one_denial(refusals, "app not enabled by the owner")


def test_an_unreadable_marker_is_refused_before_any_write(monkeypatch, two_apps, refusals) -> None:
    def unreadable(name: str) -> Path:
        raise PermissionError("the grants directory cannot be read")

    def never(name: str) -> list[str]:
        raise AssertionError("rewrote agents without a readable enable marker")

    monkeypatch.setattr(host_exec_grants, "_grant_path", unreadable)
    monkeypatch.setattr(bridges, "refresh_app_agents", never)
    assert _refresh() == AgentRefresh(refused=NOT_ENABLED)
    assert _specs(two_apps["kiro_agents"], APP) == {}
    _one_denial(refusals, "app not enabled by the owner")


def test_a_disable_during_the_rewrite_takes_the_agents_back(
    monkeypatch, two_apps, refusals
) -> None:
    kiro_agents = two_apps["kiro_agents"]
    other_before = _specs(kiro_agents, OTHER)
    answers = iter([True, False])
    monkeypatch.setattr(host_exec_grants, "host_exec_granted", lambda name: next(answers))

    assert _refresh() == AgentRefresh(declared=1, refused=NOT_ENABLED)
    assert _specs(kiro_agents, APP) == {}
    assert _specs(kiro_agents, OTHER) == other_before
    _one_denial(refusals, "app disabled during the agent refresh; its agents were removed")


def test_a_refresh_that_cannot_take_the_lock_in_time_reports_it(
    monkeypatch, two_apps, refusals
) -> None:
    async def hold_then_refresh() -> AgentRefresh:
        from kiro_crew.apps import manager

        ctx = AppContext(name=APP, data_dir=Path("unused"))
        async with manager.app_lifecycle_lock(APP):
            return await ctx.refresh_agents()

    # A deadline of zero: the lock is held by this test, so the wait cannot finish.
    deadline = "REFRESH_TIMEOUT_SEC"
    monkeypatch.setattr(agent_refresh_sdk, deadline, 0)  # flake-ok: an immediate deadline
    result = asyncio.run(asyncio.wait_for(hold_then_refresh(), timeout=FALLBACK_TIMEOUT_SECS))
    assert result == AgentRefresh(refused=agent_refresh_sdk.TIMED_OUT)
    _one_denial(refusals, "the app's lifecycle lock was not free within the deadline")


def test_a_refusal_stands_when_the_audit_cannot_be_written(monkeypatch, two_apps) -> None:
    def unavailable(**row: Any) -> None:
        raise OSError("the audit log cannot be written")

    monkeypatch.setattr("kiro_crew.sel.sel", lambda: SimpleNamespace(log_api_access=unavailable))
    assert _refresh() == AgentRefresh(refused=NOT_ENABLED)


def test_a_rewrite_past_the_deadline_keeps_the_lock_until_its_worker_returns(
    monkeypatch, two_apps, refusals
) -> None:
    from kiro_crew.apps import manager

    kiro_agents = two_apps["kiro_agents"]
    assert host_exec_grants.grant_host_exec(APP)
    release = threading.Event()
    events: list[str] = []
    real_refresh = bridges.refresh_app_agents

    def held_refresh(name: str) -> list[str]:
        assert release.wait(FALLBACK_TIMEOUT_SECS), "the test never released the worker"
        written = real_refresh(name)
        events.append("worker wrote")
        return written

    monkeypatch.setattr(bridges, "refresh_app_agents", held_refresh)
    # The worker is held until the test releases it, so this deadline always passes first.
    deadline = "REFRESH_TIMEOUT_SEC"
    monkeypatch.setattr(agent_refresh_sdk, deadline, 0.2)  # flake-ok: must pass while held

    async def disable() -> None:
        # The gateway's disable, in the order that leaves agents behind if it ran
        # mid-rewrite: deregister, then revoke the enable marker.
        async with manager.app_lifecycle_lock(APP):
            events.append("disable took the lock")
            bridges._deregister_agents(APP)
            host_exec_grants.revoke_host_exec(APP)

    async def scenario() -> AgentRefresh:
        ctx = AppContext(name=APP, data_dir=Path("unused"))
        answer = await ctx.refresh_agents()
        disabling = asyncio.ensure_future(disable())
        # The late rewrite holds the lock from its acquire until its worker returns,
        # whether or not the worker has started yet, so the disable has to wait.
        assert manager.app_lifecycle_lock(APP).locked()
        assert events == []
        release.set()
        await asyncio.wait_for(disabling, timeout=FALLBACK_TIMEOUT_SECS)
        return answer

    answer = asyncio.run(asyncio.wait_for(scenario(), timeout=FALLBACK_TIMEOUT_SECS))

    assert answer == AgentRefresh(refused=agent_refresh_sdk.TIMED_OUT)
    assert events == ["worker wrote", "disable took the lock"]
    assert _specs(kiro_agents, APP) == {}
    # The caller stopped waiting, but the rewrite ran enabled: that is not a refusal.
    assert refusals == []
