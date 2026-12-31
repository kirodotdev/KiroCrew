"""The LTS sign-in-only gateway serves sign-in and nothing else.

Design: docs/request-for-change/rfc-crew-lts-edition.md, "LTS gate".
A signed-out LTS start serves a 127.0.0.1 app holding only the sign-in
screen and the sign-in API, then boots again once a sign-in lands.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import socket
import threading
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import aiohttp
import pytest
from aiohttp import web

from kiro_crew import lts_boot
from kiro_crew import lts_sign_in as sign_in
from kiro_crew import lts_signin_gateway as signin
from kiro_crew.dashboard import routes as routes_pkg
from kiro_crew.dashboard import token_auth_tokens as tokens
from kiro_crew.dashboard.token_auth_tokens import generate_token
from kiro_crew.platform import enterprise_policy_fetch as epf
from kiro_crew.platform.context import PlatformCompositionError
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until, await_until

_NO_SIGN_IN = "no Kiro sign-in was found"
_SIGNED_OUT = PlatformCompositionError(f"policy could not be loaded: {_NO_SIGN_IN}")


@pytest.fixture
def lts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("kiro_crew.edition.EDITION", "lts")
    monkeypatch.delenv("KIROCREW_SANDBOX_ACTIVE", raising=False)
    monkeypatch.delenv(signin.DESKTOP_GATEWAY_ENV, raising=False)


@pytest.fixture
def signed_out(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """The rules fetch recorded "no sign-in"; ``signed_in()`` answers the last value here."""
    monkeypatch.setattr(epf, "_last_failure", ("", ""))
    epf._note_cause(sign_in.CAUSE_NO_SIGN_IN, _NO_SIGN_IN)
    answers = [False]
    monkeypatch.setattr(signin, "signed_in", lambda: answers[-1])
    return answers


class _Client:
    """The sign-in app served on a socket held from bind to close, so no port race."""

    def __init__(self, runner: web.AppRunner, session: aiohttp.ClientSession) -> None:
        self._runner = runner
        self._session = session

    def request(self, method: str, path: str, **kwargs: Any) -> Any:
        return self._session.request(method, path, **kwargs)

    def get(self, path: str, **kwargs: Any) -> Any:
        return self._session.get(path, **kwargs)

    def post(self, path: str, **kwargs: Any) -> Any:
        return self._session.post(path, **kwargs)

    async def close(self) -> None:
        await self._session.close()
        await self._runner.cleanup()


async def _client() -> tuple[_Client, int]:
    """The sign-in app on a port-0 socket that stays bound until the client closes."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = int(sock.getsockname()[1])
    runner = web.AppRunner(await signin.build_app(port, ""))
    await runner.setup()
    await web.SockSite(runner, sock).start()
    session = aiohttp.ClientSession(base_url=f"http://127.0.0.1:{port}")
    return _Client(runner, session), port


def _owner_cookie(port: int) -> dict[str, str]:
    session = generate_token("local-startup", register_nonce=False, session=True)
    return {f"mc_token_{port}": session}


def _dashboard_route_table() -> list[tuple[str, str]]:
    """Every (method, path) the full dashboard registers, MCP routes included."""
    from kiro_crew.dashboard import server

    app = web.Application()
    routes_pkg.register_all(app)
    server._register_mcp_routes(app)
    return [
        (route.method, route.resource.canonical)
        for route in app.router.routes()
        if route.method not in ("HEAD", "*")
    ]


def _sample_path(canonical: str) -> str:
    return re.sub(r"\{[^}]*\}", "x", canonical)


# -- when the sign-in screen applies ------------------------------------------


def test_oss_never_serves_the_sign_in_screen(signed_out: list[bool]) -> None:
    assert not signin.applies(_SIGNED_OUT)


def test_signed_out_lts_start_gets_the_sign_in_screen(lts: None, signed_out: list[bool]) -> None:
    assert signin.applies(_SIGNED_OUT)


def test_a_signed_in_failure_still_exits(lts: None, signed_out: list[bool]) -> None:
    signed_out.append(True)
    assert not signin.applies(PlatformCompositionError("rules unreachable"))


def test_a_failure_that_is_not_the_missing_sign_in_still_exits(
    lts: None, signed_out: list[bool]
) -> None:
    # Signed out, but boot failed earlier for another reason (unreadable plugin
    # metadata, say): signing in cannot fix it, so it exits as before.
    assert not signin.applies(PlatformCompositionError("plugin metadata unreadable"))


def test_other_errors_and_sandboxed_children_still_exit(
    lts: None, signed_out: list[bool], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert not signin.applies(ValueError("x"))
    monkeypatch.setenv("KIROCREW_SANDBOX_ACTIVE", "1")
    assert not signin.applies(_SIGNED_OUT)
    assert not signin.applies(None)


def test_the_desktop_app_gets_the_sign_in_screen(
    lts: None, signed_out: list[bool], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(signin.DESKTOP_GATEWAY_ENV, "1")
    assert signin.applies(_SIGNED_OUT)


_LAPSED_TEXT = "Kiro Crew's own sign-in has expired and cannot be renewed"
_LAPSED = PlatformCompositionError(f"policy could not be loaded: {_LAPSED_TEXT}")


def _stored(monkeypatch: pytest.MonkeyPatch, *, lapsed: bool) -> None:
    """The vault holds a sign-in; *lapsed* when it expired and cannot be renewed."""
    problem = (
        sign_in.SignInError(_LAPSED_TEXT, sign_in.CAUSE_SIGN_IN_UNUSABLE, sign_in.Source.VAULT)
        if lapsed
        else None
    )
    chosen = sign_in.Selection(sign_in.Source.VAULT, "arn:aws:codewhisperer:x", problem)
    monkeypatch.setattr(sign_in, "select", lambda **_kw: chosen)


def _lapsed_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    """The rules fetch recorded a sign-in that cannot be used."""
    monkeypatch.setattr(epf, "_last_failure", ("", ""))
    epf._note_cause(sign_in.CAUSE_SIGN_IN_UNUSABLE, _LAPSED_TEXT)


@pytest.mark.parametrize("lapsed", [True, False])
def test_a_lapsed_sign_in_reads_as_signed_out_a_renewable_one_as_signed_in(
    monkeypatch: pytest.MonkeyPatch, lapsed: bool
) -> None:
    _stored(monkeypatch, lapsed=lapsed)
    assert signin.signed_in() is not lapsed
    assert signin.lapsed() is lapsed


@pytest.mark.asyncio
async def test_the_page_is_told_a_stored_sign_in_has_lapsed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The sign-in API still reads a lapsed entry as signed in, so the page must
    # learn it from the status to open the form over it.
    _fast(monkeypatch)
    _stored(monkeypatch, lapsed=True)
    monkeypatch.setattr(signin, "signed_in", lambda: False)
    apps: list[web.Application] = []
    real_build = signin.build_app

    async def build(port: int, owner_id: str) -> web.Application:
        apps.append(await real_build(port, owner_id))
        return apps[-1]

    monkeypatch.setattr(signin, "build_app", build)
    task = asyncio.ensure_future(signin.serve_until_signed_in(0, "", no_open=True))
    try:
        await async_wait_until(lambda: (apps and signin._LAPSED_KEY in apps[0]) or task.done())
        if not apps:
            await task
        port = apps[0]["port"]
        body: dict[str, Any] = {}
        async with aiohttp.ClientSession(base_url=f"http://127.0.0.1:{port}") as http:
            # The port is bound before the app is built, so this read waits in
            # the backlog until the site starts.
            resp = await http.get("/api/kiro-prerequisite", cookies=_owner_cookie(port))
            body = await resp.json()
        assert body["lts_sign_in_lapsed"] is True
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


def test_an_expired_sign_in_gets_the_sign_in_screen(
    lts: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _lapsed_failure(monkeypatch)
    _stored(monkeypatch, lapsed=True)
    assert signin.applies(_LAPSED)
    # Rules that loaded anyway (the cache) with that sign-in: the screen too.
    assert signin.applies(None)


def test_a_renewable_sign_in_gets_no_sign_in_screen(
    lts: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The refresh failed for a reason a sign-in cannot fix (the network, say):
    # the stored sign-in still renews, so the start exits as before.
    _lapsed_failure(monkeypatch)
    _stored(monkeypatch, lapsed=False)
    assert not signin.applies(_LAPSED)
    assert not signin.applies(None)


def test_oss_never_serves_the_sign_in_screen_for_a_lapsed_sign_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("kiro_crew.edition.EDITION", "oss")
    _lapsed_failure(monkeypatch)
    _stored(monkeypatch, lapsed=True)
    monkeypatch.setenv(signin.DESKTOP_GATEWAY_ENV, "1")
    assert not signin.applies(_LAPSED)
    assert not signin.applies(None)


def test_an_unreadable_vault_counts_as_signed_in(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken() -> Any:
        raise OSError("unreadable")

    monkeypatch.setattr("kiro_crew.auth.bridge.default_token_store", broken)
    assert signin.signed_in()


def test_only_an_empty_vault_reads_as_signed_out(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.auth.store import TokenStore

    store = TokenStore(tmp_path)
    monkeypatch.setattr("kiro_crew.auth.bridge.default_token_store", lambda: store)
    assert not signin.signed_in()
    # A vault file that cannot be read is not proof that nobody is signed in.
    store._vault._store_path.parent.mkdir(parents=True, exist_ok=True)
    store._vault._store_path.write_bytes(b"not an encrypted vault")
    assert signin.signed_in()


# -- what the sign-in app exposes -----------------------------------------------


def test_the_app_registers_only_allow_listed_routes() -> None:
    # Only the route table is read; nothing binds, so any port number will do.
    app = asyncio.run(signin.build_app(5476, ""))
    for route in app.router.routes():
        path = _sample_path(route.resource.canonical)
        assert signin.allowed(route.method, path), (route.method, route.resource.canonical)


def test_static_prefix_allowlist_rejects_trailing_newline() -> None:
    assert signin.allowed("GET", "/assets/index.js")
    assert not signin.allowed("GET", "/assets/index.js\n")


@pytest.mark.asyncio
@pytest.mark.parametrize("with_owner_token", [False, True])
async def test_every_dashboard_route_but_the_allow_list_is_refused(with_owner_token: bool) -> None:
    table = _dashboard_route_table()
    assert len(table) > 300  # the walk saw the real tables, not an empty app
    client, port = await _client()
    cookies = _owner_cookie(port) if with_owner_token else {}
    origin = {"Origin": f"http://127.0.0.1:{port}"}
    try:
        for method, canonical in table:
            path = _sample_path(canonical)
            if signin.allowed(method, path):
                continue
            resp = await client.request(method, path, cookies=cookies, headers=origin)
            assert resp.status in (403, 404), (method, canonical, resp.status)
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_a_websocket_upgrade_on_an_allowed_path_is_refused() -> None:
    client, _port = await _client()
    try:
        resp = await client.get(
            "/api/health", headers={"Upgrade": "websocket", "Connection": "Upgrade"}
        )
        assert resp.status == 404
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_the_sign_in_api_needs_the_owner_token() -> None:
    client, port = await _client()
    try:
        assert (await client.get("/api/health")).status == 200
        assert (await client.get("/api/kas-login")).status in (401, 403)
        assert (await client.get("/api/kiro-prerequisite")).status in (401, 403)
        # The sign-in screen's own status read passes the owner gate.
        resp = await client.get("/api/kas-login", cookies=_owner_cookie(port))
        assert resp.status == 200
        assert "authenticated" in await resp.json()
        resp = await client.get("/api/kiro-prerequisite", cookies=_owner_cookie(port))
        assert resp.status == 200
        body = await resp.json()
        assert body["lts_sign_in_only"] is True
        assert body["lts_login_required"] is True
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_only_an_organisation_sign_in_can_start(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew.dashboard.handlers import kas_login

    started: list[str] = []

    async def begin(request: web.Request) -> web.Response:
        started.append((await request.json())["provider"])
        return web.json_response({"ok": True})

    monkeypatch.setattr(kas_login, "api_kas_login_begin_device", begin)
    client, port = await _client()
    owner = {"cookies": _owner_cookie(port), "headers": {"Origin": f"http://127.0.0.1:{port}"}}
    try:
        for provider in ("builder_id", "google", "github", ""):
            resp = await client.post("/api/kas-login/device", json={"provider": provider}, **owner)
            assert resp.status == 400, provider
            assert (await resp.json())["code"] == "organisation_sign_in_required"
        resp = await client.post(
            "/api/kas-login/device",
            json={"provider": "idc", "start_url": "https://x.awsapps.com/start"},
            **owner,
        )
        assert resp.status == 200
        assert started == ["idc"]
        resp = await client.post("/api/kas-login/loopback", json={"provider": "google"}, **owner)
        assert resp.status == 404
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_a_cross_site_sign_in_post_is_refused() -> None:
    client, port = await _client()
    try:
        resp = await client.post(
            "/api/kas-login/device",
            json={"provider": "idc"},
            cookies=_owner_cookie(port),
            headers={"Origin": "https://evil.example"},
        )
        assert resp.status == 403
    finally:
        await client.close()


# -- serving, then exiting -------------------------------------------------------


def _fast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(signin, "_WATCH_INTERVAL_SECS", 0.0)
    monkeypatch.setattr(signin, "_DRAIN_SECS", 0.0)
    monkeypatch.setattr("kiro_crew.frontend.ensure_dev_dist_symlink", lambda: None)
    # The sign-in that lands is one the next start can use.
    monkeypatch.setattr(sign_in, "resolve", lambda **_kw: None)


@pytest.mark.asyncio
async def test_an_unusable_sign_in_is_never_published_as_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fast(monkeypatch)
    monkeypatch.setattr(signin, "signed_in", lambda: True)

    def not_eligible(**_kw: Any) -> None:
        raise sign_in.SignInError("no organisation profile", sign_in.CAUSE_NOT_ELIGIBLE)

    monkeypatch.setattr(sign_in, "resolve", not_eligible)
    apps: list[web.Application] = []
    real_build = signin.build_app

    async def build(port: int, owner_id: str) -> web.Application:
        apps.append(await real_build(port, owner_id))
        return apps[-1]

    monkeypatch.setattr(signin, "build_app", build)
    task = asyncio.ensure_future(signin.serve_until_signed_in(0, "", no_open=True))
    with pytest.raises(sign_in.SignInError):
        await await_until(task, what="the app to refuse the unusable sign-in")
    # The page was never told "signed in", and the port is free again.
    assert not apps[0][signin._SIGNED_IN_KEY].is_set()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", apps[0]["port"]))


@pytest.mark.asyncio
async def test_serves_on_loopback_only_until_a_sign_in_lands_then_frees_the_port(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _fast(monkeypatch)
    monkeypatch.setattr(signin, "_SEEN_WAIT_SECS", 0.0)
    bound: list[Any] = []
    real_start = web.SockSite.start

    async def start(self: web.SockSite) -> None:
        bound.append(self._sock.getsockname())
        await real_start(self)

    monkeypatch.setattr(web.SockSite, "start", start)
    # The watch reads the sign-in only once the app is listening: signed out on
    # the first read, signed in on the second.
    reads: list[int] = []

    def read() -> bool:
        reads.append(1)
        return len(reads) > 1

    monkeypatch.setattr(signin, "signed_in", read)
    task = asyncio.ensure_future(signin.serve_until_signed_in(0, "", no_open=True))
    port = await await_until(task, what="the sign-in app to see the sign-in")
    assert reads == [1, 1]
    assert bound == [("127.0.0.1", port)]
    # The printed link names the bound address, never a name that may resolve to ::1.
    out = capsys.readouterr().out
    prefix = f"http://127.0.0.1:{port}?token="
    assert prefix in out
    with socket.socket() as sock:  # the sign-in app closed its socket
        sock.bind(("127.0.0.1", port))
    # The link is bound to this process: it works while the process (its boot id)
    # lives, and fails under any other. Other sessions are untouched.
    from urllib.parse import unquote

    from kiro_crew.dashboard import boot_id
    from kiro_crew.dashboard.token_auth_tokens import validate_token

    link = unquote(out.split(prefix, 1)[1].split()[0])
    other = _owner_cookie(5476)["mc_token_5476"]
    assert validate_token(link, use_session_exp=True)[0]
    monkeypatch.setattr(boot_id, "_boot_id", "a-later-process")
    assert not validate_token(link, use_session_exp=True)[0]
    assert validate_token(other, use_session_exp=True)[0]


@pytest.mark.asyncio
async def test_a_fresh_link_is_printed_before_the_last_one_expires(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _fast(monkeypatch)
    monkeypatch.setattr(signin, "_SEEN_WAIT_SECS", 0.0)
    # A margin as wide as the link window: every watch tick is past renewal.
    monkeypatch.setattr(signin, "_LINK_MARGIN_SECS", float(tokens.LINK_WINDOW_SECS))
    reads: list[int] = []

    def read() -> bool:
        reads.append(1)
        return len(reads) > 2

    monkeypatch.setattr(signin, "signed_in", read)
    opened: list[str] = []
    monkeypatch.setattr(signin, "browser_open_with_user_lookup", lambda _o, url: opened.append(url))
    task = asyncio.ensure_future(signin.serve_until_signed_in(0, "", no_open=True))
    port = await await_until(task, what="the sign-in app to see the sign-in")
    out = capsys.readouterr().out
    links = re.findall(rf"http://127\.0\.0\.1:{port}\?token=\S+", out)
    # The first link, then one per signed-out tick; each is new and none is opened.
    assert len(links) == 3 and len(set(links)) == 3
    assert out.count("New link:") == 2
    assert opened == []


@pytest.mark.asyncio
async def test_the_page_is_told_to_start_again_before_the_app_stops(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fast(monkeypatch)
    # Long enough that only the page's read can end the wait within this test.
    monkeypatch.setattr(signin, "_SEEN_WAIT_SECS", 600.0)
    monkeypatch.setattr(signin, "signed_in", lambda: True)
    apps: list[web.Application] = []
    real_build = signin.build_app

    async def build(port: int, owner_id: str) -> web.Application:
        apps.append(await real_build(port, owner_id))
        return apps[-1]

    monkeypatch.setattr(signin, "build_app", build)
    task = asyncio.ensure_future(signin.serve_until_signed_in(0, "", no_open=True))
    # The events exist once the app is built; the sign-in is seen on the first read.
    # A task that fails before the build ends the wait too, and re-raises here.
    await async_wait_until(lambda: apps or task.done())
    if not apps:
        await task
    await await_until(apps[0][signin._SIGNED_IN_KEY], what="the sign-in to be seen")
    port = apps[0]["port"]
    async with aiohttp.ClientSession(base_url=f"http://127.0.0.1:{port}") as http:
        resp = await http.get("/api/kiro-prerequisite", cookies=_owner_cookie(port))
        body = await resp.json()
        assert body["lts_signed_in_restart"] is True
        assert body["lts_start_command"] == signin.start_command()
        assert body["lts_start_command"].endswith("gateway")
    # That read ends the wait: the app stops and returns at once.
    assert await await_until(task, what="the app to stop after the page read") == port


def _no_serve(monkeypatch: pytest.MonkeyPatch, port: int = 4242) -> list[int]:
    """A stand-in sign-in app that 'signs in' at once."""
    served: list[int] = []

    async def serve(*_args: Any, **_kwargs: Any) -> int:
        served.append(port)
        return port

    serve.served = served  # type: ignore[attr-defined]
    monkeypatch.setattr(signin, "serve_until_signed_in", serve)
    return served


def _usable_sign_in(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sign_in, "resolve", lambda **_kw: None)


def test_after_sign_in_it_exits_0_naming_the_start_command(
    lts: None,
    signed_out: list[bool],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _no_serve(monkeypatch)
    _usable_sign_in(monkeypatch)
    with pytest.raises(SystemExit) as exc:
        signin.sign_in_then_exit(_SIGNED_OUT, port=0, owner_id="", no_open=True)
    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert "Signed in. Start Kiro Crew again:" in out
    assert "gateway" in out.splitlines()[-1]


def test_an_unusable_sign_in_exits_with_its_cause_not_success(
    lts: None,
    signed_out: list[bool],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    async def lapsed(*_args: Any, **_kwargs: Any) -> int:
        raise sign_in.SignInError("the sign-in has expired", sign_in.CAUSE_SIGN_IN_UNUSABLE)

    monkeypatch.setattr(signin, "serve_until_signed_in", lapsed)
    with pytest.raises(SystemExit) as exc:
        signin.sign_in_then_exit(_SIGNED_OUT, port=0, owner_id="", no_open=True)
    assert exc.value.code == lts_boot.EXIT_CODE
    captured = capsys.readouterr()
    assert "the sign-in has expired" in captured.err
    assert "Signed in." not in captured.out


def test_a_busy_port_exits(
    lts: None,
    signed_out: list[bool],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr("kiro_crew.frontend.ensure_dev_dist_symlink", lambda: None)
    with socket.socket() as held:
        held.bind(("127.0.0.1", 0))
        held.listen()
        with pytest.raises(SystemExit) as exc:
            signin.sign_in_then_exit(
                _SIGNED_OUT, port=held.getsockname()[1], owner_id="", no_open=True
            )
    assert exc.value.code == lts_boot.EXIT_CODE
    assert "sign-in screen could not open" in capsys.readouterr().err


def _cli_gateway(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
    *argv: str,
    boot_error: BaseException = _SIGNED_OUT,
) -> tuple[Any, list[int], MagicMock]:
    """Run ``kirocrew gateway <argv>`` with a first boot that fails with *boot_error*."""
    from kiro_crew import cli, cli_server

    boots: list[int] = []

    def boot(_cfg: Any) -> None:
        boots.append(1)
        raise boot_error

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr(cli, "boot_platform", boot)
    monkeypatch.setattr("kiro_crew.platform.boot_platform", boot)
    _no_serve(monkeypatch)
    monkeypatch.setattr(cli, "maybe_reexec", lambda _argv: None)
    monkeypatch.setattr(
        cli.platform_compat, "limit_malloc_arenas", cli.platform_compat.MallocArenaCap
    )
    monkeypatch.setattr(cli, "_setup_cli_logging", lambda *_args: None)
    _usable_sign_in(monkeypatch)
    gateway = MagicMock(side_effect=AssertionError("no gateway starts in the sign-in process"))
    monkeypatch.setattr(cli_server, "_gateway", gateway)
    monkeypatch.setattr(cli.sys, "argv", ["kirocrew", "gateway", *argv])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    return exc.value, boots, gateway


def test_cli_signed_out_signs_in_then_exits_0_without_starting_a_gateway(
    lts: None, signed_out: list[bool], monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    exit_, boots, gateway = _cli_gateway(monkeypatch, tmp_path, "--no-open")
    assert exit_.code == 0
    # One boot (the signed-out one); the rules are not loaded again here.
    assert boots == [1]
    gateway.assert_not_called()


def test_cli_the_sign_in_screen_takes_the_gateway_lock(
    lts: None,
    signed_out: list[bool],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from kiro_crew.config import config_dir
    from kiro_crew.gateway_lock import GatewayLock

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    held = GatewayLock(config_dir()).acquire()
    try:
        exit_, boots, gateway = _cli_gateway(monkeypatch, tmp_path, "--no-open")
    finally:
        held.release()
    # Another holder of this data home's lock: no sign-in screen is served.
    assert exit_.code != 0
    assert signin.serve_until_signed_in.served == []  # type: ignore[attr-defined]
    gateway.assert_not_called()


def test_cli_a_refused_sign_in_lock_names_who_owns_the_files(
    lts: None,
    signed_out: list[bool],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from kiro_crew import cli, data_home_owner
    from kiro_crew.gateway_lock import LockFileError

    found = data_home_owner.DataHomeAccess(
        home=str(tmp_path), foreign=(str(tmp_path / "config.json"),), owner="root"
    )
    monkeypatch.setattr(data_home_owner, "check_data_home", lambda home: found)
    lock_cls = MagicMock()
    lock_cls.return_value.acquire.side_effect = LockFileError(
        tmp_path, f"could not open {tmp_path / 'gateway.lock'}: Permission denied"
    )
    monkeypatch.setattr(cli, "GatewayLock", lock_cls)
    exit_, _boots, gateway = _cli_gateway(monkeypatch, tmp_path, "--no-open")
    assert exit_.code == 1
    assert signin.serve_until_signed_in.served == []  # type: ignore[attr-defined]
    gateway.assert_not_called()
    err = capsys.readouterr().err
    assert found.explain() in err
    assert err.index("could not open") < err.index(found.explain())


def test_cli_a_second_start_on_a_served_sign_in_screen_points_at_its_link(
    lts: None,
    signed_out: list[bool],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`kirocrew token` and `kirocrew stop` are refused until this home is signed in."""
    from kiro_crew import gateway_lock, platform_compat
    from kiro_crew.config import config_dir
    from kiro_crew.gateway_lock import LIVE_HOLDER_EXIT_CODE, GatewayLock
    from kiro_crew.platform_compat import PortListener

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    # The holder the diagnosis judges serving: alive, on the port, answering HTTP.
    pid = os.getpid()
    monkeypatch.setattr(platform_compat, "flock_owner_pid", lambda _p: pid)
    monkeypatch.setattr(platform_compat, "pid_exists", lambda _p: True)
    monkeypatch.setattr(platform_compat, "pids_holding_file", lambda _p: [pid])
    monkeypatch.setattr(platform_compat, "process_thread_count", lambda _p: 118)
    monkeypatch.setattr(
        platform_compat,
        "find_port_listeners",
        lambda _p: [PortListener(pid, "127.0.0.1", "4")],
    )
    monkeypatch.setattr(gateway_lock, "_port_answers_http", lambda *_a, **_k: True)
    held = GatewayLock(config_dir()).acquire()
    try:
        exit_, _boots, gateway = _cli_gateway(monkeypatch, tmp_path, "--no-open", "--port", "5477")
    finally:
        held.release()
    assert exit_.code == LIVE_HOLDER_EXIT_CODE
    assert signin.serve_until_signed_in.served == []  # type: ignore[attr-defined]
    gateway.assert_not_called()
    err = capsys.readouterr().err
    assert (
        f"Kiro Crew is already running for this home at http://127.0.0.1:5477 (pid {pid})." in err
    )
    assert "Open it with the latest sign-in link it printed (its terminal or log)." in err
    assert "kirocrew token" not in err and "kirocrew stop" not in err
    assert "KIROCREW_HOME" in err


@pytest.mark.parametrize("flag", ["--test-mode", "--json-ready", "--headless"])
def test_cli_test_and_scripted_starts_still_exit(
    lts: None,
    signed_out: list[bool],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
    flag: str,
) -> None:
    exit_, boots, gateway = _cli_gateway(monkeypatch, tmp_path, flag)
    assert exit_.code == lts_boot.EXIT_CODE
    assert boots == [1]
    gateway.assert_not_called()
    assert signin.serve_until_signed_in.served == []  # type: ignore[attr-defined]


@pytest.mark.parametrize("port", ["abc", "99999"])
def test_cli_a_bad_port_exits_with_the_usual_message(
    lts: None,
    signed_out: list[bool],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
    capsys: pytest.CaptureFixture[str],
    port: str,
) -> None:
    exit_, boots, gateway = _cli_gateway(monkeypatch, tmp_path, "--port", port)
    assert exit_.code == 2
    assert "--port" in capsys.readouterr().err
    assert boots == [1]
    gateway.assert_not_called()


@pytest.mark.parametrize(
    ("env", "ssm", "opens"),
    [
        ({"DISPLAY": ":0"}, False, True),
        ({}, False, True),
        ({"SSH_CONNECTION": "10.0.0.1 1 10.0.0.2 22"}, False, False),
        # A Session Manager shell sets no SSH variable and has no display.
        ({}, True, False),
        ({"DISPLAY": ":0"}, True, True),
    ],
    ids=["display", "local", "ssh", "session-manager", "session-manager-with-display"],
)
def test_the_browser_opens_only_where_the_gateway_would(
    monkeypatch: pytest.MonkeyPatch, env: dict[str, str], ssm: bool, opens: bool
) -> None:
    for name in ("SSH_CONNECTION", "SSH_CLIENT", "DISPLAY", "WAYLAND_DISPLAY"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    # The non-macOS branch on every host.
    monkeypatch.setattr(signin, "IS_MACOS", False)
    monkeypatch.setattr("kiro_crew.dashboard.urls.is_ssm_session", lambda: ssm)
    opened: list[str] = []
    monkeypatch.setattr(
        signin, "browser_open_with_user_lookup", lambda _open, url: opened.append(url)
    )
    signin._open_browser("http://127.0.0.1:1/")
    assert opened == (["http://127.0.0.1:1/"] if opens else [])


@pytest.mark.asyncio
async def test_the_browser_opens_through_the_remote_check_once_the_app_listens(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _fast(monkeypatch)
    monkeypatch.setattr(signin, "_SEEN_WAIT_SECS", 0.0)
    events: list[str] = []
    real_start = web.SockSite.start

    async def start(self: web.SockSite) -> None:
        await real_start(self)
        events.append("listening")

    monkeypatch.setattr(web.SockSite, "start", start)
    monkeypatch.setattr(signin, "signed_in", lambda: True)
    opened = threading.Event()

    def open_browser(url: str) -> None:
        events.append(url)
        opened.set()

    monkeypatch.setattr(signin, "_open_browser", open_browser)
    task = asyncio.ensure_future(signin.serve_until_signed_in(0, "", no_open=False))
    port = await await_until(task, what="the sign-in app to see the sign-in")
    await async_wait_until(opened.is_set)
    link = re.findall(rf"http://127\.0\.0\.1:{port}\?token=\S+", capsys.readouterr().out)
    assert events == ["listening", link[0]]


def test_ctrl_c_at_the_sign_in_screen_exits_cleanly(
    lts: None,
    signed_out: list[bool],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    async def interrupted(*_args: Any, **_kwargs: Any) -> int:
        raise KeyboardInterrupt

    monkeypatch.setattr(signin, "serve_until_signed_in", interrupted)
    with pytest.raises(SystemExit) as exc:
        signin.sign_in_then_exit(_SIGNED_OUT, port=0, owner_id="", no_open=True)
    assert exc.value.code == 130
    assert exc.value.__cause__ is None
    assert "Stopped before sign-in" in capsys.readouterr().err


def test_cli_the_restart_command_repeats_the_launch_options(
    lts: None,
    signed_out: list[bool],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    seen: dict[str, Any] = {}

    def sign_in_then_exit(_exc: BaseException, **kwargs: Any) -> None:
        seen.update(kwargs)
        raise SystemExit(0)

    monkeypatch.setattr(signin, "sign_in_then_exit", sign_in_then_exit)
    _cli_gateway(monkeypatch, tmp_path, "--port", "4242", "--no-crons", "--no-open")
    assert seen["start_args"] == ("--no-crons", "--no-open", "--port", "4242")
    assert signin.start_command(seen["start_args"]).endswith(
        "gateway --no-crons --no-open --port 4242"
    )


def test_the_restart_command_leaves_out_one_shot_options() -> None:
    import argparse

    from kiro_crew import cli

    args = argparse.Namespace(
        no_tunnel=True, seed="demo", seed_replace=True, approval="reads", port=None
    )
    assert cli._restart_args(args) == ("--no-tunnel", "--approval", "reads")


def test_the_restart_command_names_the_data_home_it_signed_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sign_in, "_launcher", lambda: "kirocrew")
    monkeypatch.delenv("KIROCREW_HOME", raising=False)
    assert signin.start_command(platform="linux") == "kirocrew gateway"
    monkeypatch.setenv("KIROCREW_HOME", "/tmp/crew home")
    assert (
        signin.start_command(("--no-crons",), platform="linux")
        == "KIROCREW_HOME='/tmp/crew home' kirocrew gateway --no-crons"
    )
    assert (
        signin.start_command(platform="win32")
        == "$env:KIROCREW_HOME = '/tmp/crew home'; & kirocrew gateway"
    )


# -- rules that loaded, and the desktop app -------------------------------------


def test_cli_rules_loaded_with_a_lapsed_sign_in_signs_in_then_exits_0(
    lts: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    # The rules loaded (the cache); the gateway's own sign-in check refuses.
    import argparse

    from kiro_crew import cli

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr(signin, "signed_in", lambda: False)
    served = _no_serve(monkeypatch)
    _usable_sign_in(monkeypatch)
    args = argparse.Namespace(command="gateway", no_open=True, port=None)
    # Nothing refused: nothing happens.
    cli._sign_in_after_refusal(args, None)
    assert served == []
    with pytest.raises(SystemExit) as exc:
        cli._sign_in_after_refusal(args, lts_boot.SignInRefused(lts_boot.EXIT_CODE))
    assert exc.value.code == 0
    assert served == [4242]


def test_cli_a_sign_in_refusal_a_sign_in_cannot_fix_still_exits(
    lts: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    import argparse

    from kiro_crew import cli

    monkeypatch.setattr(signin, "signed_in", lambda: True)
    served = _no_serve(monkeypatch)
    with pytest.raises(lts_boot.SignInRefused) as exc:
        cli._sign_in_after_refusal(
            argparse.Namespace(command="gateway"), lts_boot.SignInRefused(lts_boot.EXIT_CODE)
        )
    assert exc.value.code == lts_boot.EXIT_CODE
    assert served == []


@pytest.mark.asyncio
async def test_the_gateway_sign_in_check_refuses_as_a_sign_in_refusal(
    lts: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    def lapsed_resolve(**_kw: Any) -> None:
        raise sign_in.SignInError(_LAPSED_TEXT, sign_in.CAUSE_SIGN_IN_UNUSABLE)

    monkeypatch.setattr(sign_in, "resolve", lapsed_resolve)
    with pytest.raises(lts_boot.SignInRefused) as exc:
        await lts_boot.require_kiro_login()
    assert exc.value.code == lts_boot.EXIT_CODE


@pytest.mark.parametrize("edition_name, signed", [("lts", True), ("oss", False)])
def test_cli_rules_loaded_serves_no_sign_in_screen_when_signed_in_or_oss(
    monkeypatch: pytest.MonkeyPatch, edition_name: str, signed: bool
) -> None:
    import argparse

    from kiro_crew import cli

    monkeypatch.setattr("kiro_crew.edition.EDITION", edition_name)
    monkeypatch.delenv("KIROCREW_SANDBOX_ACTIVE", raising=False)
    monkeypatch.setattr(signin, "signed_in", lambda: signed)
    served = _no_serve(monkeypatch)
    # Returns, so the gateway starts as before.
    assert cli._serve_sign_in_first(argparse.Namespace(command="gateway"), None) is None
    assert served == []


def test_desktop_after_sign_in_exits_for_the_app_to_restart(
    lts: None,
    signed_out: list[bool],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv(signin.DESKTOP_GATEWAY_ENV, "1")
    _no_serve(monkeypatch)
    _usable_sign_in(monkeypatch)
    with pytest.raises(SystemExit) as exc:
        signin.sign_in_then_exit(_SIGNED_OUT, port=0, owner_id="", no_open=True)
    assert exc.value.code == signin.SIGNED_IN_RESTART_EXIT_CODE
    assert "Start Kiro Crew again:" not in capsys.readouterr().out


def test_the_desktop_exit_code_matches_the_desktop_app() -> None:
    from pathlib import Path

    js = Path(__file__).resolve().parents[1] / "website/electron/gateway-supervisor.js"
    expected = f"const SIGNED_IN_RESTART_EXIT_CODE = {signin.SIGNED_IN_RESTART_EXIT_CODE};"
    assert expected in js.read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_windows_withdraws_a_lost_listeners_credential_and_restores_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    from kiro_crew.dashboard import server as facade
    from kiro_crew.instances import run_marker

    # The guards are the dashboard's own (``listener_claims``), tested there; this
    # checks the sign-in app arms them over the sidecars it published.
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", True)
    guards: list[Any] = []

    class FakeGuard:
        def __init__(self, _runner: Any, site: Any, _event: Any, **hooks: Any) -> None:
            self.hooks, self.stopped = hooks, False
            guards.append(self)

        def arm(self) -> None:
            pass

        def stop(self) -> None:
            self.stopped = True

        def listener_open(self) -> bool:
            return True

    monkeypatch.setattr(facade, "ListenerGuard", FakeGuard)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen()
    port = int(sock.getsockname()[1])
    runner = web.AppRunner(web.Application())
    await runner.setup()
    try:
        primary = web.SockSite(runner, sock)
        await primary.start()
        state = await signin._publish_desktop_listeners(runner, primary, port, "s3")
        assert state._listener_guard is guards[0]
        assert len(guards) == len(state._listener_sidecars)
        sidecar = run_marker.listener_secret_path(port, "127.0.0.1")
        assert sidecar.read_text() == "s3"
        # Lost: nobody holds the address, so no credential names it.
        assert guards[0].hooks["on_listener_lost"]() is True
        assert not sidecar.exists()
        # Rebound: published again.
        guards[0].hooks["on_listener_restored"]()
        assert sidecar.read_text() == "s3"
    finally:
        await runner.cleanup()
        sock.close()


@pytest.mark.asyncio
async def test_windows_arms_the_second_guard_before_publishing_and_skips_a_closed_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    from kiro_crew.dashboard import server as facade
    from kiro_crew.instances import run_marker

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", True)
    events: list[str] = []

    class Guard:
        def __init__(self, _runner: Any, site: Any, _event: Any, **_hooks: Any) -> None:
            self.primary = site is primary_site[0]
            events.append("arm primary" if self.primary else "arm secondary")

        def arm(self) -> None:
            pass

        def stop(self) -> None:
            events.append("stop primary" if self.primary else "stop secondary")

        def listener_open(self) -> bool:
            # The second listener is already closed when it is checked.
            return self.primary

    real_republish = facade._republish_listener_sidecar

    def republish(state: Any, which: str) -> None:
        events.append(f"publish {which}")
        real_republish(state, which)

    monkeypatch.setattr(facade, "ListenerGuard", Guard)
    monkeypatch.setattr(facade, "_republish_listener_sidecar", republish)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen()
    port = int(sock.getsockname()[1])
    runner = web.AppRunner(web.Application())
    await runner.setup()
    primary_site: list[Any] = []
    try:
        primary_site.append(web.SockSite(runner, sock))
        await primary_site[0].start()
        state = await signin._publish_desktop_listeners(runner, primary_site[0], port, "s3")
        if "arm secondary" not in events:
            pytest.skip("no ::1 listener on this host")
        # Both guards are armed before anything is published; the closed second
        # listener is dropped and gets no sidecar.
        assert events[:2] == ["arm primary", "arm secondary"]
        assert "publish secondary" not in events
        assert events.index("stop secondary") < events.index("publish primary")
        assert state._secondary_listener_guard is None
        assert not run_marker.listener_secret_path(port, "::1").exists()
        assert run_marker.listener_secret_path(port, "127.0.0.1").read_text() == "s3"
    finally:
        await runner.cleanup()
        sock.close()


@pytest.mark.asyncio
async def test_windows_publishes_nothing_for_a_listener_closed_before_its_guard(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    from kiro_crew.dashboard import server as facade
    from kiro_crew.instances import run_marker

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", True)

    class ClosedGuard:
        def __init__(self, *_args: Any, **_hooks: Any) -> None:
            self.stopped = False

        def arm(self) -> None:
            pass

        def stop(self) -> None:
            self.stopped = True

        def listener_open(self) -> bool:
            return False

    monkeypatch.setattr(facade, "ListenerGuard", ClosedGuard)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen()
    port = int(sock.getsockname()[1])
    runner = web.AppRunner(web.Application())
    await runner.setup()
    try:
        primary = web.SockSite(runner, sock)
        await primary.start()
        with pytest.raises(OSError):
            await signin._publish_desktop_listeners(runner, primary, port, "s3")
        assert not run_marker.listener_secret_path(port, "127.0.0.1").exists()
    finally:
        await runner.cleanup()
        sock.close()


@pytest.mark.asyncio
async def test_a_guards_listener_lost_exit_stops_the_sign_in_screen(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    from kiro_crew.dashboard import server as facade
    from kiro_crew.instances import run_marker

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setenv(signin.DESKTOP_GATEWAY_ENV, "1")
    _fast(monkeypatch)
    # Signed out for a few reads, then signed in, so the wait ends either way.
    reads: list[int] = []

    def read() -> bool:
        reads.append(1)
        return len(reads) > 3

    monkeypatch.setattr(signin, "signed_in", read)
    monkeypatch.setattr(signin, "_open_browser", lambda _url: None)
    ports: list[int] = []
    real_publish = signin._publish_desktop_listeners

    async def publish(runner: Any, primary: Any, port: int, secret: str) -> Any:
        state = await real_publish(runner, primary, port, secret)
        assert "127.0.0.1" in run_marker.published_listeners(port)
        ports.append(port)
        return state

    monkeypatch.setattr(signin, "_publish_desktop_listeners", publish)
    # A guard asked for the exit (a sidecar it could not withdraw, say).
    monkeypatch.setattr(facade, "shutdown_event", SimpleNamespace(is_set=lambda: True))
    with pytest.raises(SystemExit) as exc:
        await signin.serve_until_signed_in(0, "", no_open=True)
    assert exc.value.code == facade.LISTENER_LOST_EXIT_CODE
    # Its sidecars are withdrawn on the way out.
    assert run_marker.published_listeners(ports[0]) == frozenset()


@pytest.mark.asyncio
async def test_a_desktop_window_that_cannot_mint_gets_the_printed_link(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    # No ``::1`` here: ``localhost`` is not covered, so the window cannot mint.
    from kiro_crew.dashboard import server as facade

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setenv(signin.DESKTOP_GATEWAY_ENV, "1")
    _fast(monkeypatch)
    monkeypatch.setattr(signin, "_SEEN_WAIT_SECS", 0.0)
    real_bind = facade._bind_once

    def bind(host: str, port: int) -> socket.socket:
        if host == "::1":
            raise OSError("no IPv6 loopback here")
        return real_bind(host, port)

    monkeypatch.setattr(facade, "_bind_once", bind)
    opened: list[str] = []
    monkeypatch.setattr(signin, "_open_browser", opened.append)
    reads: list[int] = []

    def read() -> bool:
        reads.append(1)
        return len(reads) > 1

    monkeypatch.setattr(signin, "signed_in", read)
    port = await await_until(
        asyncio.ensure_future(signin.serve_until_signed_in(0, "", no_open=True)),
        what="the sign-in app to see the sign-in",
    )
    out = capsys.readouterr().out
    # The link is printed and opened in the browser, though the desktop passes --no-open.
    assert f"http://127.0.0.1:{port}?token=" in out
    # The opener runs on its own thread: wait for it, bounded.
    await async_wait_until(lambda: opened)
    assert len(opened) == 1 and opened[0].startswith(f"http://127.0.0.1:{port}?token=")


@pytest.mark.asyncio
async def test_off_the_desktop_app_the_local_mint_is_not_available() -> None:
    client, _port = await _client()
    try:
        resp = await client.get("/api/token/local", headers={"X-Local-Secret": "x"})
        assert resp.status == 503
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_desktop_window_mints_its_session_and_is_told_the_app_restarts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    from kiro_crew.dashboard import boot_id
    from kiro_crew.dashboard.token_auth_tokens import validate_token
    from kiro_crew.instances import run_marker

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setenv(signin.DESKTOP_GATEWAY_ENV, "1")
    _fast(monkeypatch)
    # Long enough that only the page's read ends the wait.
    monkeypatch.setattr(signin, "_SEEN_WAIT_SECS", FALLBACK_TIMEOUT_SECS)
    # The caller is this test process, a host process the gateway may verify.
    monkeypatch.setattr(
        "kiro_crew.member_memory_auth.local_owner_bootstrap_provenance",
        lambda _request: SimpleNamespace(app=None, basis="test"),
    )
    opened: list[str] = []
    monkeypatch.setattr(signin, "browser_open_with_user_lookup", lambda _o, url: opened.append(url))
    answers = [False]
    monkeypatch.setattr(signin, "signed_in", lambda: answers[-1])
    apps: list[web.Application] = []
    real_build = signin.build_app

    async def build(port: int, owner_id: str) -> web.Application:
        apps.append(await real_build(port, owner_id))
        return apps[-1]

    monkeypatch.setattr(signin, "build_app", build)
    task = asyncio.ensure_future(signin.serve_until_signed_in(0, "", no_open=False))
    await async_wait_until(lambda: apps or task.done())
    if not apps:
        await task
    port = apps[0]["port"]
    published = run_marker.listener_secret_path(port, "127.0.0.1")

    def published_secret() -> str:
        try:
            return published.read_text().strip()
        except FileNotFoundError:
            return ""

    # Waits on the content itself, so a file seen half-written is read again, and
    # on the app holding its secret, which it does only after the build returns.
    await async_wait_until(
        lambda: published_secret() != "" and published_secret() == apps[0].get("local_secret")
    )
    secret = published_secret()
    # A host with no ``::1`` cannot cover ``localhost``: the link fallback applies
    # there (its own test below), so the no-link checks need both families.
    both_families = run_marker.listener_secret_path(port, "::1").exists()
    async with aiohttp.ClientSession(base_url=f"http://127.0.0.1:{port}") as http:
        refused = await http.get("/api/token/local", headers={"X-Local-Secret": "wrong"})
        assert refused.status == 403
        resp = await http.get("/api/token/local", headers={"X-Local-Secret": secret})
        assert resp.status == 200
        minted = (await resp.json())["token"]
    # Bound to this process, like the printed link: a later process refuses it.
    assert validate_token(minted)[0]
    real_boot = boot_id._boot_id
    monkeypatch.setattr(boot_id, "_boot_id", "a-later-process")
    assert not validate_token(minted)[0]
    monkeypatch.setattr(boot_id, "_boot_id", real_boot)
    answers.append(True)
    await await_until(apps[0][signin._SIGNED_IN_KEY], what="the sign-in to be seen")
    async with aiohttp.ClientSession(base_url=f"http://127.0.0.1:{port}") as http:
        resp = await http.get("/api/kiro-prerequisite", cookies=_owner_cookie(port))
        body = await resp.json()
    assert body["lts_signed_in_restart"] is True
    assert body["lts_restarting"] is True
    assert "lts_start_command" not in body
    await await_until(task, what="the app to stop after the page read")
    # No browser, no link in the log, and no credential left behind.
    if both_families:
        assert opened == []
        assert "token=" not in capsys.readouterr().out
    assert not published.exists()
    assert not run_marker.listener_secret_path(port, "::1").exists()
