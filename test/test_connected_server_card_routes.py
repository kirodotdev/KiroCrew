"""The dashboard's routes for a connected server: its card, its folders and Share.

The claims, over real HTTP and the real owner gate: nobody but the owner's own
dashboard gets past any of them; a server that is gone, signed out of, refusing or
not answering is said with a code the page can act on, never a 500; and a setting
that could not be saved is not shown as saved.
"""

from __future__ import annotations

import contextlib
from types import SimpleNamespace
from typing import Any, AsyncIterator, Callable, Optional

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.connected_servers import (
    client,
    desktop_runner,
    flag,
    folder_client,
    idle,
    incoming,
    pool_client,
    sharing,
    store,
)
from kiro_crew.connected_servers.store import Connection
from kiro_crew.dashboard.handlers import connected_server_desktop_runner as desktop_routes
from kiro_crew.dashboard.handlers import connected_server_folders as folder_routes
from kiro_crew.dashboard.handlers import connected_server_idle as idle_routes
from kiro_crew.dashboard.handlers import connected_server_share as share_routes
from kiro_crew.dashboard.handlers import harness_keys

SERVER = "ps-0123456789ab"
FOLDER = "f-" + "a" * 16
SESSION = "fs-" + "b" * 16
BASE = f"/api/connected-servers/{SERVER}"
SHARES = "/api/connected-servers/shares"
CATCH_UP = f"{BASE}/folders/{FOLDER}/sessions/{SESSION}/catch-up"
DOWN = client.ServerRefused("unreachable", "Corp did not answer.")


class _Desktops:
    """The desktop service: what it was told, and what it says of the server."""

    def __init__(self) -> None:
        self.kicked: list[str] = []
        self.left: list[str] = []
        self.broken = False

    def status(self, _server_id: str) -> dict[str, str]:
        return {"state": "off", "detail": ""}

    def kick(self, server_id: str) -> None:
        self.kicked.append(server_id)

    async def reconcile(self) -> None:
        if self.broken:
            raise RuntimeError("the server went away")

    async def leave_server(self, server_id: str, _url: str, _token: str) -> None:
        self.left.append(server_id)


class _Dashboard:
    """This computer's gateway, signed in to one server."""

    def __init__(self) -> None:
        self.user, self.app_id = "local-app", ""
        self.known, self.signed_in = True, True
        self.desktops = _Desktops()
        self.http: Any = None
        chat = SimpleNamespace(
            key="chat-1", messages=[{"role": "user"}], display_title="Header", linked_session_key=""
        )
        secret = SimpleNamespace(key="chat-2", memory_mode="incognito", display_title="")
        self.state = SimpleNamespace(
            owner_id="",
            _folders=[{"id": "local-1", "name": "Site"}],
            _slots={"chat-1": chat, "chat-2": secret},
        )

    async def ask(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        async with self.http.request(method, path, json=body) as answer:
            return answer.status, await answer.json()


@contextlib.asynccontextmanager
async def _serving(dash: _Dashboard) -> AsyncIterator[_Dashboard]:
    @web.middleware
    async def signed(request: web.Request, handler: Any) -> web.StreamResponse:
        request["user"], request["app"] = dash.user, dash.app_id
        return await handler(request)

    app = web.Application(middlewares=[signed])
    app["state"] = dash.state
    for routes in (idle_routes, folder_routes):
        routes.install(app)
    harness_keys.setup_harness_keys_routes(app)
    app.router.add_get(SHARES, share_routes.api_shares_get)
    app.router.add_get(SHARES + "/one", share_routes.api_share_get)
    app.router.add_put(SHARES + "/one", share_routes.api_share_put)
    app.router.add_delete(SHARES + "/one", share_routes.api_share_delete)
    app.router.add_get(SHARES + "/people", share_routes.api_people_get)
    app.router.add_get(SHARES + "/chats", share_routes.api_chats_get)
    path = "/api/connected-servers/{server_id}"
    app.router.add_post(
        path + "/folders/{folder_id}/sessions/{session_id}/catch-up",
        share_routes.api_session_catch_up,
    )
    app[desktop_routes.DESKTOP_RUNNERS_KEY] = dash.desktops  # type: ignore[misc]
    app.router.add_get(path + "/desktop-runner", desktop_routes.api_desktop_runner_get)
    app.router.add_put(path + "/desktop-runner", desktop_routes.api_desktop_runner_put)
    dash.http = TestClient(TestServer(app))
    await dash.http.start_server()
    try:
        yield dash
    finally:
        await dash.http.close()


@pytest.fixture
def dash(monkeypatch: pytest.MonkeyPatch) -> _Dashboard:
    dash = _Dashboard()
    row = {"id": SERVER, "url": "https://corp.example", "name": "Corp"}

    def server(server_id: str) -> Optional[dict[str, str]]:
        return row if dash.known and server_id == SERVER else None

    def connection(server_id: str) -> Optional[Connection]:
        return Connection("t", "", "Ada", "") if dash.signed_in and server(server_id) else None

    monkeypatch.setattr(store, "server", server)
    monkeypatch.setattr(store, "servers", lambda: [row] if dash.known else [])
    monkeypatch.setattr(store, "connection", connection)
    monkeypatch.setattr(flag, "runner_pools_enabled", lambda cfg=None: True)
    return dash


def _raises(exc: Exception) -> Callable[..., Any]:
    async def refuse(*_args: Any, **_kwargs: Any) -> Any:
        raise exc

    return refuse


def _answers(value: Any) -> Callable[..., Any]:
    async def answer(*_args: Any, **_kwargs: Any) -> Any:
        return value

    return answer


EVERY_ROUTE = [
    ("GET", BASE + "/idle"),
    ("PUT", BASE + "/idle"),
    ("GET", BASE + "/folders"),
    ("GET", f"{BASE}/folders/{FOLDER}/sessions"),
    ("GET", BASE + "/desktop-runner"),
    ("PUT", BASE + "/desktop-runner"),
    ("GET", SHARES),
    ("GET", SHARES + "/one"),
    ("PUT", SHARES + "/one"),
    ("DELETE", SHARES + "/one"),
    ("GET", SHARES + "/people"),
    ("GET", SHARES + "/chats"),
    ("POST", CATCH_UP),
    ("GET", "/api/harness-keys"),
    ("POST", "/api/harness-keys"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("user", "app_id"), [("someone-else", ""), ("local-app", "an-app")])
async def test_only_the_owners_own_dashboard_gets_an_answer(
    dash: _Dashboard, user: str, app_id: str
) -> None:
    dash.user, dash.app_id = user, app_id
    async with _serving(dash):
        for method, path in EVERY_ROUTE:
            status, body = await dash.ask(method, path, {})
            assert status == 403, (method, path, body)


@pytest.mark.asyncio
async def test_a_server_that_is_gone_is_said_so_on_every_card_route(dash: _Dashboard) -> None:
    dash.known = False
    async with _serving(dash):
        for method, path in EVERY_ROUTE[:6]:
            status, body = await dash.ask(method, path, {})
            assert (status, body["code"]) == (404, "NOT_FOUND"), (method, path)


# -- how soon a runner is handed back -------------------------------------------------


@pytest.mark.asyncio
async def test_the_idle_minutes_are_kept_and_shown_beside_the_servers_own(
    dash: _Dashboard, monkeypatch: pytest.MonkeyPatch
) -> None:
    pools: list[dict[str, Any]] = [
        {"idle_minutes": 15},
        {"idle_minutes": 60},
        {"idle_minutes": 600, "desktop": True},
        {"idle_minutes": True},
    ]
    monkeypatch.setattr(pool_client, "list_compute", _answers(pools))
    async with _serving(dash):
        assert await dash.ask("PUT", BASE + "/idle", {"minutes": 5}) == (
            200,
            {"minutes": 5, "server_minutes": 60},
        )
        assert idle.lease_fields(SERVER) == {"idle_minutes": 5}
        # A choice that is never released outlasts every other.
        pools.append({"idle_minutes": 0})
        assert (await dash.ask("GET", BASE + "/idle"))[1]["server_minutes"] == 0
        pools.clear()
        assert (await dash.ask("GET", BASE + "/idle"))[1]["server_minutes"] is None
        for wrong in (-1, True, "5", 10**9, None):
            status, body = await dash.ask("PUT", BASE + "/idle", {"minutes": wrong})
            assert (status, body["code"]) == (400, "INVALID_REQUEST")
        assert (await dash.ask("GET", BASE + "/idle"))[1]["minutes"] == 5


@pytest.mark.asyncio
async def test_the_idle_field_works_while_the_server_cannot_be_asked(
    dash: _Dashboard, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pool_client, "list_compute", _raises(DOWN))
    async with _serving(dash):
        shown = {"minutes": 7, "server_minutes": None}
        assert await dash.ask("PUT", BASE + "/idle", {"minutes": 7}) == (200, shown)
        dash.signed_in = False
        assert await dash.ask("GET", BASE + "/idle") == (200, shown)

        def full(*_args: Any) -> None:
            raise OSError("no space left on device")

        monkeypatch.setattr(idle, "set_minutes", full)
        status, body = await dash.ask("PUT", BASE + "/idle", {"minutes": 9})
        assert body["code"] == "NOT_SAVED" and status >= 400


# -- the folders on the server --------------------------------------------------------


@pytest.mark.asyncio
async def test_the_folders_say_why_they_cannot_be_listed(
    dash: _Dashboard, monkeypatch: pytest.MonkeyPatch
) -> None:
    sessions = f"{BASE}/folders/{FOLDER}/sessions"
    monkeypatch.setattr(folder_client, "list_folders", _answers([{"id": FOLDER}]))
    monkeypatch.setattr(folder_client, "list_sessions", _answers([{"id": SESSION}]))
    monkeypatch.setattr(pool_client, "list_compute", _answers([{"id": "p", "name": "Mac", "x": 1}]))
    async with _serving(dash):
        assert await dash.ask("GET", BASE + "/folders") == (
            200,
            {"folders": [{"id": FOLDER}], "pools": [{"id": "p", "name": "Mac"}]},
        )
        assert await dash.ask("GET", sessions) == (200, {"sessions": [{"id": SESSION}]})
        assert (await dash.ask("GET", BASE + "/folders/nope/sessions"))[0] == 404
        # The pools stop answering after the folders did: the whole read is refused.
        monkeypatch.setattr(pool_client, "list_compute", _raises(DOWN))
        monkeypatch.setattr(folder_client, "list_sessions", _raises(DOWN))
        for path in (BASE + "/folders", sessions):
            status, body = await dash.ask("GET", path)
            assert status == 502 and body["error"] == "Corp did not answer."
        dash.signed_in = False
        for path in (BASE + "/folders", sessions):
            assert (await dash.ask("GET", path))[1]["code"] == "SIGNED_OUT"


# -- this desktop as a runner ---------------------------------------------------------


@pytest.mark.asyncio
async def test_this_desktop_is_switched_off_even_when_the_server_cannot_be_told(
    dash: _Dashboard, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = BASE + "/desktop-runner"
    async with _serving(dash):
        assert (await dash.ask("GET", path))[1]["state"] == "starting"
        dash.desktops.broken = True
        status, body = await dash.ask("PUT", path, {"on": False})
        assert (status, body["on"], body["state"]) == (200, False, "off")
        assert dash.desktops.kicked == [SERVER] and not desktop_runner.is_on(SERVER)
        assert (await dash.ask("PUT", path, {"on": "yes"}))[0] == 400

        def full(*_args: Any) -> None:
            raise OSError("read-only file system")

        monkeypatch.setattr(desktop_runner, "set_on", full)
        assert (await dash.ask("PUT", path, {"on": True}))[1]["code"] == "NOT_SAVED"
        assert dash.desktops.kicked == [SERVER]


@pytest.mark.asyncio
async def test_a_disconnected_server_leaves_nothing_of_this_desktop_behind(
    dash: _Dashboard, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = web.Application()
    forgot: list[str] = []
    monkeypatch.setattr(desktop_runner, "forget_registration", lambda sid: forgot.append(sid))
    monkeypatch.setattr(desktop_runner, "forget_setting", lambda sid: forgot.append(sid))
    await desktop_routes.leave(app, SERVER, "https://corp.example", "t")
    assert forgot == [SERVER, SERVER]
    app[desktop_routes.DESKTOP_RUNNERS_KEY] = dash.desktops  # type: ignore[misc]
    await desktop_routes.leave(app, SERVER, "https://corp.example", "t")
    assert dash.desktops.left == [SERVER]


# -- sharing --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_sharing_is_off_without_pools_or_a_sign_in(
    dash: _Dashboard, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with _serving(dash):
        assert (await dash.ask("GET", SHARES))[1]["enabled"] is True
        dash.signed_in = False
        assert (await dash.ask("GET", SHARES))[1]["enabled"] is False
        dash.signed_in = True
        monkeypatch.setattr(flag, "runner_pools_enabled", lambda cfg=None: False)
        assert (await dash.ask("GET", SHARES))[1]["enabled"] is False
        for method, path in EVERY_ROUTE[7:13]:
            assert (await dash.ask(method, path, {}))[1]["code"] == "SHARING_OFF", (method, path)


@pytest.mark.asyncio
async def test_a_chat_is_shared_with_what_it_said_and_an_incognito_one_is_not(
    dash: _Dashboard, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[tuple[Any, ...]] = []

    async def share(*args: Any) -> dict[str, Any]:
        asked.append(args)
        return {"folderId": FOLDER}

    monkeypatch.setattr(sharing, "share", share)
    monkeypatch.setattr(sharing, "current", _answers(None))
    monkeypatch.setattr(sharing, "stop", _answers(True))
    people = [{"type": "email", "id": " bea@corp.example "}]
    put = {"kind": "session", "id": "chat-1", "serverId": SERVER, "people": people}
    one = SHARES + "/one"
    async with _serving(dash):
        assert await dash.ask("PUT", one, put) == (200, {"share": {"folderId": FOLDER}})
        kind, local, name, server, whom, messages, _key = asked[0]
        assert (kind, local, name, server) == ("session", "chat-1", "Header", SERVER)
        assert whom == [{"type": "email", "id": "bea@corp.example"}]
        assert messages == [{"role": "user"}]
        assert (await dash.ask("PUT", one, {**put, "kind": "folder", "id": "local-1"}))[0] == 200
        assert asked[1][2] == "Site" and asked[1][5] is None

        for gone in ({"id": "chat-2"}, {"id": "chat-9"}, {"kind": "folder"}, {"kind": "x"}):
            assert (await dash.ask("PUT", one, {**put, **gone}))[1]["code"] == "NOT_FOUND"
        for bad in ("bea", ["bea"], [{"type": "all", "id": "x"}], [{"type": "email", "id": " "}]):
            assert (await dash.ask("PUT", one, {**put, "people": bad}))[0] == 400
        # Not shared yet, so there is no server to change it on.
        assert (await dash.ask("PUT", one, {**put, "serverId": ""}))[0] == 400
        assert len(asked) == 2
        query = "?kind=session&id=chat-1"
        assert await dash.ask("GET", one + query) == (200, {"share": None})
        assert await dash.ask("DELETE", one + query) == (200, {"stopped": True})
        assert (await dash.ask("DELETE", one))[0] == 404


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("raised", "status", "code"),
    [
        (sharing.ShareRefused("NOT_FOUND", "It is gone."), 404, "NOT_FOUND"),
        (sharing.ShareRefused("NO_RUNNERS", "Corp has no runners."), 409, "NO_RUNNERS"),
        (DOWN, 502, "UNREACHABLE"),
        (client.ServerRefused("forbidden", "Not yours.", status=403), 403, "FORBIDDEN"),
    ],
)
async def test_every_share_route_says_why_the_server_would_not(
    dash: _Dashboard, monkeypatch: pytest.MonkeyPatch, raised: Exception, status: int, code: str
) -> None:
    for name in ("share", "current", "stop", "suggest", "catch_up"):
        monkeypatch.setattr(sharing, name, _raises(raised))
    chat = {"kind": "session", "id": "chat-1", "serverId": SERVER, "people": []}
    query = "/one?kind=session&id=chat-1"
    async with _serving(dash):
        for method, path, body in (
            ("GET", SHARES + query, None),
            ("PUT", SHARES + "/one", chat),
            ("DELETE", SHARES + query, None),
            ("GET", f"{SHARES}/people?serverId={SERVER}&q=be", None),
            ("POST", CATCH_UP, {"slot": "chat-1"}),
        ):
            got, answer = await dash.ask(method, path, body)
            assert (got, answer["code"]) == (status, code), (method, path)


@pytest.mark.asyncio
async def test_a_chat_opening_a_shared_session_joins_it_with_what_others_said(
    dash: _Dashboard, monkeypatch: pytest.MonkeyPatch
) -> None:
    joined: list[tuple[Any, ...]] = []

    async def join(*args: Any) -> None:
        joined.append(args)

    monkeypatch.setattr(incoming, "join", join)
    monkeypatch.setattr(sharing, "catch_up", _answers([{"seq": 1}, {"seq": 2}]))
    monkeypatch.setattr(sharing, "suggest", _answers([{"id": "bea"}]))
    monkeypatch.setattr(sharing, "teammate_chats", _answers({"local-1": {}}))
    async with _serving(dash):
        assert await dash.ask("POST", CATCH_UP, {"slot": "chat-1"}) == (200, {"added": 2})
        assert joined[0][1].key == "chat-1" and joined[0][2:5] == (SERVER, FOLDER, SESSION)
        for body in ({"slot": "chat-9"}, {"slot": 3}, {}):
            assert (await dash.ask("POST", CATCH_UP, body))[0] == 400
        people = f"{SHARES}/people?serverId="
        assert await dash.ask("GET", f"{people}{SERVER}&q=be") == (200, {"people": [{"id": "bea"}]})
        assert await dash.ask("GET", people + SERVER) == (200, {"people": []})
        assert (await dash.ask("GET", people + "corp&q=be"))[0] == 400
        assert await dash.ask("GET", SHARES + "/chats") == (200, {"folders": {"local-1": {}}})
    assert len(joined) == 1


# -- the key a harness card stores ----------------------------------------------------


@pytest.mark.asyncio
async def test_a_harness_key_goes_in_and_only_its_name_comes_back(
    dash: _Dashboard, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = "/api/harness-keys"
    key = {"name": "STRANDS_OPENAI_API_KEY", "value": "not-a-real-key"}
    async with _serving(dash):
        assert await dash.ask("POST", path, key) == (200, {"ok": True, "name": key["name"]})
        assert await dash.ask("GET", path) == (200, {"names": [key["name"]]})
        for wrong in ({"name": "GITHUB_TOKEN"}, {"name": key["name"] + "\n"}, {"name": None}):
            answer = await dash.ask("POST", path, {**key, **wrong})
            assert answer[1]["code"] == harness_keys.CODE_INVALID_NAME
        for wrong in ({"value": "  "}, {"value": 5}, {"value": "x" * 16385}):
            answer = await dash.ask("POST", path, {**key, **wrong})
            assert answer[1]["code"] == harness_keys.CODE_INVALID_VALUE
        async with dash.http.post(path, data=b"{") as answer:
            assert answer.status == 400
        assert (await dash.ask("GET", path))[1] == {"names": [key["name"]]}

        class Broken:
            def __init__(self, _home: Any) -> None: ...

            def list_names(self) -> list[str]:
                raise OSError("the disk went away")

            async def set(self, _name: str, _value: str) -> None:
                raise OSError("the disk went away")

        monkeypatch.setattr(harness_keys, "SecretVault", Broken)
        status, body = await dash.ask("GET", path)
        assert (status, body["code"]) == (500, "vault_unreadable")
        status, body = await dash.ask("POST", path, key)
        assert (status, body["code"]) == (500, "vault_write_failed")
        assert "disk" not in body["error"]
