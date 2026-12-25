"""With the Runtime Fabric off, the KAS MCP launch path runs main's code only.

Main's modules on this path read the switch at the call and reach a fabric-only module
only inside the on branch: importing them loads none, and an off call never touches
the HTTP front's grant table, the lazy launcher or the CPU lane.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from kiro_crew.mcp_gateway import STUB_MODULE, http_session
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

#: Fabric-only modules (``fabric-modules.tsv``) this path must not load off.
FABRIC_ONLY = (
    "kiro_crew.acp.kas_app_loader",
    "kiro_crew.acp.kas_mcp_lazy_launch",
    "kiro_crew.cpu_lane",
    "kiro_crew.kas_mcp_lazy",
    "kiro_crew.mcp_gateway.crew_placement",
    "kiro_crew.mcp_gateway.http_session",
    "kiro_crew.worker_mcp_selection",
)

_SRC = Path(__file__).resolve().parents[1] / "src"


@pytest.mark.parametrize(
    "module",
    [
        "kiro_crew.acp.client_mcp_array",
        "kiro_crew.acp.kas_agents_mcp_servers",
        "kiro_crew.acp.kas_legacy_negotiation",
        "kiro_crew.acp.mcp_projection_fingerprint",
        "kiro_crew.acp.mcp_spawn_gate_read",
        "kiro_crew.acp.mcp_start_wait",
        "kiro_crew.kas_env_shim",
    ],
)
@pytest.mark.xdist_group(name="subprocess_spawn")
def test_off_importing_a_launch_module_loads_no_fabric_module(module, tmp_path):
    code = (
        "import importlib, json, sys\n"
        f"importlib.import_module({module!r})\n"
        f"print(json.dumps([m for m in {list(FABRIC_ONLY)!r} if m in sys.modules]))\n"
    )
    env = {k: v for k, v in os.environ.items() if k != "KIROCREW_RUNTIME_FABRIC"}
    env.update(KIROCREW_HOME=str(tmp_path), PYTHONPATH=str(_SRC))
    out = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        check=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert json.loads(out.stdout.strip().splitlines()[-1]) == []


@pytest.fixture
def off(monkeypatch):
    """The switch off, set here so a run that forces it on for every test keeps it off."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")


@pytest.fixture
def front_untouched(monkeypatch, off):
    """Every front read raises: an off call that reaches one fails the test."""

    def boom(*_a, **_k):
        raise AssertionError("an off call read the HTTP front")

    for name in ("stands_for_stub", "served_on_front", "granted_frame", "grant_lost"):
        monkeypatch.setattr(http_session, name, boom)


def _http_element() -> dict:
    headers = [{"name": "Authorization", "value": "Bearer " + "f" * 64}]
    return {"type": "http", "name": "github", "url": "http://127.0.0.1:1/mcp", "headers": headers}


def test_off_the_legacy_pin_leaves_an_http_element_as_main_does(front_untouched):
    from kiro_crew.acp.kas_legacy_negotiation import _pin_legacy_negotiation

    element = _http_element()
    assert _pin_legacy_negotiation([element], 150_000) == [element]


def test_off_an_http_element_is_not_a_moved_server(front_untouched):
    from kiro_crew.acp.mcp_start_wait import _moved_onto_session

    assert _moved_onto_session(_http_element()) is False


def test_off_the_spawn_gate_reads_only_the_launches(front_untouched):
    from kiro_crew.acp.mcp_spawn_gate_read import through_gateway

    class Handle:
        stub_session_token = "tok"
        _mcp_launches = {"github": [["python3", "-m", STUB_MODULE]]}

    assert through_gateway(Handle(), ("github",)) is True
    Handle._mcp_launches = {}
    assert through_gateway(Handle(), ("github",)) is False


def test_off_the_fingerprint_reads_no_grant(front_untouched):
    from kiro_crew.acp.mcp_projection_fingerprint import projection_fingerprint

    a = projection_fingerprint({"mcpServers": []}, "tok-a")
    assert a == projection_fingerprint({"mcpServers": []}, "tok-b")


def test_off_a_fetch_failure_is_no_reattempt(front_untouched):
    from kiro_crew.acp.mcp_reattempt import start_reattempt_reason

    class Handle:
        stub_session_token = "tok"

    assert start_reattempt_reason("fetch failed", Handle(), "github") == ""


def test_off_a_crewmate_spec_build_reads_no_selection(monkeypatch, off):
    from kiro_crew import worker_mcp_selection
    from kiro_crew.acp.session_mcp_crewmate import _crewmate_worker_spec

    def boom(*_a, **_k):
        raise AssertionError("an off build read the worker MCP selection")

    monkeypatch.setattr(worker_mcp_selection, "narrowed_for_session", boom)
    spec = {"name": "kirocrew", "mcpServers": {}}
    assert _crewmate_worker_spec("kirocrew", spec, "dashboard:chat") is spec


def test_off_a_kas_worker_spec_reads_mains_checkout_first_order(monkeypatch, tmp_path, off):
    from kiro_crew.acp import session_mcp
    from kiro_crew.agent_sdk import worker_session_spec as wss
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS

    def boom(*_a, **_k):
        raise AssertionError("an off read took KAS's projection order")

    main_spec = {"name": "kirocrew", "mcpServers": {"x": {"command": "x"}}}
    monkeypatch.setattr(wss, "_kas_session_spec", boom)
    monkeypatch.setattr(session_mcp, "project_agent_spec", lambda *_a: (main_spec, main_spec))
    monkeypatch.setattr(session_mcp, "agent_spec_snapshot", lambda *_a, **_k: main_spec)
    got = wss.worker_session_spec("kirocrew", ACP_BACKEND_KAS, tmp_path)
    assert isinstance(got, dict) and got.get("mcpServers") == main_spec["mcpServers"]


def test_off_an_app_agent_gets_no_tool_search_loader(monkeypatch, off):
    from kiro_crew.acp import kas_app_loader

    monkeypatch.setattr(kas_app_loader, "registered_by_app", lambda agent, source: True)
    spec = {"name": "app-agent", "tools": ["@some-server"]}
    assert kas_app_loader.with_app_tool_search_loader("app-agent", spec) is spec
    assert kas_app_loader.with_app_tool_search_loader("app-agent", spec, bound=True) is spec
