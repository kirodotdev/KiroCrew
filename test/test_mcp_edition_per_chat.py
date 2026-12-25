"""A server the edition keeps in each chat is never shared (``per_chat_mcp_servers``).

A shared backend runs from gatewayd with ``SSH_AUTH_SOCK`` scrubbed, so a server
that signs in through the chat's ssh-agent only works in each chat's own copy.
The edition names such servers; the gateway start's auto-share skips them, its
rewrite keeps them per chat even where ``stub_overrides`` already says ``true``,
and MCP Management reports them as not shareable. A name the operator lets
receive the gateway's socket (``mcp_gateway_backends``) is shared as before.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pytest
from handlers_mcp_coverage_helpers import _payload, _request
from mcp_launch_approval_helpers import (  # noqa: F401 -- the fixture is requested by name
    _APPROVED_CMD,
    _approval_module,
    _declare,
    _targets_running,
    toggle_home_fixture,
)
from test_mcp_cwd_use import _expected_launch, _post

from kiro_crew import ssh_auth_sock_consent
from kiro_crew.mcp_gateway import auto_share, folder_use, rewriter
from kiro_crew.platform.defaults import DefaultMcpToolingProvider

#: Opts this module out of the conftest fixtures that approve every launch and
#: turn the auto-share pass off.
ENFORCE_LAUNCH_APPROVAL = True
AUTO_SHARE = True


class _Edition(DefaultMcpToolingProvider):
    def __init__(self) -> None:
        self.names: frozenset[str] = frozenset()
        self.error: Exception | None = None

    def per_chat_mcp_servers(self) -> frozenset[str]:
        if self.error is not None:
            raise self.error
        return self.names


@pytest.fixture
def edition():
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.platform import build_default_context, set_context
    from kiro_crew.platform.context import reset_context

    tooling = _Edition()
    set_context(dataclasses.replace(build_default_context(KiroCrewConfig()), mcp_tooling=tooling))
    yield tooling
    reset_context()


@pytest.fixture
def grants(monkeypatch) -> set[str]:
    """The names ``ssh_auth_sock_consent.json`` lets receive the gateway's socket."""
    granted: set[str] = set()
    monkeypatch.setattr(
        ssh_auth_sock_consent, "mcp_gateway_backends_granted", lambda: frozenset(granted)
    )
    return granted


def _start(tmp_path: Path, agents: Path) -> dict[str, str]:
    """One gateway start: auto-share, then the rewrite from ``rewrite_kwargs``."""
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.mcp_gateway.launch_resolve import rewrite_kwargs

    auto_share.share_declared_servers()
    cfg = KiroCrewConfig.load()
    inputs = rewrite_kwargs(cfg, frozenset(cfg.mcp_gateway.stub_servers))
    inputs.update(
        source_dir=agents,
        overlay_dir=tmp_path / "boot" / "mcp-gateway" / "agents",
        socket_path=tmp_path / "gw.sock",
        work_dir=tmp_path / "work",
    )
    mod = _approval_module()
    approvals = mod.load_approvals()
    approvals.auto = True
    _results, target_env = rewriter.rewrite_agents(**inputs, approvals=approvals)
    mod.save_pass(approvals)
    return target_env


def _overrides(tmp_path: Path) -> dict:
    return (
        json.loads((tmp_path / "config.json").read_text())
        .get("mcp_gateway", {})
        .get("stub_overrides", {})
    )


def test_the_list_matches_an_alias_and_leaves_out_a_granted_name(edition, grants):
    edition.names = frozenset({"ns-tool", "team-lib", "kept", "granted"})
    # gatewayd checks a slash-keyed server's grant under its alias (``team-lib``).
    grants.update({"granted", "team-lib"})
    names = ("ns/tool", "team/lib", "kept", "granted", "plain")

    assert folder_use.edition_per_chat(names) == frozenset({"ns/tool", "kept"})

    edition.error = RuntimeError("edition hook broke")
    assert folder_use.edition_per_chat(names) == frozenset()


def test_auto_share_skips_a_listed_server_unless_it_gets_the_socket(
    tmp_path, toggle_home, edition, grants
):
    entry = {"command": _APPROVED_CMD, "args": []}
    (toggle_home / "a.json").write_text(
        json.dumps(
            {
                "name": "a",
                "tools": ["*"],
                "mcpServers": {"kept": entry, "granted": entry, "plain": entry},
            }
        )
    )
    edition.names = frozenset({"kept", "granted"})
    grants.add("granted")

    assert auto_share.share_declared_servers() == ["granted", "plain"]
    assert _overrides(tmp_path) == {"granted": True, "plain": True}


def test_a_listed_server_with_a_vault_reference_keeps_its_gateway_routing(
    tmp_path, toggle_home, edition, grants
):
    # Only the gateway resolves ``secret://``: left unwrapped, the chat would
    # launch the literal reference.
    entry = {"command": _APPROVED_CMD, "args": [], "env": {"API_TOKEN": "secret://test-token"}}
    (toggle_home / "a.json").write_text(
        json.dumps({"name": "a", "tools": ["*"], "mcpServers": {"vaulted": entry}})
    )
    edition.names = frozenset({"vaulted"})

    assert folder_use.edition_per_chat(("vaulted",)) == frozenset()
    _start(tmp_path, toggle_home)

    assert _overrides(tmp_path) == {"vaulted": True}
    overlay = tmp_path / "boot" / "mcp-gateway" / "agents" / "a.json"
    servers = json.loads(overlay.read_text(encoding="utf-8"))["mcpServers"]
    assert servers["vaulted"].get("_kirocrew_mcp_gateway_wrapped")


@pytest.mark.parametrize("where", ["agent spec", "settings mcp.json"])
def test_a_true_already_recorded_stops_pooling_at_the_next_start(
    tmp_path, toggle_home, edition, grants, where
):
    _declare(toggle_home, where, _APPROVED_CMD, [])
    assert _targets_running(_start(tmp_path, toggle_home), _APPROVED_CMD)
    assert _overrides(tmp_path) == {"srv": True}

    edition.names = frozenset({"srv"})
    target_env = _start(tmp_path, toggle_home)

    # Not served from the rewrite cache: the kept set is a fingerprint input.
    assert _targets_running(target_env, _APPROVED_CMD) == []
    assert _overrides(tmp_path) == {"srv": True}
    overlay = tmp_path / "boot" / "mcp-gateway" / "agents" / "a.json"
    servers = json.loads(overlay.read_text(encoding="utf-8"))["mcpServers"]
    if where == "agent spec":
        assert servers["srv"]["command"] == _APPROVED_CMD
        assert "_kirocrew_mcp_gateway_wrapped" not in servers["srv"]
    else:
        # Not injected: kiro-cli merges the real settings entry and runs it per chat.
        assert "srv" not in servers

    # A backend granted the gateway's socket is shared again, and pooled no more
    # once the grant goes.
    grants.add("srv")
    assert _targets_running(_start(tmp_path, toggle_home), _APPROVED_CMD)
    grants.clear()
    assert _targets_running(_start(tmp_path, toggle_home), _APPROVED_CMD) == []


@pytest.mark.asyncio
async def test_a_listed_server_row_cannot_share(toggle_home, monkeypatch, edition):
    from kiro_crew.dashboard.handlers import mcp as mcp_mod

    monkeypatch.setattr(mcp_mod, "kiro_agents_dir_path", lambda: toggle_home)
    _declare(toggle_home, "agent spec", _APPROVED_CMD, [])
    path = toggle_home / "a.json"
    spec = json.loads(path.read_text(encoding="utf-8"))
    spec["mcpServers"]["plain"] = dict(spec["mcpServers"]["srv"])
    path.write_text(json.dumps(spec), encoding="utf-8")
    edition.names = frozenset({"srv"})

    response = await mcp_mod.api_mcp_gateway_servers(_request(method="GET"))

    rows = {r["name"]: r for r in _payload(response)["servers"]}
    row = rows["srv"]
    assert (row["can_stub"], row["edition_per_chat"]) == (False, True)
    assert (row["cwd_roots"], row["session_label"], row["denylisted"]) == (False, False, False)
    assert (rows["plain"]["can_stub"], rows["plain"]["edition_per_chat"]) == (True, False)


@pytest.mark.asyncio
@pytest.mark.parametrize("listed", [True, False])
async def test_the_toggle_refuses_to_share_a_listed_server(
    tmp_path, toggle_home, monkeypatch, edition, listed
):
    # ``False`` is the control: the same press on an unlisted server shares it.
    from kiro_crew.dashboard.handlers import mcp as mcp_mod

    monkeypatch.setattr(mcp_mod, "kiro_agents_dir_path", lambda: toggle_home)
    _declare(toggle_home, "agent spec", _APPROVED_CMD, [])
    expected = await _expected_launch()
    if listed:
        edition.names = frozenset({"srv"})

    status, body = await _post(
        {"name": "srv", "stub": True, "expected_launch": expected, "cwd_use": "not_used"}
    )

    if not listed:
        assert status == 200, body
        assert _overrides(tmp_path) == {"srv": True}
        return
    assert (status, body["code"]) == (409, "edition_per_chat")
    assert _overrides(tmp_path) == {}
    assert _approval_module().load_approvals().approved == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("listed", [True, False])
async def test_the_batch_share_skips_a_listed_server(
    tmp_path, toggle_home, monkeypatch, edition, listed
):
    # ``False`` is the control: the same server, unlisted, is stubbed.
    from types import SimpleNamespace

    import kiro_crew.agent as agent_mod
    from kiro_crew.dashboard.handlers import mcp as mcp_mod

    monkeypatch.setattr(agent_mod, "KIRO_AGENTS_DIR", toggle_home)
    monkeypatch.setattr(mcp_mod, "kiro_agents_dir_path", lambda: toggle_home)
    meta = SimpleNamespace(
        status="ok",
        capabilities={"experimental": {"kirocrew.caller-identity": {}}},
        protocol_version="2024-11-05",
        tool_annotations=[],
        tools=[SimpleNamespace(name="t")],
    )
    monkeypatch.setattr(mcp_mod, "probe_metadata", lambda n: meta if n == "srv" else None)
    _declare(toggle_home, "agent spec", _APPROVED_CMD, [])
    expected = await _expected_launch()
    if listed:
        edition.names = frozenset({"srv"})
    (tmp_path / "config.json").write_text(
        json.dumps({"mcp_gateway": {"enabled": False, "cwd_use": {"srv": "not_used"}}})
    )

    status, body = await _post(
        {"name": "srv", "stub": True, "expected_launch": expected, "resolve_eligibility": True}
    )

    assert status == 200, body
    if not listed:
        assert (body["stubbed"], body["skipped"]) == (["srv"], [])
        return
    assert body["stubbed"] == []
    assert body["skipped"] == [{"name": "srv", "reason": "edition_per_chat"}]
    assert _approval_module().load_approvals().approved == {}
