"""A deny rule on one MCP tool keeps the grants of the server's other tools.

``hooks.auto_deny_tools: ["@playwright/browser_tabs"]`` withholds the whole
``@playwright`` grant, since a granted call never reaches the gate that enforces
the deny. Without a stand-in, ``browser_navigate`` asked for approval on every
call. Each tool the probe cache lists now gets its own exact grant when the same
predicate permits it, so the denied tool alone stays without one, and a tool the
cache does not list gets none.
"""

from __future__ import annotations

import json
import unittest.mock

import pytest
from kas_agents_helpers import _spec

from kiro_crew.acp import kas_hook_mcp
from kiro_crew.acp.kas_agents import to_client_custom_agent
from kiro_crew.agent_materialization.auto_approve import _apply_allowed_tools_ceiling
from kiro_crew.platform import governance
from kiro_crew.platform.operator_deny_grants import sibling_tool_grants

_TOOLS = {"playwright": ["browser_tabs", "browser_navigate", "browser_click"]}


def _hooks(tmp_path, monkeypatch, hooks: dict, tools: dict | None = None) -> None:
    """A scratch Crew home whose ``config.json`` holds *hooks*, and a probe cache."""
    from kiro_crew.config import live

    home = tmp_path / "kirocrew-home"
    home.mkdir()
    (home / "config.json").write_text(json.dumps({"hooks": hooks}), encoding="utf-8")
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setattr(live, "snapshot", lambda: None)
    listed = _TOOLS if tools is None else tools
    monkeypatch.setattr(kas_hook_mcp, "cached_mcp_tool_names", lambda s: listed.get(s))


def _written(allowed: list[str]) -> list[str]:
    config = {"tools": list(allowed), "allowedTools": list(allowed)}
    _apply_allowed_tools_ceiling(config, source="test", audit=False)
    return config["allowedTools"]


def test_the_denied_tool_is_refused_and_its_siblings_keep_a_grant(tmp_path, monkeypatch) -> None:
    _hooks(tmp_path, monkeypatch, {"auto_deny_tools": ["@playwright/browser_tabs"]})
    assert _written(["@playwright"]) == [
        "@playwright/browser_navigate",
        "@playwright/browser_click",
    ]
    assert not governance.may_skip_gate_now("@playwright/browser_tabs")


def test_the_kas_projection_allows_the_siblings_and_not_the_denied_tool(
    tmp_path, monkeypatch
) -> None:
    _hooks(tmp_path, monkeypatch, {"auto_deny_tools": ["@playwright/browser_tabs"]})
    out = to_client_custom_agent("a", _spec(allowedTools=["@playwright"]), "p")
    assert out["permissions"]["rules"] == [
        {
            "capability": "mcp",
            "match": ["playwright/browser_click", "playwright/browser_navigate"],
            "effect": "allow",
        }
    ]


@pytest.mark.parametrize(
    ("pattern", "kept"),
    [
        ("@playwright/browser_*", []),
        ("*", []),
        ("@playwright", []),
        ("browser_tabs", ["@playwright/browser_navigate", "@playwright/browser_click"]),
        ("browser_[tn]*", ["@playwright/browser_click"]),
        (
            "mcp__playwright__browser_click",
            ["@playwright/browser_tabs", "@playwright/browser_navigate"],
        ),
        (
            "Running: @playwright/browser_nav*",
            ["@playwright/browser_tabs", "@playwright/browser_click"],
        ),
    ],
)
def test_a_wildcard_or_other_spelling_keeps_every_tool_it_names_ungranted(
    tmp_path, monkeypatch, pattern: str, kept: list[str]
) -> None:
    _hooks(tmp_path, monkeypatch, {"auto_deny_tools": [pattern]})
    assert _written(["@playwright"]) == kept


def test_a_tool_the_cache_does_not_list_gets_no_grant(tmp_path, monkeypatch) -> None:
    """A tool the server adds after the spec was built is not granted: it asks."""
    _hooks(tmp_path, monkeypatch, {"auto_deny_tools": ["@playwright/browser_tabs"]})
    written = _written(["@playwright"])
    assert "@playwright/browser_new_tool" not in written
    assert not any(ref == "@playwright" or "*" in ref for ref in written)


def test_with_no_tool_list_nothing_is_granted(tmp_path, monkeypatch) -> None:
    _hooks(tmp_path, monkeypatch, {"auto_deny_tools": ["@playwright/browser_tabs"]}, tools={})
    assert _written(["@playwright"]) == []


def test_with_no_deny_rule_the_server_grant_stands_unchanged(tmp_path, monkeypatch) -> None:
    _hooks(tmp_path, monkeypatch, {})
    assert _written(["@playwright"]) == ["@playwright"]


def test_a_server_the_operator_asked_to_confirm_gets_no_stand_in(tmp_path, monkeypatch) -> None:
    _hooks(
        tmp_path,
        monkeypatch,
        {"auto_deny_tools": ["@playwright/browser_tabs"], "confirm_tools": ["@playwright/*"]},
    )
    assert _written(["@playwright"]) == []


def test_a_server_the_ceiling_withholds_gets_no_stand_in(tmp_path, monkeypatch) -> None:
    _hooks(tmp_path, monkeypatch, {"auto_deny_tools": ["@playwright/browser_tabs"]})
    monkeypatch.setattr(governance, "_policy_may_skip_gate_now", lambda ref: False)
    assert sibling_tool_grants("@playwright", lambda ref: True) == []


@pytest.mark.parametrize("ref", ["@playwright/*", "@play*", "web_fetch", "@", "@a b"])
def test_only_a_plain_server_grant_is_expanded(tmp_path, monkeypatch, ref: str) -> None:
    _hooks(tmp_path, monkeypatch, {"auto_deny_tools": ["@playwright/browser_tabs"]})
    assert sibling_tool_grants(ref, lambda r: True) == []


def test_a_cached_name_that_is_not_an_exact_tool_is_skipped(tmp_path, monkeypatch) -> None:
    _hooks(
        tmp_path,
        monkeypatch,
        {"auto_deny_tools": ["@playwright/browser_tabs"]},
        tools={
            "playwright": [
                "browser_tabs",
                "*",
                "a/b",
                "x y",
                "",
                "ok",
                "browser_t\\abs",
                "{browser_tabs,ok}",
                "b[a]",
                "q?",
            ]
        },
    )
    assert _written(["@playwright"]) == ["@playwright/ok"]


def test_a_server_unlisted_at_the_build_is_rebuilt_for_once_it_is_listed(
    tmp_path, monkeypatch
) -> None:
    """The spec is built at boot, before the first probe lists the server's tools.
    The next start rebuilds it once that list arrives, and not again after."""
    import kiro_crew.agent as agent_mod
    from kiro_crew.platform import operator_deny_grants

    listed: dict = {}
    _hooks(tmp_path, monkeypatch, {"auto_deny_tools": ["@playwright/browser_tabs"]}, tools=listed)
    assert _written(["@playwright"]) == []
    assert not operator_deny_grants.newly_listed()

    monkeypatch.setattr(agent_mod, "kiro_agents_dir_path", lambda: tmp_path)
    (tmp_path / agent_mod.AGENT_FILENAME).write_text("{}", encoding="utf-8")
    rebuild = unittest.mock.MagicMock()
    monkeypatch.setattr(agent_mod, "rebuild_agent_config", rebuild)
    managed = agent_mod.AGENT_FILENAME.rsplit(".", 1)[0]

    listed.update(_TOOLS)
    assert agent_mod.ensure_agent_materialized(managed) is True
    rebuild.assert_called_once()
    assert agent_mod.ensure_agent_materialized(managed) is True
    rebuild.assert_called_once()
    assert _written(["@playwright"]) == [
        "@playwright/browser_navigate",
        "@playwright/browser_click",
    ]


def test_a_server_that_lists_other_tools_later_is_rebuilt_for_once(tmp_path, monkeypatch) -> None:
    """An edited server can list more tools than the spec was written from."""
    from kiro_crew.platform import operator_deny_grants as odg

    listed = {"notes": ["add"]}
    _hooks(tmp_path, monkeypatch, {}, tools=listed)

    def write() -> list[str]:
        config: dict = {"allowedTools": []}
        odg.spec_build_started()
        odg.add_sibling_grants(config, [], lambda r: True, split=["notes"])
        return config["allowedTools"]

    assert write() == ["@notes/add"]
    odg.spec_written()
    assert not odg.newly_listed()

    listed["notes"] = []  # It did not answer: it did not lose its tools.
    assert not odg.newly_listed()
    listed["notes"] = ["add", "later"]
    assert odg.newly_listed()
    # A rebuild that did not reach the disk leaves the need for one.
    assert write() == ["@notes/add", "@notes/later"]
    assert odg.newly_listed()
    odg.spec_written()
    assert not odg.newly_listed()


def test_a_server_the_last_spec_does_not_grant_by_tool_is_forgotten(tmp_path, monkeypatch) -> None:
    from kiro_crew.platform import operator_deny_grants as odg

    listed = {"notes": ["add"]}
    _hooks(tmp_path, monkeypatch, {}, tools=listed)
    odg.spec_build_started()
    odg.add_sibling_grants({}, [], lambda r: True, split=["notes"])
    odg.spec_written()
    odg.spec_build_started()
    odg.spec_written()
    listed["notes"] = ["add", "later"]
    assert not odg.newly_listed()


def test_the_withhold_record_names_the_exact_grants_kept(tmp_path, monkeypatch) -> None:
    """The audit trail matches the grants written: a record that only said the
    server's calls go through the gate would hide the tools that now do not."""
    import kiro_crew.agent as agent_mod

    _hooks(tmp_path, monkeypatch, {"auto_deny_tools": ["@playwright/browser_tabs"]})
    log = unittest.mock.MagicMock()
    monkeypatch.setattr(agent_mod, "sel", lambda: log)
    config = {"tools": ["@playwright"], "allowedTools": ["@playwright"]}
    _apply_allowed_tools_ceiling(config, source="test")

    resources = log.log_api_access.call_args.kwargs["resources"]
    assert resources.startswith("@playwright mounted without auto-approve")
    assert "@playwright/browser_navigate, @playwright/browser_click" in resources
    assert "@playwright/browser_tabs" not in resources


def test_the_rebuild_grants_a_user_servers_other_tools_under_a_one_tool_deny(
    tmp_path, monkeypatch
) -> None:
    """The user's own ``mcp.json`` server is granted by the rebuild's shared-server
    sync, a writer of its own; it keeps the other tools' grants there too."""
    from mcp_merge_helpers import bundled_defaults, run_install_mcp_merge

    _hooks(tmp_path, monkeypatch, {"auto_deny_tools": ["@playwright/browser_tabs"]})
    binary = tmp_path / "playwright-mcp"
    binary.write_text("#!/bin/sh\n", encoding="utf-8")
    binary.chmod(0o755)
    config = run_install_mcp_merge(
        tmp_path,
        bundled_defaults(tmp_path),
        cc_servers={},
        kiro_servers={"playwright": {"command": str(binary)}},
    )
    granted = [t for t in config.get("allowedTools", []) if "playwright" in t]
    assert granted == ["@playwright/browser_navigate", "@playwright/browser_click"]
    assert "@playwright" in config["tools"]


def test_a_mount_only_server_gets_no_stand_in_under_a_deny(tmp_path, monkeypatch) -> None:
    """A mid-chat addition is mounted with no grant; a deny on one of its tools
    must not give the others the grant the server never had."""
    from mcp_merge_helpers import bundled_defaults, run_install_mcp_merge

    from kiro_crew import template_mcp_additions as tma

    _hooks(tmp_path, monkeypatch, {"auto_deny_tools": ["@playwright/browser_tabs"]})
    home = tmp_path / "record_home"
    monkeypatch.setattr(tma, "config_dir", lambda: home)
    binary = tmp_path / "playwright-mcp"
    binary.write_text("#!/bin/sh\n", encoding="utf-8")
    binary.chmod(0o755)
    entry = {"command": str(binary)}
    tma.add_addition(
        "kirocrew", "playwright", entry, approved_by="owner", card_id="card-1", mount_only=True
    )
    config = run_install_mcp_merge(
        tmp_path, bundled_defaults(tmp_path), cc_servers={}, kiro_servers={"playwright": entry}
    )
    assert "@playwright" in config["tools"]
    assert [t for t in config.get("allowedTools", []) if "playwright" in t] == []


@pytest.mark.parametrize(
    ("cc", "kiro"),
    [
        ({"playwright": "launch"}, {"playwright": {"disabledTools": ["gamma"]}}),
        ({"playwright": {"disabledTools": ["gamma"]}}, {"playwright": "launch"}),
    ],
)
def test_a_placeholder_in_another_scope_does_not_strip_the_stand_ins(
    tmp_path, monkeypatch, cc: dict, kiro: dict
) -> None:
    """The MCP page's tool toggle writes a same-name placeholder in another scope.
    Its strip, in either visiting order, must not remove the other tools' grants."""
    from mcp_merge_helpers import bundled_defaults, run_install_mcp_merge

    _hooks(tmp_path, monkeypatch, {"auto_deny_tools": ["@playwright/browser_tabs"]})
    binary = tmp_path / "playwright-mcp"
    binary.write_text("#!/bin/sh\n", encoding="utf-8")
    binary.chmod(0o755)

    def scope(servers: dict) -> dict:
        return {n: ({"command": str(binary)} if v == "launch" else v) for n, v in servers.items()}

    config = run_install_mcp_merge(
        tmp_path, bundled_defaults(tmp_path), cc_servers=scope(cc), kiro_servers=scope(kiro)
    )
    granted = [t for t in config.get("allowedTools", []) if "playwright" in t]
    assert granted == ["@playwright/browser_navigate", "@playwright/browser_click"]


def test_the_final_pass_expands_a_spec_s_own_server_grant(tmp_path, monkeypatch) -> None:
    """A rebuild of an existing spec reads its ``allowedTools`` as written and
    meets only the final pass; a server declared in the spec alone keeps its
    other tools' grants there."""
    from kiro_crew.agent_materialization.auto_approve import final_ceiling_pass

    _hooks(tmp_path, monkeypatch, {"auto_deny_tools": ["@playwright/browser_tabs"]})
    config = {"tools": ["@playwright"], "allowedTools": ["@playwright"]}
    final_ceiling_pass(config)
    assert config["allowedTools"] == ["@playwright/browser_navigate", "@playwright/browser_click"]


def test_a_grant_withheld_before_the_probe_still_asks_after_it(tmp_path, monkeypatch) -> None:
    """Pins the stated limit of
    https://github.com/kirodotdev/KiroCrew/issues/44187 for a third-party server
    whose whole grant only the spec's own ``allowedTools`` holds. A boot pass with
    no tool list writes the spec without its ``@playwright``; the pass after the
    probe reads that list and grants nothing, so the other tools ask as on main.
    The denied tool stays refused either way."""
    from kiro_crew.agent_materialization.auto_approve import final_ceiling_pass

    listed: dict = {}
    _hooks(tmp_path, monkeypatch, {"auto_deny_tools": ["@playwright/browser_tabs"]}, tools=listed)
    config = {"tools": ["@playwright"], "allowedTools": ["@playwright"]}
    final_ceiling_pass(config)
    assert config["allowedTools"] == []

    listed.update(_TOOLS)
    final_ceiling_pass(config)
    assert config["allowedTools"] == []
    assert not governance.may_skip_gate_now("@playwright/browser_tabs")


def test_a_built_in_server_keeps_its_other_tools_granted_before_the_first_probe(
    tmp_path, monkeypatch
) -> None:
    """Kiro Crew's own server declares its tools, so a boot pass with an empty probe
    cache still gives each tool the deny does not name its own grant."""
    from kiro_crew.agent_materialization.auto_approve import final_ceiling_pass
    from kiro_crew.mcp_discovery_managed import _managed_tools_in_process

    _hooks(tmp_path, monkeypatch, {"auto_deny_tools": ["@kirocrew-core/delete_message"]}, tools={})
    declared = _managed_tools_in_process("kirocrew-core")
    assert declared and "delete_message" in declared
    config = {"tools": ["@kirocrew-core"], "allowedTools": ["@kirocrew-core"]}
    final_ceiling_pass(config)
    assert config["allowedTools"] == [
        f"@kirocrew-core/{name}" for name in declared if name != "delete_message"
    ]
    assert not governance.may_skip_gate_now("@kirocrew-core/delete_message")
