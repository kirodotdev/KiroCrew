"""A control-plane tool switched off in the Kiro Crew store, on the Claude Code path.

The MCP page saves a tool switch to ``<data home>/mcp.json``. The spec rebuild
copies no store entry onto Crew's own managed servers, so a tool switched off on
``kirocrew-core`` is in neither source ``session_mcp_disabled_tools`` reads.
``session_mcp_deny_rules``, the Claude Code seed's reader, takes the control
plane's switch-offs from the store for the managed default agent. The shared
set, which every other backend and agent reads, is unchanged.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest
from acp_session_mcp_helpers import agents_dir_fixture  # noqa: F401
from acp_session_mcp_helpers import _by_name, _write_spec

from kiro_crew import agent as agent_mod
from kiro_crew.acp import session_mcp
from kiro_crew.agent_sdk.agent_specs import switched_off_tools
from kiro_crew.providers.mirrors.codex import codex_projection

_SPEC_SERVERS = {
    "kirocrew-core": {"command": "/x"},
    "kirocrew-cron": {"command": "/c"},
    "third": {"command": "/y"},
}
_TOOLS = [f"@{name}" for name in _SPEC_SERVERS]
_BROWSER_OFF = {
    "kirocrew-core": {"command": "/x", "args": ["mcp-core"], "disabledTools": ["browser"]}
}


@pytest.fixture(name="store")
def store_fixture(agents_dir, tmp_path, monkeypatch):
    """Write the Kiro Crew store's ``mcp.json``; no spec holds a switch-off."""
    _write_spec(agents_dir, servers=_SPEC_SERVERS, tools=_TOOLS)
    _write_spec(agents_dir, name="my-agent", servers=_SPEC_SERVERS, tools=_TOOLS)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(agent_mod, "_user_dir", lambda: home)

    def write(servers: object) -> None:
        (home / "mcp.json").write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")

    return write


def test_a_tool_switched_off_on_the_control_plane_becomes_a_deny_rule(store):
    store(_BROWSER_OFF)
    # Only the tool that is off: its siblings on the same server get no rule.
    assert session_mcp.session_mcp_deny_rules("kirocrew") == ["mcp__kirocrew-core__browser"]


def test_both_control_plane_servers_are_read_and_the_sources_union(store, tmp_path):
    store(
        {
            "kirocrew-core": {"disabledTools": ["browser"]},
            "kirocrew-cron": {"disabledTools": ["cron_add"]},
        }
    )
    (tmp_path / "settings-mcp.json").write_text(
        json.dumps({"mcpServers": {"kirocrew-core": {"disabledTools": ["spawn_run"]}}}),
        encoding="utf-8",
    )
    assert session_mcp.session_mcp_deny_rules("kirocrew") == [
        "mcp__kirocrew-core__browser",
        "mcp__kirocrew-core__spawn_run",
        "mcp__kirocrew-cron__cron_add",
    ]


def test_a_tool_that_is_on_gets_no_rule(store):
    store({"kirocrew-core": {"command": "/x"}, "kirocrew-cron": {"disabledTools": []}})
    assert session_mcp.session_mcp_deny_rules("kirocrew") == []


def test_only_control_plane_names_are_taken_from_the_store(store):
    """Any other store entry reaches the spec through the rebuild, a raw key by its
    alias rules; it is not read a second time here."""
    store(
        {
            "kirocrew-work": {"disabledTools": ["work_report"]},
            "third": {"command": "/y", "disabledTools": ["a"]},
            "npm:@playwright/mcp": {"command": "/p", "disabledTools": ["nav"]},
        }
    )
    assert session_mcp.session_mcp_deny_rules("kirocrew") == []


def test_another_agent_keeps_the_tool(store):
    store(_BROWSER_OFF)
    assert session_mcp.session_mcp_deny_rules("my-agent") == []
    assert session_mcp.session_mcp_deny_rules(None) == []


def test_the_shared_set_does_not_read_the_store(store):
    """Cron's script proxy, KAS, pi and codex read this set, not the deny rules."""
    store({**_BROWSER_OFF, "third": {"command": "/y", "disabledTools": ["a"]}})
    assert session_mcp.session_mcp_disabled_tools("kirocrew") == frozenset()
    assert switched_off_tools({"mcpServers": dict(_SPEC_SERVERS)}) == frozenset()
    projection = session_mcp.session_mcp_projection("kirocrew")
    assert projection.disabled_tools == frozenset()
    assert projection.restricted == frozenset()


def test_codex_still_mounts_a_server_with_one_tool_off_in_the_store(store):
    """codex has no per-tool deny, so a server in its restricted set is withheld
    whole. A store switch-off puts no server there, managed or not."""
    store(
        {
            **_BROWSER_OFF,
            "kirocrew-dashboard": {"disabledTools": ["member_dispatch"]},
            "third": {"command": "/y", "disabledTools": ["a"]},
        }
    )
    projection = codex_projection("kirocrew")
    assert "third" in _by_name(projection.params["mcpServers"])
    assert projection.restricted_servers == frozenset()
    assert projection.denied_tools == frozenset()
    assert "third" not in dict(projection.withheld_servers)


@pytest.mark.parametrize(
    "servers",
    [
        ["kirocrew-core"],
        {"kirocrew-core": "mcp-core"},
        {"kirocrew-core": {"disabledTools": "browser"}},
        {"kirocrew-core": {"disabledTools": [3, "", None]}},
    ],
)
def test_a_malformed_store_adds_no_rule_and_never_raises(store, servers):
    store(servers)
    assert session_mcp.session_mcp_deny_rules("kirocrew") == []


def test_an_absent_or_unreadable_store_adds_no_rule_and_the_bad_read_is_logged(
    store, monkeypatch, caplog
):
    """Deliberate: a store that cannot be read is treated like an absent one, as the
    spec and the global settings file are. The bad read is logged, never silent."""
    path = agent_mod._user_dir() / "mcp.json"

    def logged() -> list[str]:
        return [r.getMessage() for r in caplog.records if r.name == "kiro_crew.user_json"]

    with caplog.at_level(logging.WARNING, logger="kiro_crew.user_json"):
        assert not path.exists()
        assert session_mcp.session_mcp_deny_rules("kirocrew") == []
        assert logged() == []

        store(_BROWSER_OFF)
        assert session_mcp.session_mcp_deny_rules("kirocrew") == ["mcp__kirocrew-core__browser"]
        assert logged() == []

        path.write_text("{not json", encoding="utf-8")
        assert session_mcp.session_mcp_deny_rules("kirocrew") == []
        assert [str(path) in line for line in logged()] == [True]

        caplog.clear()
        store(_BROWSER_OFF)
        read_bytes = Path.read_bytes

        def held(self: Path) -> bytes:
            if self == path:
                raise PermissionError("held by another process")
            return read_bytes(self)

        monkeypatch.setattr(Path, "read_bytes", held)
        assert session_mcp.session_mcp_deny_rules("kirocrew") == []
        assert [str(path) in line for line in logged()] == [True]


def test_a_data_home_that_cannot_be_resolved_adds_no_rule_and_never_raises(store, monkeypatch):
    store(_BROWSER_OFF)

    def refuse() -> None:
        raise OSError("data home unavailable")

    monkeypatch.setattr(agent_mod, "_user_dir", refuse)
    assert session_mcp.session_mcp_deny_rules("kirocrew") == []
