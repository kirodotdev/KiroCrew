"""A confined worker that runs Kiro Crew's own servers in its own engine is not lean.

The lean price (``agent_budget.LEAN_SESSION_COST_MB``) is for a worker whose Crew
servers are shared. A worker confined beyond the ``standard`` tier keeps them per
chat, as on main (``mcp_gateway.crew_placement.crew_spec_side``), so it is charged
a whole session (``agent_budget.SESSION_COST_MB``) unless the roster names them.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from kiro_crew.acp_backends import ACP_BACKEND_KAS
from kiro_crew.config.integration_sections import MANAGED_STUB_LEADER
from kiro_crew.config.section_builders import _build_mcp_gateway_config

#: These tests exercise the runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


@pytest.mark.parametrize(
    ("sandbox", "section", "lean"),
    [
        ("strict", {"stub_servers": []}, False),
        ("strict", {"stub_servers": [MANAGED_STUB_LEADER]}, True),
        ("auto", {"stub_servers": []}, True),
    ],
)
def test_a_confined_worker_running_crews_servers_itself_is_not_lean(
    monkeypatch, sandbox, section, lean
):
    from kiro_crew import worker_mcp_selection as selection
    from kiro_crew.config import live

    execution = SimpleNamespace(
        member_id=None,
        memory_mode="persistent",
        template_id=next(iter(selection.DEFAULT_TEMPLATES)),
    )
    monkeypatch.setattr("kiro_crew.execution_context.read_session_execution", lambda key: execution)
    monkeypatch.setattr(selection, "selection_of", lambda execution: ())
    cfg = SimpleNamespace(
        agent=SimpleNamespace(acp_backend=ACP_BACKEND_KAS, sandbox=sandbox, harness_sandbox={}),
        mcp_gateway=_build_mcp_gateway_config(dict(section)),
    )
    monkeypatch.setattr(live, "snapshot", lambda: cfg)
    assert (selection.record_price("worker:w-1") == selection.PRICE_LEAN) is lean


def test_an_unreadable_config_is_full_price_with_a_backend_override(monkeypatch):
    from kiro_crew import worker_mcp_selection as selection
    from kiro_crew.config import live
    from kiro_crew.config.loader import KiroCrewConfig

    execution = SimpleNamespace(
        member_id=None,
        memory_mode="persistent",
        template_id=next(iter(selection.DEFAULT_TEMPLATES)),
    )
    monkeypatch.setattr("kiro_crew.execution_context.read_session_execution", lambda key: execution)
    monkeypatch.setattr(selection, "selection_of", lambda execution: ())
    monkeypatch.setattr(live, "snapshot", lambda: None)

    def unreadable():
        raise OSError("config unreadable")

    monkeypatch.setattr(KiroCrewConfig, "load", staticmethod(unreadable))
    assert selection.record_price("worker:w-1", ACP_BACKEND_KAS) != selection.PRICE_LEAN


@pytest.mark.parametrize("override", [None, ACP_BACKEND_KAS], ids=["config-backend", "override"])
def test_an_unreadable_live_snapshot_is_full_price(monkeypatch, override):
    from kiro_crew import worker_mcp_selection as selection
    from kiro_crew.config import live

    execution = SimpleNamespace(
        member_id=None,
        memory_mode="persistent",
        template_id=next(iter(selection.DEFAULT_TEMPLATES)),
    )
    monkeypatch.setattr("kiro_crew.execution_context.read_session_execution", lambda key: execution)
    monkeypatch.setattr(selection, "selection_of", lambda execution: ())

    def unreadable():
        raise OSError("snapshot unreadable")

    monkeypatch.setattr(live, "snapshot", unreadable)
    assert selection.record_price("worker:w-1", override) != selection.PRICE_LEAN
