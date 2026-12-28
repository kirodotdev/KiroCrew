"""A stale pick refuses the whole apply before anything is written.

The apply route writes in two phases: the config-writing categories first,
then ``mcp_servers`` outside the config lock. Every pick is checked against one
fresh plan before the first phase writes, so when the MCP servers the person
picked are gone from the source by the time they press Import (removed from
``~/.codex/config.toml`` while the review was open), the route answers 400
``invalid_request`` with no skill installed. A server removed after that check
is a source change the engine's own re-scan sees, as in any apply: the skills
import, the server does not, and nothing is refused after a write.

The tests drive the real route and the real engine against a temporary Codex
home and a temporary Kiro Crew data home, and count what is installed.
"""

from __future__ import annotations

import importlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew import onboarding_import

pytestmark = pytest.mark.usefixtures("isolate_mcp_host_paths")

_BODY = {"sources": [{"id": "codex", "categories": ["skills", "mcp_servers"]}]}


def _codex_home(home: Path) -> Path:
    codex = home / ".codex"
    for name in ("alpha", "beta", "gamma"):
        (codex / "skills" / name).mkdir(parents=True)
        (codex / "skills" / name / "SKILL.md").write_text(f"# {name}\n", encoding="utf-8")
    config = codex / "config.toml"
    config.write_text('[mcp_servers.helper]\ncommand = "codex-helper"\n', encoding="utf-8")
    return config


def _bound_backend(home: Path, data_home: Path, before_apply=None) -> SimpleNamespace:
    def preview_import(source_ids=None):
        return onboarding_import.preview_import(source_ids=source_ids, home=home, env={})

    def apply_import(plan, **kwargs):
        if before_apply is not None:
            before_apply(plan)
        return onboarding_import.apply_import(plan, data_home=data_home, **kwargs)

    return SimpleNamespace(preview_import=preview_import, apply_import=apply_import)


def _app(module) -> web.Application:
    @web.middleware
    async def as_owner(request: web.Request, handler):
        request["user"] = "owner"
        request["app"] = ""
        return await handler(request)

    app = web.Application(middlewares=[as_owner])
    app["state"] = SimpleNamespace(owner_id="owner")
    app.router.add_get("/api/onboarding/import/scan", module.api_onboarding_import_scan)
    app.router.add_post("/api/onboarding/import/apply", module.api_onboarding_import_apply)
    return app


def _installed_skills(data_home: Path) -> list[str]:
    root = data_home / "skills" / "imported" / "codex"
    if not root.is_dir():
        return []
    return sorted(path.name for path in root.iterdir() if not path.name.startswith("."))


def _installed_servers(data_home: Path) -> list[str]:
    path = data_home / "mcp.json"
    if not path.is_file():
        return []
    return sorted(json.loads(path.read_text(encoding="utf-8")).get("mcpServers", {}))


def _patch(module, monkeypatch: pytest.MonkeyPatch, backend: SimpleNamespace) -> list[int]:
    rebuilds: list[int] = []
    monkeypatch.setattr(module, "_backend", lambda: backend)
    monkeypatch.setattr(module, "_sel", lambda: SimpleNamespace(log_api_access=lambda **_: None))
    monkeypatch.setattr(module, "_rebuild_agent_config", lambda: rebuilds.append(1) or True)
    return rebuilds


@pytest.mark.asyncio
async def test_a_stale_mcp_pick_installs_no_skill(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = importlib.import_module("kiro_crew.dashboard.handlers.onboarding_import")
    home = tmp_path / "home"
    data_home = tmp_path / "crew"
    config = _codex_home(home)
    rebuilds = _patch(module, monkeypatch, _bound_backend(home, data_home))

    async with TestClient(TestServer(_app(module))) as client:
        scan = await client.get("/api/onboarding/import/scan")
        assert scan.status == 200
        codex_row = next(s for s in (await scan.json())["sources"] if s["id"] == "codex")
        assert {c["id"] for c in codex_row["categories"]} == {"skills", "mcp_servers"}

        # While the review is open the person drops the server from Codex.
        config.write_text("", encoding="utf-8")
        response = await client.post("/api/onboarding/import/apply", json=_BODY)
        reply = await response.json()

    # The route refuses the stale pick, as it does when the stale pick is the
    # first phase's; a refusal must mean nothing was imported.
    assert response.status == 400
    assert reply["code"] == "invalid_request"
    assert _installed_skills(data_home) == []
    assert _installed_servers(data_home) == []
    assert rebuilds == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("removed_while_skills_install", "servers"),
    [(False, ["helper"]), (True, [])],
    ids=["fresh-source", "server-removed-after-the-check"],
)
async def test_an_apply_whose_picks_were_fresh_is_not_refused(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    removed_while_skills_install: bool,
    servers: list[str],
) -> None:
    module = importlib.import_module("kiro_crew.dashboard.handlers.onboarding_import")
    home = tmp_path / "home"
    data_home = tmp_path / "crew"
    config = _codex_home(home)

    def before_apply(plan: dict) -> None:
        categories = {item["category_id"] for item in plan["selection"]}
        if removed_while_skills_install and "skills" in categories:
            config.write_text("", encoding="utf-8")

    rebuilds = _patch(module, monkeypatch, _bound_backend(home, data_home, before_apply))

    async with TestClient(TestServer(_app(module))) as client:
        response = await client.post("/api/onboarding/import/apply", json=_BODY)
        reply = await response.json()

    assert response.status == 200
    assert reply["summary"]["imported"] == 3 + len(servers)
    assert _installed_skills(data_home) == ["alpha", "beta", "gamma"]
    assert _installed_servers(data_home) == servers
    assert rebuilds == [1]
