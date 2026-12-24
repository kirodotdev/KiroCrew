"""Every ``/api/connected-servers`` route answers the machine owner alone.

The owner's connection holds their member token, whose one-time open links sign
a browser in to the owner's Crews as the owner, so a Shared Crew teammate on any
transport (an SSM invite guest, a Tailscale collaborator, a Kiro relay teammate)
is refused every route. The walk reads the registered route table, so a route
added under the prefix later is checked too. The callback is the one route served
without a dashboard credential; a pending flow's ``state`` admits it.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, Callable
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from shared_crew_host_isolation import host_isolation  # noqa: F401
from teammate_caller import (
    enable_teammates,
    publish_relay_teammate,
    publish_tailnet_collaborator,
    publish_teammate,
)

from kiro_crew.dashboard.handlers import connected_servers
from kiro_crew.dashboard.routes import connections
from kiro_crew.dashboard.token_auth_paths import CONNECTED_SERVER_CALLBACK_PATH
from kiro_crew.shared_crew import owner, people
from kiro_crew.shared_crew.teammate_access import (
    is_owner_only_for_teammates,
    is_shared_crew_teammate,
)

pytestmark = pytest.mark.usefixtures("host_isolation")

OWNER = "U0OWNER"
PUBLISHERS: dict[str, Callable[[Any], None]] = {
    "ssm": publish_teammate,
    "tailscale": publish_tailnet_collaborator,
    "relay": publish_relay_teammate,
}


@pytest.fixture(autouse=True)
def _fresh(tmp_path, _floor_monkeypatch: pytest.MonkeyPatch):
    enable_teammates(_floor_monkeypatch)
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    people.reset_for_tests()
    owner.set_owner_subject(OWNER)
    with patch("kiro_crew.sel.sel", return_value=MagicMock()):
        yield
    people.reset_for_tests()


def _app() -> web.Application:
    app = web.Application()
    app["state"] = SimpleNamespace(owner_id=OWNER)
    return app


def _routes() -> list[tuple[str, str, Any, dict[str, str]]]:
    app = web.Application()
    connections.register(app)
    picked = []
    for route in app.router.routes():
        canonical = route.resource.canonical if route.resource else ""
        if route.method == "HEAD" or not canonical.startswith("/api/connected-servers"):
            continue
        if canonical == CONNECTED_SERVER_CALLBACK_PATH:
            continue
        names = [part[1:-1] for part in canonical.split("/") if part.startswith("{")]
        match_info = {name: "ps-0123456789ab" for name in names}
        path = canonical
        for name, value in match_info.items():
            path = path.replace("{" + name + "}", value)
        picked.append((route.method, path, route.handler, match_info))
    return picked


ROUTES = _routes()


def _request(who: str, method: str, path: str, match_info: dict[str, str]) -> Any:
    request = make_mocked_request(method, path, app=_app(), match_info=match_info)
    if who == "owner":
        request["app"] = ""
        request["is_dashboard_user"] = True
        request["user"] = OWNER
    else:
        PUBLISHERS[who](request)
    return request


def test_the_walk_finds_every_route() -> None:
    assert {(method, path) for method, path, _h, _m in ROUTES} >= {
        ("GET", "/api/connected-servers"),
        ("POST", "/api/connected-servers/probe"),
        ("POST", "/api/connected-servers/connect"),
        ("POST", "/api/connected-servers/connect/finish"),
        ("GET", "/api/connected-servers/connect/status"),
        ("DELETE", "/api/connected-servers/ps-0123456789ab"),
    }


@pytest.mark.parametrize("who", sorted(PUBLISHERS))
def test_each_publisher_is_an_admitted_teammate(who: str) -> None:
    """The refusals below are the owner-only table's, not a teammate who never passed."""
    request = _request(who, "GET", "/api/connected-servers", {})
    assert is_shared_crew_teammate(request)


@pytest.mark.parametrize("who", sorted(PUBLISHERS))
@pytest.mark.parametrize(("method", "path", "handler", "match_info"), ROUTES)
def test_the_routes_are_owner_only_for_teammates(
    who: str, method: str, path: str, handler: Any, match_info: dict[str, str]
) -> None:
    assert is_owner_only_for_teammates(_request(who, method, path, match_info))


@pytest.mark.asyncio
@pytest.mark.parametrize("who", sorted(PUBLISHERS))
@pytest.mark.parametrize(("method", "path", "handler", "match_info"), ROUTES)
async def test_a_teammate_is_refused_every_route(
    who: str, method: str, path: str, handler: Any, match_info: dict[str, str]
) -> None:
    response = await handler(_request(who, method, path, match_info))
    assert response.status == 403
    code = json.loads(response.body)["code"]
    assert code == ("relay_local_credential" if who == "relay" else "owner_only")
    assert response.headers["Cache-Control"] == "no-store"


@pytest.mark.asyncio
@pytest.mark.parametrize(("method", "path", "handler", "match_info"), ROUTES)
async def test_the_owner_passes_the_gate(
    method: str, path: str, handler: Any, match_info: dict[str, str]
) -> None:
    request = _request("owner", method, path, match_info)
    assert await connected_servers._gate(request, "connected_servers.test") is None
