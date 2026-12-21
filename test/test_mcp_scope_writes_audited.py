"""An MCP apply keeps an omitted kiro-cli scope, and each flag write is audited.

``POST /api/mcp/apply`` read an omitted ``kiroGlobal`` as ``false`` and removed the
server from ``~/.kiro/settings/mcp.json``, while every companion scope key kept its
current presence. ``POST /api/mcp/toggle`` and ``/api/mcp/toggle-all`` set the
``disabled`` flag with no security event that names the server, and the apply's
``mcp_scope_apply`` event gave only each scope's new state.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from handlers_mcp_coverage_helpers import sandbox_fixture  # noqa: F401
from handlers_mcp_coverage_helpers import _payload, _read_global, _request, _write_global

from kiro_crew.dashboard.handlers import mcp as mcp_mod
from kiro_crew.platform.interfaces import McpScope

pytestmark = pytest.mark.asyncio


def _rows(sandbox: SimpleNamespace, operation: str) -> list[str]:
    return [
        c.kwargs["resources"]
        for c in sandbox.sel.log_api_access.call_args_list
        if c.kwargs.get("operation") == operation
    ]


async def test_an_omitted_kiro_global_keeps_the_server_and_false_removes_it(
    sandbox: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mcp_mod, "rebuild_agent_config_reporting", lambda: (Path(), True))
    _write_global(sandbox, {"a": {"command": "a"}, "b": {"command": "b"}})

    resp = await mcp_mod.api_mcp_apply(_request({"changes": [{"name": "a", "kirocrew": True}]}))
    assert resp.status == 200, _payload(resp)
    assert set(_read_global(sandbox)) == {"a", "b"}
    assert _rows(sandbox, "mcp_scope_apply") == ["a mc=on(noop) kiro=on(noop)"]

    change = {"name": "a", "kirocrew": True, "kiroGlobal": False}
    resp = await mcp_mod.api_mcp_apply(_request({"changes": [change]}))
    assert resp.status == 200, _payload(resp)
    assert set(_read_global(sandbox)) == {"b"}
    assert _rows(sandbox, "mcp_scope_apply")[-1] == "a mc=on(added) kiro=off(removed)"


async def test_a_toggle_names_the_server_the_file_and_the_state_change(
    sandbox: SimpleNamespace, tmp_path: Path
) -> None:
    _write_global(sandbox, {"b": {"command": "b"}})
    resp = await mcp_mod.api_mcp_toggle(_request({"name": "b", "enabled": False}))
    assert resp.status == 200, _payload(resp)
    assert _rows(sandbox, "mcp_toggle") == [f"b file={sandbox.global_json} enabled=true->false"]

    # A server only Kiro Crew's own store holds has its flag, and its event, there.
    store = tmp_path / "crew" / "mcp.json"
    store.parent.mkdir(parents=True, exist_ok=True)
    store.write_text(json.dumps({"mcpServers": {"own": {"command": "o"}}}), encoding="utf-8")
    resp = await mcp_mod.api_mcp_toggle(_request({"name": "own", "enabled": False}))
    assert resp.status == 200, _payload(resp)
    assert _rows(sandbox, "mcp_toggle")[-1] == f"own file={store} enabled=true->false"


async def test_toggle_all_logs_each_server_with_its_state_before(
    sandbox: SimpleNamespace,
) -> None:
    _write_global(sandbox, {"a": {"command": "a"}, "b": {"command": "b", "disabled": True}})
    resp = await mcp_mod.api_mcp_toggle_all(_request({"enabled": True}))
    assert resp.status == 200, _payload(resp)
    assert sorted(_rows(sandbox, "mcp_toggle_all")) == [
        f"a file={sandbox.global_json} enabled=true->true",
        f"b file={sandbox.global_json} enabled=false->true",
    ]


async def test_an_omitted_scope_keeps_a_muted_server_muted(
    sandbox: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(mcp_mod, "rebuild_agent_config_reporting", lambda: (Path(), True))
    cc_path = tmp_path / "cc.json"
    cc_path.write_text(
        json.dumps({"mcpServers": {"a": {"command": "a", "disabled": True}}}), encoding="utf-8"
    )
    monkeypatch.setattr(mcp_mod, "_extra_mcp_scopes", lambda: [McpScope("cc", cc_path, None)])
    _write_global(sandbox, {"a": {"command": "a", "disabled": True}})

    resp = await mcp_mod.api_mcp_apply(_request({"changes": [{"name": "a", "kirocrew": False}]}))
    assert resp.status == 200, _payload(resp)
    assert _read_global(sandbox) == {"a": {"command": "a", "disabled": True}}
    cc = json.loads(cc_path.read_text(encoding="utf-8"))["mcpServers"]
    assert cc == {"a": {"command": "a", "disabled": True}}
