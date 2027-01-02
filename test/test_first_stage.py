"""What a staged start answers before the rest of the gateway is loaded, and to whom.

One rule runs through these: a request gets here the answer the whole application gives it,
or it waits for the whole application. The comparisons ask one listener the same requests
before and after ``start_dashboard`` took it over.
"""

from __future__ import annotations

import asyncio
import errno
import json
import logging
import socket
import threading
import time
from pathlib import Path
from types import FunctionType, SimpleNamespace

import pytest
from first_stage_helpers import (
    OWNER,
    SHELL,
    body_of,
    build_page,
    home_of,
    is_bound,
    opened,
    whole_answers,
)

from kiro_crew import shutdown_event
from kiro_crew.config import KiroCrewConfig
from kiro_crew.dashboard import first_stage, listener_guard, start_announcement
from kiro_crew.dashboard.first_stage_list import FirstList
from kiro_crew.dashboard.token_auth_tokens import (
    generate_token,
    owner_mint_extra,
    revoke_access_cookie,
)
from kiro_crew.testing.wait import (
    FALLBACK_TIMEOUT_SECS,
    async_wait_until,
    await_until,
    finished,
)

# ── the same answer, or none ────────────────────────────────────────────────


def _asks(at) -> dict[str, dict]:
    """Requests this stage answers, by what each is about."""
    good = at.cookie()
    revoked = at.cookie()
    assert revoke_access_cookie(revoked.partition("=")[2])
    forged = good[:-4] + ("AAAA" if not good.endswith("AAAA") else "BBBB")
    expired = at.cookie(ttl_seconds=-1)  # flake-ok: born expired, nothing waits for it
    secret = {"X-Local-Secret": at.stage.secret}
    asks: dict[str, dict] = {}
    for path in ("/", "/index.html", "/chat", "/chat/chat-1-a", "/chat/a%20b"):
        asks[f"document {path}"] = {"path": path}
        asks[f"document {path}, signed in"] = {"path": path, "cookie": good}
    for path in (
        "/assets/app-1a2b3c4d.js",
        "/assets/no-such-1a2b3c4d.js",
        "/assets/%2e%2e/index.html",
        "/assets/..%2findex.html",
        "/vendor/react.mjs",
        "/fonts/face.woff2",
        "/sprites/none.png",
        "/app-assets/none.png",
        "/sw.js",
        "/manifest.json",
        "/icon-192.png",
        "/logo.png",
        "/favicon.ico",
        "/api/health",
        "/api/live",
        "/api/theme/boot",
    ):
        asks[path] = {"path": path}
    for path in ("/api/chat/short-list", "/api/ui-prefs"):
        for who, cookie in {
            "nobody": "",
            "a forged cookie": forged,
            "an expired cookie": expired,
            "a revoked cookie": revoked,
            "the owner": good,
            "a garbled cookie": f"mc_token_{at.stage.served_port}=x.y",
        }.items():
            asks[f"{path} for {who}"] = {"path": path, "cookie": cookie}
        asks[f"{path} from another site"] = {
            "path": path,
            "cookie": good,
            "headers": {"Origin": "https://elsewhere.example"},
        }
    asks["mint without the secret"] = {"path": "/api/token/local"}
    asks["mint with another secret"] = {
        "path": "/api/token/local",
        "headers": {"X-Local-Secret": "0" * 32},
    }
    asks["mint"] = {"path": "/api/token/local", "headers": secret}
    asks["stop without the secret"] = {"path": "/api/shutdown", "method": "POST"}
    return asks


def _links() -> dict[str, str]:
    """Sign-in links, each good for one comparison."""
    good = generate_token(OWNER, extra=owner_mint_extra())
    return {
        "a link": good,
        "a forged link": good[:-4] + "AAAA",
        "an expired link": generate_token(
            OWNER, ttl_seconds=-1, extra=owner_mint_extra()  # flake-ok: born expired
        ),
    }


#: What one answer may say and the next need not.
_OF_THE_MOMENT = ("date", "content-length", "x-crew-start")
#: The list of a start is not kept by the browser, the later ones are compared with its copy.
_OF_THE_LIST = ("cache-control", "etag", "vary")


def _seen(name: str, answer) -> tuple:
    left_out = _OF_THE_MOMENT
    if name.startswith("/api/chat/short-list") and answer.status == 200:
        left_out += _OF_THE_LIST
    headers = {k: v for k, v in answer.headers.items() if k not in left_out}
    # A token is another one each time, and a process that serves says more of its loop.
    body = {} if name == "mint" or answer.headers["content-type"] != "application/json" else None
    if body is None:
        body = {k: v for k, v in body_of(answer).items() if k != "loop"}
    return answer.status, headers, answer.cookies, body


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("instances", "url", "refresh_path"),
    [
        (False, "", "/api/auth"),
        (True, "", "/api/auth"),
        (False, "https://crew.example.test/team", "/team/api/auth"),
    ],
)
async def test_every_answer_is_the_whole_applications(
    tmp_path, monkeypatch, instances, url, refresh_path
) -> None:
    build_page(tmp_path, monkeypatch)
    config = home_of(tmp_path, monkeypatch) / "config.json"
    said = {"instances": {"enabled": instances}, "dashboard": {"url": url} if url else {}}
    config.write_text(json.dumps(said), encoding="utf-8")
    async with opened(tmp_path, monkeypatch, cfg=KiroCrewConfig.load()) as at:
        asks = _asks(at)
        first = {name: await at.ask(**ask) for name, ask in asks.items()}
        for name, link in _links().items():
            first[name] = await at.ask(f"/?token={link}")
        async with whole_answers(at, monkeypatch):
            whole = {name: await at.ask(**ask) for name, ask in asks.items()}
            for name, link in _links().items():
                whole[name] = await at.ask(f"/?token={link}")
    assert {n: _seen(n, a) for n, a in first.items()} == {n: _seen(n, a) for n, a in whole.items()}
    # The comparison saw both a yes and a no of each kind.
    status = {name: answer.status for name, answer in first.items()}
    assert (
        status["/api/chat/short-list for the owner"] == status["/api/ui-prefs for the owner"] == 200
    )
    assert {s for n, s in status.items() if n.endswith("cookie") or n.endswith("nobody")} == {403}
    assert (status["mint"], status["mint with another secret"]) == (200, 403)
    assert not first["a forged link"].cookies
    refresh = [c for c in first["a link"].cookies if c.startswith("mc_refresh_")]
    assert len(refresh) == 1 and f"; Path={refresh_path};" in refresh[0] + ";"
    policy = first["document /"].headers["content-security-policy"]
    assert (first_stage._INSTANCES_FRAME_SRC_EXTRA in policy) is instances
    assert first["/api/chat/short-list for the owner"].headers["x-crew-start"] == "1"
    assert "x-crew-start" not in whole["/api/chat/short-list for the owner"].headers


def _left_to_the_whole(at) -> dict[str, dict]:
    """Requests this stage has no word on."""
    port, good = at.stage.served_port, at.cookie()
    page = {"path": "/", "cookie": good}
    listed = {"path": "/api/chat/short-list", "cookie": good}
    secret = {"X-Local-Secret": at.stage.secret}
    asks = {
        "another path": {"path": "/api/chat/slots", "cookie": good},
        "another method": {**page, "method": "HEAD"},
        "a write": {
            "path": "/api/ui-prefs",
            "method": "PUT",
            "cookie": good,
            "headers": {"Origin": f"http://localhost:{port}", "Content-Type": "application/json"},
            "body": b'{"prefs": {}}',
        },
        "a read with a body": {**listed, "body": b"{}"},
        "HTTP/1.0": {**page, "version": "1.0"},
        "another host": {**page, "host": f"gateway.example:{port}"},
        "another port in the host": {**page, "host": f"localhost:{port + 1}"},
        "no port in the host": {**page, "host": "localhost"},
        "another user": {**listed, "cookie": at.cookie("U123", extra={})},
        "an app's token": {**listed, "cookie": at.cookie(app="some-app", extra={})},
        "an app's link": {"path": f"/?token={generate_token(OWNER, app='some-app')}"},
        "a link on a read": {"path": f"/api/ui-prefs?token={generate_token(OWNER)}"},
        "a mint of a page": {
            "path": "/api/token/local",
            "headers": {**secret, "Origin": f"http://localhost:{port}"},
        },
        "a mint of an app": {"path": "/api/token/local", "headers": {**secret, "X-App-Id": "a"}},
        "a mint by another method": {
            "path": "/api/token/local",
            "method": "POST",
            "headers": secret,
        },
        "a stop by another method": {"path": "/api/shutdown", "headers": secret},
        "a file the build lacks": {"path": "/pcm-worklet.js"},
        "a folder below a chat": {"path": "/chat/a/b"},
    }
    for name in (
        "X-Forwarded-For",
        "X-Forwarded-Host",
        "Forwarded",
        "Via",
        "Authorization",
        "X-Internal-Secret",
        "X-Session-Key",
        "X-Kiro-Relay-User",
        "Tailscale-User-Login",
        "Proxy-Authorization",
        "Upgrade",
    ):
        asks[f"with {name}"] = {**listed, "headers": {name: "for=10.0.0.1"}}
    return asks


@pytest.mark.asyncio
async def test_every_other_request_waits_and_is_the_whole_applications(
    tmp_path, monkeypatch
) -> None:
    build_page(tmp_path, monkeypatch)
    async with opened(tmp_path, monkeypatch) as at:
        asks = _left_to_the_whole(at)
        waiting = {name: await at.waits(**ask) for name, ask in asks.items()}
        async with whole_answers(at, monkeypatch):
            waited = {name: await await_until(asked) for name, asked in waiting.items()}
            again = {name: await at.ask(**ask) for name, ask in asks.items()}
    assert {name: answer.status for name, answer in waited.items()} == {
        name: answer.status for name, answer in again.items()
    }
    refused = {name for name, answer in waited.items() if answer.status in (401, 403)}
    assert {"another host", "another user", "an app's token"} <= refused
    served = {name for name, answer in waited.items() if answer.status == 200}
    assert {"another path", "a write", "HTTP/1.0", "a mint of an app", "with Via"} <= served


def test_what_is_admitted_is_what_has_a_route(tmp_path) -> None:
    """No path of the one is missing in the other, and none is an internal caller's own."""
    from kiro_crew.dashboard import server_internal_paths as internal
    from kiro_crew.dashboard.token_auth import internal_path_matches

    stage = first_stage.FirstStage(KiroCrewConfig(), port=5476, no_open=True, began=0.0)
    stage.served_port = 5476
    app = stage._application()
    routes = {(r.method, r.resource.canonical) for r in app.router.routes() if r.method != "HEAD"}
    folders = {f"{folder}{{tail}}" for folder in first_stage._BUILD_FOLDERS}
    named = {*first_stage._DOCUMENTS, *first_stage._LOGOS, "/api/chat/slots/{slot}"}
    named |= {*first_stage._OPEN, *first_stage._SIGNED_IN}
    wanted = {("GET", path) for path in {*folders, *named, "/chat/{name}", "/{name}"}}
    assert routes == wanted | {(m, path) for path, m in first_stage._WITH_SECRET.items()}
    for _method, path in routes:
        assert not internal_path_matches(path, internal._STRICT_INTERNAL_API_PATHS), path
        assert internal_path_matches(
            path, first_stage._SHARED_WITH_INTERNAL_CALLERS
        ) == internal_path_matches(path, internal._MIXED_INTERNAL_API_PATHS), path


def test_every_name_a_borrowed_function_reads_is_here() -> None:
    """The owners' functions run on this module's names, and it imports each one."""
    names = vars(first_stage)
    functions = [
        v for v in names.values() if isinstance(v, FunctionType) and v.__globals__ is names
    ]
    borrowed = [f for f in functions if "server_runtime" in f.__code__.co_filename]
    assert len(borrowed) > 20
    missing = {
        (function.__name__, name)
        for function in borrowed
        for name in _global_names(function)
        if name not in names
    }
    assert missing == set()


def _global_names(function: FunctionType) -> set[str]:
    import builtins
    import dis
    from types import CodeType

    def read(code: CodeType) -> set[str]:
        found = {str(i.argval) for i in dis.get_instructions(code) if i.opname == "LOAD_GLOBAL"}
        for const in code.co_consts:
            if isinstance(const, CodeType):
                found |= read(const)
        return found

    return {name for name in read(function.__code__) if not hasattr(builtins, name)}


# ── before the accept, and right after it ───────────────────────────────────


@pytest.fixture
def order(monkeypatch) -> list[str]:
    """The steps of :meth:`FirstStage.begin`, as they are taken."""
    steps: list[str] = []

    def spied(owner, name: str, step: str) -> None:
        real = getattr(owner, name)

        async def _async(*args, **kwargs):
            steps.append(step)
            return await real(*args, **kwargs)

        def _plain(*args, **kwargs):
            steps.append(step)
            return real(*args, **kwargs)

        monkeypatch.setattr(owner, name, _async if asyncio.iscoroutinefunction(real) else _plain)

    spied(first_stage, "refuse_unusable_signing_key", "signing key")
    spied(first_stage, "warm_auth_singletons", "revocations")
    spied(first_stage, "warm_sel_singleton", "security log")
    spied(first_stage, "_reserve_dashboard_port", "bind")
    spied(first_stage, "_arm_listener_guard", "guard")
    spied(first_stage, "_write_instance_credentials", "credential")
    spied(first_stage.web.SockSite, "start", "accept")
    return steps


@pytest.mark.asyncio
async def test_the_checks_are_done_before_the_accept_and_the_guard_right_after_it(
    tmp_path, monkeypatch, order
) -> None:
    async with opened(tmp_path, monkeypatch):
        pass
    assert order[:6] == ["signing key", "revocations", "security log", "bind", "accept", "guard"]
    assert order[-1] == "credential"


@pytest.mark.asyncio
async def test_numpy_is_loaded_before_a_taken_port_is_looked_into(
    tmp_path, monkeypatch, order
) -> None:
    """Who holds it is found with modules that load numpy, with a thread for each core.

    The sockets are bound here and handed over: a number that was given back is anybody's.
    """
    monkeypatch.setattr(
        first_stage, "load_numpy_single_threaded", lambda: order.append("numpy, one thread")
    )
    other, main, waited_for = (first_stage._bind_once("127.0.0.1", 0) for _ in range(3))
    monkeypatch.setattr(first_stage, "_bind_pair", lambda *_a: (other, main))
    async with opened(tmp_path, monkeypatch, port=main.getsockname()[1]):
        assert "accept" in order and "numpy, one thread" not in order

    async def _once_it_is_free(*_a) -> socket.socket:
        order.append("bind")
        return waited_for

    order.clear()
    monkeypatch.setattr(first_stage, "_bind_pair", lambda *_a: None)
    monkeypatch.setattr(first_stage, "_reserve_dashboard_port", _once_it_is_free)
    async with opened(tmp_path, monkeypatch, port=waited_for.getsockname()[1]):
        assert order[order.index("bind") - 1] == "numpy, one thread"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "check", ["refuse_unusable_signing_key", "warm_auth_singletons", "warm_sel_singleton"]
)
async def test_a_check_that_fails_leaves_nothing_listening(
    tmp_path, monkeypatch, order, check
) -> None:
    async def _refuses() -> None:
        raise RuntimeError("refused")

    monkeypatch.setattr(first_stage, check, _refuses)
    with pytest.raises(RuntimeError, match="refused"):
        async with opened(tmp_path, monkeypatch):
            pass
    assert "bind" not in order and "accept" not in order


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "refusal",
    [
        OSError(errno.EADDRNOTAVAIL, "no such address"),
        OSError(errno.EAFNOSUPPORT, "no such family"),
        socket.gaierror(socket.EAI_FAMILY, "no such family"),
    ],
    ids=["no ::1", "no IPv6", "no name for it"],
)
async def test_a_host_without_ipv6_opens_its_page_and_asks_nobody_about_the_port(
    tmp_path, monkeypatch, refusal
) -> None:
    """As in many containers. Nobody holds the port there, so numpy stays behind the page."""
    build_page(tmp_path, monkeypatch)
    loaded: list[str] = []
    monkeypatch.setattr(first_stage, "load_numpy_single_threaded", lambda: loaded.append("numpy"))
    bind = first_stage._bind_once
    mine = bind("127.0.0.1", 0)
    port = mine.getsockname()[1]

    def _bind_once(host: str, _port: int) -> socket.socket:
        if host == "::1":
            raise refusal
        return mine

    monkeypatch.setattr(first_stage, "_bind_once", _bind_once)
    async with opened(tmp_path, monkeypatch, port=port) as at:
        assert (await at.ask("/")).status == 200
        assert (at.stage.served_port, at.stage.second) == (port, None)
        assert loaded == []

        def _taken(host: str, port: int) -> socket.socket:
            return _bind_once(host, port) if host == "::1" else bind(host, port)

        monkeypatch.setattr(first_stage, "_bind_once", _taken)
        assert first_stage._bind_pair("::1", "127.0.0.1", port) is None


@pytest.mark.asyncio
async def test_a_read_waits_for_this_runs_credential_and_the_page_does_not(
    tmp_path, monkeypatch
) -> None:
    build_page(tmp_path, monkeypatch)
    write, asked, go_on = (
        first_stage._write_instance_credentials,
        threading.Event(),
        threading.Event(),
    )

    def _held(*args) -> None:
        asked.set()
        assert go_on.wait(60)
        write(*args)

    monkeypatch.setattr(first_stage, "_write_instance_credentials", _held)
    stages: list[first_stage.FirstStage] = []
    real = first_stage.FirstStage.__init__

    def _noted(self, *args, **kwargs) -> None:
        stages.append(self)
        real(self, *args, **kwargs)

    monkeypatch.setattr(first_stage.FirstStage, "__init__", _noted)

    async def _asks() -> None:
        from first_stage_helpers import Stage

        await async_wait_until(asked.is_set)
        at = Stage(stages[0], tmp_path / "home")
        assert (await at.ask("/")).status == 200
        health = asyncio.create_task(at.ask("/api/health"))
        assert (await at.ask("/")).status == 200 and not health.done()
        go_on.set()
        assert (await await_until(health)).status == 200

    asking = asyncio.create_task(_asks())
    async with opened(tmp_path, monkeypatch) as at:
        await await_until(asking)
        published = (at.home / ".local_secret").read_text(encoding="utf-8").strip()
        assert published == at.stage.secret


def _free_ipv6_port() -> int:
    with socket.socket(socket.AF_INET6) as free:
        free.bind(("::1", 0))
        return free.getsockname()[1]


def test_both_loopback_families_are_taken_together_or_not_at_all() -> None:
    with first_stage._bind_once("127.0.0.1", 0) as taken:
        port = taken.getsockname()[1]
        assert first_stage._bind_pair("::1", "127.0.0.1", port) is None
    try:
        port = _free_ipv6_port()
    except OSError:
        pytest.skip("this host has no IPv6 loopback")
    for _ in range(20):  # another process can take one port meanwhile, and not twenty in a row
        pair = first_stage._bind_pair("::1", "127.0.0.1", port)
        if pair is not None:
            break
        port = _free_ipv6_port()
    assert pair is not None, "twenty free ports were not taken"
    assert [s.getsockname()[:2] for s in pair] == [("::1", port), ("127.0.0.1", port)]
    assert [s.family for s in pair] == [socket.AF_INET6, socket.AF_INET]
    for held in pair:
        held.close()


# ── what waits longer ───────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_while_an_older_app_backend_may_live_nobody_signs_in(tmp_path, monkeypatch) -> None:
    build_page(tmp_path, monkeypatch)
    monkeypatch.setattr(first_stage.leftover_app_backends, "may_run", lambda _home: True)
    monkeypatch.setattr(first_stage.first_stage_list, "read", lambda: FirstList(b"{}", True))
    announced = []

    async def _announce(*args) -> None:
        announced.append(args)

    monkeypatch.setattr(start_announcement, "announce", _announce)
    async with opened(tmp_path, monkeypatch) as at:
        secret = {"X-Local-Secret": at.stage.secret}
        waiting = [
            await at.waits("/api/chat/short-list", cookie=at.cookie()),
            await at.waits("/api/ui-prefs", cookie=at.cookie()),
            await at.waits("/api/chat/slots/chat-1-a?limit=100", cookie=at.cookie()),
            await at.waits(f"/?token={generate_token(OWNER, extra=owner_mint_extra())}"),
            await at.waits("/api/token/local", headers=secret),
            await at.waits("/api/shutdown", method="POST", headers=secret),
        ]
        page, ready = await at.ask("/", cookie=at.cookie()), await at.ask("/api/ready")
        assert (page.status, ready.status) == (200, 503)
        assert "page_ready" not in body_of(ready) and announced == []
        assert at.stage.announcement is None
        for asked in waiting:
            asked.cancel()


@pytest.mark.asyncio
async def test_a_page_waits_for_the_frame_origins_an_app_had(tmp_path, monkeypatch) -> None:
    from kiro_crew.apps import frame_sources

    build_page(tmp_path, monkeypatch)
    monkeypatch.setattr(frame_sources, "_published", "")
    monkeypatch.setattr(first_stage, "last_scan_published", lambda: True)

    def _scan() -> str:
        frame_sources._published = " https://frames.example"
        return frame_sources._published

    monkeypatch.setattr(frame_sources, "refresh_frame_sources", _scan)
    async with opened(tmp_path, monkeypatch) as at:
        page = asyncio.create_task(at.ask("/"))
        assert (await at.ask("/assets/app-1a2b3c4d.js")).status == 200
        assert (await at.ask("/api/ready")).status == 503 and not page.done()
        await at.stage.read_frame_origins()
        answer = await await_until(page)
    assert answer.status == 200 and answer.body == SHELL.encode()
    policy = answer.headers["content-security-policy"]
    sources = policy.partition("frame-src")[2].partition(";")[0].split()
    assert {"https://frames.example"}.issubset(sources)


@pytest.mark.asyncio
async def test_a_page_that_is_not_built_yet_waits_and_is_not_announced(
    tmp_path, monkeypatch
) -> None:
    dist = build_page(tmp_path, monkeypatch)
    (dist / "index.html").unlink()
    monkeypatch.setattr(first_stage.first_stage_list, "read", lambda: FirstList(b"{}", True))
    async with opened(tmp_path, monkeypatch) as at:
        page = await at.waits("/")
        assert "page_ready" not in body_of(await at.ask("/api/ready"))
        assert at.stage.announcement is None
        page.cancel()


@pytest.mark.asyncio
async def test_a_logo_of_the_persons_own_waits(tmp_path, monkeypatch) -> None:
    build_page(tmp_path, monkeypatch)
    cfg = KiroCrewConfig()
    cfg.dashboard.avatar = str(tmp_path / "me.png")
    async with opened(tmp_path, monkeypatch, cfg=cfg) as at:
        (await at.waits("/logo.png")).cancel()


@pytest.mark.asyncio
async def test_a_list_nobody_here_can_give_waits(tmp_path, monkeypatch) -> None:
    async def _nothing(_state) -> None:
        return None

    monkeypatch.setattr(first_stage.first_stage_list, "read", lambda: None)
    async with opened(tmp_path, monkeypatch) as at:
        await finished(at.stage.open_chats(), "the first chats")
        monkeypatch.setattr(at.stage._chats, "list_from_transcripts", _nothing)
        (await at.waits("/api/chat/short-list", cookie=at.cookie())).cancel()
        assert (await at.ask("/api/chat/short-list")).status == 403


# ── the person is told once ─────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("has_rows", [True, False])
async def test_the_page_is_announced_once_its_list_has_a_session(
    tmp_path, monkeypatch, has_rows
) -> None:
    build_page(tmp_path, monkeypatch)
    monkeypatch.setattr(first_stage.first_stage_list, "read", lambda: FirstList(b"{}", has_rows))
    announced = []

    async def _announce(where, _keep, *_open) -> None:
        announced.append(where)

    monkeypatch.setattr(start_announcement, "announce", _announce)
    async with opened(tmp_path, monkeypatch, no_open=False) as at:
        told = [t for t in at.stage.state._background_tasks if t.get_name() == "first-stage-page"]
        await finished(asyncio.gather(*told), "the announcement")
        if at.stage.announcement is not None:
            await await_until(at.stage.announcement)
        ready = await at.ask("/api/ready")
        assert ready.status == 503
        assert body_of(ready).get("page_ready", False) is has_rows
        assert [where.port for where in announced] == ([at.stage.served_port] if has_rows else [])
        assert all(where.may_open and where.local_only for where in announced)


@pytest.mark.asyncio
async def test_the_gateway_says_nothing_the_stage_has_said(monkeypatch) -> None:
    from kiro_crew.slack import gateway

    said = asyncio.create_task(asyncio.sleep(0))
    orch = gateway.GatewayOrchestrator.__new__(gateway.GatewayOrchestrator)
    orch._announcement, orch._background_tasks = None, set()
    orch._listener = SimpleNamespace(announcement=said)
    monkeypatch.setattr(orch, "_announce_dashboard", lambda *_a: pytest.fail("said it again"))
    assert orch._start_announcement() is said
    await said


# ── a start that hangs, stops or loses its listener ─────────────────────────


@pytest.mark.asyncio
async def test_a_start_that_hangs_is_told_to_who_waits_and_can_still_finish(
    tmp_path, monkeypatch, caplog
) -> None:
    build_page(tmp_path, monkeypatch)
    caplog.set_level(logging.CRITICAL, logger=first_stage.logger.name)
    monkeypatch.setattr(first_stage, "last_scan_published", lambda: False)
    began = time.monotonic() - first_stage.START_LIMIT_SECS
    async with opened(tmp_path, monkeypatch, began=began) as at:
        refused = await at.ask("/api/chat/slots", cookie=at.cookie())
        assert (refused.status, body_of(refused)["code"]) == (503, "start_stalled")
        # What this stage knows is still said.
        assert (await at.ask("/")).status == 200
        assert (await at.ask("/api/chat/short-list", cookie=at.cookie())).status == 200
        # The page's socket goes on waiting: refused, the page would say its gateway is gone.
        socket_of_the_page = await at.waits(
            "/api/ws", cookie=at.cookie(), headers={"Upgrade": "websocket"}
        )
        ours = [r for r in caplog.records if r.name == first_stage.logger.name]
        [record] = [r for r in ours if "has not finished starting" in r.getMessage()]
        assert "test_a_start_that_hangs" in record.getMessage()  # every stack is in it
        async with whole_answers(at, monkeypatch) as state:
            assert state.ready
            assert (await await_until(socket_of_the_page)).status != 503
            assert (await at.ask("/api/chat/slots", cookie=at.cookie())).status == 200


@pytest.mark.asyncio
async def test_the_wait_for_the_port_is_no_part_of_a_hang(tmp_path, monkeypatch) -> None:
    now = [1000.0]
    monkeypatch.setattr(first_stage, "time", SimpleNamespace(monotonic=lambda: now[0]))
    listen = first_stage.FirstStage._listen

    async def _after_the_last_gateway(self) -> None:
        now[0] += 2 * first_stage.START_LIMIT_SECS
        await listen(self)

    monkeypatch.setattr(first_stage.FirstStage, "_listen", _after_the_last_gateway)
    loop = asyncio.get_running_loop()
    left = first_stage.START_LIMIT_SECS - 20  # what the process took before the wait does count
    before = loop.time()
    async with opened(tmp_path, monkeypatch, began=now[0] - 20) as at:
        assert at.stage._limit is not None
        # As sums, as the timer has it: a difference of two such times can be a float error off.
        assert before + left <= at.stage._limit.when() <= loop.time() + left


def test_a_start_may_take_as_long_as_the_desktop_app_waits() -> None:
    text = (
        Path(__file__).resolve().parents[1] / "website" / "electron" / "gateway-wait.js"
    ).read_text(encoding="utf-8")
    assert f"const LOCAL_GATEWAY_WAIT_MS = {int(first_stage.START_LIMIT_SECS)}_000;" in text


@pytest.mark.asyncio
async def test_a_stop_during_the_first_stage_ends_it_and_what_it_published(
    tmp_path, monkeypatch
) -> None:
    shutdown_event.clear()
    try:
        async with opened(tmp_path, monkeypatch) as at:
            port, home = at.stage.served_port, at.home
            assert is_bound(port)
            sidecars = set((home / "run").glob(f"gateway-{port}*"))
            assert sidecars
            stopped = await at.ask(
                "/api/shutdown", method="POST", headers={"X-Local-Secret": at.stage.secret}
            )
            assert stopped.status == 200
            await async_wait_until(shutdown_event.is_set)
        assert not is_bound(port)
        assert not [p for p in sidecars if p.suffix == ".secret" and p.exists()]
    finally:
        shutdown_event.clear()


@pytest.mark.asyncio
async def test_a_stop_while_the_credential_is_written_leaves_none(tmp_path, monkeypatch) -> None:
    """The write is on a thread, which goes on when the start is cancelled."""
    home = home_of(tmp_path, monkeypatch)
    write, clear = first_stage._write_instance_credentials, first_stage.run_marker.clear_marker
    asked, go_on, steps = threading.Event(), threading.Event(), []

    def _held(*args) -> None:
        asked.set()
        assert go_on.wait(60)
        write(*args)
        steps.append("written")

    def _cleared(port: int) -> None:
        steps.append("cleared")
        clear(port)

    monkeypatch.setattr(first_stage, "_write_instance_credentials", _held)
    monkeypatch.setattr(first_stage.run_marker, "clear_marker", _cleared)
    stage = first_stage.FirstStage(KiroCrewConfig(), port=0, no_open=True, began=time.monotonic())
    start = asyncio.create_task(stage.begin())
    await async_wait_until(asked.is_set)
    start.cancel()
    with pytest.raises(asyncio.CancelledError):
        await await_until(start, what="the start that is cut")
    asyncio.get_running_loop().call_soon(go_on.set)
    await finished(stage.close(), "the end of the start")
    assert steps == ["written", "cleared"]
    assert not list((home / "run").glob("*.secret"))


@pytest.mark.asyncio
async def test_the_listeners_own_guard_is_answered(tmp_path, monkeypatch) -> None:
    """It takes a listener that says nothing for dead, and opens it again."""
    async with opened(tmp_path, monkeypatch) as at:
        stage = at.stage
        held = [stage.bind_ip, *([stage.second.address] if stage.second is not None else [])]
        for address in held:
            asked = listener_guard.http_probe(
                address, stage.served_port, timeout=FALLBACK_TIMEOUT_SECS
            )
            assert await finished(asked, f"the probe of {address}")


@pytest.mark.asyncio
async def test_the_guards_and_claims_go_over_as_they_are(tmp_path, monkeypatch) -> None:
    async with opened(tmp_path, monkeypatch) as at:
        first, second = SimpleNamespace(stop=lambda: None), SimpleNamespace(stop=lambda: None)
        at.stage.state._listener_guard, at.stage.state._secondary_listener_guard = first, second
        whole = SimpleNamespace(_shutdown_is_restart=False)
        at.stage.hand_over_to(whole)
        assert whole._listener_guard is first and whole._secondary_listener_guard is second
        assert whole._listener_sidecars is at.stage.state._listener_sidecars
        assert set(whole._listener_sidecars) >= {"primary"}
        at.stage.state._listener_guard = at.stage.state._secondary_listener_guard = None


@pytest.mark.parametrize("overnight", [True, False])
def test_a_relaunch_stop_asked_here_goes_over_with_whether_it_is_the_overnight_one(overnight):
    """The whole application's exit path reads both: the overnight relaunch keeps the yeses."""
    whole = SimpleNamespace(_shutdown_is_restart=False, _shutdown_is_overnight=False)
    here = SimpleNamespace(_shutdown_is_restart=True, _shutdown_is_overnight=overnight)
    first_stage.FirstStage._pass_the_stop_on(SimpleNamespace(_whole=whole, state=here))
    assert whole._shutdown_is_restart is True
    assert whole._shutdown_is_overnight is overnight


@pytest.mark.asyncio
async def test_a_lost_listener_is_the_exit_of_a_gateway_that_lost_it(tmp_path, monkeypatch) -> None:
    async with opened(tmp_path, monkeypatch) as at:
        assert at.stage.exit_code() == 0
        lost = SimpleNamespace(stop=lambda: None)
        monkeypatch.setattr(
            first_stage, "listener_guard_exit_code", lambda guard: 69 if guard is lost else 0
        )
        at.stage.state._listener_guard = lost
        assert at.stage.exit_code() == first_stage.LISTENER_LOST_EXIT_CODE == 69
        at.stage.state._listener_guard = None


# ── the takeover ────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_takeover_comes_right_after_the_chats_on_screen(tmp_path, monkeypatch) -> None:
    from kiro_crew.dashboard import server, tab_restore

    build_page(tmp_path, monkeypatch)
    settle, wait = server._settle_apps, tab_restore.wait_for_screen
    whole_answered: dict[str, bool] = {}
    async with opened(tmp_path, monkeypatch) as at:

        async def _settle(*args):
            apps = await settle(*args)
            # An app backend of an earlier run is ended by then, a denied app's grants too.
            whole_answered["apps vetted"] = at.stage.runner._whole_answers
            return apps

        async def _wait(state) -> None:
            await wait(state)
            whole_answered["chats on screen"] = at.stage.runner._whole_answers

        monkeypatch.setattr(server, "_settle_apps", _settle)
        monkeypatch.setattr(tab_restore, "wait_for_screen", _wait)
        before = {(s.name, id(s)) for s in at.stage.runner.sites}
        async with whole_answers(at, monkeypatch, restore_in_background=True) as state:
            assert list(whole_answered.items()) == [
                ("apps vetted", False),
                ("chats on screen", False),
            ]
            assert at.stage.runner._whole_answers
            assert state.ready and at.stage.runner.app["local_secret"] == at.stage.secret
            assert at.stage.runner.app["served_port"] == at.stage.served_port
            # The same listener, not one more.
            assert before <= {(s.name, id(s)) for s in at.stage.runner.sites}
            ports = {a[1] for a in at.stage.runner.addresses if isinstance(a, tuple)}
            assert ports == {at.stage.served_port}
            assert at.stage._list.result() is None  # not held for the gateway's life


@pytest.mark.asyncio
async def test_a_start_that_fails_behind_the_page_closes_the_listener(
    tmp_path, monkeypatch
) -> None:
    from kiro_crew.dashboard import server

    async def _fails(*_a) -> None:
        raise RuntimeError("the vet could not run")

    async with opened(tmp_path, monkeypatch) as at:
        waiting = await at.waits("/api/chat/slots", cookie=at.cookie())
        monkeypatch.setattr(server, "_settle_apps", _fails)
        with pytest.raises(RuntimeError, match="the vet could not run"):
            async with whole_answers(at, monkeypatch):
                pass
        assert (await await_until(waiting)).status == 503
        assert not is_bound(at.stage.served_port)
