"""The dashboard's default-template write refuses a side turn's generated spec.

A side-panel reply runs under ``<agent>--readonly``, a copy of the agent's spec
that ``dashboard.side_readonly_spec.publish_readonly_spec`` writes into the
agents directory with every pre-approval grant and every hook removed.
Discovery lists that file like a user template, so the templates tab's
``default_eligible`` and the ``PUT /api/config/default-agent`` template write
refuse it by ``is_internal_agent_spec``, as the agent sync and the spawn roster
do. A user's own ``<name>--readonly`` without the owner marker stays eligible.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.agent_discovery import AgentInfo
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.paths import config_dir, kiro_agents_dir
from kiro_crew.dashboard.handlers.agent_templates import api_agent_templates
from kiro_crew.dashboard.handlers.agents import api_default_agent
from kiro_crew.dashboard.side_readonly_spec import OWNER_MARKER, publish_readonly_spec


@pytest.fixture(autouse=True)
def _owner_caller(_floor_monkeypatch):
    """Past the owner boundary; owner-auth has its own enumerated coverage."""
    _floor_monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.source_providers.is_owner_dashboard_request",
        lambda request: True,
    )


@pytest.fixture
def side_spec() -> str:
    """A base ``reviewer``, a user's ``notes--readonly`` and the side spec for ``reviewer``.

    ``kiro_agents_dir()`` is this test's own agents directory: the conftest
    floor pins the data home and the ``~/.kiro`` paths for every test.
    """
    agents_dir = kiro_agents_dir()
    agents_dir.mkdir(parents=True, exist_ok=True)
    for name in ("reviewer", "notes--readonly"):
        (agents_dir / f"{name}.json").write_text(
            json.dumps({"name": name, "tools": ["fs_read"], "allowedTools": ["fs_read"]}),
            encoding="utf-8",
        )
    KiroCrewConfig().save()
    published = publish_readonly_spec("reviewer")
    assert (agents_dir / f"{published.name}.json").is_file()
    return published.name


def _templates_request():
    request = MagicMock(spec=web.Request)
    request.method = "GET"
    request.match_info = {}
    state = MagicMock()
    state.read_folders = AsyncMock(side_effect=lambda read: read([]))
    request.app = {"state": state}
    return request


def _app() -> web.Application:
    app = web.Application()
    app.router.add_route("*", "/api/config/default-agent", api_default_agent)
    return app


@pytest.mark.asyncio
async def test_templates_tab_does_not_offer_the_side_turn_spec_as_default(side_spec):
    resp = await api_agent_templates(_templates_request())
    rows = {r["name"]: r["default_eligible"] for r in json.loads(resp.text)["templates"]}
    assert rows == {"reviewer": True, "notes--readonly": True, side_spec: False}


@pytest.mark.asyncio
async def test_default_write_refuses_the_side_turn_spec_before_writing(side_spec):
    config_file = config_dir() / "config.json"
    async with TestClient(TestServer(_app())) as client:
        before = await (await client.get("/api/config/default-agent")).json()
        saved = config_file.read_bytes()
        refused = await client.put(
            "/api/config/default-agent", json={"agent": side_spec, "agent_kind": "template"}
        )
        refused_body = await refused.json()
        after = await (await client.get("/api/config/default-agent")).json()
        unchanged = config_file.read_bytes()
    assert refused.status == 409, refused_body
    assert refused_body["code"] == "default_template_internal"
    assert unchanged == saved
    assert after["default_template"] == before["default_template"] != side_spec


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["reviewer", "notes--readonly"])
async def test_default_write_still_takes_an_ordinary_template(side_spec, name):
    async with TestClient(TestServer(_app())) as client:
        ok = await client.put(
            "/api/config/default-agent", json={"agent": name, "agent_kind": "template"}
        )
        ok_text = await ok.text()
        final = await (await client.get("/api/config/default-agent")).json()
    assert ok.status == 200, ok_text
    assert final["default_template"] == name


@pytest.mark.asyncio
async def test_locked_recheck_refuses_a_side_spec_published_after_the_probe(monkeypatch):
    """The probe saw the user's own file; by the locked recheck a side turn has
    published its generated spec at that filename, which is another template."""
    kiro_agents_dir().mkdir(parents=True, exist_ok=True)
    KiroCrewConfig().save()
    rows = [
        AgentInfo(
            name="notes--readonly", filename="notes--readonly.json", description="", model=""
        ),
        AgentInfo(
            name="notes--readonly",
            filename="notes--readonly.json",
            description=f"{OWNER_MARKER} of 'notes'",
            model="",
        ),
    ]
    scans: list[int] = []

    def _list_agents(*args, **kwargs):
        scans.append(1)
        return [rows[min(len(scans), 2) - 1]]

    monkeypatch.setattr("kiro_crew.dashboard.handlers.agents.list_agents", _list_agents)
    async with TestClient(TestServer(_app())) as client:
        resp = await client.put(
            "/api/config/default-agent",
            json={"agent": "notes--readonly", "agent_kind": "template"},
        )
        body = await resp.json()
        after = await (await client.get("/api/config/default-agent")).json()
    assert len(scans) == 2
    assert resp.status == 409, body
    assert body["code"] == "stale_binding"
    assert after["default_template"] != "notes--readonly"
