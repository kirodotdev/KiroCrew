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
from kiro_crew.apps.backend_runtime.tracking import AppProcess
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


#: As ``_ASK``, for each session key too ("" sends none), once told to start.
_ASK_AS = """
import itertools, json, sys, urllib.error, urllib.request
src, base, sockets, secret, keys, *asked = sys.argv[1:]
sys.path.insert(0, src)
from kiro_crew.loopback_http import loopback_urlopen
sys.stdin.readline()
answers = {}
for key, name, path in itertools.product(keys.split(","), sockets.split(","), asked):
    req = urllib.request.Request(base + path)
    req.add_header("X-Internal-Secret", secret)
    if key:
        req.add_header("X-Session-Key", key)
    try:
        with loopback_urlopen(req, timeout=30, unix_socket_path=name) as resp:
            answer = [resp.status, ""]
    except urllib.error.HTTPError as exc:
        answer = [exc.code, json.loads(exc.read())["code"]]
    answers.setdefault(f"{key} {path}", []).append(answer)
print(json.dumps(answers))
"""


@pytest.mark.skipif(sys.platform != "linux", reason="reads the TCP caller's process from /proc")
@pytest.mark.asyncio
async def test_a_named_session_or_an_adopted_backend_is_still_the_app(
    monkeypatch: pytest.MonkeyPatch, short_sock_dir: Path
) -> None:
    """Real processes over the socket and TCP: spawned, adopted, and no app at all."""
    monkeypatch.setattr(token_auth, "sessionless_internal_call_mode", lambda: "log")
    app = _server("/api/apps")
    live = short_sock_dir / "live"
    runner = build_hardened_runner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        base = "http://127.0.0.1:%d" % runner.addresses[0][1]
        await web.UnixSite(runner, str(live)).start()
        src = str(Path(token_auth.__file__).parents[2])
        keys = ("", "dashboard:s1", "slack:anything")
        sockets = f"{live},{short_sock_dir / 'nothing'}"
        argv = [sys.executable, "-I", "-c", _ASK_AS, src, base, sockets, SECRET]
        argv += [",".join(keys), *_ASKED]

        def ask(kind: str) -> dict[str, list[list[Any]]]:
            def start() -> subprocess.Popen[bytes]:
                return subprocess.Popen(
                    argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, start_new_session=True
                )

            child = ports._attributed_spawn(APP, start) if kind == "spawned" else start()
            try:
                if kind == "adopted":
                    recorded = {child.pid: ports._proc_start_time(child.pid)}
                    adopted = AppProcess(
                        app_name=APP, adopted_pids=[child.pid], adopted_start_times=recorded
                    )
                    monkeypatch.setitem(ports._processes, APP, adopted)
                out = child.communicate(b"go\n", timeout=FALLBACK_TIMEOUT_SECS)[0]
                return json.loads(out)
            finally:
                child.kill()
                child.wait(timeout=FALLBACK_TIMEOUT_SECS)
                ports._processes.pop(APP, None)

        outside_a, outside_b, own = _ASKED
        refused, reached = [[403, "app_token_required"]] * 2, [[REACHED, ""]] * 2
        for kind in ("spawned", "adopted"):
            app[SEEN].clear()
            assert await asyncio.to_thread(ask, kind) == {
                f"{key} {path}": reached if path == own else refused
                for key in keys
                for path in _ASKED
            }, kind
            assert {seen["app"] for seen in app[SEEN]} == {APP}, kind
        app[SEEN].clear()
        assert await asyncio.to_thread(ask, "host") == {
            f"{key} {path}": reached for key in keys for path in _ASKED
        }
        assert not [seen for seen in app[SEEN] if seen.get("app")]
    finally:
        await runner.cleanup()


@pytest.mark.asyncio
@MODES
async def test_a_named_session_from_an_unreadable_caller_keeps_its_answer(
    monkeypatch: pytest.MonkeyPatch, placement: dict, mode: str
) -> None:
    """Only a positive match limits a call that names a session."""
    from kiro_crew import member_memory_auth

    monkeypatch.setattr(token_auth, "sessionless_internal_call_mode", lambda: mode)
    monkeypatch.setitem(
        ports._processes,
        APP,
        AppProcess(app_name=APP, adopted_pids=[2**22 + 1], adopted_start_times={2**22 + 1: "x"}),
    )

    def _unreadable(*_args: Any, **_kwargs: Any) -> Any:
        raise OSError("unreadable")

    for reader in (lambda *_a, **_k: frozenset(), _unreadable):
        monkeypatch.setattr(member_memory_auth, "_request_peer_pids", reader)
        async with TestClient(TestServer(_server())) as client:
            resp = await client.get("/api/crons", headers=_secret("dashboard:s1"))
            assert resp.status == REACHED


def test_the_candidates_reach_below_each_backend_and_its_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A worker's worker and a session member are candidates; another process is not."""
    monkeypatch.setattr(ports, "_spawned_children", {})
    monkeypatch.setattr(ports, "_spawned_sessions", {10: (APP, "s")})
    monkeypatch.setattr(ports, "_exited_root_left_workers", lambda _root: True)
    adopted = AppProcess(app_name=APP, adopted_pids=[20], adopted_start_times={20: "s"})
    monkeypatch.setattr(ports, "_processes", {APP: adopted})
    monkeypatch.setattr(ports, "_adopted_owner_live", lambda _pid, _start: True)
    monkeypatch.setattr(
        ports.platform_compat,
        "proc_child_map",
        lambda **_kw: {10: [11], 11: [12], 20: [21], 1: [10, 20, 99]},
    )
    assert ports.backend_process_candidates() == {10, 11, 12, 20, 21}


@pytest.fixture
def single_process_chain(monkeypatch):
    monkeypatch.setattr(ports, "process_ancestry", lambda pid: [pid])
    if ports.platform_compat.IS_POSIX:
        monkeypatch.setattr(ports.os, "getsid", lambda pid: pid)


def test_a_stopping_adopted_backend_is_still_named_until_its_process_ends(
    monkeypatch: pytest.MonkeyPatch,
    single_process_chain,
) -> None:
    started: dict[int, str | None] = {20: "s"}
    monkeypatch.setattr(ports, "_proc_start_time", started.get)
    monkeypatch.setattr(ports.platform_compat, "get_process_start_id", started.get)
    monkeypatch.setattr(ports, "_verified_adopted", {})
    monkeypatch.setattr(ports, "_retiring_adopted", {})
    monkeypatch.setattr(ports, "_processes", {})
    monkeypatch.setattr(ports, "_spawned_children", {})
    monkeypatch.setattr(ports, "_spawned_sessions", {})
    monkeypatch.setattr(ports, "_spawned_job_roots", {})
    adopted = AppProcess(app_name=APP, adopted_pids=[20], adopted_start_times={20: "s"})
    with ports._lock:
        ports._retire_adopted_locked(APP, adopted)
    assert ports.backends_may_be_running()
    assert ports.adopted_backend_apps(20) == {APP}

    monkeypatch.setattr(ports.platform_compat, "pid_exists", lambda _: False)
    started[20] = None
    assert not ports.adopted_backend_apps(20)
    assert not ports.backends_may_be_running()


def test_no_process_table_is_read_once_the_last_backend_has_exited(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ports, "_retiring_adopted", {})
    monkeypatch.setattr(ports, "_processes", {})
    monkeypatch.setattr(ports, "_spawned_children", {})
    monkeypatch.setattr(ports, "_spawned_sessions", {10: (APP, "s")})
    monkeypatch.setattr(ports, "_spawned_job_roots", {})
    monkeypatch.setattr(ports, "_exited_root_left_workers", lambda _root: False)

    def _listed(**_kw: Any) -> Any:
        raise AssertionError("the process table was read")

    monkeypatch.setattr(ports.platform_compat, "proc_child_map", _listed)
    assert ports.backend_process_candidates() == frozenset()
    assert not ports.backends_may_be_running()


@pytest.mark.asyncio
@MODES
async def test_a_connection_two_apps_share_is_refused(
    monkeypatch: pytest.MonkeyPatch, placement: dict, mode: str
) -> None:
    from kiro_crew import member_memory_auth
    from kiro_crew.apps import backend
    from kiro_crew.dashboard import token_auth_sessionless as sessionless

    monkeypatch.setattr(token_auth, "sessionless_internal_call_mode", lambda: mode)
    monkeypatch.setattr(backend, "backends_may_be_running", lambda: True)
    monkeypatch.setattr(backend, "backend_process_candidates", lambda: None)
    monkeypatch.setattr(backend, "spawned_child_app", {2**22 + 1: APP, 2**22 + 2: "other"}.get)
    monkeypatch.setattr(
        member_memory_auth,
        "_request_peer_pids",
        lambda *_a, **_k: frozenset({2**22 + 1, 2**22 + 2}),
    )
    monkeypatch.setattr(sessionless, "_still_running", lambda pid, start_id: True)
    async with TestClient(TestServer(_server())) as client:
        # "other" sorts first: picking one app would admit the call to its own path.
        resp = await client.get("/api/apps/other/x", headers=_secret("dashboard:s1"))
        assert resp.status == 403


def test_a_stop_keeps_the_adopted_owners_named(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew.apps import backend

    monkeypatch.setattr(ports, "_retiring_adopted", {})
    adopted = AppProcess(app_name=APP, adopted_pids=[20], adopted_start_times={20: "s"})
    monkeypatch.setitem(backend._processes, APP, adopted)
    backend.stop_app_backend(APP)
    assert ports._retiring_adopted == {(APP, 20): "s"}


def test_a_matched_adopted_owner_is_read_once(monkeypatch: pytest.MonkeyPatch) -> None:
    reads: list[int] = []

    def _recorded(pid: int) -> str:
        reads.append(pid)
        return "s"

    monkeypatch.setattr(ports, "_proc_start_time", _recorded)
    monkeypatch.setattr(ports.platform_compat, "get_process_start_id", lambda _pid: "id")
    monkeypatch.setattr(ports, "_verified_adopted", {})
    assert ports._adopted_owner_live(20, "s") and ports._adopted_owner_live(20, "s")
    assert reads == [20]
    monkeypatch.setattr(ports.platform_compat, "get_process_start_id", lambda _pid: "later")
    assert ports._adopted_owner_live(20, "s")
    assert reads == [20, 20]


def test_an_adopted_owner_that_exited_on_its_own_costs_no_process_scan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gone = AppProcess(app_name=APP, adopted_pids=[20], adopted_start_times={20: "s"})
    monkeypatch.setattr(ports, "_processes", {APP: gone})
    monkeypatch.setattr(ports.platform_compat, "get_process_start_id", lambda _pid: None)
    monkeypatch.setattr(ports.platform_compat, "pid_exists", lambda _pid: False)

    def _read(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("read for an owner that is gone")

    monkeypatch.setattr(ports, "_proc_start_time", _read)
    monkeypatch.setattr(ports.platform_compat, "proc_child_map", _read)
    assert ports.backend_process_candidates() == frozenset()


def test_a_replaced_adoption_record_drops_its_cached_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ports, "_retiring_adopted", {})
    monkeypatch.setattr(ports, "_verified_adopted", {20: ("s", "id"), 30: ("t", "id")})
    now = AppProcess(app_name=APP, adopted_pids=[30], adopted_start_times={30: "t"})
    monkeypatch.setattr(ports, "_processes", {APP: now})
    with ports._lock:
        ports._adopted_records_locked()
    assert list(ports._verified_adopted) == [30]


@pytest.mark.asyncio
@MODES
async def test_no_owner_lookup_once_no_backend_is_left(
    monkeypatch: pytest.MonkeyPatch, placement: dict, mode: str
) -> None:
    from kiro_crew import member_memory_auth
    from kiro_crew.apps import backend

    reads: list[None] = []

    def _looked_up(*_args: Any, **_kwargs: Any) -> Any:
        reads.append(None)
        return frozenset()

    monkeypatch.setattr(token_auth, "sessionless_internal_call_mode", lambda: mode)
    monkeypatch.setattr(backend, "backends_may_be_running", lambda: True)
    monkeypatch.setattr(backend, "backend_process_candidates", lambda: frozenset())
    monkeypatch.setattr(member_memory_auth, "_request_peer_pids", _looked_up)
    async with TestClient(TestServer(_server())) as client:
        resp = await client.get("/api/crons", headers=_secret("dashboard:s1"))
        assert resp.status == REACHED
    assert reads == []


@pytest.mark.parametrize(
    "apps, spawn_exited", [([APP], False), ([APP], True), ([APP, OTHER], False)]
)
def test_each_adopted_owner_counts_on_both_auth_paths(
    monkeypatch, single_process_chain, apps, spawn_exited
):
    from kiro_crew import member_memory_auth
    from kiro_crew.apps import backend
    from kiro_crew.dashboard import token_auth_sessionless as sessionless

    pid = 2**22 + 1
    records = {
        name: AppProcess(app_name=name, adopted_pids=[pid], adopted_start_times={pid: "s"})
        for name in apps
    }
    monkeypatch.setattr(ports, "_processes", records)
    monkeypatch.setattr(ports, "_adopted_owner_live", lambda *_: True)
    monkeypatch.setattr(
        backend,
        "spawned_child_app",
        MagicMock(side_effect=OSError) if spawn_exited else lambda _: None,
    )
    monkeypatch.setattr(token_auth, "request_is_unix_socket", lambda _: True)
    monkeypatch.setattr(member_memory_auth, "_request_peer_pids", lambda *_: {pid})
    monkeypatch.setattr(ports.platform_compat, "get_process_start_id", lambda _: "s")
    monkeypatch.setattr(sessionless, "_still_running", lambda *_: True)
    expected = APP if len(apps) == 1 and not spawn_exited else None
    request = MagicMock(transport=asyncio.BaseTransport())
    assert sessionless._named_session_app(request) == expected
    assert sessionless._caller_placement(request) == expected


def test_adopted_worker_and_ancestor_claims_are_combined(monkeypatch):
    names = {22: APP, 21: OTHER, 20: "listener", 19: "session-leader"}
    records = {
        name: AppProcess(app_name=name, adopted_pids=[pid], adopted_start_times={pid: "s"})
        for pid, name in names.items()
    }
    monkeypatch.setattr(ports, "_processes", records)
    monkeypatch.setattr(ports, "_retiring_adopted", {})
    monkeypatch.setattr(ports, "_adopted_owner_live", lambda *_: True)
    monkeypatch.setattr(ports, "process_ancestry", lambda _: [22, 21, 20, 1])
    monkeypatch.setattr(ports.os, "getpid", lambda: 1)
    if ports.platform_compat.IS_POSIX:
        monkeypatch.setattr(ports.os, "getsid", lambda _: 19)
    expected = {APP, OTHER, "listener"}
    if ports.platform_compat.IS_POSIX:
        expected.add("session-leader")
    assert ports.adopted_backend_apps(22) == expected


def test_rebound_owner_survives_an_unreadable_identity_until_pid_reuse(
    monkeypatch, single_process_chain
):
    from kiro_crew.apps.backend_runtime import supervision

    ap = AppProcess(app_name=APP, adopted_pids=[20], adopted_start_times={20: "old"})
    monkeypatch.setitem(supervision._processes, APP, ap)
    monkeypatch.setattr(supervision, "_capture_adopted_owners", lambda *_: ([30], {30: "new"}))
    assert supervision._rebind_adopted_owners(ap, "/health")
    starts = {20: None, 30: "new"}
    monkeypatch.setattr(ports, "_proc_start_time", starts.get)
    monkeypatch.setattr(ports.platform_compat, "get_process_start_id", starts.get)
    monkeypatch.setattr(ports.platform_compat, "pid_exists", lambda _: True)
    with ports._lock:
        assert (APP, 20, "old") in ports._adopted_records_locked()
    starts[20] = "old"
    assert ports.adopted_backend_apps(20) == {APP}
    starts[20] = "reused"
    with ports._lock:
        assert (APP, 20, "old") not in ports._adopted_records_locked()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX sessions")
def test_adopted_session_of_a_stable_ancestor_counts(monkeypatch):
    ap = AppProcess(app_name=APP, adopted_pids=[20], adopted_start_times={20: "s"})
    monkeypatch.setattr(ports, "_processes", {APP: ap})
    monkeypatch.setattr(ports, "_adopted_owner_live", lambda *_: True)
    monkeypatch.setattr(ports.os, "getsid", {22: 22, 21: 20, 1: 1}.__getitem__)
    monkeypatch.setattr(ports, "process_ancestry", lambda _: [22, 21, 1])
    assert ports.adopted_backend_apps(22) == {APP}
    monkeypatch.setattr(ports, "process_ancestry", MagicMock(side_effect=[[22, 21, 1], [22, 1]]))
    assert ports.adopted_backend_apps(22) == {APP, ports._INCONCLUSIVE_OWNER}


@pytest.mark.parametrize("direct", [False, True])
def test_changed_chain_keeps_matched_owners_and_marks_the_lookup_ambiguous(monkeypatch, direct):
    owners = {21: OTHER}
    if direct:
        owners[22] = APP
    records = {
        name: AppProcess(app_name=name, adopted_pids=[pid], adopted_start_times={pid: "s"})
        for pid, name in owners.items()
    }
    monkeypatch.setattr(ports, "_processes", records)
    monkeypatch.setattr(ports, "_retiring_adopted", {})
    monkeypatch.setattr(ports, "_adopted_owner_live", lambda *_: True)
    monkeypatch.setattr(ports.os, "getpid", lambda: 1)
    monkeypatch.setattr(ports.os, "getsid", lambda pid: pid, raising=False)
    monkeypatch.setattr(ports, "process_ancestry", MagicMock(side_effect=[[22, 21, 1], [22, 1]]))
    assert ports.adopted_backend_apps(22) == {*owners.values(), ports._INCONCLUSIVE_OWNER}


def test_a_direct_adopted_owner_stays_named_when_its_parents_cannot_be_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adopted = AppProcess(app_name=APP, adopted_pids=[20], adopted_start_times={20: "s"})
    monkeypatch.setattr(ports, "_processes", {APP: adopted})
    monkeypatch.setattr(ports, "_retiring_adopted", {})
    monkeypatch.setattr(ports, "_adopted_owner_live", lambda _pid, _start: True)
    monkeypatch.setattr(ports.os, "getsid", lambda pid: pid, raising=False)

    def _gone(_pid: int) -> Any:
        raise OSError("a parent exited")

    monkeypatch.setattr(ports, "process_ancestry", _gone)
    assert ports.adopted_backend_apps(20) == {APP, ports._INCONCLUSIVE_OWNER}
    with pytest.raises(OSError):
        ports.adopted_backend_apps(21)


@pytest.mark.parametrize("failing", ["spawned_child_app", "adopted_backend_apps"])
def test_one_failed_lookup_marks_the_other_lookups_match_ambiguous(monkeypatch, failing):
    monkeypatch.setattr(ports, "spawned_child_app", lambda _: APP)
    monkeypatch.setattr(ports, "adopted_backend_apps", lambda _: {OTHER})
    monkeypatch.setattr(ports, failing, MagicMock(side_effect=OSError("a parent exited")))
    matched = OTHER if failing == "spawned_child_app" else APP
    assert ports.backend_process_apps(20) == {matched, ports._INCONCLUSIVE_OWNER}
