"""A server withdrawn for asking for its roots keeps its target, with the Runtime Fabric on.

The next broker restart leaves the server out of every overlay, so a new session starts
its own copy. An engine session opened before it still holds the server's stub: with the
fabric on the daemon keeps the launch for it (``rewriter_fabric``), and off the stub's
call fails with "stopped being shared", as on main.
"""

from __future__ import annotations

import json
from pathlib import Path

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


def test_a_server_another_rule_keeps_per_chat_gets_no_target() -> None:
    from kiro_crew.mcp_gateway.rewriter_fabric import AttachedTargets

    attached = AttachedTargets({"srv", "labelled"})
    attached.leave_out({"labelled"})
    assert attached.names == {"srv"}
    attached.leave_out({"srv"})
    spec = {"name": "a", "mcpServers": {"srv": {"command": "x"}}, "tools": ["@srv"]}
    assert attached.stubs(spec, {}, spec_path=Path("a.json")) == {}
