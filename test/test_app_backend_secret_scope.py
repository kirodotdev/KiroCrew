"""What the internal secret reaches when an app's own backend sends it and names no session.

Its own ``/api/apps/<app>/`` paths, and nothing else, for a read as for a write and in
both modes. The sweep walks every ``/api`` and ``/v1`` route the dashboard registers,
through the real middleware and the real internal path sets, so a route added later is
held to the same answer. The other callers of the same routes are swept beside it: the
host, a call that names its session, and the app's own token.
"""

from __future__ import annotations

import asyncio
import functools
import json
import re
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.apps.backend_runtime import ports
from kiro_crew.dashboard import token_auth, token_auth_tokens
from kiro_crew.dashboard.origin import request_is_unix_socket
from kiro_crew.dashboard.server_internal_paths import (
    _MIXED_INTERNAL_API_PATHS,
    _STRICT_INTERNAL_API_PATHS,
)
from kiro_crew.dashboard.slowloris import build_hardened_runner
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

APP = "probe-app"
OTHER = "other-app"
SECRET = "s3cret"
MODES = pytest.mark.parametrize("mode", ["log", "enforce"])
#: The surface keys that name no session: absent, and the dashboard page's own.
NO_SESSION = pytest.mark.parametrize("key", [None, "dashboard:ui"])
SEEN = web.AppKey("seen", list)
#: How a route answers a request the middleware let through. No route answers it.
REACHED = 299


@functools.lru_cache(maxsize=1)
def _routes() -> tuple[tuple[str, str], ...]:
    """``(method, path)`` of every registered /api and /v1 route, parameters filled in."""
    from kiro_crew.dashboard.routes import register_all

    app = web.Application()
    register_all(app)
    found = set()
    for route in app.router.routes():
        template = route.resource.canonical if route.resource is not None else ""
        if template.startswith(("/api/", "/v1/")) and route.method not in ("*", "HEAD"):
            found.add((route.method, re.sub(r"\{[^}]+\}", OTHER, template)))
    return tuple(sorted(found))


def _internal(path: str) -> bool:
    return token_auth.internal_path_matches(
        path, _STRICT_INTERNAL_API_PATHS | _MIXED_INTERNAL_API_PATHS
    )


def _server(*extra_internal: str) -> web.Application:
    seen: list[dict[str, Any]] = []

    @web.middleware
    async def _stop_here(request: web.Request, handler: Any) -> web.StreamResponse:
        seen.append(dict(request.items()))
        return web.Response(status=REACHED)

    async def _unused(_request: web.Request) -> web.Response:
        raise AssertionError("the stop middleware answers every admitted request")

    auth = token_auth.token_auth_middleware(
        internal_paths=_STRICT_INTERNAL_API_PATHS,
        mixed_internal_paths=_MIXED_INTERNAL_API_PATHS | frozenset(extra_internal),
        internal_secret=SECRET,
    )
    app = web.Application(middlewares=[auth, _stop_here])
    state = MagicMock()
    state.owner_id = ""
    state._slots = {}
    state.crons._jobs = []
    state.subagents._agents = {}
    app["state"] = state
    app[SEEN] = seen
    app.router.add_route("*", "/{path:.*}", _unused)
    return app


@pytest.fixture
def placement(_floor_monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Where the caller's process is placed, and how many times that was asked."""
    answer: dict[str, Any] = {"is": APP, "asked": 0}

    def _placed(_request: web.Request) -> Any:
        answer["asked"] += 1
        return answer["is"]

    _floor_monkeypatch.setattr(token_auth, "_caller_placement", _placed, raising=False)
    _floor_monkeypatch.setattr(token_auth, "_platform_has_sandbox", lambda: True)
    _floor_monkeypatch.setattr(token_auth_tokens, "_app_token_live", lambda *_a: True)
    return answer


async def _sweep(
    monkeypatch: pytest.MonkeyPatch, mode: str, headers: dict[str, str]
) -> dict[tuple[str, str], tuple[int, str]]:
    """``{(method, path): (status, body)}`` over every route."""
    monkeypatch.setattr(token_auth, "sessionless_internal_call_mode", lambda: mode)
    answers = {}
    async with TestClient(TestServer(_server())) as client:
        for method, path in _routes():
            resp = await client.request(method, path, headers=headers, allow_redirects=False)
            answers[method, path] = (resp.status, await resp.text())
    return answers


def _secret(key: str | None) -> dict[str, str]:
    return {"X-Internal-Secret": SECRET, **({} if key is None else {"X-Session-Key": key})}


def test_the_sweep_covers_reads_and_writes_on_internal_routes() -> None:
    methods = {method for method, path in _routes() if _internal(path)}
    assert {"GET", "POST", "PUT", "DELETE"} <= methods
    assert any(path.startswith("/v1/") for _method, path in _routes())


@pytest.mark.asyncio
@MODES
@NO_SESSION
async def test_the_secret_gets_an_app_backend_no_other_route(
    monkeypatch: pytest.MonkeyPatch, placement: dict, mode: str, key: str | None
) -> None:
    answers = await _sweep(monkeypatch, mode, _secret(key))
    # Routes that need no credential here answer everyone, so the secret adds nothing.
    public = {
        route
        for route, (status, _body) in (await _sweep(monkeypatch, mode, {})).items()
        if status == REACHED
    }
    reached = {route for route, (status, _body) in answers.items() if status == REACHED}
    assert reached == public
    assert not [route for route in public if _internal(route[1])]
    wrong = {
        route: answer
        for route, answer in answers.items()
        if _internal(route[1]) and (answer[0] != 403 or "app_token_required" not in answer[1])
    }
    assert not wrong


@pytest.mark.asyncio
@MODES
@pytest.mark.parametrize("key", [None, "dashboard:ui", "dashboard:s1"])
async def test_the_host_and_a_call_with_a_session_still_reach_every_internal_route(
    monkeypatch: pytest.MonkeyPatch, placement: dict, mode: str, key: str | None
) -> None:
    """The gateway's own calls, the CLI and the desktop app are placed on the host."""
    from kiro_crew.dashboard.handlers import _shared

    async def _no_refusal(_request: web.Request) -> None:
        return None

    monkeypatch.setattr(_shared, "private_chat_route_refusal", _no_refusal)
    placement["is"] = True if key != "dashboard:s1" else APP
    answers = await _sweep(monkeypatch, mode, _secret(key))
    refused = {r: a for r, a in answers.items() if _internal(r[1]) and a[0] != REACHED}
    assert not refused
    if key == "dashboard:s1":
        assert placement["asked"] == 0


@pytest.mark.asyncio
@MODES
async def test_the_app_token_is_not_asked_where_its_process_is(
    monkeypatch: pytest.MonkeyPatch, placement: dict, mode: str
) -> None:
    monkeypatch.setattr(token_auth, "sessionless_internal_call_mode", lambda: mode)
    monkeypatch.setattr(token_auth, "app_token_path_allowed", lambda *_a: True)
    app = _server()
    async with TestClient(TestServer(app)) as client:
        cookie = f"mc_token_{client.port}={token_auth.generate_token(APP, app=APP)}"
        for method, path in (("GET", "/api/crons"), ("POST", "/api/spawn")):
            resp = await client.request(method, path, headers={"Cookie": cookie})
            assert resp.status == REACHED
    assert [seen["app"] for seen in app[SEEN]] == [APP, APP]
    assert placement["asked"] == 0


@pytest.mark.asyncio
@MODES
@NO_SESSION
async def test_an_app_backend_reaches_its_own_paths_as_the_app(
    monkeypatch: pytest.MonkeyPatch, placement: dict, mode: str, key: str | None
) -> None:
    monkeypatch.setattr(token_auth, "sessionless_internal_call_mode", lambda: mode)
    app = _server("/api/apps")
    async with TestClient(TestServer(app)) as client:
        for method in ("GET", "POST"):
            own = await client.request(method, f"/api/apps/{APP}/state", headers=_secret(key))
            assert own.status == REACHED
        for name in (OTHER, f"{APP}-2"):
            other = await client.get(f"/api/apps/{name}/state", headers=_secret(key))
            assert other.status == 403
    assert len(app[SEEN]) == 2
    for seen in app[SEEN]:
        assert seen["internal_auth"] is True
        assert (seen["app"], seen["is_dashboard_user"]) == (APP, False)


@pytest.mark.asyncio
async def test_the_refusal_names_the_next_step(
    monkeypatch: pytest.MonkeyPatch, placement: dict
) -> None:
    monkeypatch.setattr(token_auth, "sessionless_internal_call_mode", lambda: "log")
    async with TestClient(TestServer(_server())) as client:
        for method, path in (("GET", "/api/crons"), ("POST", "/v1/chat/completions")):
            resp = await client.request(method, path, headers=_secret(None))
            body = await resp.json()
            assert (resp.status, body["code"]) == (403, "app_token_required")
            assert f"POST /api/apps/{APP}/token" in body["error"]


#: What each process asks, in both modes, with each of the things a socket path can hold.
_ASKED = ("/api/crons", f"/api/apps/{OTHER}/state", f"/api/apps/{APP}/state")
_AT_THE_PATH = ("live", "nothing", "file", "dead")

#: Asks every combination with the secret, preferring the socket, and prints the answers.
_ASK = """
import itertools, json, sys, urllib.error, urllib.request
src, base, sockets, secret, *asked = sys.argv[1:]
sys.path.insert(0, src)
from kiro_crew.loopback_http import loopback_urlopen
answers = {}
for mode, name, path in itertools.product(("log", "enforce"), sockets.split(","), asked):
    req = urllib.request.Request(base + path)
    req.add_header("X-Internal-Secret", secret)
    req.add_header("X-Test-Mode", mode)
    try:
        with loopback_urlopen(req, timeout=30, unix_socket_path=name) as resp:
            answer = [resp.status, ""]
    except urllib.error.HTTPError as exc:
        answer = [exc.code, json.loads(exc.read())["code"]]
    answers.setdefault(path, []).append(answer)
print(json.dumps(answers))
"""


@pytest.mark.skipif(sys.platform != "linux", reason="reads the TCP caller's process from /proc")
@pytest.mark.asyncio
async def test_falling_back_to_tcp_leaves_an_app_backend_an_app_backend(
    monkeypatch: pytest.MonkeyPatch, short_sock_dir: Path
) -> None:
    """Real processes and the real check: the transport changes, the answer does not.

    One process asks every combination, so the test starts two and no more.
    """
    mode = {"is": ""}
    monkeypatch.setattr(token_auth, "sessionless_internal_call_mode", lambda: mode["is"])
    over_socket: list[bool] = []

    @web.middleware
    async def _set_mode(request: web.Request, handler: Any) -> web.StreamResponse:
        mode["is"] = request.headers["X-Test-Mode"]
        over_socket.append(request_is_unix_socket(request))
        return await handler(request)

    app = _server("/api/apps")
    app.middlewares.insert(0, _set_mode)
    paths = {name: short_sock_dir / name for name in _AT_THE_PATH}
    paths["file"].touch()
    with socket.socket(socket.AF_UNIX) as dead:
        dead.bind(str(paths["dead"]))
    runner = build_hardened_runner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        base = "http://127.0.0.1:%d" % runner.addresses[0][1]
        await web.UnixSite(runner, str(paths["live"])).start()
        src = str(Path(token_auth.__file__).parents[2])
        sockets = ",".join(map(str, paths.values()))
        argv = [sys.executable, "-I", "-c", _ASK, src, base, sockets, SECRET, *_ASKED]

        def ask(name: str | None) -> dict[str, list[list[Any]]]:
            def start() -> subprocess.Popen[bytes]:
                return subprocess.Popen(argv, stdout=subprocess.PIPE, start_new_session=True)

            child = ports._attributed_spawn(name, start) if name else start()
            try:
                return json.loads(child.communicate(timeout=FALLBACK_TIMEOUT_SECS)[0])
            finally:
                child.kill()
                child.wait(timeout=FALLBACK_TIMEOUT_SECS)

        combinations = 2 * len(_AT_THE_PATH)
        refused, reached = [[403, "app_token_required"]], [[REACHED, ""]]
        outside_a, outside_b, own = _ASKED
        assert await asyncio.to_thread(ask, APP) == {
            outside_a: refused * combinations,
            outside_b: refused * combinations,
            own: reached * combinations,
        }
        assert {seen["app"] for seen in app[SEEN]} == {APP}
        only_live = [name == "live" for name in _AT_THE_PATH for _asked in _ASKED] * 2
        assert over_socket == only_live
        # The same process outside an app is the host's, so the refusals are the app's own.
        assert await asyncio.to_thread(ask, None) == dict.fromkeys(_ASKED, reached * combinations)
    finally:
        await runner.cleanup()
