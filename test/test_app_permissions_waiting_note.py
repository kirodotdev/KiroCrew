"""One bell note when an update leaves an enabled app with permissions waiting.

Contract under test (``apps/permissions_waiting_note.py``):
- an update of an installed, enabled app that holds back a new ``permissions.api``
  entry, or a new entry of another family (``permissions.events``), puts one
  ``system.apps`` note in the bell, named by the app's name, linking to its
  detail page, at the channel's default priority, with no action;
- a disabled app, and an update that adds nothing, ring nothing;
- only an entry the update's snapshot lacks rings: what an install left waiting
  rings nothing, through any number of updates that add nothing, and a call with
  no snapshot never rings;
- the waiting set holds only what the page's approval offers: a watch recipe's
  separate yes, a site the owner removed, and a framed-origin or link declaration
  that fails validation are not in it;
- a set that only shrank keeps the stored note; a set with a new entry removes the
  stored note first, so the new one rings;
- once the owner approves (``enable_app(grants_consent=...)``), removes the waiting
  site, disables or uninstalls the app, the call removes the stored note;
- the update route reaches the producer after a successful update only, the
  register route on a re-registration only (a first registration over an app
  folder that already holds an ``app.json`` included, and an unsafe name answers
  400 without it), the store install routes over an installed app, and the
  approval, disable and uninstall routes; a producer failure never fails the
  update.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web

from kiro_crew.apps import (
    browser_recipes,
    browser_sites,
    crew_api_grant,
    manager,
)
from kiro_crew.apps import permissions_waiting_note as note_mod
from kiro_crew.apps import (
    protected_app_state,
    routes_install,
)
from kiro_crew.apps.manager import (
    APP_MANIFEST_FILENAME,
    app_dir,
    disable_app,
    enable_app,
    get_app_manifest,
    install_app,
    uninstall_app,
    update_app,
)
from kiro_crew.apps.point_grants import grant_source
from kiro_crew.dashboard import token_auth
from kiro_crew.notifications.bus import NotificationBus

APP = "perm-demo"
OLD_API = "/api/status"
NEW_API = "/api/sessions"
SITE = "https://www.example.com/watch"
SKIP_AD = {"name": "skip_ad", "site": SITE, "watch": True, "steps": [{"click": ".skip"}]}


class _State:
    """What the note producer reads off the dashboard state."""

    def __init__(self) -> None:
        self._notification_log: list[dict[str, Any]] = []
        self.notification_bus = NotificationBus(sink=self._deliver)
        self.last_notification_persist: asyncio.Future[bool] | None = None
        self.dismissed: list[str] = []

    def _deliver(self, note: dict[str, Any]) -> None:
        self._notification_log.append(note)
        done: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        done.set_result(True)
        self.last_notification_persist = done

    async def dismiss_notification(self, *, source: str, key: str) -> tuple[bool, bool]:
        held = [
            n for n in self._notification_log if n.get("source") == source and n.get("key") == key
        ]
        self.dismissed.append(key)
        self._notification_log[:] = [n for n in self._notification_log if n not in held]
        return bool(held), True


def _source(tmp_path, sub, version="1.0.0", api=(OLD_API,), events=(), **permissions):
    src = tmp_path / sub / APP
    src.mkdir(parents=True)
    manifest = {
        "name": APP,
        "version": version,
        "displayName": "Display Name An Author Chose",
        "description": "permissions waiting note",
        "author": "tester",
        "permissions": {"api": list(api), "events": list(events), **permissions},
    }
    (src / APP_MANIFEST_FILENAME).write_text(json.dumps(manifest), encoding="utf-8")
    return src


@pytest.fixture()
def app_home(tmp_path, monkeypatch):
    home = tmp_path / "kirocrew-home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    (home / "config.json").write_text(
        json.dumps({"agent": {"apps_allow_third_party": True}}), encoding="utf-8"
    )
    monkeypatch.setattr(token_auth, "_app_perms_cache", {})
    return home


def _installed_v1(tmp_path, *, enabled=True, **permissions):
    assert install_app(_source(tmp_path, "v1", **permissions)).ok
    if enabled:
        assert enable_app(APP).ok


def _notes(state: _State) -> list[dict[str, Any]]:
    return [n for n in state._notification_log if n.get("channel") == "system.apps"]


@pytest.mark.asyncio
async def test_an_update_holding_back_an_api_entry_rings_one_note(tmp_path, app_home):
    _installed_v1(tmp_path)
    before = await note_mod.snapshot(APP)
    assert before == {}
    result = update_app(_source(tmp_path, "v2", "1.1.0", api=[OLD_API, NEW_API]))
    assert result.ok, result.error
    assert "stay off until you approve them" in result.message
    state = _State()

    assert await note_mod.publish(state, APP, before=before) is True

    (note,) = _notes(state)
    assert note["source"] == "system"
    from kiro_crew.notifications.bus import SYSTEM_CHANNELS

    # The channel's default: passive, so no app update pops up.
    assert note["priority"] == SYSTEM_CHANNELS["system.apps"] == "passive"
    assert note["url"] == f"/apps/detail/{APP}"
    assert note["title"] == f"{APP} has new permissions waiting"
    assert "review and approve them on the app's page" in note["body"]
    assert "Display Name" not in note["title"] + note["body"]
    assert note["i18n"] == {"id": "app_permissions_waiting", "params": {"name": APP}}
    assert not note.get("actions")
    assert note["waits_on_person"] is True
    assert note["key"] == f"app-permissions-waiting:{APP}"
    assert note_mod.waiting_permissions(APP) == {"api": [NEW_API]}


@pytest.mark.asyncio
async def test_an_update_holding_back_an_events_entry_rings_too(tmp_path, app_home):
    _installed_v1(tmp_path)
    before = await note_mod.snapshot(APP)
    assert update_app(_source(tmp_path, "v2", "1.1.0", events=["log"])).ok
    state = _State()

    assert await note_mod.publish(state, APP, before=before) is True

    assert len(_notes(state)) == 1
    assert note_mod.waiting_permissions(APP) == {"events": ["log"]}


@pytest.mark.asyncio
async def test_a_disabled_app_rings_nothing(tmp_path, app_home):
    _installed_v1(tmp_path)
    assert disable_app(APP).ok
    before = await note_mod.snapshot(APP)
    assert update_app(_source(tmp_path, "v2", "1.1.0", api=[OLD_API, NEW_API])).ok
    state = _State()

    assert await note_mod.publish(state, APP, before=before) is False
    assert _notes(state) == []


@pytest.mark.asyncio
async def test_an_update_adding_nothing_rings_nothing(tmp_path, app_home):
    _installed_v1(tmp_path)
    before = await note_mod.snapshot(APP)
    assert update_app(_source(tmp_path, "v2", "1.1.0")).ok
    state = _State()

    assert await note_mod.publish(state, APP, before=before) is False
    assert _notes(state) == []


@pytest.mark.asyncio
async def test_the_same_waiting_set_rings_once_and_a_new_one_rings_again(tmp_path, app_home):
    _installed_v1(tmp_path)
    before = await note_mod.snapshot(APP)
    assert update_app(_source(tmp_path, "v2", "1.1.0", api=[OLD_API, NEW_API])).ok
    state = _State()
    assert await note_mod.publish(state, APP, before=before) is True
    first = _notes(state)[0]
    first["acknowledged"] = True  # read, still stored

    before = await note_mod.snapshot(APP)
    assert update_app(_source(tmp_path, "v2b", "1.1.1", api=[OLD_API, NEW_API])).ok
    assert await note_mod.publish(state, APP, before=before) is False
    assert _notes(state) == [first]
    assert state.dismissed == []

    before = await note_mod.snapshot(APP)
    assert update_app(_source(tmp_path, "v3", "1.2.0", api=[OLD_API, NEW_API], events=["log"])).ok
    assert await note_mod.publish(state, APP, before=before) is True
    (note,) = _notes(state)
    assert note is not first
    assert note_mod.waiting_permissions(APP) == {"api": [NEW_API], "events": ["log"]}
    assert state.dismissed == [f"app-permissions-waiting:{APP}"]


@pytest.mark.asyncio
async def test_what_an_install_left_waiting_rings_only_once_an_update_adds_to_it(
    tmp_path, app_home
):
    # An install never approves the owner-approved families: the site waits from the start.
    _installed_v1(tmp_path, browserSites=[SITE])
    assert note_mod.waiting_permissions(APP) == {"browserSites": [SITE]}
    state = _State()

    for sub in ("v1b", "v1c"):  # a same-version sync, then the next one
        before = await note_mod.snapshot(APP)
        assert update_app(_source(tmp_path, sub, browserSites=[SITE])).ok
        assert await note_mod.publish(state, APP, before=before) is False
    assert _notes(state) == []

    before = await note_mod.snapshot(APP)
    v2 = _source(tmp_path, "v2", "1.1.0", api=[OLD_API, NEW_API], browserSites=[SITE])
    assert update_app(v2).ok
    assert await note_mod.publish(state, APP, before=before) is True
    assert len(_notes(state)) == 1


@pytest.mark.asyncio
async def test_a_call_with_no_snapshot_never_rings(tmp_path, app_home):
    _installed_v1(tmp_path)
    assert update_app(_source(tmp_path, "v2", "1.1.0", api=[OLD_API, NEW_API])).ok
    state = _State()

    assert await note_mod.publish(state, APP) is False
    assert _notes(state) == []
    assert note_mod.waiting_permissions(APP) == {"api": [NEW_API]}


@pytest.mark.asyncio
async def test_a_waiting_set_that_only_shrank_keeps_the_stored_note(tmp_path, app_home):
    _installed_v1(tmp_path)
    before = await note_mod.snapshot(APP)
    assert update_app(_source(tmp_path, "v2", "1.1.0", api=[OLD_API, NEW_API], events=["log"])).ok
    state = _State()
    assert await note_mod.publish(state, APP, before=before) is True
    (first,) = _notes(state)

    # A partial approval: the events entry still waits, and nothing new does.
    assert enable_app(APP, grants_consent={"api": [NEW_API]}).ok
    assert await note_mod.publish(state, APP) is False

    assert _notes(state) == [first]
    assert state.dismissed == []


@pytest.mark.asyncio
async def test_only_what_the_page_offers_for_approval_waits(tmp_path, app_home, monkeypatch):
    browser = {"browserSites": [SITE], "browserRecipes": [SKIP_AD]}
    _installed_v1(tmp_path, **browser)
    (recipe,) = browser_recipes.browser_recipe_grant_entries(browser)["browserRecipes"]
    # The owner approves the recipe, leaves its watch off and removes the site.
    assert enable_app(APP, grants_consent={"browserRecipes": [recipe]}).ok
    browser_sites.site_change(APP, "remove", SITE)
    before = await note_mod.snapshot(APP)
    assert update_app(_source(tmp_path, "v2", "1.1.0", api=[OLD_API, NEW_API], **browser)).ok
    state = _State()

    assert await note_mod.publish(state, APP, before=before) is True
    assert len(_notes(state)) == 1
    assert note_mod.waiting_permissions(APP) == {"api": [NEW_API]}

    # Approving what the page offers ends the wait, with no new note for the rest, and is
    # audited as the whole approval it is.
    audited: list[Any] = []
    monkeypatch.setattr(
        manager,
        "sel",
        lambda: SimpleNamespace(
            log_api_access=lambda **row: audited.append((row["operation"], row["outcome"]))
        ),
    )
    assert enable_app(APP, grants_consent={"api": [NEW_API]}).ok
    assert audited == [("grants_approved", "success")]
    assert await note_mod.publish(state, APP) is False
    assert _notes(state) == []
    assert state.dismissed == [f"app-permissions-waiting:{APP}"]


def test_an_unread_crew_api_approval_is_no_answer(tmp_path, app_home, monkeypatch):
    _installed_v1(tmp_path, crewApi=["instance:read"])
    monkeypatch.setattr(crew_api_grant, "_approved", lambda name, declared: None)

    assert note_mod.has_permissions_waiting(APP) is None


@pytest.mark.asyncio
async def test_an_installed_app_whose_manifest_breaks_keeps_its_note(tmp_path, app_home):
    _installed_v1(tmp_path)
    state = _State()
    assert update_app(_source(tmp_path, "v2", "1.1.0", api=[OLD_API, NEW_API])).ok
    assert await note_mod.publish(state, APP, before={})
    (app_dir(APP) / APP_MANIFEST_FILENAME).write_text("{", encoding="utf-8")

    assert note_mod.has_permissions_waiting(APP) is None
    assert not await note_mod.publish(state, APP)
    assert _notes(state)


@pytest.mark.asyncio
async def test_unread_browser_sites_do_not_silence_another_new_entry(tmp_path, app_home):
    sites = ["https://example.com/*"]
    _installed_v1(tmp_path, browserSites=sites)
    record = protected_app_state._owner_sites_path(APP)
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text("{not json", encoding="utf-8")

    before = await note_mod.snapshot(APP)
    assert before == {}
    v2 = _source(tmp_path, "v2", "1.1.0", api=[OLD_API, NEW_API], browserSites=sites)
    assert update_app(v2).ok

    assert await note_mod.publish(_State(), APP, before)


@pytest.mark.parametrize(
    ("section", "value", "family"),
    [
        ("ui", {"frameSources": ["https://x.com; script-src *"]}, "frameSources"),
        (
            "contributes",
            {"linkOpen": [{"id": "open", "hosts": [], "fullUrl": True}]},
            "linkOpenFullUrl",
        ),
        (
            "contributes",
            {"linkPreviews": [{"id": "preview", "fullUrl": True}]},
            "linkPreviewFullUrl",
        ),
    ],
)
def test_a_declaration_the_page_offers_none_of_does_not_wait(
    tmp_path, app_home, section, value, family
):
    _installed_v1(tmp_path)
    assert update_app(_source(tmp_path, "v2", "1.1.0", api=[OLD_API, NEW_API])).ok
    # Written past validation, as a re-registration's manifest is: the page offers none of it.
    manifest_path = app_dir(APP) / APP_MANIFEST_FILENAME
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    data[section] = value
    manifest_path.write_text(json.dumps(data), encoding="utf-8")
    approved = note_mod._effective_approved_grants(APP, note_mod._read_installed(APP))
    from kiro_crew.apps.app_agent_tools import tool_approval

    live = get_app_manifest(APP)
    assert note_mod._widening_entries(
        APP, approved, grant_source(live), tools=tool_approval(APP, live)
    )[family]

    assert note_mod.waiting_permissions(APP) == {"api": [NEW_API]}


@pytest.mark.asyncio
@pytest.mark.parametrize("turn_off", [disable_app, uninstall_app])
async def test_a_disable_or_uninstall_then_the_call_removes_the_note(tmp_path, app_home, turn_off):
    _installed_v1(tmp_path)
    before = await note_mod.snapshot(APP)
    assert update_app(_source(tmp_path, "v2", "1.1.0", api=[OLD_API, NEW_API])).ok
    state = _State()
    assert await note_mod.publish(state, APP, before=before) is True

    assert turn_off(APP).ok
    assert await note_mod.publish(state, APP) is False

    assert _notes(state) == []


@pytest.mark.asyncio
async def test_the_approval_removes_the_note(tmp_path, app_home):
    _installed_v1(tmp_path)
    before = await note_mod.snapshot(APP)
    assert update_app(_source(tmp_path, "v2", "1.1.0", api=[OLD_API, NEW_API])).ok
    state = _State()
    assert await note_mod.publish(state, APP, before=before) is True

    assert enable_app(APP, grants_consent={"api": [NEW_API], "events": []}).ok
    assert await note_mod.publish(state, APP) is False

    assert _notes(state) == []


@pytest.mark.asyncio
async def test_a_failure_to_work_out_the_note_is_logged_not_raised(monkeypatch, app_home):
    def boom(_name: str) -> dict[str, list[str]]:
        raise OSError("unreadable")

    monkeypatch.setattr(note_mod, "waiting_permissions", boom)

    assert await note_mod.publish(_State(), APP) is False


@pytest.mark.asyncio
async def test_removing_the_waiting_site_on_the_page_removes_the_note(tmp_path, app_home):
    # Call level: ``handle_change_site`` makes this call after a successful change.
    _installed_v1(tmp_path)
    before = await note_mod.snapshot(APP)
    assert update_app(_source(tmp_path, "v2", "1.1.0", browserSites=[SITE])).ok
    state = _State()
    assert await note_mod.publish(state, APP, before=before) is True

    browser_sites.site_change(APP, "remove", SITE)
    assert await note_mod.publish(state, APP) is False

    assert _notes(state) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(("status", "called"), [(200, True), (400, False)])
async def test_the_update_route_reaches_the_producer_after_a_successful_update(
    monkeypatch, status, called
):
    from kiro_crew import bot_chat_app_tools

    seen: list[tuple[str, Any]] = []
    snap = {"api": [OLD_API]}

    async def fake_update(_request: Any) -> web.Response:
        return web.json_response({"ok": status == 200}, status=status)

    async def fake_snapshot(_name: str) -> dict[str, list[str]]:
        return snap

    async def fake_publish(_state: Any, name: str, before: Any = None) -> bool:
        seen.append((name, before))
        return True

    async def nothing(_state: Any) -> None:
        return None

    monkeypatch.setattr(routes_install, "_update_app", fake_update)
    monkeypatch.setattr(note_mod, "snapshot", fake_snapshot)
    monkeypatch.setattr(note_mod, "publish", fake_publish)
    monkeypatch.setattr(bot_chat_app_tools, "after_app_change", nothing)

    class _Request:
        app: dict[str, Any] = {"state": _State()}
        match_info = {"name": APP}

    resp = await routes_install.handle_update_app(_Request())  # type: ignore[arg-type]

    assert resp.status == status
    assert seen == ([(APP, snap)] if called else [])


def _recording_publish(seen: list[tuple[str, Any]]) -> Any:
    async def fake_publish(_state: Any, name: str, before: Any = None) -> bool:
        seen.append((name, before))
        return False

    return fake_publish


@pytest.mark.asyncio
async def test_the_register_route_reaches_the_producer_on_a_re_registration_only(
    monkeypatch, app_home
):
    from aiohttp.test_utils import TestClient, TestServer
    from apps_routes_coverage_helpers import _make_app as _make_routes_app

    seen: list[tuple[str, Any]] = []
    monkeypatch.setattr(note_mod, "publish", _recording_publish(seen))
    manifest = {
        "name": "self-app",
        "version": "1.0.0",
        "displayName": "Self App",
        "permissions": {"browserSites": [SITE]},
    }
    body = {"name": "self-app", "version": "1.0.0", "displayName": "Self App", "manifest": manifest}
    async with TestClient(TestServer(_make_routes_app(dashboard_user="owner"))) as client:
        assert (await client.post("/api/apps/register", json=body)).status == 201
        assert seen == []
        # The next launch sends the same body: what the first one left waiting is
        # the snapshot, so nothing in it is new.
        resp = await client.post("/api/apps/register", json=body)
        assert resp.status < 400

    assert seen == [("self-app", {"browserSites": [SITE]})]


@pytest.mark.asyncio
async def test_the_register_route_refuses_an_unsafe_name_with_400(monkeypatch, app_home):
    from aiohttp.test_utils import TestClient, TestServer
    from apps_routes_coverage_helpers import _make_app as _make_routes_app

    seen: list[tuple[str, Any]] = []
    monkeypatch.setattr(note_mod, "publish", _recording_publish(seen))
    assert await note_mod.snapshot("a/b") is None
    body = {"name": "a/b", "version": "1", "displayName": "X"}
    async with TestClient(TestServer(_make_routes_app(dashboard_user="owner"))) as client:
        assert (await client.post("/api/apps/register", json=body)).status == 400

    assert seen == []


@pytest.mark.asyncio
async def test_the_approval_disable_and_uninstall_routes_reach_the_producer(tmp_path, monkeypatch):
    import apps_routes_coverage_helpers as route_helpers
    from aiohttp.test_utils import TestClient, TestServer

    import kiro_crew.apps.routes as routes_mod
    from kiro_crew.apps import teardown as teardown_mod

    route_helpers._setup_env(tmp_path, monkeypatch)
    route_helpers._install(tmp_path)
    route_app = route_helpers.APP
    assert enable_app(route_app).ok
    seen: list[tuple[str, Any]] = []
    monkeypatch.setattr(note_mod, "publish", _recording_publish(seen))
    monkeypatch.setattr(teardown_mod, "stop_app_backend", lambda _name: None)
    monkeypatch.setattr(routes_mod, "start_app_backend", lambda _name: None)
    async with TestClient(TestServer(route_helpers._make_app(dashboard_user="owner"))) as client:
        consent = {"grantsConsent": {"api": [], "events": []}}
        assert (await client.post(f"/api/apps/{route_app}/enable", json=consent)).status == 200
        assert seen == [(route_app, None)]
        assert (await client.post(f"/api/apps/{route_app}/disable")).status == 200
        assert seen == [(route_app, None)] * 2
        resp = await client.post(
            f"/api/apps/{route_app}/uninstall", json={"keep_dependencies": True}
        )
        assert resp.status == 200, await resp.text()

    assert seen == [(route_app, None)] * 3


@pytest.mark.asyncio
async def test_a_first_registration_over_a_folder_manifest_is_not_an_update(monkeypatch, app_home):
    from aiohttp.test_utils import TestClient, TestServer
    from apps_routes_coverage_helpers import _make_app as _make_routes_app

    manifest = {
        "name": "self-app",
        "version": "1.0.0",
        "displayName": "Self App",
        "permissions": {"browserSites": [SITE]},
    }
    # The app laid out its own folder before it registered.
    app_dir("self-app").mkdir(parents=True)
    (app_dir("self-app") / APP_MANIFEST_FILENAME).write_text(json.dumps(manifest), encoding="utf-8")
    assert await note_mod.snapshot("self-app") is None
    seen: list[tuple[str, Any]] = []
    monkeypatch.setattr(note_mod, "publish", _recording_publish(seen))
    body = {"name": "self-app", "version": "1.0.0", "displayName": "Self App", "manifest": manifest}
    async with TestClient(TestServer(_make_routes_app(dashboard_user="owner"))) as client:
        assert (await client.post("/api/apps/register", json=body)).status == 201

    assert seen == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path", ["/api/apps/registry/install", "/api/apps/registry/install-stream"]
)
async def test_a_store_install_over_an_installed_app_reaches_the_producer(
    tmp_path, monkeypatch, path
):
    from types import SimpleNamespace

    import apps_routes_coverage_helpers as route_helpers
    from aiohttp.test_utils import TestClient, TestServer

    import kiro_crew.apps.routes as routes_mod

    route_helpers._setup_env(tmp_path, monkeypatch)
    route_helpers._install(tmp_path)
    route_app = route_helpers.APP
    assert enable_app(route_app).ok
    seen: list[tuple[str, Any]] = []
    monkeypatch.setattr(note_mod, "publish", _recording_publish(seen))

    async def _reinstall(name: str, **kwargs: Any) -> dict[str, Any]:
        await kwargs["before_replace"]()
        return {"ok": True, "name": name}

    monkeypatch.setattr(routes_mod, "install_from_registry", _reinstall)
    monkeypatch.setattr(
        routes_mod,
        "register_app",
        lambda _n: SimpleNamespace(to_dict=dict, mcp_servers=[], left_out=[]),
    )
    monkeypatch.setattr(routes_mod, "deregister_app", route_helpers._deregister_into([]))
    monkeypatch.setattr(routes_mod, "stop_app_backend", lambda _n: None)
    monkeypatch.setattr(routes_mod, "start_app_backend", lambda _n: None)
    async with TestClient(TestServer(route_helpers._make_app(dashboard_user="owner"))) as client:
        resp = await client.post(path, json={"name": route_app})
        text = await resp.text()

    # The snapshot read before the reinstall is passed on.
    assert [(name, isinstance(before, dict)) for name, before in seen] == [(route_app, True)], text
