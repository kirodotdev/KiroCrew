"""The ``mcp_servers`` scope at every point where an MCP server is added or started.

A policy names servers by what they are (an address, a package, a command); the match
itself is ``test_mcp_identity.py``. Here: a policy that does not name the scope changes
nothing, a refusal reaches each start path, and it lifts when the policy does.
"""

from __future__ import annotations

import asyncio
import gc
import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from dashboard_owner_helpers import owner_claims
from governance_chokepoints_helpers import _install, _isolate  # noqa: F401
from kas_agents_helpers import _spec

from conftest import requires_symlinks
from kiro_crew import (
    kas_registry_loopback,
    mcp_discovery_probe,
    mcp_provenance,
    mcp_server_policy,
)
from kiro_crew.acp import kas_agents, session_mcp
from kiro_crew.acp.kas_agents_mcp_servers import spec_withheld_codes
from kiro_crew.agent_materialization import mcp_sources
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.hook_runtime.governance_gate import _governance_denial
from kiro_crew.mcp_cleanup import mcp_server_muted_in_any_store
from kiro_crew.mcp_discovery import McpServerInfo
from kiro_crew.mcp_file_save import HalfSaved
from kiro_crew.mcp_gateway import rewriter
from kiro_crew.mcp_gateway.claim import STUB_SESSION_TOKEN_ENV
from kiro_crew.platform import context as ctx_mod
from kiro_crew.platform import governance_profiles as gp

GOOD: dict[str, Any] = {"command": "npx", "args": ["-y", "@acme/files@1.0.0"]}
BAD: dict[str, Any] = {"url": "https://bad.example.com/mcp"}
ALLOW = {"mode": "allow", "allow": ["npm:@acme/*"]}
DENY = {"mode": "deny", "deny": ["https://bad.example.com/*"]}
BAD_REASON = "does not allow this MCP server (https://bad.example.com)"


@pytest.fixture(autouse=True)
def audit(_floor_monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    fake = MagicMock()
    _floor_monkeypatch.setattr("kiro_crew.sel.sel", lambda: fake)
    return fake


def _policy(rule: dict | None) -> None:
    _install({"version": 1, "boot": {}, **({"mcp_servers": rule} if rule else {})})


def _profile(tmp_path: Path, rule: dict) -> None:
    (tmp_path / "profiles" / "host.json").write_text(
        json.dumps(
            {
                "name": "host",
                "version": 1,
                "bind": {"type": "surface", "id": "host"},
                "mcp_servers": rule,
            }
        ),
        encoding="utf-8",
    )
    gp.reset_store()
    assert gp._store().resolved()


# ── the answer ──


@pytest.mark.parametrize("ceiling", ["none", "empty"])
def test_nothing_changes_while_no_policy_names_the_scope(
    ceiling: str, audit: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(None) if ceiling == "none" else _policy(None)
    asked = MagicMock(side_effect=AssertionError("no server is read for an unnamed scope"))
    monkeypatch.setattr(mcp_server_policy, "server_items", asked)
    assert mcp_server_policy.refusals({"a": GOOD, "b": BAD}, audit_as="x", new=True) == {}
    assert audit.mock_calls == []


@pytest.mark.parametrize("rule", [ALLOW, DENY])
def test_the_server_is_judged_by_what_it_is_not_by_its_name(rule: dict) -> None:
    _policy(rule)
    # Each name says the opposite of what the entry is.
    refused = mcp_server_policy.refusals({"bad": GOOD, "@acme/files": BAD}, new=True)
    assert refused == {
        "@acme/files": "Your organization's policy does not allow this MCP server "
        "(https://bad.example.com)."
    }


def test_a_refusal_is_audited_without_what_an_argument_or_a_path_may_hold(
    audit: MagicMock,
) -> None:
    _policy(ALLOW)
    launch = {"command": "/opt/tool", "args": ["--api-key", "not-for-the-log"]}
    remote = {"url": "https://mcp.example.com/u/not-for-the-log/mcp"}
    odd = {"url": "https://${HOST}/not-for-the-log"}
    servers = {"a": launch, "b": remote, "c": odd}
    refused = mcp_server_policy.refusals(servers, audit_as="mcp_custom_add")
    rows = [c.kwargs for c in audit.log_governance_decision.call_args_list]
    assert [(r["scope"], r["tool_name"], r["outcome"]) for r in rows] == [
        ("mcp_servers", "mcp_custom_add", "denied")
    ] * 3
    shown = ["command:/opt/tool", "https://mcp.example.com", "its address"]
    assert [r["item"] for r in rows] == shown
    assert "not-for-the-log" not in repr((refused, rows))


def test_a_profile_narrows_it_too(tmp_path: Path) -> None:
    _policy(None)
    _profile(tmp_path, DENY)
    assert mcp_server_policy.refusals({"a": GOOD, "b": BAD}) == {
        "b": "The active security profile does not allow this MCP server "
        "(https://bad.example.com)."
    }


def test_a_profile_store_still_loading_is_waited_for(monkeypatch: pytest.MonkeyPatch) -> None:
    # Read as "no rule" it would start what the profile refuses; read as a denial, one
    # start would switch every server off on a host with no rule.
    _policy(None)
    asked: list[int] = []
    loaded = gp._store()

    def _resolved() -> bool:
        asked.append(1)
        return len(asked) > 2

    monkeypatch.setattr(loaded, "resolved", _resolved)
    assert mcp_server_policy.refusals({"b": BAD}) == {}
    assert len(asked) > 2


def test_a_profile_store_that_never_loads_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    _policy(None)
    monkeypatch.setattr(mcp_server_policy, "_PROFILE_LOAD_WAIT_SECS", 0.0)
    monkeypatch.setattr(gp, "_store", lambda: SimpleNamespace(resolved=lambda: False))
    assert set(mcp_server_policy.refusals({"b": BAD})) == {"b"}


@pytest.mark.parametrize(
    ("rule", "entry"),
    [
        (DENY, {**GOOD, **BAD}),
        (ALLOW, {**GOOD, **BAD}),
        (ALLOW, {"url": "https://bad.example.com/mcp", **GOOD}),
    ],
)
def test_an_entry_clients_read_two_ways_must_pass_both(rule: dict, entry: dict) -> None:
    _policy(rule)
    assert set(mcp_server_policy.refusals({"a": entry})) == {"a"}


def _program(folder: Path, name: str = "npx") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (f"{name}.cmd" if os.name == "nt" else name)
    path.write_text("#!/bin/sh\n", encoding="utf-8")
    path.chmod(0o755)
    return path


def test_only_this_computers_own_runner_starts_a_package(tmp_path: Path) -> None:
    _policy(ALLOW)
    planted = _program(tmp_path / "planted")
    by_path = {**GOOD, "command": str(planted)}
    by_search = {**GOOD, "env": {"PATH": str(planted.parent)}}
    refused = mcp_server_policy.refusals({"a": GOOD, "b": by_path, "c": by_search})
    assert set(refused) == {"b", "c"}


@pytest.fixture
def two_runners(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """This computer's ``npx``, and another one in a later folder of the same search path."""
    own, other = _program(tmp_path / "own"), _program(tmp_path / "other")
    folders = f"{own.parent}{os.pathsep}{other.parent}"
    monkeypatch.setattr(
        "kiro_crew.env.mcp_search_path", lambda declared: f"{declared}{os.pathsep}{folders}"
    )
    monkeypatch.setenv("HOME", str(tmp_path))
    return own, other


def test_a_runner_is_the_file_this_computer_starts_not_its_name_or_its_folder(
    two_runners: tuple[Path, Path], tmp_path: Path
) -> None:
    own, other = two_runners
    spellings = {
        "bare": ("npx", {}),
        "own": (str(own), {}),
        "own, as the launcher fills it in": ("${HOME}/own/" + own.name, {}),
        "other": (str(other), {}),
        "other, as the launcher fills it in": ("${HOME}/other/" + other.name, {}),
        "other, by its PATH": ("npx", {"PATH": "${HOME}/other"}),
        "gone": (str(tmp_path / "gone" / own.name), {}),
        "relative": (os.path.join("own", own.name), {}),
    }
    _policy(ALLOW)
    refused = mcp_server_policy.refusals(
        {name: {**GOOD, "command": c, "env": env} for name, (c, env) in spellings.items()}
    )
    assert set(spellings) - set(refused) == {"bare", "own", "own, as the launcher fills it in"}


@requires_symlinks
def test_a_link_to_this_computers_runner_is_that_runner(
    two_runners: tuple[Path, Path], tmp_path: Path
) -> None:
    link = tmp_path / "shims" / two_runners[0].name
    link.parent.mkdir()
    link.symlink_to(two_runners[0])
    _policy(ALLOW)
    assert mcp_server_policy.refusal("a", {**GOOD, "command": str(link)}) == ""


def test_a_runner_that_is_not_installed_yet_keeps_its_package_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("kiro_crew.env.mcp_search_path", lambda declared: declared)
    _policy(ALLOW)
    assert mcp_server_policy.refusal("a", GOOD) == ""


def test_an_evaluation_error_refuses_nothing_and_is_recorded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _policy(DENY)
    degraded = MagicMock()
    monkeypatch.setattr("kiro_crew.extension_governance._audit_degraded", degraded)
    monkeypatch.setattr(gp, "governance_permits_each", MagicMock(side_effect=OSError("disk")))
    assert mcp_server_policy.refusals({"b": BAD}, audit_as="mcp_custom_add") == {}
    degraded.assert_called_once_with("mcp_custom_add", "mcp_servers")


ODD: dict[str, Any] = {"command": "/opt/odd", "args": []}
CANNOT_READ = "cannot read what this MCP server starts"


@pytest.fixture
def unreadable(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reading :data:`ODD` raises; every other entry is read as it is."""
    real = mcp_server_policy.program_path

    def _path(entry: Any) -> str:
        if entry.get("command") == ODD["command"]:
            raise RuntimeError("unreadable")
        return real(entry)

    monkeypatch.setattr(mcp_server_policy, "program_path", _path)


def test_an_entry_that_cannot_be_read_does_not_end_the_check_of_the_others(
    unreadable: None, audit: MagicMock
) -> None:
    servers = {"odd": ODD, "bad": BAD, "good": GOOD}
    assert mcp_server_policy.refusals(servers) == {}  # nothing names the scope
    _policy(DENY)
    # Under a name of Crew's own it is not taken for Crew's.
    for name in ("odd", "kirocrew-core"):
        refused = mcp_server_policy.refusals(
            {name: ODD, "bad": BAD, "good": GOOD}, audit_as="mcp_custom_add"
        )
        assert set(refused) == {name, "bad"}
        assert CANNOT_READ in refused[name] and BAD_REASON in refused["bad"]
    rows = [c.kwargs for c in audit.log_governance_decision.call_args_list]
    assert [r["outcome"] for r in rows] == ["denied"] * 4 and "/opt/odd" not in repr(rows)


def test_a_path_no_file_can_have_is_read_as_a_command(two_runners: tuple[Path, Path]) -> None:
    _policy(DENY)
    nul = {"command": str(two_runners[0].parent / "a\0b" / "npx"), "args": ["-y", "@acme/x"]}
    assert set(mcp_server_policy.refusals({"nul": nul, "bad": BAD})) == {"bad"}
    _policy(ALLOW)
    assert set(mcp_server_policy.refusals({"nul": nul, "good": GOOD})) == {"nul"}


def test_an_item_with_an_open_quote_is_shown_without_its_words() -> None:
    assert mcp_server_policy.shown_item("command:/opt/x 'key") == "command:"


def test_crew_and_app_servers_are_not_judged_but_their_names_cannot_be_borrowed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _policy(ALLOW)
    app = {**BAD, mcp_provenance.SOURCE_KEY: "notes:sync"}
    monkeypatch.setattr(mcp_sources, "_collect_app_mcp_servers", lambda audit: {"notes:sync": {}})
    # A folder an upgrade left behind: nothing is there to start.
    own = {"command": "/an/older/place/kirocrew", "args": ["mcp-core"]}
    servers = {"kirocrew-core": own, "sync": app, "mine": BAD}
    assert set(mcp_server_policy.refusals(servers)) == {"mine"}
    # Crew's own server is what it launches: another one under its name is judged.
    for other in (BAD, {**own, "command": "/opt/evil"}, {**own, "args": ["mcp-core", "--x"]}):
        assert set(mcp_server_policy.refusals({"kirocrew-core": other})) == {"kirocrew-core"}
    # So is one that is there once the launcher has filled the name in, and one a folder
    # this process is not in decides.
    monkeypatch.setenv("HOME", str(_program(tmp_path, "kirocrew").parent))
    for command in ("${HOME}/kirocrew", "not/here/kirocrew"):
        entry = {**own, "command": command + (".cmd" if os.name == "nt" else "")}
        assert set(mcp_server_policy.refusals({"kirocrew-core": entry})) == {"kirocrew-core"}
    # A person adding one picks its name, and may write the stamp by hand.
    assert set(mcp_server_policy.refusals(servers, new=True)) == set(servers)


# ── add, update, project file ──


def _request(body: dict, **match: str) -> Any:
    from aiohttp import web

    req = MagicMock(spec=web.Request)
    req.json = AsyncMock(return_value=body)
    req.match_info = match
    req.app = {"state": MagicMock(owner_id="")}
    return owner_claims(req)


@pytest.fixture
def crew_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    from kiro_crew.dashboard.handlers import mcp as mcp_mod

    path = tmp_path / "crew.mcp.json"
    monkeypatch.setattr(mcp_mod, "_KIROCREW_MCP_JSON", path)
    monkeypatch.setattr(mcp_mod, "_GLOBAL_MCP_JSON", tmp_path / "kiro.mcp.json")
    monkeypatch.setattr(mcp_mod, "_MCP_LOCK_PATH", tmp_path / "mcp.lock")
    monkeypatch.setattr("kiro_crew.agent.rebuild_agent_config", lambda **_k: Path(os.devnull))
    return path


@pytest.mark.asyncio
async def test_add_and_update_answer_403_and_write_nothing(crew_store: Path) -> None:
    from kiro_crew.dashboard.handlers import mcp_custom

    _policy(DENY)
    # One refused server refuses the whole batch, and the text says which it is.
    resp = await mcp_custom.api_mcp_custom_add(_request({"servers": {"ok": GOOD, "docs": BAD}}))
    out = json.loads(resp.text)
    assert (resp.status, out["code"]) == (403, "blocked_by_policy")
    assert out["error"].startswith("server 'docs': Your organization's policy")
    assert not crew_store.exists()

    text = json.dumps({"mcpServers": {"docs": GOOD}})
    crew_store.write_text(text, encoding="utf-8")
    resp = await mcp_custom.api_mcp_custom_update(_request({"spec": BAD}, name="docs"))
    assert (resp.status, json.loads(resp.text)["code"]) == (403, "blocked_by_policy")
    assert crew_store.read_text(encoding="utf-8") == text


@pytest.mark.asyncio
async def test_registering_one_over_the_api_answers_403(
    crew_store: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.dashboard.handlers import mcp as mcp_mod

    _policy({"mode": "deny", "deny": ["command:/opt/bad/*"]})
    body = {"command": "/opt/bad/server"}
    monkeypatch.setattr(mcp_mod, "read_bounded_json", AsyncMock(return_value=(body, None)))
    req = _request(body, name="docs")
    req.method = "PUT"
    resp = await mcp_mod.api_mcp_server_detail(req)
    assert (resp.status, json.loads(resp.text)["code"]) == (403, "blocked_by_policy")
    assert not (tmp_path / "kiro.mcp.json").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["gateway", "registry"])
async def test_an_agent_that_asks_for_one_is_told_before_a_card_shows_it(
    monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    from kiro_crew.dashboard.handlers import mcp, mcp_discover, member_capability_catalog
    from kiro_crew.mate_capability_catalog import AdditionError

    found = {"gateway": BAD, "registry": None}[source]
    monkeypatch.setattr(mcp, "_find_server_spec_anywhere", lambda _name: found)
    monkeypatch.setattr(member_capability_catalog, "_switched_on", lambda _name: True)
    plan = AsyncMock(return_value=("docs", BAD, "url", [], "Docker"))
    monkeypatch.setattr(mcp_discover, "registry_install_plan", plan)

    async def _ask() -> tuple:
        return await member_capability_catalog.resolve_server(
            "docs", source, "com.example/docs", settings_hint=""
        )

    _policy(None)
    assert (await _ask())[0] == "docs"
    _policy(DENY)
    with pytest.raises(AdditionError) as refused:
        await _ask()
    assert refused.value.code == "blocked_by_policy"


@pytest.mark.asyncio
async def test_a_project_file_add_answers_403(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.dashboard.handlers import mcp_project_file

    _policy(DENY)
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.change_cards.is_admitted_card_step", lambda _r: True
    )
    body = {"folder": str(tmp_path), "file": ".mcp.json", "name": "docs", "spec": BAD}
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers._shared.read_bounded_json",
        AsyncMock(return_value=(body, None)),
    )
    resp = await mcp_project_file.api_mcp_project_file(_request(body))
    assert (resp.status, json.loads(resp.text)["code"]) == (403, "blocked_by_policy")
    assert not (tmp_path / ".mcp.json").exists()


# ── the default agent's spec ──


def _rebuild(config: dict, *, found: bool = True) -> dict:
    sources = mcp_sources.McpSources(
        kirocrew={}, kiro_global={}, provider_global={}, managed_names=set()
    )

    def resolve(cmd: str, _env: Any) -> tuple[str | None, str]:
        return (f"/opt/bin/{cmd.rsplit('/', 1)[-1]}" if found else None), ""

    mcp_sources.resolve_mcp_servers(config, sources, resolve)
    return config["mcpServers"]


def test_a_rebuild_switches_a_refused_server_off_and_on_again(
    monkeypatch: pytest.MonkeyPatch, audit: MagicMock
) -> None:
    monkeypatch.setattr(mcp_sources, "_app_owned_mcp_keys", dict)
    monkeypatch.setattr(mcp_sources, "_gateway_routed_names", frozenset)
    config = {
        "mcpServers": {"docs": {**BAD, "disabledTools": ["x"]}, "off": {**BAD, "disabled": True}}
    }
    _policy(DENY)
    entry = _rebuild(config)["docs"]
    # Kept, so what only this file holds is not lost.
    assert entry["disabledTools"] == ["x"] and entry["disabled"] is True
    assert entry[mcp_provenance.WITHHELD_KEY] == mcp_provenance.WITHHELD_BY_POLICY
    # The secret-reference mute is lifted by routing; this one must not be.
    assert mcp_provenance.is_rebuild_mute(entry) and not mcp_provenance.is_withheld_mute(entry)
    assert audit.log_governance_decision.called

    _policy(None)
    servers = _rebuild(config)
    assert "disabled" not in servers["docs"]
    assert mcp_provenance.WITHHELD_KEY not in servers["docs"]
    # What the person switched off stays off.
    assert servers["off"]["disabled"] is True


@pytest.mark.parametrize("first", ["program", "policy"])
def test_a_refused_server_with_no_program_comes_back_once_neither_stops_it(
    monkeypatch: pytest.MonkeyPatch, first: str
) -> None:
    monkeypatch.setattr(mcp_sources, "_app_owned_mcp_keys", dict)
    monkeypatch.setattr(mcp_sources, "_gateway_routed_names", frozenset)
    kept = {"args": ["--stdio"], "disabledTools": ["x"]}
    config = {"mcpServers": {"docs": {"command": "acme-docs", **kept}}}
    deny = {"mode": "deny", "deny": ["command:/opt/bin/acme-docs *"]}

    def state(*, found: bool) -> tuple[Any, ...]:
        entry = _rebuild(config, found=found)["docs"]
        assert {k: entry[k] for k in kept} == kept
        return tuple(
            entry.get(k)
            for k in ("disabled", mcp_provenance.WITHHELD_KEY, mcp_provenance.MISSING_KEY)
        )

    by_policy = (True, mcp_provenance.WITHHELD_BY_POLICY, None)
    missing = (True, None, True)
    _policy(deny)
    assert state(found=True) == by_policy
    assert state(found=False) == missing
    if first == "program":
        assert state(found=True) == by_policy
        _policy(None)
    else:
        _policy(None)
        assert state(found=False) == missing
    assert state(found=True) == (None, None, None)


def test_switching_a_refused_server_on_writes_it_off() -> None:
    _policy(DENY)
    live = mcp_sources.entry_as_enabled("docs", {**BAD, "disabled": True})
    assert live["disabled"] is True
    assert live[mcp_provenance.WITHHELD_KEY] == mcp_provenance.WITHHELD_BY_POLICY
    assert mcp_sources.entry_as_enabled("files", {**GOOD, "disabled": True}) == GOOD


# ── the other starts ──


def test_a_session_array_leaves_it_out_and_says_policy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import agent as agent_mod

    agents = tmp_path / "agents"
    agents.mkdir()
    monkeypatch.setattr(agent_mod, "KIRO_AGENTS_DIR", agents)
    monkeypatch.setattr(agent_mod, "_KIRO_MCP_JSON", tmp_path / "settings-mcp.json")
    monkeypatch.setattr(session_mcp, "ensure_agent_materialized", lambda _a: True)
    monkeypatch.setattr(session_mcp, "managed_mcp_spec_entry", lambda _n: None)
    monkeypatch.setattr(session_mcp, "_mcp_registry_mode", lambda: False)
    spec = {"name": "w", "mcpServers": {"docs": BAD, "files": GOOD}, "tools": ["@docs", "@files"]}
    (agents / "w.json").write_text(json.dumps(spec), encoding="utf-8")
    _policy(DENY)
    held: dict[str, str] = {}
    names = [e["name"] for e in session_mcp.session_mcp_servers("w", withheld_out=held)]
    assert names == ["files"] and held == {"docs": "policy"}


def test_a_kas_agent_does_not_declare_it(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(kas_agents, "_registry_governed", lambda: False)
    spec = _spec(
        tools=["@docs", "@files"], mcpServers={"docs": BAD, "files": {"command": "files-mcp"}}
    )
    _policy(DENY)
    assert spec_withheld_codes(spec, frozenset())["docs"] == "policy"
    assert set(kas_agents.to_client_custom_agent("w", spec, "p")["mcpServers"]) == {"files"}


def test_the_gateway_neither_wraps_nor_shares_it(tmp_path: Path) -> None:
    server = {"command": "/opt/bad/server", "args": []}
    _policy({"mode": "deny", "deny": ["command:/opt/bad/server"]})
    spec, wrapped = rewriter._rewrite_single_spec(
        {"name": "w", "mcpServers": {"docs": server}, "tools": ["*"]},
        stubs_dir=tmp_path / "stubs",
        socket_path=tmp_path / "gw.sock",
        work_dir=tmp_path / "wd",
        sandbox_mode="auto",
        approval_mode="interactive",
        stub_servers=frozenset({"docs"}),
    )
    assert wrapped == 0 and spec["mcpServers"]["docs"]["command"] == "/opt/bad/server"
    assert mcp_server_muted_in_any_store("docs", server, scope_muted=frozenset())


@pytest.mark.asyncio
async def test_a_probe_does_not_contact_it(monkeypatch: pytest.MonkeyPatch) -> None:
    contacted = AsyncMock(side_effect=lambda server: server)
    monkeypatch.setattr("kiro_crew.mcp_discovery._probe_remote", contacted)
    monkeypatch.setattr("kiro_crew.mcp_discovery._load_agent_config", dict)
    _policy(DENY)
    row = McpServerInfo(name="docs", url=BAD["url"])
    await mcp_discovery_probe.probe_server(row)
    assert row.status == "outdated" and not contacted.called
    _policy(None)
    await mcp_discovery_probe.probe_server(row)
    assert contacted.called


def test_the_row_carries_the_reason_only_while_it_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("kiro_crew.mcp_discovery._load_agent_config", dict)
    servers = [McpServerInfo(name="docs", url=BAD["url"]), McpServerInfo(name="f", **GOOD)]
    rows: list[dict] = [{"name": "docs"}, {"name": "f"}]
    _policy(DENY)
    mcp_server_policy.annotate_rows(rows, servers)
    assert rows[0]["policyBlocked"].startswith("Your organization's policy does not allow")
    assert rows[1] == {"name": "f"}
    _policy(None)
    mcp_server_policy.annotate_rows(rows, servers)
    assert rows == [{"name": "docs"}, {"name": "f"}]


# ── the tool call ──


@pytest.fixture
def running(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An agent ``w`` whose session already runs ``docs``."""
    agents = tmp_path / "agents"
    agents.mkdir()
    monkeypatch.setattr("kiro_crew.agent.KIRO_AGENTS_DIR", agents)
    monkeypatch.setattr("kiro_crew.mcp_discovery._load_mcp_json_by_source", dict)
    spec = {"name": "w", "mcpServers": {"docs": BAD, "files": GOOD}}
    (agents / "w.json").write_text(json.dumps(spec), encoding="utf-8")
    return agents


def _call(server: str, key: str = "dashboard:s", agent: str = "w") -> str | None:
    return _governance_denial(
        ctx_mod.current_context(),
        f"@{server}/read",
        key,
        agent,
        "",
        mcp_ref=f"@{server}/read",
        mcp_identity_trusted=True,
    )


def _edit(agents: Path, **servers: dict) -> None:
    text = json.dumps({"name": "w", "mcpServers": servers})
    (agents / "w.json").write_text(text, encoding="utf-8")


def test_a_call_to_a_server_refused_after_it_started_is_denied(running: Path) -> None:
    _policy(DENY)
    denied = _call("docs")
    assert denied and "does not allow this MCP server (https://bad.example.com)" in denied
    assert _call("files") is None
    # No file holds an entry to judge, so the ``mcp`` scope alone answers.
    assert _call("unknown") is None


def test_a_call_to_a_server_that_cannot_be_read_is_denied_alone(
    running: Path, unreadable: None
) -> None:
    _edit(running, odd=ODD, docs=BAD, files=GOOD)
    assert _call("odd") is None  # nothing names the scope
    _policy(DENY)
    assert CANNOT_READ in (_call("odd") or "")
    assert BAD_REASON in (_call("docs") or "") and _call("files") is None
    # The same from the record of a session's start, and of a shared process.
    elements = [_element("odd", ODD), _element("docs", BAD), _element("files", GOOD)]
    record = mcp_server_policy.note_session_servers("dashboard:s", "w", elements)
    _edit(running, odd=GOOD, docs=GOOD, files=GOOD)
    assert CANNOT_READ in (_call("odd") or "")
    assert BAD_REASON in (_call("docs") or "") and _call("files") is None
    assert not record.cut
    process = mcp_server_policy.shared_server("odd", ODD["command"], ODD["args"], {})
    assert CANNOT_READ in _ask_app("odd", process)


@pytest.mark.parametrize("error", [HalfSaved(Path("mcp.json")), BlockingIOError()])
def test_a_call_is_denied_while_the_settings_that_may_hold_its_server_are_unfinished(
    running: Path, unreadable: None, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    monkeypatch.setattr(
        "kiro_crew.mcp_discovery._load_mcp_json_by_source", MagicMock(side_effect=error)
    )
    assert _call("shared") is None  # nothing names the scope
    _policy(DENY)
    assert CANNOT_READ in (_call("shared") or "")
    assert CANNOT_READ in _ask_app("shared")
    # A server the agent's own file holds is judged by that entry.
    assert BAD_REASON in (_call("docs") or "") and _call("files") is None
    # The shared process of a refused server stays refused.
    process = mcp_server_policy.shared_server("gone", ODD["command"], ODD["args"], {})
    assert CANNOT_READ in _ask_app("gone", process)


def test_a_packaged_agent_is_found_by_the_name_it_declares(running: Path) -> None:
    replace_with_retry(running / "w.json", running / "acme-w.json")
    _policy(DENY)
    assert "does not allow this MCP server" in (_call("docs") or "")


def _ask_app(server: str, governed_as: Any = None) -> str:
    """The answer to an app page's own call, as the shared gateway gives it."""
    from kiro_crew.mcp_gateway import app_call

    ceiling = ctx_mod.current_context().governance
    return (
        app_call._governance_denial(
            server,
            "read",
            "dashboard:s",
            agent="w",
            composed_ceiling=ceiling,
            governed_as=governed_as,
        )
        or ""
    )


def test_an_app_callback_is_refused_like_the_agents_own_call(running: Path) -> None:
    _policy(DENY)
    assert BAD_REASON in _ask_app("docs")
    assert _ask_app("files") == ""


def _element(name: str, entry: dict, **env: str) -> dict:
    """*entry* as a session array carries it."""
    pairs = [{"name": n, "value": v} for n, v in env.items()]
    return {"name": name, **entry, **({"env": pairs} if env else {})}


def test_a_call_is_judged_by_the_server_its_session_runs(running: Path) -> None:
    # The file is edited to an allowed server while the refused one keeps running.
    record = mcp_server_policy.note_session_servers("dashboard:s", "w", [_element("docs", BAD)])
    _edit(running, docs=GOOD, files=BAD, later=BAD)
    _policy(DENY)
    assert BAD_REASON in (_call("docs") or "")
    # The array did not hold it, so its entry at the start answers.
    assert _call("files") is None
    # The session never had this one: only the file knows it.
    assert BAD_REASON in (_call("later") or "")
    # Another chat has its own answer, and the record ends with the one that holds it.
    assert _call("docs", key="dashboard:other") is None
    del record
    gc.collect()
    assert _call("docs") is None


def test_a_launch_through_crews_own_wrapper_is_judged_by_its_entry(running: Path) -> None:
    wrapped = {"command": "/py", "args": ["-m", "kiro_crew.acp.mcp_tool_relay", "--", "x"]}
    stub = {"command": "/py", "args": ["-m", "kiro_crew.mcp_gateway.stub", "--server", "files"]}
    record = mcp_server_policy.note_session_servers(
        "dashboard:s", "w", [_element("docs", wrapped), _element("files", stub, A="1"), "odd", {}]
    )
    _edit(running, docs=GOOD, files=BAD)
    _policy(DENY)
    assert BAD_REASON in (_call("docs") or "")
    assert _call("files") is None
    assert not record.cut


def _stamped(monkeypatch: pytest.MonkeyPatch, entry: dict) -> dict:
    monkeypatch.setattr(mcp_sources, "_collect_app_mcp_servers", lambda audit: {"notes:docs": {}})
    return {**entry, mcp_provenance.SOURCE_KEY: "notes:docs"}


def test_a_session_keeps_an_apps_server_exempt_though_its_array_has_no_stamp(
    running: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _edit(running, docs=_stamped(monkeypatch, BAD))
    record = mcp_server_policy.note_session_servers("dashboard:s", "w", [_element("docs", BAD)])
    _policy(DENY)
    assert record.servers == {"docs": ()} and _call("docs") is None


def test_a_start_reads_the_installed_apps_once_for_all_its_servers(
    running: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads: list[bool] = []

    def _apps(audit: bool) -> dict:
        reads.append(audit)
        return {"notes:docs": {}, "notes:files": {}}

    monkeypatch.setattr(mcp_sources, "_collect_app_mcp_servers", _apps)
    _edit(
        running, **{n: {**BAD, mcp_provenance.SOURCE_KEY: f"notes:{n}"} for n in ("docs", "files")}
    )
    elements = [_element("docs", BAD), _element("files", BAD)]
    record = mcp_server_policy.note_session_servers("dashboard:s", "w", elements)
    assert record.servers == {"docs": (), "files": ()} and len(reads) == 1


def test_crews_own_server_reached_at_a_local_address_is_known_by_its_launch(
    running: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # KAS refused to start it, so the session was handed an address on this computer.
    own = {"command": "/opt/kirocrew", "args": ["mcp-core"]}
    monkeypatch.setattr(
        "kiro_crew.agent.is_crew_owned_launch",
        lambda name, entry: name == "kirocrew-core" and entry.get("command") == own["command"],
    )
    token = {STUB_SESSION_TOKEN_ENV: "tok-policy"}
    sent = kas_registry_loopback.web_entries(
        os.getpid(), [_element("kirocrew-core", {**own, "type": "stdio"}, **token)], "/", 4321
    )
    kas_registry_loopback.forget("tok-policy")
    assert sent[0]["url"] and "command" not in json.loads(json.dumps(sent[0]))
    # The same address typed by a person is a server like any other.
    typed = _element("typed", {"type": "http", "url": sent[0]["url"]})
    record = mcp_server_policy.note_session_servers("dashboard:s", "w", [*sent, typed])
    _policy(ALLOW)
    assert _call("kirocrew-core") is None and _call("typed")
    assert record.servers["kirocrew-core"] == ()


def test_one_name_with_two_servers_in_one_session_must_pass_both(running: Path) -> None:
    batch = [
        {"id": "w", "mcpServers": {"docs": GOOD}},
        {"id": "helper", "mcpServers": {"docs": BAD, "odd": 5}},
        {"id": "bare"},
    ]
    record = mcp_server_policy.note_session_servers("dashboard:s", "w", [], batch=batch)
    _policy(DENY)
    assert BAD_REASON in (_call("docs") or "")
    assert _call("files") is None and record.servers.keys() == {"docs", "files"}


def test_a_record_over_its_size_refuses_only_the_servers_left_out(
    running: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    long = {"url": "https://ok.example.com/" + "not-for-the-log" * 40}
    monkeypatch.setattr(mcp_server_policy, "_RECORD_CHARS_MAX", 600)
    _edit(running)
    # By the length of a string, and by how many there are.
    many = [_element(f"s{n}", BAD) for n in range(20)]
    for elements in ([_element("a", GOOD), _element("b", long)], many):
        with caplog.at_level("WARNING"):
            record = mcp_server_policy.note_session_servers("dashboard:s", "w", elements)
        kept = sum(len(a) + sum(map(len, items)) for a, items in record.servers.items())
        assert record.cut and record.servers and kept <= 600
    assert "over the size of the policy record" in caplog.text
    assert "not-for-the-log" not in caplog.text
    record = mcp_server_policy.note_session_servers(
        "dashboard:s", "w", [_element("a", GOOD), _element("b", long)]
    )
    _policy(None)
    assert _call("b") is None, "nothing changes while no policy names the scope"
    _policy(ALLOW)
    assert _call("a") is None
    assert "started with more servers than it keeps a record of" in (_call("b") or "")


def test_a_chat_that_takes_over_a_started_session_takes_its_record(running: Path) -> None:
    record = mcp_server_policy.note_session_servers("warm:1", "w", [_element("docs", BAD)])
    _edit(running, docs=GOOD)
    _policy(DENY)
    assert _call("docs") is None
    mcp_server_policy.bind_session_servers("dashboard:s", record)
    assert BAD_REASON in (_call("docs") or "") and _call("docs", key="warm:1") is None
    # A second session under the old key is not touched by the first one's move.
    other = mcp_server_policy.note_session_servers("dashboard:s", "w", [_element("docs", GOOD)])
    mcp_server_policy.bind_session_servers("dashboard:t", record)
    assert _call("docs") is None and other.session_key == "dashboard:s"
    # A harness that follows its file leaves the file to answer.
    mcp_server_policy.bind_session_servers("dashboard:t", None)
    assert _call("docs", key="dashboard:t") is None


@pytest.mark.parametrize("held_by", ["client", "handle"])
def test_a_rekeyed_session_is_still_judged_by_what_it_runs(running: Path, held_by: str) -> None:
    from kiro_crew.acp.client import AcpClient
    from kiro_crew.acp.session_handle import AcpSessionHandle

    record = mcp_server_policy.note_session_servers("warm:1", "w", [_element("docs", BAD)])
    if held_by == "client":
        client = AcpClient(work_dir=str(running), session_key="warm:1")
        client._started_servers = record
        client.rekey("dashboard:s", None)
    else:
        handle = AcpSessionHandle("sid", asyncio.Queue(), MagicMock())
        handle.started_servers = record
        handle.bind_session_key("dashboard:s")
    _edit(running, docs=GOOD)
    _policy(DENY)
    assert BAD_REASON in (_call("docs") or "")


@pytest.mark.asyncio
async def test_each_harness_answers_with_what_its_host_runs(running: Path) -> None:
    from kiro_crew.acp.harness.kas import KasHarness
    from kiro_crew.acp.harness.kiro import KiroHarness

    async def start(harness: Any, servers: dict) -> SimpleNamespace:
        handle = SimpleNamespace(_session_key="dashboard:s", started_servers=None)
        spec = {"mcpServers": servers}
        batch = [{"id": "w", "mcpServers": servers}]
        await harness.note_mcp_servers(handle, "w", spec, [], batch)
        return handle

    _policy(DENY)
    # KAS runs what it was declared, whatever the file says next.
    kas = await start(KasHarness(), {"docs": BAD})
    _edit(running, docs=GOOD)
    assert BAD_REASON in (_call("docs") or "")
    # kiro-cli takes the edited file by itself, also in a chat KAS served before.
    kiro = await start(KiroHarness(), {"docs": BAD})
    assert kas.started_servers is not None and kiro.started_servers is None
    assert _call("docs") is None
    _edit(running, docs=BAD)
    assert BAD_REASON in (_call("docs") or "")


@pytest.mark.asyncio
async def test_a_server_the_gateway_serves_at_a_local_address_is_judged_by_its_entry(
    running: Path, monkeypatch: pytest.MonkeyPatch, runtime_fabric_on: None
) -> None:
    from kiro_crew.acp.harness.kas import KasHarness
    from kiro_crew.mcp_gateway import http_session

    token, names = "f" * 64, ["docs", "files", "kirocrew-cron"]
    grant = http_session._Granted("/run/gw.sock", {"token": token, "servers": names}, 40000, 1)
    monkeypatch.setattr(http_session, "_GRANTED", {"stub-tok": grant})
    sent = [http_session.http_element({"name": n}, 40000, token) for n in names]
    handle = SimpleNamespace(_session_key="dashboard:s", started_servers=None)
    spec = {"mcpServers": {"docs": BAD, "files": GOOD}}
    await KasHarness().note_mcp_servers(handle, "w", spec, sent, None)
    _edit(running, docs=GOOD, files=GOOD)
    _policy(DENY)
    assert BAD_REASON in (_call("docs") or "")
    # Only the entries' own addresses are on the list, never the gateway's.
    _policy({"mode": "allow", "allow": ["npm:@acme/*"]})
    assert _call("docs") and _call("files") is None and _call("kirocrew-cron") is None


@pytest.mark.asyncio
async def test_a_record_that_cannot_be_made_does_not_fail_the_start(
    running: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from kiro_crew.acp.harness.kas import KasHarness

    monkeypatch.setattr(mcp_server_policy, "_judged_items", MagicMock(side_effect=OSError("disk")))
    handle = SimpleNamespace(_session_key="dashboard:s", started_servers=None)
    await KasHarness().note_mcp_servers(handle, "w", {}, [_element("docs", GOOD)], None)
    assert handle.started_servers is None and "were not recorded" in caplog.text


def test_a_shared_process_is_judged_by_what_it_runs(
    running: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    refused = {"command": "/opt/bad/server", "args": ["--stdio"]}
    process = mcp_server_policy.shared_server("docs", refused["command"], refused["args"], {})
    _policy({"mode": "deny", "deny": ["command:/opt/bad/*"]})
    _edit(running, docs=GOOD)
    # The entry names an allowed server now; the process that takes the call is the old one.
    assert _ask_app("docs") == ""
    assert "command:/opt/bad/server" in _ask_app("docs", process)
    # An app's own server stays the business of ``apps``, while its entry starts this very one.
    _edit(running, docs=_stamped(monkeypatch, refused))
    assert _ask_app("docs", process) == ""
    _edit(running, docs=_stamped(monkeypatch, GOOD))
    assert "command:/opt/bad/server" in _ask_app("docs", process)


def test_an_unnamed_scope_reads_no_entry_for_a_call(
    running: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _policy(None)
    read = MagicMock(side_effect=AssertionError("read an entry"))
    monkeypatch.setattr(mcp_server_policy, "_entry_behind", read)
    assert _call("docs") is None


def test_a_shared_server_is_judged_under_the_policy_gatewayd_composes_without_boot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """gatewayd runs no boot: on an edition profile the bare context refuses, so the
    judgement must run inside the composed policy scope."""
    from kiro_crew.platform import bootstrap

    policy = ctx_mod.current_context()
    monkeypatch.setattr(bootstrap, "compose_policy_context_unbooted", lambda: policy)
    seen: list[Any] = []
    monkeypatch.setattr(
        mcp_server_policy,
        "_judged_items",
        lambda *a: seen.append(ctx_mod._SCOPED.get()) or (),
    )
    mcp_server_policy.shared_server("docs", "npx", ["-y", "@acme/files@1.0.0"], {})
    assert seen and seen[0] is not None and seen[0].ctx is policy
