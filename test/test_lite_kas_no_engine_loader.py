"""``kirocrew-lite`` on KAS is sent without the engine's own loader tools.

KAS gives every session ``load_resource``, ``tool_load`` and ``tool_call`` whatever
its ``tools`` names, and only ``excludedTools`` takes them away
(``agent_sdk.tool_search.kas_engine_loader_survives``). Lite mounts nothing for them
to load, so the KAS template excludes them and a background one-liner carries none
of their definitions. kiro-cli's template, the file on disk, is unchanged.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from kiro_crew.acp.kas_agents import build_kas_custom_agents
from kiro_crew.acp.kas_engine_loader import kas_exclusions
from kiro_crew.agent_discovery import spec_is_toolless
from kiro_crew.agent_materialization import service_agents
from kiro_crew.agent_sdk.tool_search import KAS_ENGINE_LOADER_TOOLS, kas_engine_loader_survives


@pytest.fixture
def lite_kas_spec(monkeypatch: pytest.MonkeyPatch) -> dict:
    from kiro_crew import agent as agent_module

    monkeypatch.setattr(agent_module, "_background_agent_model", lambda: "auto")
    return service_agents.lite_spec_for_kas()


def test_lite_kas_spec_excludes_engine_loader(lite_kas_spec):
    assert lite_kas_spec["excludedTools"] == list(KAS_ENGINE_LOADER_TOOLS)
    assert kas_engine_loader_survives(kas_exclusions(lite_kas_spec)) is False


def test_lite_kas_spec_is_still_toolless(lite_kas_spec):
    assert lite_kas_spec["tools"] == [] and lite_kas_spec["mcpServers"] == {}
    assert spec_is_toolless(lite_kas_spec)


def test_the_wire_entry_carries_the_exclusion(lite_kas_spec):
    entry = build_kas_custom_agents(Path("."), "kirocrew-lite", lite_kas_spec)[0]
    excluded = entry.get("excludedTools")
    assert isinstance(excluded, list)
    for tool in KAS_ENGINE_LOADER_TOOLS:
        assert tool in excluded
    assert kas_engine_loader_survives(excluded) is False


def test_kiro_cli_lite_template_has_no_excluded_tools(monkeypatch):
    from kiro_crew import agent as agent_module

    monkeypatch.setattr(agent_module, "_background_agent_model", lambda: "auto")
    assert "excludedTools" not in service_agents._lite_agent_config()


def test_each_call_builds_a_fresh_exclusion_list(lite_kas_spec):
    lite_kas_spec["excludedTools"].append("mutated")
    assert service_agents.lite_spec_for_kas()["excludedTools"] == list(KAS_ENGINE_LOADER_TOOLS)
