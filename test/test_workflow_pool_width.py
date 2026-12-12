"""A workflow service with no concurrency sizes its warm pool from the default width.

``agent.workflow_default_width`` (16), bounded by the agent budget's limit.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from kiro_crew.agent_budget import AGENT_BUDGET
from kiro_crew.workflows import service as service_mod
from kiro_crew.workflows.service import WorkflowService

#: These tests exercise the runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


def _pool_width(monkeypatch, concurrency):
    captured: dict = {}

    def _spy(*_args, **kwargs):
        captured.update(kwargs)
        return (lambda *_a, **_k: None), None

    monkeypatch.setattr(service_mod, "build_pooled_agent_fn", _spy)
    svc = WorkflowService(
        sessions=SimpleNamespace(), persist=False, pool_agents=True, concurrency=concurrency
    )
    scope = SimpleNamespace(
        execution_context=None, memory_mode="persistent", validate=None, origin="dashboard:x"
    )
    svc._runner("run-width", memory_scope=scope, session_key="dashboard:x", default_agent=None)
    return captured["max_workers"], captured["max_starting"]


@pytest.mark.parametrize("limit, width", [(4, 4), (37, 16), (256, 16)])
def test_an_unset_concurrency_takes_the_default_width_under_the_budget(monkeypatch, limit, width):
    monkeypatch.setattr(AGENT_BUDGET, "limit", lambda: limit)
    assert _pool_width(monkeypatch, None) == (width, 2)


def test_a_set_concurrency_keeps_its_own_width(monkeypatch):
    monkeypatch.setattr(AGENT_BUDGET, "limit", lambda: 99)
    assert _pool_width(monkeypatch, 3) == (3, 2)


def test_a_lifted_budget_bounds_no_width(monkeypatch):
    from kiro_crew import limits_off

    monkeypatch.setenv(limits_off.ENV, "agent_budget")
    monkeypatch.setattr(AGENT_BUDGET, "limit", lambda: 7)
    assert _pool_width(monkeypatch, None) == (limits_off.UNLIMITED, 2)
