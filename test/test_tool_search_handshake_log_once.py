"""A KAS start states an agent's unchanged MCP Tool Search decision at INFO once.

Every KAS start builds the ``initialize`` request again, and each build logged the
agent's Tool Search decision at INFO. On one install that was 174 lines in 8 hours
for 6 distinct decisions, so nearly every line repeated the one before it for its
agent. The line now goes to INFO the first time an agent meets a decision and to
DEBUG while that decision holds. Another agent, or a changed decision for the same
agent, is said at INFO again. The wire settings are built the same on every start.
"""

from __future__ import annotations

import asyncio
import logging

import pytest

from kiro_crew import verdict_log
from kiro_crew.acp.harness._common import MANDATORY_MCPS_ENV
from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.acp.types import ACP_BACKEND_KAS
from kiro_crew.agent_sdk.tool_search import ToolSearchSettings

LINE = "AcpRuntime handshake: MCP Tool Search"
LOADER = {"tools": ["tool_search", "@kirocrew-core"]}


@pytest.fixture
def start(monkeypatch, caplog):
    """One KAS start's handshake build; returns the wire ``toolSearch`` it sent."""
    from kiro_crew.acp import kas_secret_storage, runtime_spawn_launch

    monkeypatch.delenv(MANDATORY_MCPS_ENV, raising=False)
    monkeypatch.setattr(kas_secret_storage, "persistence_enabled", lambda: False)
    monkeypatch.setattr(
        runtime_spawn_launch,
        "_known_server_tool_names",
        {"kirocrew-core": ["memory_recall", "skill_search"]}.get,
        raising=False,
    )
    caplog.set_level(logging.DEBUG, logger="kiro_crew.acp.runtime")

    def run(agent: str, *, enabled: bool | None = True, spec: dict | None = None) -> dict | None:
        """``enabled=None`` is a runtime given no Tool Search settings at all."""
        rt = AcpRuntime(acp_backend=ACP_BACKEND_KAS)
        rt._agent = agent
        rt._tool_search = None if enabled is None else ToolSearchSettings(enabled, 5, 50_000)
        rt._projected_spawn_spec = lambda: LOADER if spec is None else spec
        caps = asyncio.run(runtime_spawn_launch._handshake_client_capabilities(rt))
        return caps["_meta"]["kiro"]["settings"].get("toolSearch")

    return run


#: Agent names no other test starts, so a runtime another test left running cannot add a record.
LITE_AGENT, WORKER, CONDUCTOR = "b122-lite", "b122-worker", "b122-conductor"


def _levels(caplog) -> list[tuple[str, str]]:
    return [
        (r.levelname, agent)
        for r in caplog.records
        for agent in (LITE_AGENT, WORKER, CONDUCTOR)
        if r.name == "kiro_crew.acp.runtime"
        and r.getMessage().startswith(LINE)
        and f"for agent={agent} " in r.getMessage()
    ]


def test_a_repeated_start_says_the_decision_at_info_once(start, caplog):
    first = start(LITE_AGENT, spec={"tools": ["@kirocrew-core"]})
    second = start(LITE_AGENT, spec={"tools": ["@kirocrew-core"]})
    assert first == second
    assert _levels(caplog) == [("INFO", LITE_AGENT), ("DEBUG", LITE_AGENT)]


def test_another_agent_is_said_at_info(start, caplog):
    start(WORKER)
    start(CONDUCTOR)
    start(WORKER)
    assert _levels(caplog) == [("INFO", WORKER), ("INFO", CONDUCTOR), ("DEBUG", WORKER)]


def test_a_changed_decision_is_said_at_info_again(start, caplog):
    assert start(WORKER)["enabled"] is True
    assert start(WORKER, enabled=False)["enabled"] is False
    assert start(WORKER)["enabled"] is True
    assert _levels(caplog) == [("INFO", WORKER)] * 3


def test_a_start_given_no_tool_search_settings_forgets_the_decision(start, caplog):
    start(WORKER)
    assert start(WORKER, enabled=None) is None
    start(WORKER)
    assert _levels(caplog) == [("INFO", WORKER)] * 2


def test_a_start_that_asks_no_gate_row_forgets_the_engine_loader_pin(start, caplog):
    """A start whose spec grants the loader asks no row, so the next pin is said again."""
    caplog.set_level(logging.DEBUG, logger="kiro_crew.acp.kas_engine_loader")
    loaderless = {"tools": ["@kirocrew-core"]}
    for spec in (loaderless, loaderless, LOADER, loaderless):
        start(LITE_AGENT, spec=spec)
    pins = [
        r.levelname
        for r in caplog.records
        if r.name == "kiro_crew.acp.kas_engine_loader"
        and r.getMessage().endswith(f" pins agent={LITE_AGENT}")
    ]
    assert pins == ["INFO", "DEBUG", "INFO"]


def test_a_new_gateway_process_says_it_again(start, caplog):
    """A gateway restart is a new process with nothing said yet."""
    start(WORKER)
    verdict_log._said.clear()
    start(WORKER)
    assert _levels(caplog) == [("INFO", WORKER)] * 2
