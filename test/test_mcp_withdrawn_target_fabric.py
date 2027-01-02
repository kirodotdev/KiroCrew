"""A server withdrawn for asking for its roots keeps its target, with the Runtime Fabric on.

The next broker restart leaves the server out of every overlay, so a new session starts
its own copy. An engine session opened before it still holds the server's stub: with the
fabric on the daemon keeps the launch for it (``rewriter_fabric``), and off the stub's
call fails with "stopped being shared", as on main.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from mcp_launch_approval_helpers import (  # noqa: F401 -- the fixture is requested by name
    _APPROVED_CMD,
    _approval_module,
    _declare,
    _targets_running,
    toggle_home_fixture,
)
from test_mcp_cwd_use import _boot_rewrite, _expected_launch, _post
from test_mcp_folder_use import _saw_roots
from test_mcp_footprint import _proc
from test_mcp_footprint_route import OWNER, _claims_app, _get

#: Opts this module out of the conftest fixture that approves every gatewayd launch.
ENFORCE_LAUNCH_APPROVAL = True


@pytest.fixture(params=["on", "off"])
def fabric(request, monkeypatch) -> bool:
    if request.param == "on":
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    else:
        monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC", raising=False)
    return request.param == "on"


async def _share_srv(tmp_path: Path, toggle_home: Path, where: str) -> None:
    _declare(toggle_home, where, _APPROVED_CMD, [])
    source = (
        toggle_home / "a.json"
        if where == "agent spec"
        else toggle_home.parent / "settings" / "mcp.json"
    )
    spec = json.loads(source.read_text(encoding="utf-8"))
    spec["mcpServers"]["srv"]["env"] = {"SRV_MODE": "kept"}
    source.write_text(json.dumps(spec), encoding="utf-8")
    status, body = await _post(
        {
            "name": "srv",
            "stub": True,
            "expected_launch": await _expected_launch(),
            "cwd_use": "not_used",
        }
    )
    assert status == 200, body
    config = tmp_path / "config.json"
    data = json.loads(config.read_text(encoding="utf-8"))
    data["mcp_gateway"].pop("cwd_use", None)
    data["mcp_gateway"].pop("cwd_use_launch", None)
    config.write_text(json.dumps(data), encoding="utf-8")


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["agent spec", "settings mcp.json"])
async def test_a_withdrawn_server_keeps_its_target_for_the_stubs_already_attached(
    tmp_path, toggle_home, where, fabric
):
    from kiro_crew.mcp_gateway.session_servers import injection_server_names

    await _share_srv(tmp_path, toggle_home, where)
    boot = tmp_path / "boot" / "mcp-gateway"
    _stubs, before = _boot_rewrite(tmp_path, toggle_home)
    assert _targets_running(before, _APPROVED_CMD)
    assert "srv" in injection_server_names(boot / "agents", "a", work_dir=None)
    sidecars = sorted(p.name for p in boot.rglob("*srv*.json"))

    _saw_roots(tmp_path / "gw.sock")

    for _start in ("the restart that withdraws it", "the next one, from unchanged inputs"):
        _stubs, after = _boot_rewrite(tmp_path, toggle_home)
        assert "srv" not in injection_server_names(
            boot / "agents", "a", work_dir=None
        ), "a new session runs its own copy"
        if fabric:
            assert after == before, "the daemon still finds the launch the old stub names"
            assert sorted(p.name for p in boot.rglob("*srv*.json")) == sidecars
        else:
            assert _targets_running(after, _APPROVED_CMD) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["agent spec", "settings mcp.json"])
async def test_the_memory_reading_offers_no_reload_for_a_withdrawn_server(
    tmp_path, toggle_home, where, fabric, monkeypatch
):
    """A chat that runs its own copy is stale only while new chats share the server.

    On, the daemon still holds the withdrawn server's target, but a reloaded chat would
    start its own copy again, so the page must not ask for the reload.
    """
    from kiro_crew import agent
    from kiro_crew.dashboard.handlers import mcp as mcp_mod
    from kiro_crew.mcp_gateway import footprint

    for module in (agent, mcp_mod):
        monkeypatch.setattr(module, "kiro_agents_dir_path", lambda: toggle_home)
    await _share_srv(tmp_path, toggle_home, where)
    config = tmp_path / "config.json"
    data = json.loads(config.read_text(encoding="utf-8"))
    data["mcp_gateway"]["enabled"] = True
    data["mcp_gateway"]["overlay_dir"] = str(tmp_path / "boot" / "mcp-gateway" / "agents")
    config.write_text(json.dumps(data), encoding="utf-8")

    proc = tmp_path / "proc"
    proc.mkdir()
    _proc(proc, 4242, 1, ["kiro-cli", "acp"], 50)
    _proc(proc, 4243, 4242, [_APPROVED_CMD], 90)
    measure, seen = footprint.measure, {}

    def _measure(sessions, specs, backends=(), **_kw):
        seen.update(specs)
        return measure(sessions, specs, backends, proc_root=proc)

    monkeypatch.setattr(footprint, "measure", _measure)

    async def _stats() -> dict:
        return {"backends": []}

    async def _stale_chats() -> list[str]:
        _stubs, targets = _boot_rewrite(tmp_path, toggle_home)
        app = _claims_app(user=OWNER, app_claim="")
        app["state"]._mcp_gateway_manager = SimpleNamespace(
            is_running=True, _spec=SimpleNamespace(mcp_target_env=targets), stats=_stats
        )
        status, body = await _get(app)
        assert status == 200, body
        return body["stale_chats"]

    assert await _stale_chats() == ["chat-1"], "a reload moves this chat onto the shared copy"
    assert seen["srv"].shared_now is True

    _saw_roots(tmp_path / "gw.sock")

    assert await _stale_chats() == []
    assert seen["srv"].shared_now is False


def test_a_crewmates_withdrawn_server_keeps_its_target(tmp_path, monkeypatch, fabric):
    from kiro_crew import mate_config
    from kiro_crew.mcp_gateway import mate_overlays, rewriter

    agents, mates = tmp_path / "agents", tmp_path / "mates" / "agents"
    overlay = tmp_path / "crew" / "mcp-gateway" / "agents"
    for folder in (agents, mates):
        folder.mkdir(parents=True)
    (agents / "kirocrew.json").write_text(json.dumps({"name": "kirocrew", "mcpServers": {}}))
    jira = {"command": sys.executable, "args": ["-V"], "env": {"JIRA_MODE": "kept"}}
    (mates / "pixel.json").write_text(
        json.dumps({"name": "pixel", "tools": ["*"], "mcpServers": {"jira": jira}})
    )
    monkeypatch.setattr(mate_config, "crewmate_file_on_record", lambda mate_id: mate_id == "pixel")

    def _pass() -> tuple[dict[str, str], bool, list[str]]:
        _results, targets = rewriter.rewrite_agents(
            source_dir=agents,
            overlay_dir=overlay,
            socket_path=tmp_path / "gw.sock",
            work_dir=tmp_path / "work",
            stub_servers=frozenset({"jira"}),
            pooling_enabled=True,
            mate_source_dir=mates,
        )
        mate = json.loads((mate_overlays.mate_overlay_dir(overlay) / "pixel.json").read_text())
        stubbed = mate["mcpServers"]["jira"].get(rewriter._WRAPPER_MARKER) is True
        return targets, stubbed, sorted(p.name for p in overlay.parent.rglob("*jira*.json"))

    targets, stubbed, sidecars = _pass()
    assert targets and stubbed and sidecars

    _saw_roots(tmp_path / "gw.sock", "jira")

    after, stubbed, kept = _pass()
    assert not stubbed, "a new worker session runs its own copy"
    assert (after, kept) == ((targets, sidecars) if fabric else ({}, []))


def test_a_server_another_rule_keeps_per_chat_gets_no_target() -> None:
    from kiro_crew.mcp_gateway.rewriter_fabric import AttachedTargets

    attached = AttachedTargets({"srv", "labelled"})
    attached.leave_out({"labelled"})
    assert attached.names == {"srv"}
    attached.leave_out({"srv"})
    spec = {"name": "a", "mcpServers": {"srv": {"command": "x"}}, "tools": ["@srv"]}
    assert attached.stubs(spec, {}, spec_path=Path("a.json")) == {}
