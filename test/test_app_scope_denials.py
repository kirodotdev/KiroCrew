"""Repeated app token scope refusals are counted, not written twice each.

An app that polls a route its owner has not approved yet is refused at the scope check
(``token_auth_app_scope._enforce_app_scope``) on every poll. Each refusal wrote two
security event log rows, ``app_scope_check`` and ``dashboard.token_auth``, so two apps
polling every few seconds wrote about 17,600 rows a day. These tests pin the streak
rules ``dashboard/app_token_denials.py`` now applies to that check too: the first
refusal of an (app, path, reason, ``forwarded``) streak keeps both rows, later ones are
counted, one summary row per window keeps every refusal countable, and the 403 carries
``Retry-After``. The allow or deny answer never changes.
"""

from __future__ import annotations

import asyncio
import json
import socket
import types

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from kiro_crew.apps.manager import (
    APP_MANIFEST_FILENAME,
    app_token_iat_floor,
    enable_app,
    install_app,
    update_app,
)
from kiro_crew.apps.manifest_names import APP_NAME_MAX_LENGTH
from kiro_crew.dashboard import app_token_denials as denials
from kiro_crew.dashboard import token_auth
from kiro_crew.dashboard import token_auth_app_scope as scope_mod
from kiro_crew.dashboard.origin import AUDIT_COUNTED_KEY
from kiro_crew.testing.clock import ManualClock

APP = "scope-app"
DECLARED = "/api/sessions"
HELD = "/api/memory/*"
HELD_PATH = "/api/memory/notes"
UNDECLARED = "/api/crons"
OUT_OF_SCOPE = "app token out of scope"


def _source(tmp_path, sub, version="1.0.0", api=()):
    src = tmp_path / sub / APP
    src.mkdir(parents=True)
    manifest = {
        "name": APP,
        "version": version,
        "displayName": "Scope App",
        "description": "repeated scope refusals",
        "author": "tester",
        "permissions": {"api": list(api), "events": []},
    }
    (src / APP_MANIFEST_FILENAME).write_text(json.dumps(manifest), encoding="utf-8")
    return src


@pytest.fixture
def rows(tmp_path, monkeypatch) -> list[dict]:
    """APP installed and enabled, then updated to ask for HELD, which waits for the owner.

    Returns every SEL row the scope check and the streak summaries write, in order.
    """
    home = tmp_path / "kirocrew-home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    (home / "config.json").write_text(
        json.dumps({"agent": {"apps_allow_third_party": True}}), encoding="utf-8"
    )
    monkeypatch.setattr(token_auth, "_app_perms_cache", {})
    monkeypatch.setattr(token_auth, "_app_grant_facts", {})
    monkeypatch.setattr(token_auth, "_app_perms_denied", set())
    assert install_app(_source(tmp_path, "v1", api=[DECLARED])).ok
    assert enable_app(APP).ok
    assert update_app(_source(tmp_path, "v2", "2.0.0", api=[DECLARED, HELD])).ok
    written: list[dict] = []
    sink = types.SimpleNamespace(log_api_access=lambda **kw: written.append(kw))
    # The scope check's rows (through the facade, which mirrors it to every owner) and
    # the summaries ``app_token_denials`` writes go to one sink.
    monkeypatch.setattr(token_auth, "_sel_fn", lambda: sink)
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: sink)
    # The healthy path: the startup warm built the SEL singleton.
    monkeypatch.setattr("kiro_crew.sel.sel_is_warm", lambda: True)
    denials._reset()
    # The gateway's app installs the exit writes before it serves (``routes.system``).
    monkeypatch.setattr(denials, "_installed", True, raising=False)
    yield written
    denials._reset()


@pytest.fixture
def clock(monkeypatch) -> ManualClock:
    c = ManualClock()
    c.install(monkeypatch, denials, time=True, datetime=True)
    return c


def _scope(path: str, *, proxied: bool = False, method: str = "GET", app: str = APP):
    """The scope check's answer for *app*'s token on *path*, its allowlist read fresh."""
    token_auth._app_perms_cache.clear()
    headers = {"X-Forwarded-For": "203.0.113.9"} if proxied else {}
    return token_auth._enforce_app_scope(make_mocked_request(method, path, headers), app, path)


def _first_rows(path: str, forwarded: bool = False) -> list[dict]:
    """The two rows one refusal of *path* writes on main, unchanged."""
    return [
        {
            "caller": APP,
            "forwarded": forwarded,
            "operation": "app_scope_check",
            "outcome": "denied",
            "source": "token_auth",
            "resources": path,
            "error": OUT_OF_SCOPE,
        },
        {
            "caller": APP,
            "forwarded": forwarded,
            "operation": "dashboard.token_auth",
            "outcome": "denied",
            "resources": path,
            "error": f"{OUT_OF_SCOPE}: {path}",
        },
    ]


def _summaries(written: list[dict]) -> list[dict]:
    return [r for r in written if "metadata" in r]


def _refusals_recorded(written: list[dict]) -> int:
    """The refusals the scope check's rows record: a summary counts its ``repeated``."""
    return sum(
        r.get("metadata", {}).get("repeated", 1)
        for r in written
        if r["operation"] == "app_scope_check"
    )


def test_a_repeated_refusal_writes_its_first_in_full_and_counts_the_rest(rows, clock) -> None:
    for _ in range(5):
        assert _scope(UNDECLARED).status == 403
        clock.advance(1)

    assert rows == _first_rows(UNDECLARED), "a repeat must be counted, not written"

    clock.advance(denials.WINDOW_SECS)
    denials.flush_due()

    [summary] = _summaries(rows)
    assert summary == {
        "caller": APP,
        "operation": "app_scope_check",
        "outcome": "denied",
        "source": "token_auth",
        "resources": UNDECLARED,
        "error": OUT_OF_SCOPE,
        "forwarded": False,
        "metadata": {
            "repeated": 4,
            "method": "GET",
            "first_at": summary["metadata"]["first_at"],
            "last_at": summary["metadata"]["last_at"],
        },
    }
    assert summary["metadata"]["first_at"] < summary["metadata"]["last_at"]
    assert _refusals_recorded(rows) == 5


def test_only_a_counted_refusal_skips_the_request_audit_row(rows, clock) -> None:
    """A request audit around the check writes no row for a request marked counted: the
    summary records it."""
    first = make_mocked_request("PUT", UNDECLARED)
    repeat = make_mocked_request("PUT", UNDECLARED)

    token_auth._enforce_app_scope(first, APP, UNDECLARED)
    token_auth._enforce_app_scope(repeat, APP, UNDECLARED)

    assert not first.get(AUDIT_COUNTED_KEY)
    assert repeat.get(AUDIT_COUNTED_KEY) is True


def test_every_refusal_gets_the_same_answer_with_retry_after(rows, clock) -> None:
    first = _scope(HELD_PATH)
    clock.advance(1)
    repeat = _scope(HELD_PATH)

    for response in (first, repeat):
        assert response.status == 403
        assert response.headers.get("Retry-After") == str(denials.RETRY_AFTER_SECS)
        assert response.headers["X-Auth-Required"] == "true"
    assert repeat.body == first.body
    body = json.loads(first.body)
    # The body is the one main sends: Retry-After is a header only.
    assert set(body) == {"error", "code", "pending_approval"}
    assert body["code"] == "app_permission_not_approved"
    assert body["pending_approval"] == [HELD]


def test_a_new_path_method_or_forwarded_verdict_is_written_in_full(rows, clock) -> None:
    """A refused ``DELETE`` never joins a refused ``GET``'s count."""
    _scope(UNDECLARED)
    _scope(UNDECLARED)
    _scope(UNDECLARED, method="DELETE")
    _scope(HELD_PATH)
    _scope(HELD_PATH, proxied=True)

    assert rows == (
        _first_rows(UNDECLARED) * 2 + _first_rows(HELD_PATH) + _first_rows(HELD_PATH, True)
    )


@pytest.mark.parametrize(
    "path, refused",
    [
        (UNDECLARED, True),
        (HELD_PATH, True),
        (f"/api/apps/{APP}-other/config", True),
        ("/apps/another-app/", True),
        (DECLARED, False),
        (f"/api/apps/{APP}/config", False),
        ("/api/notifications/push", False),
        ("/api/ws", False),
    ],
)
def test_counting_never_changes_the_answer(rows, clock, path, refused) -> None:
    allowed = token_auth.app_token_path_allowed(APP, path)
    assert allowed is not refused
    for _ in range(3):
        for _ in range(3):
            answer = _scope(path)
            assert (answer is not None) is refused
            if refused:
                assert answer.status == 403
                assert answer.headers.get("Retry-After") == str(denials.RETRY_AFTER_SECS)
            clock.advance(1)
        clock.advance(denials.WINDOW_SECS)
        denials.flush_due()
    if refused:
        assert _refusals_recorded(rows) == 9
    else:
        assert _summaries(rows) == []


def test_the_owner_approval_admits_the_path_at_once_mid_streak(rows, clock) -> None:
    assert _scope(HELD_PATH) is not None
    clock.advance(1)
    assert _scope(HELD_PATH) is not None

    assert enable_app(APP, grants_consent={"api": [HELD], "events": []}).ok

    assert _scope(HELD_PATH) is None, "a streak must never hold a refusal"
    denials.write_pending()
    assert _refusals_recorded(rows) == 2


def test_a_token_mint_ends_no_scope_streak(rows, clock) -> None:
    """The app re-mints its token after each 403. A mint ends its exchange streaks
    only, or every scope refusal after the re-mint would be a first row again."""
    _scope(UNDECLARED)
    clock.advance(1)
    _scope(UNDECLARED)

    denials.release(APP)
    _scope(UNDECLARED)

    assert rows == _first_rows(UNDECLARED)
    denials.write_pending()
    assert _summaries(rows)[0]["metadata"]["repeated"] == 2


def test_a_quiet_window_ends_the_streak(rows, clock) -> None:
    _scope(UNDECLARED)
    clock.advance(1)
    _scope(UNDECLARED)
    clock.advance(denials.WINDOW_SECS)
    denials.flush_due()
    clock.advance(denials.WINDOW_SECS)
    denials.flush_due()

    _scope(UNDECLARED)

    assert rows[-2:] == _first_rows(UNDECLARED)
    assert _refusals_recorded(rows) == 3


def test_a_cold_sel_writes_every_refusal(rows, clock, monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.sel.sel_is_warm", lambda: False)
    for _ in range(3):
        assert _scope(UNDECLARED).headers.get("Retry-After") == str(denials.RETRY_AFTER_SECS)

    assert rows == _first_rows(UNDECLARED) * 3


def test_after_close_every_refusal_is_written(rows, clock) -> None:
    _scope(UNDECLARED)
    _scope(UNDECLARED)

    denials.close()
    assert [s["metadata"]["repeated"] for s in _summaries(rows)] == [1]
    _scope(UNDECLARED)

    assert rows[-2:] == _first_rows(UNDECLARED)
    assert _refusals_recorded(rows) == 3


def test_a_full_table_writes_a_new_path_in_full(rows, clock) -> None:
    now = denials.time.monotonic()
    for i in range(denials._MAX_STREAKS):
        denials._streaks[(f"app-{i}", "invalid secret", None, None)] = denials._Streak(
            window_start=now, last_seen=now
        )

    _scope(UNDECLARED)
    _scope(UNDECLARED)

    assert rows == _first_rows(UNDECLARED) * 2
    assert len(denials._streaks) == denials._MAX_STREAKS


def test_a_long_path_is_never_counted(rows, clock) -> None:
    path = UNDECLARED + "/" + "x" * denials.MAX_COUNTED_PATH
    _scope(path)
    _scope(path)

    assert rows == _first_rows(path) * 2
    assert denials._streaks == {}


def test_a_long_method_is_never_counted(rows, clock) -> None:
    """aiohttp's pure-Python parser takes any token as a method."""
    method = "X" * (denials.MAX_COUNTED_METHOD + 1)
    _scope(UNDECLARED, method=method)
    _scope(UNDECLARED, method=method)

    assert rows == _first_rows(UNDECLARED) * 2
    assert denials._streaks == {}


def test_an_app_name_past_the_name_bound_is_never_counted(rows, clock) -> None:
    """No installed app has such a name; a key never holds one either."""
    long_name = "a" * (APP_NAME_MAX_LENGTH + 1)
    _scope(UNDECLARED, app=long_name)
    _scope(UNDECLARED, app=long_name)

    assert [r["caller"] for r in rows] == [long_name] * 4
    assert denials._streaks == {}


def test_no_scope_refusal_is_counted_where_no_app_installed_the_exit_writes(
    rows, clock, monkeypatch
) -> None:
    """An application that mounts the scope check without ``install`` would drop the
    counts at exit, so each of its refusals is written in full."""
    monkeypatch.setattr(denials, "_installed", False, raising=False)
    for _ in range(3):
        assert _scope(UNDECLARED).status == 403

    assert rows == _first_rows(UNDECLARED) * 3
    assert denials._streaks == {}


MCP_PATH = "/api/mcp/servers/newsrv"


def _managed(path: str = UNDECLARED, app: web.Application | None = None) -> web.Request:
    """A request from APP's managed session, as token auth publishes it for
    ``PUT /api/mcp/servers/{name}``, which checks the scope in its handler."""
    request = make_mocked_request("PUT", path, app=app)
    request["internal_auth"] = True
    request["app"] = APP
    return request


def test_a_managed_sessions_refusal_is_written_in_full_and_joins_no_streak(rows, clock) -> None:
    for _ in range(2):
        token_auth._app_perms_cache.clear()
        request = _managed()
        assert token_auth._enforce_app_scope(request, APP, UNDECLARED).status == 403
        assert not request.get(AUDIT_COUNTED_KEY)
    assert rows == _first_rows(UNDECLARED) * 2
    assert denials._streaks == {}

    # The app's own client starts its own streak on the same route, and a managed
    # refusal after it is still written, never folded into the client's count.
    _scope(UNDECLARED, method="PUT")
    _scope(UNDECLARED, method="PUT")
    token_auth._app_perms_cache.clear()
    token_auth._enforce_app_scope(_managed(), APP, UNDECLARED)

    assert rows == _first_rows(UNDECLARED) * 4
    denials.write_pending()
    assert [s["metadata"]["repeated"] for s in _summaries(rows)] == [1]


async def _through(request: web.Request, handler) -> web.StreamResponse:
    return await handler(request)


@pytest.mark.asyncio
async def test_every_managed_session_repeat_keeps_its_request_row(rows, clock) -> None:
    """An operator filtering for ``dashboard_user:<app>`` finds every repeat."""
    import kiro_crew.dashboard.server as server

    app = web.Application()
    server._install_dashboard_middlewares(
        app,
        deny_audit_middleware=_through,
        host_validation_middleware=_through,
        csrf_middleware=_through,
        internal_secret="per-boot",
        port=0,
        local_only=True,
        tailnet_trust=None,
        host_canonical_redirect=_through,
        tailnet_host="",
        configured_host="127.0.0.1",
        dashboard_url="",
    )
    audit = next(mw for mw in app.middlewares if mw.__name__ == "sel_audit_middleware")

    async def _handler(request: web.Request) -> web.StreamResponse:
        # What ``api_mcp_server_detail`` does for an app's managed session.
        answer = token_auth._enforce_app_scope(request, APP, request.path)
        assert answer is not None
        return answer

    for _ in range(3):
        token_auth._app_perms_cache.clear()
        assert (await audit(_managed(MCP_PATH, app), _handler)).status == 403

    request_rows = [r for r in rows if r["operation"] == f"PUT {MCP_PATH}"]
    assert [r["caller"] for r in request_rows] == [f"dashboard_user:{APP}"] * 3


class _FailingKasService:
    async def close(self) -> None:
        raise RuntimeError("the sign-in service did not close")


async def _app_token() -> str:
    """APP's token as the exchange route mints it (``handlers.core.api_app_token``).

    Its ``iat`` is just past the app's token cutoff, which the fixture's last record write
    set to that write's clock reading. A mint without the floor can land in the same
    clock tick (about 15.6 ms on Windows' Python 3.12 clock), and the token gate then
    refuses it as an ``invalid signature`` before the scope check runs.
    """
    floor = await asyncio.to_thread(app_token_iat_floor, APP)
    return token_auth.generate_token(APP, app=APP, iat_floor=floor)


@pytest.mark.asyncio
@pytest.mark.parametrize("kas_close_fails", [False, True])
async def test_the_lts_sign_in_app_writes_its_counted_refusals_on_shutdown(
    rows, clock, monkeypatch, kas_close_fails
) -> None:
    """The sign-in app mounts the same token check, and its runner's cleanup is the
    shutdown of a normal sign-in. A sign-in service whose close raises skips the
    cleanups after it, so the counts are written before it."""
    from kiro_crew import lts_signin_gateway as signin

    # Counting starts only when the sign-in app installs its exit writes.
    monkeypatch.setattr(denials, "_installed", False, raising=False)
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = int(sock.getsockname()[1])
    app = await signin.build_app(port, "")
    if kas_close_fails:
        app["kas_login_service"] = _FailingKasService()
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.SockSite(runner, sock).start()
        token = await _app_token()
        async with aiohttp.ClientSession(base_url=f"http://127.0.0.1:{port}") as client:
            for _ in range(3):
                token_auth._app_perms_cache.clear()
                async with client.get("/api/kas-login", params={"token": token}) as resp:
                    assert resp.status == 403
                    assert resp.headers.get("Retry-After") == str(denials.RETRY_AFTER_SECS)
    finally:
        raised = False
        try:
            await runner.cleanup()
        except RuntimeError:
            raised = True
        sock.close()

    assert raised is kas_close_fails, "the failing sign-in service close did not run"
    assert _refusals_recorded(rows) == 3, rows


@pytest.mark.asyncio
@pytest.mark.parametrize("installed", [False, True])
async def test_the_scope_check_loses_no_counted_refusal_at_a_normal_shutdown(
    rows, clock, monkeypatch, installed
) -> None:
    """F1 at ``token_auth_app_scope._enforce_app_scope``: it counts repeats only in a
    process whose application installed the exit writes, and that application's normal
    shutdown (its runner cleanup) records every refusal it counted."""
    monkeypatch.setattr(denials, "_installed", False, raising=False)
    app = web.Application()
    if installed:
        denials.install(app)
    runner = web.AppRunner(app)
    await runner.setup()
    for _ in range(3):
        scope_mod._app_perms_cache.clear()
        answer = scope_mod._enforce_app_scope(
            make_mocked_request("GET", UNDECLARED), APP, UNDECLARED
        )
        assert answer is not None and answer.status == 403
    before_shutdown = list(rows)
    await runner.cleanup()

    assert _refusals_recorded(rows) == 3, rows
    if installed:
        assert before_shutdown == _first_rows(UNDECLARED), "the repeats were not counted"
        assert [s["metadata"]["repeated"] for s in _summaries(rows)] == [2]
    else:
        assert rows == _first_rows(UNDECLARED) * 3
