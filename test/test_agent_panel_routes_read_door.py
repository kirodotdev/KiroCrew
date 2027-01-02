"""The read door: ``GET /api/agent-panel/dashboard/read``.

A script cron bound to a crewmate reads that crewmate's applied Dashboard page and the
values it shows, with no tab open and no model turn. These tests pin who may read (the
record door's own gate), that the Bot is the cron's and never the query's, that the read
leaves the owner's armed page alone, that a value that did not prime is MISSING and not a
default, that page and values are redacted, and that the door reads what the tab reads.
"""

from __future__ import annotations

import dataclasses
import json
import re
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from agent_panel_routes_helpers import _crew_log_on  # noqa: F401 -- autouse fixture by name
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from member_dashboard_package_route_helpers import (  # noqa: F401 -- fixture by name
    CREW,
    PACKAGE_SLUG,
    PATH,
    SLUG,
    _call,
    _fake_cfg,
    _request,
    _Store,
    wired_fixture,
)
from test_agent_panel_routes_record import (  # noqa: F401 -- fixture by name
    CRON_KEY,
    MEMBER_ID,
    _execution,
    _scope_is,
    bound_cron_fixture,
)

from kiro_crew import execution_context
from kiro_crew import members as members_mod
from kiro_crew.artifact_store import dashboard_package as dp
from kiro_crew.crew_log import bus as crew_log_bus
from kiro_crew.cron_script_context import empty_dashboard_read
from kiro_crew.dashboard.handlers import _shared
from kiro_crew.dashboard.handlers import agent_panel as routes
from kiro_crew.dashboard.handlers import member_dashboard as md
from kiro_crew.dashboard_templates import catalog, instance
from kiro_crew.testing.synthetic_credentials import github_classic

READ_PATH = "/api/agent-panel/dashboard/read"
PATH_PLAIN = f"/api/members/{SLUG}/dashboard?member={CREW}"
SECRET = github_classic(seed=31)
#: Above any revision the eager folder has already minted for the slot.
_REVISION = 3_000_000

_HTML = (
    '<p data-dashboard-field="goal"></p><p data-dashboard-field="stuck"></p>'
    '<p data-dashboard-field="verdict"></p>'
    "<script>window.kirocrew.subscribe('goal', (v) => v);</script>"
)


def _package(html: str = _HTML) -> dict[str, Any]:
    """Three fields: one on a warm fold, one on a fold that never primes, one written."""
    return dp.validate_package(
        {
            "kind": "dashboard",
            "bound_to": f"crewmate:{SLUG}",
            "model": {
                "types": {
                    "goal": {
                        "type": "text",
                        "label": "Goal",
                        "source": {"fold": "work", "path": "conductor.goal"},
                    },
                    "stuck": {
                        "type": "text",
                        "label": "Stuck",
                        "source": {"fold": "mistakes", "path": "latest"},
                    },
                    "verdict": {
                        "type": "text",
                        "label": "Verdict",
                        "source": {"agentic": True},
                    },
                }
            },
            "view": {"html": html},
            "theme": {"tokens": {}},
        }
    )


def _warm(monkeypatch: pytest.MonkeyPatch, folds: dict[str, dict[str, Any]]) -> None:
    """Make exactly *folds* warm; every other slot fold has no baseline and never primes."""

    def _baseline(scope: str, key: str, fold: str) -> Any:
        value = folds.get(fold)
        if value is None:
            return None
        return crew_log_bus.FoldAdvanced(
            scope=scope, key=key, fold=fold, revision=_REVISION, value=value, seq=1
        )

    monkeypatch.setattr(crew_log_bus, "_read_baseline", _baseline)


@pytest.fixture(name="door")
def door_fixture(wired: Any, bound_cron: str, monkeypatch: pytest.MonkeyPatch) -> Any:
    """The wired package app, a cron bound to its Bot, and a package with three fields."""
    monkeypatch.setattr(
        execution_context,
        "member_config_for_id",
        lambda _cfg, member_id: (CREW, SimpleNamespace(member_id=member_id)),
    )
    wired.store.content = dp.dump_package(_package())
    # A fresh record keeps the older rule: the page is the one the Bot's binding names.
    monkeypatch.setattr("kiro_crew.dashboard_agentic.bound_package", lambda _slug: PACKAGE_SLUG)
    _warm(monkeypatch, {"work": {"conductor": {"goal": "ship the host"}}})

    @web.middleware
    async def _internal(request: web.Request, handler: Any) -> web.StreamResponse:
        request["internal_auth"] = True
        request["peer_verified"] = True
        request["app"] = ""
        return await handler(request)

    wired.app.middlewares.append(_internal)
    routes.register_agent_panel_routes(wired.app)
    return wired


@asynccontextmanager
async def _client(door: Any):
    c = TestClient(TestServer(door.app))
    await c.start_server()
    try:
        yield c
    finally:
        await c.close()


async def _read(c: TestClient, query: str = "", key: str = CRON_KEY) -> tuple[int, Any]:
    with patch.object(md.KiroCrewConfig, "load", return_value=_fake_cfg()):
        resp = await c.get(READ_PATH + query, headers={"X-Session-Key": key})
        return resp.status, await resp.json()


# ----------------------------------------------------------------- who may read


@pytest.mark.asyncio
async def test_a_caller_that_is_not_an_attested_cron_is_refused(door, monkeypatch):
    _scope_is(monkeypatch, _shared.MemberScope("dashboard:chat-1", True, "", None))
    async with _client(door) as c:
        status, body = await _read(c, key="dashboard:chat-1")
    assert (status, body["code"]) == (403, "caller_not_cron")
    assert "read its dashboard" in body["error"]


@pytest.mark.asyncio
async def test_a_cron_bound_to_no_bot_is_refused(door, monkeypatch):
    _scope_is(monkeypatch, _shared.MemberScope(CRON_KEY, True, "", _execution(None)))
    async with _client(door) as c:
        status, body = await _read(c)
    assert (status, body["code"]) == (403, "cron_not_member_bound")
    assert "dashboard to read" in body["error"]


@pytest.mark.asyncio
async def test_an_app_token_caller_is_turned_away(door):
    """The 404 every member route gives an app identity, before any identity is read."""

    @web.middleware
    async def _as_app(request: web.Request, handler: Any) -> web.StreamResponse:
        request["app"] = "some-app"
        return await handler(request)

    door.app.middlewares.append(_as_app)
    async with _client(door) as c:
        # Later middleware wraps closer to the handler, so it overrides the plain one's "".
        status, _body = await _read(c)
    assert status == 404


@pytest.mark.asyncio
async def test_the_door_closes_with_the_crew_panel_switch(door, monkeypatch):
    monkeypatch.setattr(members_mod, "crew_panel_enabled", lambda: False)
    async with _client(door) as c:
        status, body = await _read(c)
    assert (status, body["code"]) == (403, "crew_panel_disabled")


@pytest.mark.asyncio
async def test_the_bot_is_the_crons_and_never_the_querys(door):
    """A query that names another Bot is read by nothing: the body is the bound Bot's page."""
    async with _client(door) as c:
        status, plain = await _read(c)
        other = await _read(c, "?slug=nyx&member=Nyx&dashboard=nyx-dashboard")
    assert status == 200
    assert plain["page_version"] == 4
    assert other == (200, plain)


# ------------------------------------------------------------------ what it reads


@pytest.mark.asyncio
async def test_a_warm_read_with_no_tab_open_answers_real_values_and_leaves_the_pages_alone(door):
    pages = door.app.setdefault("member_dashboard_live_pages", {})
    disarmed: list[str] = []
    sentinel = SimpleNamespace(version=7, disarm=lambda: disarmed.append("someone"))
    pages[("someone", "else")] = sentinel
    before = dict(pages)
    async with _client(door) as c:
        status, body = await _read(c)
    assert status == 200
    assert body["read"]["fields"] == {"goal": "ship the host"}
    assert body["page_version"] == 4
    assert body["fields"] == {"goal": "text", "stuck": "text", "verdict": "text"}
    assert 'data-dashboard-field="goal"' in body["page_html"]
    assert set(body["read"]) <= {
        "fields",
        "agentic",
        "written_at",
        "missing",
        "stale_after",
        "locale",
    }
    assert door.app["member_dashboard_live_pages"] is pages
    assert dict(pages) == before and pages[("someone", "else")] is sentinel
    assert disarmed == [], "the door disarmed the owner's page"
    assert door.frames == [], "the door pushed a frame to the owner's sockets"


@pytest.mark.asyncio
async def test_the_owners_armed_page_and_its_version_counter_are_untouched(door):
    await _call(md.api_member_dashboard, _request(door.app, "GET", PATH))
    pages = door.app["member_dashboard_live_pages"]
    page = pages[(SLUG, PACKAGE_SLUG)]
    version = page._version
    async with _client(door) as c:
        status, _body = await _read(c)
    assert status == 200
    assert pages[(SLUG, PACKAGE_SLUG)] is page
    assert page._version == version and page._armed


@pytest.mark.asyncio
async def test_a_field_that_never_primed_is_missing_and_carries_no_default(door):
    async with _client(door) as c:
        _status, body = await _read(c)
    read = body["read"]
    assert read["missing"] == ["stuck", "verdict"]
    assert "stuck" not in read["fields"] and "verdict" not in read["fields"]
    assert read["fields"] == {"goal": "ship the host"}


@pytest.mark.asyncio
async def test_the_door_reads_what_the_tab_reads(door):
    await _call(md.api_member_dashboard, _request(door.app, "GET", PATH))
    tab = door.app["member_dashboard_live_pages"][(SLUG, PACKAGE_SLUG)].first_frame()
    async with _client(door) as c:
        _status, body = await _read(c)
    for key in ("fields", "missing", "agentic"):
        assert body["read"][key] == tab[key], key


@pytest.mark.asyncio
async def test_a_credential_in_a_value_and_in_the_page_is_redacted_in_both(door, monkeypatch):
    _warm(monkeypatch, {"work": {"conductor": {"goal": f"key {SECRET} seen"}}})
    marker = "PAGE-MARKER"
    door.store.content = dp.dump_package(_package(_HTML + f"<!-- {marker} -->")).replace(
        marker, SECRET
    )
    async with _client(door) as c:
        status, body = await _read(c)
    assert status == 200, body
    assert SECRET not in body["read"]["fields"]["goal"]
    assert SECRET not in body["page_html"]
    assert SECRET not in str(body)


@pytest.mark.asyncio
async def test_a_bot_with_no_applied_page_answers_an_empty_page(door, monkeypatch):
    monkeypatch.setattr("kiro_crew.dashboard_agentic.bound_package", lambda _slug: "")
    async with _client(door) as c:
        status, body = await _read(c)
    assert (status, body) == (200, empty_dashboard_read())
    # The shape a script indexes without a guard.
    assert body["read"] == {
        "fields": {},
        "agentic": [],
        "written_at": {},
        "missing": [],
        "stale_after": {},
        "locale": "",
    }


@pytest.mark.asyncio
async def test_a_package_bound_to_another_bot_is_the_tabs_refusal(door):
    door.store.content = dp.dump_package(_package()).replace(f"crewmate:{SLUG}", "crewmate:nyx")
    async with _client(door) as c:
        status, body = await _read(c)
    assert status in (403, 409), body
    assert body["code"] in ("dashboard_not_bound", "dashboard_refused")
    assert "page_html" not in body


# ----------------------------------------------------- a Bot on a template instance

_TEMPLATE = {
    "id": "read-door-board",
    "version": 1,
    "title": "Read door board",
    "description": "A template this test owns.",
    "source": "builtin",
    "fields": {"credits": {"type": "number", "source": {"fold": "usage", "path": "credits"}}},
}
_TEMPLATE_HTML = '<div><b data-dashboard-field="credits"></b></div>'
_ISLAND = re.compile(r'<script type="application/json" id="[^"]+">(.*?)</script>', re.S)


@pytest.fixture(name="on_template")
def on_template_fixture(door: Any, tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    """The Bot adopted a shipped template: its page in force is a template instance."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    builtin = tmp_path / "builtin" / _TEMPLATE["id"]
    builtin.mkdir(parents=True)
    (builtin / "manifest.json").write_text(json.dumps(_TEMPLATE), encoding="utf-8")
    (builtin / "template.html").write_text(_TEMPLATE_HTML, encoding="utf-8")
    monkeypatch.setattr(catalog, "builtin_dir", lambda: builtin.parent)
    monkeypatch.setattr("kiro_crew.dashboard_agentic.bound_package", lambda _slug: "")
    _warm(monkeypatch, {"usage": {"credits": 12.5}})
    instance.adopt(SLUG, _TEMPLATE["id"])
    return door


@pytest.mark.asyncio
async def test_a_bot_on_a_template_instance_reads_that_page(on_template):
    async with _client(on_template) as c:
        status, body = await _read(c)
    assert status == 200
    assert 'data-dashboard-field="credits"' in body["page_html"]
    assert body["page_version"] >= 1
    assert body["fields"] == {"credits": "number"}
    assert body["read"]["fields"] == {"credits": 12.5}
    assert set(body["read"]) == set(empty_dashboard_read()["read"])


@pytest.mark.asyncio
async def test_the_door_reads_what_the_tab_reads_for_a_template_instance(on_template):
    status, tab = await _call(md.api_member_dashboard, _request(on_template.app, "GET", PATH_PLAIN))
    assert status == 200 and tab["state"] == "live"
    island = json.loads(_ISLAND.search(tab["rendered_html"]).group(1))
    async with _client(on_template) as c:
        _status, body = await _read(c)
    assert body["page_html"] == tab["html"]
    assert body["page_version"] == tab["instance_version"]
    for key in ("fields", "missing", "agentic"):
        assert body["read"][key] == island[key], key


@pytest.mark.asyncio
async def test_a_template_panel_field_reads_the_published_panel_as_the_tab_does(
    on_template, tmp_path, monkeypatch
):
    template = {
        **_TEMPLATE,
        "id": "read-door-panel",
        "fields": {"note": {"type": "object", "source": {"fold": "panel", "path": "data"}}},
    }
    builtin = tmp_path / "builtin" / template["id"]
    builtin.mkdir(parents=True)
    (builtin / "manifest.json").write_text(json.dumps(template), encoding="utf-8")
    (builtin / "template.html").write_text(
        '<div data-dashboard-field="note"></div>', encoding="utf-8"
    )
    monkeypatch.setattr(catalog, "builtin_dir", lambda: builtin.parent)
    instance.adopt(SLUG, template["id"])
    published = {"data": {"headline": "shipped"}, "published_at": "2026-12-27T00:00:00Z"}
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.agent_panel.owned_panel_record",
        lambda *_a, **_k: published,
    )
    status, tab = await _call(md.api_member_dashboard, _request(on_template.app, "GET", PATH_PLAIN))
    assert status == 200
    island = json.loads(_ISLAND.search(tab["rendered_html"]).group(1))
    async with _client(on_template) as c:
        status, body = await _read(c)
    assert status == 200, body
    assert body["read"]["fields"]["note"] == {"headline": "shipped"}
    assert body["read"]["fields"] == island["fields"]
    assert body["read"]["missing"] == island["missing"] == []


@pytest.mark.asyncio
async def test_a_template_instance_in_the_error_state_is_refused_not_answered_empty(
    on_template, monkeypatch
):
    real = instance.read
    broken = dataclasses.replace(
        real(SLUG),
        state=instance.STATE_ERROR,
        state_reason=f"the stored copy no longer loads: token {SECRET}",
    )
    monkeypatch.setattr(instance, "read", lambda _slug: broken)
    async with _client(on_template) as c:
        status, body = await _read(c)
    assert (status, body["code"]) == (409, "dashboard_refused")
    assert "no longer loads" in body["error"]
    assert SECRET not in str(body)
    assert "page_html" not in body


# ----------------------------------------------------------------- the theme style


@pytest.mark.asyncio
async def test_a_package_with_a_theme_returns_its_style_first_as_the_tab_does(door):
    package = _package()
    package["theme"] = {"tokens": {"--kc-accent": "#4caf50"}}
    door.store.content = dp.dump_package(dp.validate_package(package))
    async with _client(door) as c:
        _status, body = await _read(c)
    html = body["page_html"]
    assert html.startswith("<style>") and "--kc-accent" in html.split("</style>")[0]
    assert 'data-dashboard-field="goal"' in html.split("</style>", 1)[1]
