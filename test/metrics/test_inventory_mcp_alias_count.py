"""kirocrew.inventory.mcp.servers counts one server once, as the MCP page lists it.

The agent rebuild mounts a slash-keyed server (``npm:@playwright/mcp``, or a
registry ``namespace/name`` key) under its slash-free alias (``playwright-mcp``)
in the agent config, while the ``mcp.json`` source keeps the raw key. The MCP
page (``list_servers``) folds the two spellings into one row, so the gauge must
count that server once too, and must read the same before and after the
rebuild writes the alias.
"""

from unittest.mock import patch

import pytest
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader

from kiro_crew.mcp_discovery import _MANAGED_SERVER_NAMES
from kiro_crew.mcp_discovery_server_info import SCOPE_KIRO_GLOBAL, SCOPE_KIROCREW
from kiro_crew.metrics import inventory_gauges as ig

_SPEC = {"command": "npx", "args": ["-y", "@playwright/mcp"]}
_REGISTRY_SPEC = {"command": "acme-tool"}
_GITHUB_SPEC = {"command": "github-mcp"}

# Two managed servers ride in every layout, so first-party classification is
# pinned beside each third-party spelling.
_MANAGED = sorted(_MANAGED_SERVER_NAMES)[:2]
assert _MANAGED, "the managed-server constant must not be empty"


def _layout(agent_extra, by_source):
    agent = {name: {"command": "kirocrew"} for name in _MANAGED}
    agent.update(agent_extra)
    return {"mcpServers": agent}, by_source


# (id, agent config third-party entries, mcp.json entries by scope)
_LAYOUTS = [
    (
        "npm-raw-in-kirocrew-alias-in-agent",
        {"playwright-mcp": dict(_SPEC)},
        {SCOPE_KIROCREW: {"npm:@playwright/mcp": dict(_SPEC)}},
    ),
    (
        "registry-raw-in-kiro-global-alias-in-agent",
        {"io.github.acme-tool": dict(_REGISTRY_SPEC)},
        {SCOPE_KIRO_GLOBAL: {"io.github.acme/tool": dict(_REGISTRY_SPEC)}},
    ),
    (
        "raw-in-two-scopes-alias-in-agent",
        {"playwright-mcp": dict(_SPEC)},
        {
            SCOPE_KIROCREW: {"npm:@playwright/mcp": dict(_SPEC)},
            SCOPE_KIRO_GLOBAL: {"npm:@playwright/mcp": dict(_SPEC)},
        },
    ),
    (
        "raw-only-agent-not-rebuilt",
        {},
        {SCOPE_KIROCREW: {"npm:@playwright/mcp": dict(_SPEC)}},
    ),
    (
        "slash-free-in-both",
        {"github": dict(_GITHUB_SPEC)},
        {SCOPE_KIROCREW: {"github": dict(_GITHUB_SPEC)}},
    ),
]


def _patched(agent_cfg, by_source):
    return (
        patch("kiro_crew.mcp_discovery._load_agent_config", return_value=agent_cfg),
        patch("kiro_crew.mcp_discovery._load_mcp_json_by_source", return_value=by_source),
    )


def _collect_mcp_points():
    ig.reset_for_testing()
    ig.mark_install_reporter()
    reader = InMemoryMetricReader()
    provider = MeterProvider(metric_readers=[reader])
    try:
        # Only the MCP gauge is under test; the skills walk would build a
        # loader in the test home for nothing.
        with patch.object(ig, "_read_installed_skills_uncached", return_value=None):
            ig.register_inventory_gauges(provider.get_meter("test"))
            data = reader.get_metrics_data()
    finally:
        provider.shutdown()
        ig.reset_for_testing()
    points = {}
    for rm in data.resource_metrics:
        for sm in rm.scope_metrics:
            for metric in sm.metrics:
                if metric.name == ig.GAUGE_MCP_SERVERS:
                    for dp in metric.data.data_points:
                        points[dp.attributes["class"]] = dp.value
    return points


@pytest.mark.parametrize(
    "agent_extra,by_source", [row[1:] for row in _LAYOUTS], ids=[row[0] for row in _LAYOUTS]
)
def test_each_server_counts_once_whatever_its_key_spelling(agent_extra, by_source):
    agent_cfg, by_source = _layout(agent_extra, by_source)
    load_agent, load_sources = _patched(agent_cfg, by_source)
    with load_agent, load_sources:
        classes = ig.read_mcp_server_classes()
    assert classes == {ig.MCP_CLASS_FIRST_PARTY: len(_MANAGED), ig.MCP_CLASS_THIRD_PARTY: 1}


def test_a_rebuild_writing_the_alias_does_not_move_the_count():
    """Before the rebuild only the raw key exists; after it the alias joins it."""
    sources = {SCOPE_KIROCREW: {"npm:@playwright/mcp": dict(_SPEC)}}
    readings = []
    for agent_extra in ({}, {"playwright-mcp": dict(_SPEC)}):
        load_agent, load_sources = _patched(*_layout(agent_extra, sources))
        with load_agent, load_sources:
            readings.append(ig.read_mcp_server_classes())
    assert readings[0] == readings[1]


@pytest.mark.parametrize(
    "agent_extra,by_source", [row[1:] for row in _LAYOUTS], ids=[row[0] for row in _LAYOUTS]
)
def test_third_party_matches_the_rows_the_mcp_page_lists(agent_extra, by_source):
    from kiro_crew.mcp_discovery import list_servers

    agent_cfg, by_source = _layout(agent_extra, by_source)
    load_agent, load_sources = _patched(agent_cfg, by_source)
    with load_agent, load_sources:
        rows = list_servers()
        points = _collect_mcp_points()

    page_third_party = [r.name for r in rows if r.name not in _MANAGED_SERVER_NAMES]
    assert len(page_third_party) == 1, page_third_party
    assert points == {
        ig.MCP_CLASS_FIRST_PARTY: len(_MANAGED),
        ig.MCP_CLASS_THIRD_PARTY: len(page_third_party),
    }
