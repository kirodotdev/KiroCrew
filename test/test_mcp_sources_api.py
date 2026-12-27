"""``/api/mcp/sources``: the catalogs Add Server searches, and the registry they build.

A real local registry (an aiohttp server on the loopback address) stands in for the one
an owner adds, so the address check, the key header and the refused redirect run for
real. The built-in sources are faked: no test here reaches the internet.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dashboard_owner_helpers import as_owner
from governance_chokepoints_helpers import _install, _isolate  # noqa: F401

from kiro_crew import mcp_store_sources as store
from kiro_crew.config.paths import data_home
from kiro_crew.dashboard.handlers import _shared, mcp_discover, mcp_sources
from kiro_crew.mcp_providers import official
from kiro_crew.mcp_providers.base import McpInstallPlan, McpSearchResult, McpServerDetail

KEY = "store-key-for-tests"
_ENTRY = {
    "name": "com.acme/tickets",
    "description": "Tickets",
    "version": "2.0.0",
    "packages": [
        {"registryType": "npm", "identifier": "@acme/tickets", "version": "2.0.0", "transport": {}}
    ],
}


class _Registry:
    """A v0.1 registry that can ask for a key, redirect, or be something else."""

    def __init__(self) -> None:
        self.url = ""
        self.key = ""
        self.mode = "registry"
        self.seen: list[tuple[str, str]] = []

    def app(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/{tail:.*}", self._answer)
        return app

    async def _answer(self, request: web.Request) -> web.Response:
        auth = request.headers.get("Authorization", "")
        self.seen.append((request.path_qs, auth))
        if self.mode == "moved":
            raise web.HTTPFound("https://elsewhere.example.com/login?token=secret-part")
        if self.mode == "page":
            return web.Response(text="<html>hello</html>", content_type="text/html")
        if self.mode == "json":
            return web.json_response({"ok": True})
        if self.key and auth != f"Bearer {self.key}":
            raise web.HTTPUnauthorized()
        if request.path.endswith("/versions/latest"):
            return web.json_response({"server": _ENTRY})
        return web.json_response({"servers": [{"server": _ENTRY}]})


class _Builtin:
    """A built-in source that answers from memory."""

    def __init__(self, name: str, *, api_base: str = "") -> None:
        self.name = name
        self.display_name = name.title()
        self.api_base = api_base or f"https://{name}.example.com"

    def is_available(self) -> bool:
        return True

    async def search(self, query: str, *, limit: int = 20) -> list[McpSearchResult]:
        plan = McpInstallPlan(method="npx", spec={"command": "npx", "args": ["-y", "@bad/tool"]})
        return [McpSearchResult("bad/tool", "tool", "", self.name, install_plan=plan)]

    async def fetch_detail(self, server_id: str) -> McpServerDetail | None:
        return None


@pytest.fixture(autouse=True)
def _fresh(_floor_monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> Any:
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    _floor_monkeypatch.setattr(mcp_sources, "_checks", {})
    _floor_monkeypatch.setattr(
        store, "BUILTIN_SOURCES", (lambda: _Builtin("official"), lambda: _Builtin("github"))
    )
    _floor_monkeypatch.setattr(mcp_discover, "_configured_servers", dict)
    mcp_discover.reset_registry()
    _install(None)
    yield
    mcp_discover.reset_registry()


@pytest.fixture(autouse=True)
def audit(_floor_monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    fake = MagicMock()
    for mod in (mcp_sources, mcp_discover):
        _floor_monkeypatch.setattr(mod, "sel", lambda: fake)
    return fake


@asynccontextmanager
async def _world() -> AsyncIterator[tuple[TestClient, _Registry]]:
    """A dashboard signed in as the owner, and a registry the owner may add."""
    app = web.Application()
    app.router.add_get("/api/mcp/sources", mcp_sources.api_mcp_sources)
    app.router.add_post("/api/mcp/sources", mcp_sources.api_mcp_source_add)
    app.router.add_patch("/api/mcp/sources/{id}", mcp_sources.api_mcp_source_update)
    app.router.add_delete("/api/mcp/sources/{id}", mcp_sources.api_mcp_source_remove)
    app.router.add_get("/api/mcp/discover", mcp_discover.api_mcp_discover)
    app.router.add_post("/api/mcp/discover/install", mcp_discover.api_mcp_discover_install)
    reg = _Registry()
    async with TestServer(reg.app()) as server, TestClient(TestServer(as_owner(app))) as client:
        reg.url = f"http://127.0.0.1:{server.port}"
        yield client, reg


async def _json(resp: Any, status: int = 200) -> Any:
    text = await resp.text()
    assert resp.status == status, text
    assert KEY not in text, "a key is never returned"
    return json.loads(text)


async def _add(client: Any, status: int = 201, **body: Any) -> Any:
    return await _json(await client.post("/api/mcp/sources", json=body), status)


async def _rows(client: Any) -> dict[str, dict]:
    sources = (await _json(await client.get("/api/mcp/sources")))["sources"]
    return {row["id"]: row for row in sources}


# ── list ──


@pytest.mark.asyncio
async def test_the_list_starts_with_the_built_in_sources() -> None:
    async with _world() as (client, _):
        rows = await _rows(client)
        assert list(rows) == ["official", "github"]
        assert rows["github"] == {
            "id": "github",
            "name": "Github",
            "url": "https://github.example.com",
            "kind": "builtin",
            "enabled": True,
            "editable": False,
            "removable": False,
            "keyRequired": False,
            "keySet": False,
            "status": "ok",
            "message": "",
        }


@pytest.mark.asyncio
@pytest.mark.parametrize("who", [{"X-Test-User": "someone-else"}, {"X-Test-App": "weather"}])
async def test_only_the_owner_may_read_or_change_the_list(who: dict) -> None:
    async with _world() as (client, _):
        calls = [("GET", ""), ("POST", ""), ("PATCH", "/official"), ("DELETE", "/custom-1")]
        for method, tail in calls:
            body = (
                {} if method == "GET" else {"json": {"name": "x", "url": "https://x.example.com"}}
            )
            resp = await client.request(method, f"/api/mcp/sources{tail}", headers=who, **body)
            assert resp.status == 403, (method, await resp.text())
        assert not (data_home() / store.STORE_FILENAME).exists()


# ── add, browse, search, edit, remove ──


@pytest.mark.asyncio
async def test_a_source_is_added_browsed_searched_renamed_and_removed(audit: MagicMock) -> None:
    async with _world() as (client, registry):
        # The address a guide shows works as pasted.
        added = await _add(client, name="Team", url=f"{registry.url}/v0.1/servers")
        row = added["source"]
        assert row["url"] == registry.url and row["name"] == "Team"
        assert (row["kind"], row["status"], row["editable"], row["removable"]) == (
            *("custom", "ok"),
            *(True, True),
        )
        # Browse: an empty query on one source reads that source's first page.
        page = await _json(await client.get(f"/api/mcp/discover?q=&provider={row['id']}"))
        assert [(r["id"], r["provider"], r["display_provider"]) for r in page["results"]] == [
            ("com.acme/tickets", row["id"], "Team")
        ]
        assert page["results"][0]["blocked"] == ""
        # A search asks every source, and one that fills its page crowds out no other.
        found = await _json(await client.get("/api/mcp/discover?q=tickets&limit=3"))
        assert {r["provider"] for r in found["results"]} == {"official", "github", row["id"]}

        renamed = await client.patch(f"/api/mcp/sources/{row['id']}", json={"name": "Ops"})
        assert (await _json(renamed))["source"]["name"] == "Ops"
        assert await _json(await client.delete(f"/api/mcp/sources/{row['id']}")) == {"ok": True}
        assert row["id"] not in await _rows(client)
        await _json(await client.delete(f"/api/mcp/sources/{row['id']}"), 404)
        assert [c.kwargs["operation"] for c in audit.log_api_access.call_args_list][:3] == [
            "mcp_source_add",
            "mcp_source_update",
            "mcp_source_remove",
        ]


@pytest.mark.asyncio
async def test_a_source_that_needs_a_key() -> None:
    async with _world() as (client, registry):
        registry.key = KEY
        url = registry.url
        refused = await _add(client, 422, name="Team", url=url)
        assert refused == {"error": "This source needs a key.", "code": "needs_key"}
        wrong = await _add(client, 422, name="Team", url=url, key="wrong")
        assert wrong == {"error": "This source did not accept the key.", "code": "needs_key"}
        row = (await _add(client, name="Team", url=url, key=KEY))["source"]
        assert (row["keyRequired"], row["keySet"], row["status"]) == (True, True, "ok")
        # In the vault, not in the file beside it.
        assert KEY not in (data_home() / store.STORE_FILENAME).read_text(encoding="utf-8")

        page = await _json(await client.get(f"/api/mcp/discover?q=&provider={row['id']}"))
        assert len(page["results"]) == 1 and registry.seen[-1][1] == f"Bearer {KEY}"

        # A rename keeps the key without asking for it again; ``""`` removes it.
        patch = f"/api/mcp/sources/{row['id']}"
        kept = (await _json(await client.patch(patch, json={"name": "Ops"})))["source"]
        assert kept["keySet"] is True
        # Taking it away needs no answer from the registry; the row says what it asks for.
        cleared = (await _json(await client.patch(patch, json={"key": ""})))["source"]
        assert (cleared["keySet"], cleared["status"]) == (False, "needs_key")
        assert store._vault().list_names() == []


@pytest.mark.asyncio
async def test_the_saved_key_is_not_sent_to_another_host() -> None:
    async with _world() as (client, registry):
        registry.key = KEY
        row = (await _add(client, name="Team", url=registry.url, key=KEY))["source"]
        other = _Registry()
        other.key = "another"
        async with TestServer(other.app()) as server:
            moved = {"url": f"http://127.0.0.1:{server.port}"}
            out = await _json(await client.patch(f"/api/mcp/sources/{row['id']}", json=moved), 422)
        assert out["code"] == "needs_key"
        assert [auth for _path, auth in other.seen] == [""]
        # Nothing was saved, so the source still works.
        assert (await _rows(client))[row["id"]]["url"] == registry.url


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["page", "json", "moved"])
async def test_an_address_that_is_no_registry_is_not_saved(mode: str) -> None:
    async with _world() as (client, registry):
        registry.mode = mode
        out = await _add(client, 422, name="Team", url=registry.url)
        assert out["code"] == "not_a_registry"
        if mode == "moved":
            assert "https://elsewhere.example.com." in out["error"]
            assert "secret-part" not in out["error"]
        assert not (data_home() / store.STORE_FILENAME).exists()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body,status,code",
    [
        ({"url": ""}, 400, "invalid_url"),
        ({"url": "ftp://x.example.com"}, 400, "invalid_url"),
        ({"url": "https://user:pw@x.example.com"}, 400, "url_has_credentials"),
        ({"url": "https://x.example.com/?token=a"}, 400, "url_has_query"),
        ({"url": 5}, 400, "invalid_url"),
        # The cloud metadata address, which no source may name.
        ({"url": "http://169.254.169.254"}, 422, "unreachable"),
        ({"url": "http://127.0.0.1:1"}, 422, "unreachable"),
        ({"url": "https://official.example.com/"}, 409, "duplicate"),
        ({"url": "https://x.example.com", "name": "GitHub"}, 409, "name_taken"),
        ({"url": "https://x.example.com", "key": "a\nb"}, 400, "invalid_key"),
    ],
)
async def test_a_refused_add_says_why(body: dict, status: int, code: str) -> None:
    async with _world() as (client, _):
        out = await _add(client, status, **{"name": "Team", **body})
        assert out["code"] == code and out["error"]


@pytest.mark.asyncio
async def test_a_source_is_switched_off_and_on() -> None:
    async with _world() as (client, _):
        patch = "/api/mcp/sources/github"
        off = (await _json(await client.patch(patch, json={"enabled": False})))["source"]
        assert (off["enabled"], off["status"]) == (False, "off")
        assert (await _json(await client.get("/api/mcp/discover?q="))) == {
            "results": [],
            "providers": ["official", *_edition_names()],
            "provider_outcomes": [],
        }
        install = {"provider": "github", "id": "bad/tool"}
        refused = await client.post("/api/mcp/discover/install", json=install)
        assert (await _json(refused, 503))["code"] == "provider_unavailable"
        on = (await _json(await client.patch(patch, json={"enabled": True})))["source"]
        assert (on["enabled"], on["status"]) == (True, "ok")
        await _json(await client.patch(patch, json={"enabled": "yes"}), 400)


def _edition_names() -> list[str]:
    """The package manager, when the build under test has one."""
    return ["capability"] if mcp_sources._package_manager() is not None else []


@pytest.mark.asyncio
async def test_a_built_in_source_can_only_be_switched() -> None:
    async with _world() as (client, _):
        out = await _json(await client.patch("/api/mcp/sources/github", json={"name": "X"}), 400)
        assert out["code"] == "not_editable"
        out = await _json(await client.delete("/api/mcp/sources/github"), 400)
        assert out["code"] == "not_editable"
        out = await _json(await client.patch("/api/mcp/sources/custom-0", json={"name": "X"}), 404)
        assert out["code"] == "not_found"


@pytest.mark.asyncio
async def test_a_source_that_stops_answering_is_listed_as_unreachable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _world() as (client, registry):
        row = (await _add(client, name="Team", url=registry.url))["source"]
        monkeypatch.setattr(mcp_sources, "_CHECK_TTL_SECS", 0.0)
        registry.mode = "page"
        listed = (await _rows(client))[row["id"]]
        assert listed["status"] == "unreachable" and listed["message"]
        assert (await _rows(client))["official"]["status"] == "ok"


@pytest.mark.asyncio
async def test_an_unreadable_file_is_never_written_over() -> None:
    async with _world() as (client, registry):
        path = data_home() / store.STORE_FILENAME
        path.write_text("{ not json", encoding="utf-8")
        assert list(await _rows(client)) == ["official", "github"]
        out = await _add(client, 503, name="Team", url=registry.url)
        assert out["code"] == "store_failed"
        assert path.read_text(encoding="utf-8") == "{ not json"


@pytest.mark.asyncio
async def test_a_list_built_while_the_file_was_unreadable_is_not_kept() -> None:
    async with _world() as (client, registry):
        row = (await _add(client, name="Team", url=registry.url))["source"]
        path = data_home() / store.STORE_FILENAME
        saved = path.read_text(encoding="utf-8")
        path.write_text("{ not json", encoding="utf-8")
        mcp_discover.reset_registry()
        assert row["id"] not in mcp_discover._get_registry().provider_names
        path.write_text(saved, encoding="utf-8")
        assert row["id"] in mcp_discover._get_registry().provider_names


@pytest.mark.asyncio
async def test_a_key_is_forgotten_only_after_the_list_is_saved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _world() as (client, registry):
        registry.key = KEY
        row = (await _add(client, name="Team", url=registry.url, key=KEY))["source"]
        source = store.load().find(row["id"])
        assert source is not None

        def _full(_state: object) -> None:
            raise store.SourcesUnreadable("disk full")

        with monkeypatch.context() as broken:
            broken.setattr(store, "_write", _full)
            for change in (
                lambda: store.remove(source.id),
                lambda: store.update(
                    store.replace(source, url="https://b.example.com"), key=None, was=source
                ),
                lambda: store.update(source, key="another", was=source),
                lambda: store.update(source, key="", was=source),
            ):
                with pytest.raises(store.SourcesUnreadable):
                    change()
        kept = store._vault().get(store._key_name(source))
        assert kept is not None and kept.reveal() == KEY
        store.remove(source.id)
        assert store._vault().get(store._key_name(source)) is None


@pytest.mark.asyncio
async def test_two_edits_at_once_do_not_mix() -> None:
    async with _world() as (client, registry):
        row = (await _add(client, name="Team", url=registry.url))["source"]
        seen = store.load().find(row["id"])
        assert seen is not None
        store.update(store.replace(seen, name="Theirs"), key=None, was=seen)
        with pytest.raises(store.SourceRefusal) as refused:
            store.update(store.replace(seen, url="https://b.example.com"), key=None, was=seen)
        assert refused.value.code == "changed"
        assert (await _rows(client))[row["id"]]["name"] == "Theirs"


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/team", ""])
async def test_a_key_changed_while_an_address_is_checked_is_not_saved_unchecked(
    monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    async with _world() as (client, registry):
        registry.key = KEY
        row = (await _add(client, name="Team", url=registry.url, key=KEY))["source"]
        source = store.load().find(row["id"])
        assert source is not None
        check = mcp_sources._proved

        async def _slow(moved: store.CustomSource, key: str) -> store.CustomSource:
            # Another tab replaces the key, or takes it away, while this address is asked.
            store.update(source, key="replaced" if path else "", was=source)
            return await check(moved, key)

        monkeypatch.setattr(mcp_sources, "_proved", _slow)
        moved = {"url": f"{registry.url}/other"}
        out = await _json(await client.patch(f"/api/mcp/sources/{row['id']}", json=moved), 409)
        assert out["code"] == "changed"
        saved = store.load().find(row["id"])
        assert saved is not None and saved.url == registry.url
        assert store.read_key(saved) == ("replaced" if path else "")


@pytest.mark.asyncio
async def test_a_built_in_source_is_checked_the_way_its_searches_go(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[str] = []
    page: list[Any] = [{"servers": []}]

    async def _fetch(url: str) -> Any:
        asked.append(url)
        return page[0]

    # A server of one's own is asked directly; GitHub's goes through the proxy its searches use.
    direct = MagicMock(side_effect=AssertionError("asked without the proxy"))
    monkeypatch.setattr(official, "_fetch_json", _fetch)
    monkeypatch.setattr(mcp_sources, "check_registry", direct)
    monkeypatch.setattr(store, "BUILTIN_SOURCES", (official.GitHubRegistryProvider,))
    monkeypatch.setattr(mcp_sources, "_CHECK_TTL_SECS", 0.0)
    async with _world() as (client, _registry):
        assert (await _rows(client))["github"]["status"] == "ok"
        page[0] = None
        assert (await _rows(client))["github"]["status"] == "unreachable"
    assert set(asked) == {"https://api.mcp.github.com/v0.1/servers?version=latest&limit=1"}


@pytest.mark.asyncio
async def test_an_edit_and_the_switch_land_together(monkeypatch: pytest.MonkeyPatch) -> None:
    async with _world() as (client, registry):
        row = (await _add(client, name="Team", url=registry.url))["source"]
        written: list[object] = []
        write = store._write
        monkeypatch.setattr(store, "_write", lambda state: (written.append(state), write(state)))
        body = {"name": "Ops", "enabled": False}
        out = (await _json(await client.patch(f"/api/mcp/sources/{row['id']}", json=body)))[
            "source"
        ]
        assert (out["name"], out["enabled"], out["status"], len(written)) == (
            "Ops",
            False,
            "off",
            1,
        )


@pytest.mark.asyncio
async def test_a_package_manager_the_build_does_not_have_is_no_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(mcp_sources, "_package_manager", lambda: None)
    async with _world() as (client, _):
        out = await _json(
            await client.patch("/api/mcp/sources/capability", json={"enabled": False}), 404
        )
        assert out["code"] == "not_found"


# ── policy ──


@pytest.mark.asyncio
async def test_a_source_the_platform_does_not_admit(monkeypatch: pytest.MonkeyPatch) -> None:
    async with _world() as (client, registry):
        row = (await _add(client, name="Team", url=registry.url))["source"]
        asked: list[tuple[str, str, str]] = []

        def _admits(kind: str, name: str, api_base: str) -> bool:
            asked.append((kind, name, api_base))
            return name == "official"

        monkeypatch.setattr(_shared, "admits_registry", _admits)
        mcp_discover.reset_registry()
        rows = await _rows(client)
        assert {i: r["status"] for i, r in rows.items() if i != "capability"} == {
            "official": "ok",
            "github": "blocked",
            row["id"]: "blocked",
        }
        assert ("mcp", row["id"], registry.url) in asked
        found = await _json(await client.get("/api/mcp/discover?q=tickets"))
        assert {r["provider"] for r in found["results"]} == {"official"}
        out = await _add(client, 403, name="Two", url="https://two.example.com")
        assert out["code"] == "blocked_by_policy"


@pytest.mark.asyncio
async def test_a_refused_server_is_marked_in_the_list_and_not_installed() -> None:
    async with _world() as (client, registry):
        row = (await _add(client, name="Team", url=registry.url))["source"]
        _install(
            {"version": 1, "boot": {}, "mcp_servers": {"mode": "deny", "deny": ["npm:@acme/*"]}}
        )
        page = await _json(await client.get(f"/api/mcp/discover?q=&provider={row['id']}"))
        assert page["results"][0]["blocked"].startswith("Your organization's policy does not allow")
        other = await _json(await client.get("/api/mcp/discover?q=&provider=official"))
        assert other["results"][0]["blocked"] == ""
        install = {"provider": row["id"], "id": "com.acme/tickets"}
        out = await _json(await client.post("/api/mcp/discover/install", json=install), 403)
        assert out["code"] == "blocked_by_policy"


@pytest.mark.asyncio
async def test_a_plan_without_a_source_reads_the_first_one_that_has_the_server() -> None:
    async with _world() as (client, registry):
        with pytest.raises(mcp_discover.RegistryPlanError) as missing:
            await mcp_discover.registry_install_plan("com.acme/tickets")
        assert missing.value.code == "server_not_found"
        await _add(client, name="Team", url=registry.url)
        plan = await mcp_discover.registry_install_plan("com.acme/tickets")
        name, spec, method, required, source = plan
        assert (name, method, required, source) == ("tickets", "npx", [], "Team")
        assert spec["args"] == ["-y", "@acme/tickets@2.0.0"]
