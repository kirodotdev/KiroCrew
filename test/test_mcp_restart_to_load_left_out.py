"""A server the rebuild left out is not named as one a new chat would load.

Add custom and Edit JSON tell each running chat that cannot apply the change live to
start a new chat to use the server: a row plus a ``restart_to_load`` entry per chat on
main, none here, while one the rebuilt spec mounts is still told, whatever the drop
record says.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dashboard_owner_helpers import as_owner

import kiro_crew.agent as agent_mod
from kiro_crew import mcp_dropped_servers
from kiro_crew.acp.mcp_session_report import McpSessionReport
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard.chat_runner import _ChatSlot

_STDIO = {"command": "weather-mcp", "args": ["--stdio"]}


def _rebuild_that_mounts(*kept: str):
    """A rebuild that writes the default agent spec with only *kept* mounted."""

    def _rebuild(**kwargs: Any) -> Path:
        wrote_out = kwargs.get("_wrote_out")
        if wrote_out is not None:
            wrote_out.append(True)
        spec = agent_mod.kiro_agents_dir_path() / agent_mod.AGENT_FILENAME
        spec.write_text(json.dumps({"name": "kirocrew", "mcpServers": dict.fromkeys(kept, _STDIO)}))
        return spec

    return _rebuild


@pytest.fixture
def sandbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """MCP config paths and the data home in *tmp_path*, the spec rebuild faked."""
    from kiro_crew.dashboard.handlers import mcp as mcp_mod
    from kiro_crew.dashboard.handlers import mcp_custom

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(mcp_dropped_servers, "store_path", lambda: tmp_path / "dropped.json")
    monkeypatch.setattr(agent_mod, "kiro_agents_dir_path", lambda: tmp_path)
    monkeypatch.setattr(mcp_mod, "_KIROCREW_MCP_JSON", tmp_path / "kirocrew.mcp.json")
    monkeypatch.setattr(mcp_mod, "_GLOBAL_MCP_JSON", tmp_path / "kiro.mcp.json")
    monkeypatch.setattr(mcp_mod, "_MCP_LOCK_PATH", tmp_path / "kiro.mcp.lock")
    rebuild = MagicMock(side_effect=_rebuild_that_mounts("notes"))
    monkeypatch.setattr(agent_mod, "rebuild_agent_config", rebuild)
    monkeypatch.setattr(mcp_custom, "sel", lambda: MagicMock())
    return SimpleNamespace(rebuild=rebuild)


class _Provider:
    """A running session that cannot apply an MCP change live (Claude Code, codex, pi)."""

    def __init__(self) -> None:
        self.report = McpSessionReport()
        self.report.begin_session([{"name": "kirocrew-core"}])
        self.mcp_config_hot_reload = False
        self.mcp_config_wire_reinject = False
        self.mcp_config_relaunch_reload = False
        self.session_id = "sess"

    def mcp_session_report(self) -> McpSessionReport:
        return self.report

    def mark_mcp_config_changed(self) -> None:
        pass


@pytest.fixture
def rows(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Every row appended through ``append_and_surface``."""
    seen: list[dict[str, Any]] = []
    monkeypatch.setattr(
        chat_runner,
        "append_and_surface",
        lambda state, slot, role, text, cls="", **kw: seen.append(
            {"slot": slot.key, "text": text, "meta": kw.get("meta")}
        ),
    )
    return seen


def _state(providers: dict[str, _Provider]) -> SimpleNamespace:
    slots = {key: _ChatSlot(key) for key in providers}
    by_session = {chat_runner.effective_session_key(slots[k]): p for k, p in providers.items()}
    return SimpleNamespace(
        owner_id="",
        _slots=slots,
        sessions=SimpleNamespace(
            get_provider=by_session.get,
            active_providers=lambda: list(providers.values()),
            warm_providers=lambda: [],
        ),
        broadcast_ws=lambda *a, **k: None,
    )


async def _client(state: SimpleNamespace) -> TestClient:
    from kiro_crew.dashboard.handlers import mcp_custom as mod

    app = web.Application()
    app["state"] = state
    app.router.add_post("/api/mcp/custom", mod.api_mcp_custom_add)
    app.router.add_put("/api/mcp/custom/{name}", mod.api_mcp_custom_update)
    client = TestClient(TestServer(as_owner(app)))
    await client.start_server()
    return client


def _told(rows: list[dict[str, Any]], providers: dict[str, _Provider], name: str) -> int:
    """Notice rows plus ``restart_to_load`` entries that name *name*."""
    notices = sum(1 for row in rows if name in (row["meta"] or {}).get("servers", ()))
    pending = 0
    for provider in providers.values():
        payload = provider.report.payload()
        assert payload is not None
        pending += payload["restart_to_load"].count(name)
    return notices + pending


@pytest.mark.asyncio
@pytest.mark.parametrize("chats", [1, 5, 20])
async def test_an_add_the_rebuild_left_out_tells_no_chat_to_start_a_new_one(
    sandbox, rows, chats: int
) -> None:
    # A drop record this rebuild failed to replace still names notes, and not weather.
    mcp_dropped_servers.record_rebuild_drops({"notes": "notes-mcp"})
    providers = {f"chat-{n}": _Provider() for n in range(chats)}
    client = await _client(_state(providers))
    try:
        resp = await client.post(
            "/api/mcp/custom",
            json={"servers": {"weather": _STDIO, "notes": _STDIO}, "enable": True},
        )
        assert resp.status == 200
        assert (await resp.json())["agent_spec_rewritten"] is True
    finally:
        await client.close()
    told = _told(rows, providers, "weather")
    assert told == 0, f"{told} rows/report entries tell {chats} chat(s) a new chat loads it"
    # The server the rebuild did mount is still told to every chat: one row, one entry.
    assert _told(rows, providers, "notes") == 2 * chats
    assert all("weather" not in row["text"] for row in rows)


@pytest.mark.asyncio
@pytest.mark.parametrize(("kept", "told"), [((), 0), (("weather",), 2)], ids=["left-out", "kept"])
async def test_an_edit_is_named_only_if_the_rebuild_kept_it(sandbox, rows, kept, told) -> None:
    providers = {"chat-codex": _Provider()}
    sandbox.rebuild.side_effect = _rebuild_that_mounts("weather")
    client = await _client(_state(providers))
    try:
        await client.post("/api/mcp/custom", json={"servers": {"weather": _STDIO}, "enable": True})
        providers["chat-codex"].report.begin_session([{"name": "kirocrew-core"}])
        rows.clear()
        # Left out: the edit names a program that is not installed.
        sandbox.rebuild.side_effect = _rebuild_that_mounts(*kept)
        changed = {**_STDIO, "command": "weather-mcp-2"}
        assert (await client.put("/api/mcp/custom/weather", json={"spec": changed})).status == 200
    finally:
        await client.close()
    assert _told(rows, providers, "weather") == told
