"""Repeated app token exchange refusals are counted, not written once each.

One app retrying a stale secret at ``POST /api/apps/<name>/token`` must not rotate the
security event log with one ``app_token_exchange`` ``denied`` row per refusal. These
tests drive the handler and pin the streak rules in ``dashboard/app_token_denials.py``:
the first refusal is a row, later ones are counted, one summary row per window keeps
every attempt counted, and every refusal gets the same 403 with ``Retry-After``.
"""

from __future__ import annotations

import asyncio
import errno
import json
import sys
import threading
from collections.abc import Iterator
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from dashboard_handlers_core_coverage_helpers import _req

from kiro_crew.dashboard import app_token_denials as denials
from kiro_crew.dashboard.handlers import core as core_mod
from kiro_crew.sel_request_provenance import bind_request_forwarded
from kiro_crew.testing.clock import ManualClock

_APP = "notes"


@pytest.fixture
def recorder(monkeypatch) -> Iterator[MagicMock]:
    rec = MagicMock()
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: rec)
    # The healthy path: the startup warm built the SEL singleton.
    monkeypatch.setattr("kiro_crew.sel.sel_is_warm", lambda: True)
    denials._reset()
    yield rec
    denials._reset()


@pytest.fixture
def clock(monkeypatch) -> ManualClock:
    c = ManualClock()
    c.install(monkeypatch, denials, time=True, datetime=True)
    return c


@pytest.fixture
def secret_ok(monkeypatch) -> dict:
    """``validate_app_secret`` accepts only ``state["secret"]``."""
    state = {"secret": "right"}
    monkeypatch.setattr(
        "kiro_crew.dashboard.token_auth.validate_app_secret",
        lambda _name, provided: provided == state["secret"],
    )
    monkeypatch.setattr("kiro_crew.dashboard.token_auth.generate_token", lambda *_a, **_k: "tok")
    # The install check after the body read reads sealed records from disk.
    monkeypatch.setattr(
        "kiro_crew.dashboard.app_crew_api_token.still_this_install", lambda *_a: True
    )
    return state


async def _exchange(secret: str | None = "wrong", app: str = _APP, *, body: bool = False):
    """One exchange. *body* sends a body, which a Crew API token request needs."""
    headers = {} if secret is None else {"X-App-Secret": secret}
    request = _req(match_info={"name": app}, headers=headers)
    request.body_exists = body
    return await core_mod.api_app_token(request)


def _rows(rec: MagicMock) -> list[dict]:
    return [c.kwargs for c in rec.log_api_access.call_args_list]


def _summaries(rec: MagicMock) -> list[dict]:
    return [r for r in _rows(rec) if "metadata" in r]


def _answer(response: web.Response) -> tuple[int, str | None, dict]:
    return response.status, response.headers.get("Retry-After"), json.loads(response.body)


@pytest.mark.asyncio
async def test_first_refusal_is_a_row_later_ones_are_counted_and_answered_the_same(
    recorder, clock, secret_ok
) -> None:
    first = await _exchange()
    status, retry_after, body = _answer(first)
    assert (status, retry_after) == (403, str(denials.RETRY_AFTER_SECS))
    assert body["code"] == "invalid_secret"
    assert body["retryAfter"] == denials.RETRY_AFTER_SECS
    assert body["error"] == "invalid secret"
    assert body["hint"].startswith("The app must be enabled by the owner.")
    assert _rows(recorder) == [
        {
            "caller": _APP,
            "operation": "app_token_exchange",
            "outcome": "denied",
            "source": "app_auth",
            "error": "invalid secret",
        }
    ]

    clock.advance(1)
    assert _answer(await _exchange()) == (status, retry_after, body)
    assert len(_rows(recorder)) == 1, "a repeat must be counted, not written"


@pytest.mark.asyncio
async def test_another_callers_refusal_does_not_change_the_answer(
    recorder, clock, secret_ok
) -> None:
    """The route needs no dashboard token, so a refusal must not show a caller that
    someone else was refused for the same app, or that the real app signed in since."""
    fresh = _answer(await _exchange())
    denials._reset()
    for _ in range(3):
        await _exchange()
        clock.advance(1)
    assert _answer(await _exchange()) == fresh, "the answer showed another caller's refusal"
    assert (await _exchange("right")).status == 200
    clock.advance(1)
    assert _answer(await _exchange()) == fresh, "the answer showed that the app signed in"


async def _through(request: web.Request, handler) -> web.StreamResponse:
    return await handler(request)


def _audit_layer(chain: str):
    """The real ``sel_audit_middleware`` of *chain*, its barriers passed through."""
    import kiro_crew.dashboard.server as server

    app = web.Application()
    common = {
        "deny_audit_middleware": _through,
        "host_validation_middleware": _through,
        "csrf_middleware": _through,
        "internal_secret": "per-boot",
        "port": 0,
        "local_only": True,
        "tailnet_trust": None,
    }
    if chain == "dashboard":
        server._install_dashboard_middlewares(
            app,
            host_canonical_redirect=_through,
            tailnet_host="",
            configured_host="127.0.0.1",
            dashboard_url="",
            **common,
        )
    else:
        server._install_api_middlewares(app, **common)
    return app, next(mw for mw in app.middlewares if mw.__name__ == "sel_audit_middleware")


@pytest.mark.asyncio
@pytest.mark.parametrize("chain", ["dashboard", "headless"])
async def test_the_request_audit_writes_no_row_for_a_counted_refusal(
    chain, recorder, clock, secret_ok, monkeypatch
) -> None:
    """Counted refusals add no request row; the first refusal and a grant keep theirs.

    Both chains' request audit logs every mutating ``/api/`` request, so an
    unmarked refusal would add one ``POST`` row per attempt.
    """
    import kiro_crew.dashboard.server as server

    monkeypatch.setattr(server, "sel", lambda: recorder)
    app, audit = _audit_layer(chain)

    async def _post(secret: str) -> int:
        request = make_mocked_request(
            "POST",
            f"/api/apps/{_APP}/token",
            headers={"X-App-Secret": secret},
            match_info={"name": _APP},
            app=app,
        )
        return (await audit(request, core_mod.api_app_token)).status

    statuses = [await _post("wrong") for _ in range(4)]
    statuses.append(await _post("right"))
    assert statuses == [403, 403, 403, 403, 200]
    request_rows = [r for r in _rows(recorder) if r["operation"].startswith("POST ")]
    assert [r["outcome"] for r in request_rows] == ["error", "ok"]
    exchange_rows = [r for r in _rows(recorder) if r["operation"] == "app_token_exchange"]
    assert [(r["outcome"], r.get("metadata", {}).get("repeated")) for r in exchange_rows] == [
        ("denied", None),
        ("denied", 3),
        ("granted", None),
    ]


@pytest.mark.asyncio
async def test_each_window_writes_one_summary_with_its_count(recorder, clock, secret_ok) -> None:
    await _exchange()
    for _ in range(4):
        clock.advance(30)
        assert (await _exchange()).status == 403
    assert _summaries(recorder) == []

    # 120 s in; the next refusal 180 s later closes the first window.
    clock.advance(180)
    assert (await _exchange()).status == 403
    [summary] = _summaries(recorder)
    assert summary["caller"] == _APP
    assert summary["operation"] == "app_token_exchange"
    assert summary["outcome"] == "denied"
    assert summary["error"] == "invalid secret"
    assert summary["resources"] == "repeated 4 times"
    meta = summary["metadata"]
    assert meta["repeated"] == 4
    assert meta["first_at"] < meta["last_at"]

    # The refusal that closed the window opened the next one with a count of 1.
    denials.write_pending()
    assert [s["metadata"]["repeated"] for s in _summaries(recorder)] == [4, 1]


@pytest.mark.asyncio
async def test_the_timer_writes_a_window_no_later_refusal_closes(
    recorder, clock, secret_ok
) -> None:
    await _exchange()
    clock.advance(10)
    await _exchange()
    clock.advance(10)
    await _exchange()
    handle = denials._flush_handle
    assert handle is not None, "a counted refusal must arm the window timer"
    assert handle.when() - asyncio.get_running_loop().time() <= denials.WINDOW_SECS

    # Run the callback by hand on the virtual clock instead of waiting for real time.
    handle.cancel()
    clock.advance(denials.WINDOW_SECS)
    denials.flush_due()
    [summary] = _summaries(recorder)
    assert summary["metadata"]["repeated"] == 2
    assert denials._flush_handle is None, "nothing left to count, so no timer"


@pytest.mark.asyncio
async def test_a_cold_sel_counts_nothing_so_no_summary_write_finds_it_cold(
    recorder, clock, secret_ok, monkeypatch
) -> None:
    """On a cold SEL, ``sel()`` retries its file setup on the caller's thread. A summary
    write runs on the event loop, from a refusal, the timer or the exit, so only a warm
    SEL counts. A cold one writes each refusal as its own row, as the route did before."""
    monkeypatch.setattr("kiro_crew.sel.sel_is_warm", lambda: False)
    for _ in range(3):
        assert (await _exchange()).status == 403
        clock.advance(1)
    armed = denials._flush_handle
    clock.advance(denials.WINDOW_SECS)
    assert (await _exchange()).status == 403
    denials.close()
    assert _summaries(recorder) == [], "a summary was written while SEL was cold"
    assert [r["outcome"] for r in _rows(recorder)] == ["denied"] * 4
    assert armed is None, "a cold SEL must not arm the timer"


@pytest.mark.asyncio
async def test_a_quiet_window_ends_the_streak(recorder, clock, secret_ok) -> None:
    await _exchange()
    clock.advance(5)
    await _exchange()
    clock.advance(denials.WINDOW_SECS + 1)
    await _exchange()
    rows = _rows(recorder)
    # After a quiet window the next refusal is a first row again.
    assert [r.get("metadata", {}).get("repeated") for r in rows] == [None, 1, None]


@pytest.mark.asyncio
async def test_a_grant_writes_pending_counts_first_and_ends_the_streak(
    recorder, clock, secret_ok
) -> None:
    await _exchange()
    clock.advance(1)
    await _exchange()
    clock.advance(1)
    await _exchange()

    granted = await _exchange("right")
    assert granted.status == 200, "a correct secret is granted inside a streak"
    rows = _rows(recorder)
    assert rows[-2]["metadata"]["repeated"] == 2
    assert rows[-1]["outcome"] == "granted"

    await _assert_grant_ended_the_streak(recorder, clock, len(rows))


async def _assert_grant_ended_the_streak(
    recorder: MagicMock, clock: ManualClock, rows_before: int
) -> None:
    """A grant ends the streak, so the next refusal is a first row again."""
    clock.advance(1)
    assert (await _exchange()).status == 403
    rows = _rows(recorder)
    assert len(rows) == rows_before + 1
    assert (rows[-1]["outcome"], "metadata" in rows[-1]) == ("denied", False)


@pytest.fixture
def crew_api(monkeypatch) -> dict:
    """The Crew API preview is on, and the App's grant is paused when ``state["paused"]``."""
    from kiro_crew.dashboard import app_crew_api_token
    from kiro_crew.dashboard import local_authorization_installed as installed

    state = {"paused": False}

    async def crew_api_audience(_request):
        return app_crew_api_token.CREW_API_AUDIENCE

    def access_token(_store, _app_name, _issuer, *, presented_install):
        if state["paused"]:
            raise installed.NoInstalledGrant(installed.PAUSED)
        return {"access_token": "t", "grant_id": "g1"}

    monkeypatch.setattr("kiro_crew.edition_locks.preview_on", lambda _name, cfg=None: True)
    monkeypatch.setattr(app_crew_api_token, "requested_audience", crew_api_audience)
    monkeypatch.setattr(installed, "access_token", access_token)
    monkeypatch.setattr(
        "kiro_crew.dashboard.local_authorization.gateway_local_authorization", lambda: object()
    )
    return state


@pytest.mark.asyncio
async def test_a_crew_api_grant_writes_pending_counts_first(
    recorder, clock, secret_ok, crew_api
) -> None:
    from kiro_crew.dashboard import app_crew_api_token

    await _exchange()
    clock.advance(1)
    await _exchange()

    assert (await _exchange("right", body=True)).status == 200
    rows = _rows(recorder)
    assert rows[-2]["metadata"]["repeated"] == 1
    assert (rows[-1]["outcome"], rows[-1]["resources"]) == (
        "granted",
        f"audience={app_crew_api_token.CREW_API_AUDIENCE} grant=g1",
    )
    await _assert_grant_ended_the_streak(recorder, clock, len(rows))


@pytest.mark.asyncio
async def test_a_paused_crew_api_grant_does_not_end_the_streak(
    recorder, clock, secret_ok, crew_api
) -> None:
    """A valid secret refused for a paused grant mints no token, so the streak goes on."""
    crew_api["paused"] = True
    await _exchange()
    clock.advance(1)
    await _exchange()

    refused = await _exchange("right", body=True)
    assert refused.status == 403
    assert json.loads(refused.body)["code"] == "grant_paused"
    clock.advance(1)
    assert (await _exchange()).status == 403
    assert _summaries(recorder) == [], "the paused exchange wrote the counts early"
    assert [r["outcome"] for r in _rows(recorder)] == ["denied", "denied"]

    denials.write_pending()
    [summary] = _summaries(recorder)
    assert summary["metadata"]["repeated"] == 2


@pytest.mark.asyncio
async def test_streaks_are_per_app_reason_and_forwarded(recorder, clock, secret_ok) -> None:
    await _exchange()
    await _exchange(None)  # a missing header is its own reason
    await _exchange(app="other")
    with bind_request_forwarded(True):
        await _exchange()  # a forwarded request is its own streak
    assert len(_rows(recorder)) == 4, "each first refusal is a row"
    await _exchange()
    missing = await _exchange(None)
    assert len(_rows(recorder)) == 4, "a repeat in its own streak is counted"
    assert _answer(missing) == (
        403,
        str(denials.RETRY_AFTER_SECS),
        {
            "error": "missing X-App-Secret header",
            "code": "missing_secret",
            "hint": None,
            "retryAfter": denials.RETRY_AFTER_SECS,
        },
    )


@pytest.mark.asyncio
async def test_shutdown_writes_what_is_still_counted(recorder, clock, secret_ok) -> None:
    await _exchange()
    await _exchange()
    await _exchange(app="other")
    await _exchange(app="other")
    await _exchange(app="other")
    await denials.write_pending_at_exit(MagicMock())
    counts = sorted((s["caller"], s["metadata"]["repeated"]) for s in _summaries(recorder))
    assert counts == [(_APP, 1), ("other", 2)]
    assert denials._streaks == {}
    assert denials._flush_handle is None


@pytest.mark.asyncio
async def test_a_refusal_after_the_exit_write_is_a_row_and_a_403(
    recorder, clock, secret_ok
) -> None:
    """The routes serve until the process ends, and the exit drops whatever is counted.

    So after the exit's write nothing is counted: each refusal is written as before.
    """
    await _exchange()
    await _exchange()
    await denials.write_pending_at_exit(MagicMock())
    before = len(_rows(recorder))

    statuses = [(await _exchange()).status for _ in range(3)]

    assert statuses == [403, 403, 403]
    assert len(_rows(recorder)) == before + 3
    assert _summaries(recorder)[-1]["metadata"]["repeated"] == 1
    assert denials._streaks == {}
    assert denials._flush_handle is None


def test_install_writes_on_cleanup_and_on_the_pre_exec_seam() -> None:
    from kiro_crew import pre_exec_stops

    app = web.Application()
    denials.install(app)
    assert denials.write_pending_at_exit in list(app.on_cleanup)
    assert pre_exec_stops._stops == {denials.PRE_EXEC_STOP_NAME: denials.write_pending_at_exit}


def test_install_adds_no_work_to_the_gateway_startup() -> None:
    """aiohttp runs ``on_startup`` before the socket accepts requests, so a hook here
    would add work to the gateway boot path (``no-new-work-on-gateway-boot-path``)."""
    fresh = len(web.Application().on_startup)
    app = web.Application()
    denials.install(app)
    assert len(app.on_startup) == fresh


def test_the_token_route_registration_installs_the_exit_writes() -> None:
    """The gateway's own route registration wires both exit writes, or an exit drops counts."""
    from kiro_crew import pre_exec_stops
    from kiro_crew.dashboard.routes import system

    app = web.Application()
    system.register(app)
    assert denials.write_pending_at_exit in list(app.on_cleanup)
    assert pre_exec_stops._stops.get(denials.PRE_EXEC_STOP_NAME) is denials.write_pending_at_exit
    # The refusal audit adds no startup work.
    from_denials = [h for h in app.on_startup if getattr(h, "__module__", "") == denials.__name__]
    assert from_denials == []


@pytest.mark.asyncio
async def test_the_in_place_restart_writes_and_drains_the_counts_before_its_exec(
    recorder, clock, secret_ok, monkeypatch
) -> None:
    """The exec skips ``on_cleanup``: the seam writes the summary, the drain lands it.

    The routes serve during the half-second pause before the exec, so the drain must
    come after that pause and land the row of a refusal made during it."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    from local_asyncio_helpers import asyncio_with_sleep

    from kiro_crew import platform_compat
    from kiro_crew.dashboard.handlers import updates

    seen: list[str] = []
    recorder.log_api_access.side_effect = lambda **kw: seen.append(
        "summary" if "metadata" in kw else "row"
    )

    async def _pause(delay: float, *args, **kwargs) -> None:
        # The restart's pause before its exec. A stale app polls during it.
        if delay == 0.5:
            seen.append(f"pause {(await _exchange()).status}")
            return
        await asyncio.sleep(delay, *args, **kwargs)

    # The facade patch reaches each update owner's asyncio, and only the restart sleeps
    # 0.5 s. Other sleeps pass through, and the stdlib asyncio.sleep stays real.
    monkeypatch.setattr(updates, "asyncio", asyncio_with_sleep(_pause))

    async def _drain(*_a, **_k) -> None:
        # A refusal that arrives after the pre-exec stops, while the restart winds down.
        seen.append(f"late {(await _exchange()).status}")
        seen.append(f"late {(await _exchange()).status}")
        seen.append("drain")

    # The restart binds the drain at import (``updates_apply``), so it is patched there.
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.updates_apply.flush_audit_queue_before_hard_exit", _drain
    )
    monkeypatch.setattr(updates, "resolve_restart_launcher", lambda: None)
    monkeypatch.setattr(updates, "reexec_launcher", Mock())
    monkeypatch.setattr(updates, "reexec_python_module", lambda *_a, **_k: seen.append("exec"))
    # The interpreter guard stats the exec target; on every host it finds this one.
    monkeypatch.setattr(platform_compat, "execv_target_available", lambda _exe: True)
    denials.install(web.Application())
    await _exchange()
    await _exchange()
    await _exchange()
    state = SimpleNamespace(
        _gateway_restart_in_progress=False,
        push_update_progress=Mock(),
        sessions=SimpleNamespace(close_all=AsyncMock()),
        _mcp_gateway_stop=AsyncMock(),
    )

    assert await updates._restart_gateway(state, resolver=lambda: "/python") is True

    assert seen == [
        "row",
        "summary",
        "row",
        "pause 403",
        "row",
        "late 403",
        "row",
        "late 403",
        "drain",
        "exec",
    ]
    [summary] = _summaries(recorder)
    assert summary["metadata"]["repeated"] == 2
    assert denials._streaks == {}, "nothing is left counted for the exec to drop"


@pytest.mark.asyncio
async def test_the_owner_restart_writes_the_counts_before_its_drain_and_exit(
    recorder, clock, secret_ok, monkeypatch
) -> None:
    """``/kirocrew restart`` ends in ``os._exit``, which runs no cleanup hook."""
    from unittest.mock import AsyncMock, patch

    from kiro_crew.slack.events import _handle_restart

    seen: list[str] = []
    recorder.log_api_access.side_effect = lambda **kw: seen.append(
        "summary" if "metadata" in kw else "row"
    )

    async def _drain(*_a, **_k) -> None:
        seen.append(f"late {(await _exchange()).status}")
        seen.append(f"late {(await _exchange()).status}")
        seen.append("drain")

    await _exchange()
    await _exchange()
    # monkeypatch restores the worker's owner when the test ends.
    monkeypatch.setattr("kiro_crew.slack.handler._owner_id", "U_OWNER")
    # A service manager relaunches the gateway, so the restart exits.
    monkeypatch.setenv("KIROCREW_SERVICE_MANAGED", "1")
    orch = MagicMock()
    orch.sessions = MagicMock()
    orch.sessions.close_all = AsyncMock()
    orch.dashboard_state = None
    orch.subagent_mgr = None
    with (
        patch("kiro_crew.slack.events.sel", return_value=MagicMock()),
        patch("kiro_crew.sel.flush_audit_queue_before_hard_exit", _drain),
        patch("os._exit", side_effect=lambda _code: seen.append("exit")),
    ):
        await _handle_restart(orch, "U_OWNER", "", AsyncMock())

    assert seen == ["row", "summary", "row", "late 403", "row", "late 403", "drain", "exit"]
    assert denials._streaks == {}


@pytest.mark.asyncio
async def test_at_the_bound_a_new_app_keeps_every_live_streak(
    recorder, clock, secret_ok, monkeypatch
) -> None:
    """A new name past the bound is counted under one shared key, and no live streak
    ends early or splits its window."""
    monkeypatch.setattr(denials, "_MAX_STREAKS", 2)
    await _exchange(app="a")
    await _exchange(app="a")
    await _exchange(app="b")
    clock.advance(1)
    await _exchange(app="c")
    assert _summaries(recorder) == [], "a new name ended a live streak"
    await _exchange(app="c")
    await _exchange(app="a")
    assert set(k[0] for k in denials._streaks) == {"a", "b", denials._Bucket.TABLE_FULL}
    assert [r["caller"] for r in _rows(recorder)] == ["a", "b", "c"]

    denials.write_pending()
    counts = sorted((s["caller"], s["metadata"]["repeated"]) for s in _summaries(recorder))
    assert counts == [(denials.TABLE_FULL_KEY, 1), ("a", 2)]


@pytest.mark.asyncio
async def test_at_the_bound_streaks_a_window_old_make_room(
    recorder, clock, secret_ok, monkeypatch
) -> None:
    monkeypatch.setattr(denials, "_MAX_STREAKS", 2)
    await _exchange(app="a")
    await _exchange(app="a")
    await _exchange(app="b")
    clock.advance(denials.WINDOW_SECS)
    await _exchange(app="c")
    assert set(k[0] for k in denials._streaks) == {"c"}
    [summary] = _summaries(recorder)
    assert (summary["caller"], summary["metadata"]["repeated"]) == ("a", 1)


@pytest.mark.asyncio
async def test_each_new_name_writes_its_own_first_row_up_to_the_bound(
    recorder, clock, secret_ok
) -> None:
    """A caller can send a new name with every request. Each name writes its own first
    row until the real bound of 1,024 keys. The 1,025th live name in the window is
    counted under ``TABLE_FULL_KEY``, and a repeat of that name writes no row."""
    assert denials._MAX_STREAKS == 1024
    names = [f"new-{i}" for i in range(denials._MAX_STREAKS + 1)]
    for name in names[:-1]:
        assert (await _exchange(app=name)).status == 403
    assert [r["caller"] for r in _rows(recorder)] == names[:-1]
    assert _summaries(recorder) == []

    # The table is full of live streaks. The fixed key's first refusal is a row.
    last = names[-1]
    assert (await _exchange(app=last)).status == 403
    assert (await _exchange(app=last)).status == 403
    assert len(_rows(recorder)) == len(names), "the repeat of the 1,025th name was written"
    assert _rows(recorder)[-1]["caller"] == last
    assert (last, "invalid secret", None, None) not in denials._streaks
    assert denials._streaks[(denials._Bucket.TABLE_FULL, "invalid secret", None, None)].count == 1

    denials.write_pending()
    [summary] = _summaries(recorder)
    assert (summary["caller"], summary["metadata"]["repeated"]) == (denials.TABLE_FULL_KEY, 1)
    assert summary["metadata"]["bucket"] == "table_full"


@pytest.mark.asyncio
@pytest.mark.parametrize("chain", ["dashboard", "headless"])
async def test_the_request_audit_writes_no_row_for_a_counted_new_name(
    chain, recorder, clock, secret_ok, monkeypatch
) -> None:
    """Each new name below the bound writes its own rows. Past the bound a new name is
    counted under ``TABLE_FULL_KEY``, and a counted 403 adds no request row either."""
    import kiro_crew.dashboard.server as server

    monkeypatch.setattr(denials, "_MAX_STREAKS", 2)
    monkeypatch.setattr(server, "sel", lambda: recorder)
    app, audit = _audit_layer(chain)
    statuses = []
    for name in ("new-a", "new-b", "new-c", "new-c", "new-d"):
        request = make_mocked_request(
            "POST",
            f"/api/apps/{name}/token",
            headers={"X-App-Secret": "wrong"},
            match_info={"name": name},
            app=app,
        )
        statuses.append((await audit(request, core_mod.api_app_token)).status)
    assert statuses == [403] * 5
    request_rows = [r for r in _rows(recorder) if r["operation"].startswith("POST ")]
    assert [r["resources"] for r in request_rows] == [
        "/api/apps/new-a/token",
        "/api/apps/new-b/token",
        "/api/apps/new-c/token",
    ]
    exchange_rows = [r for r in _rows(recorder) if r["operation"] == "app_token_exchange"]
    assert [r["caller"] for r in exchange_rows] == ["new-a", "new-b", "new-c"]
    assert denials._streaks[(denials._Bucket.TABLE_FULL, "invalid secret", None, None)].count == 2


@pytest.mark.asyncio
async def test_new_names_at_the_bound_write_no_pending_count(
    recorder, clock, secret_ok, monkeypatch
) -> None:
    """New names past the bound share one fixed key, so an app's count stays pending."""
    monkeypatch.setattr(denials, "_MAX_STREAKS", 3)
    await _exchange()
    await _exchange()
    for i in range(10):
        await _exchange(app=f"new-{i}")
    assert _summaries(recorder) == [], "the bound wrote a summary early"
    assert set(k[0] for k in denials._streaks) == {
        _APP,
        "new-0",
        "new-1",
        denials._Bucket.TABLE_FULL,
    }
    assert [r["caller"] for r in _rows(recorder)] == [_APP, "new-0", "new-1", "new-2"]
    denials.write_pending()
    counts = sorted((s["caller"], s["metadata"]["repeated"]) for s in _summaries(recorder))
    assert counts == [(denials.TABLE_FULL_KEY, 7), (_APP, 1)]


@pytest.mark.asyncio
async def test_a_name_longer_than_an_app_name_shares_no_app_streak(
    recorder, clock, secret_ok
) -> None:
    """A name over ``APP_NAME_MAX_LENGTH`` characters is keyed as ``OVERLENGTH_KEY``.
    Its refusals do not join the streak of the app whose name is its first
    ``APP_NAME_MAX_LENGTH`` characters, its summary does not name that app, and a grant
    of that app does not end it."""
    from kiro_crew.apps.manifest_names import APP_NAME_MAX_LENGTH

    app = "a" * APP_NAME_MAX_LENGTH
    long_name = app + "b" * 8000
    await _exchange(app=app)
    await _exchange(app=long_name)
    await _exchange(app=long_name)
    assert [r["caller"] for r in _rows(recorder)] == [app, long_name]
    assert {k[0] for k in denials._streaks} == {app, denials._Bucket.OVERLENGTH}
    assert len(denials.OVERLENGTH_KEY) <= APP_NAME_MAX_LENGTH

    denials.release(app)
    assert {k[0] for k in denials._streaks} == {denials._Bucket.OVERLENGTH}
    denials.write_pending()
    [summary] = _summaries(recorder)
    assert (summary["caller"], summary["metadata"]["repeated"]) == (denials.OVERLENGTH_KEY, 1)
    assert summary["metadata"]["bucket"] == "overlength"


@pytest.mark.asyncio
@pytest.mark.parametrize("label", [denials.TABLE_FULL_KEY, denials.OVERLENGTH_KEY])
async def test_a_name_that_is_a_bucket_label_gets_its_own_key(
    label, recorder, clock, secret_ok, monkeypatch
) -> None:
    """A caller that sends a bucket's label as the name gets the key of that name, not
    the bucket's. Its summary carries no ``metadata.bucket``, it is admitted under the
    bound like any new name, and a real overflow still writes its own summary."""
    from kiro_crew.apps.manifest_names import APP_NAME_MAX_LENGTH

    assert denials._key_name("x" * (APP_NAME_MAX_LENGTH + 1)) != label
    monkeypatch.setattr(denials, "_MAX_STREAKS", 2)
    await _exchange(app=label)
    await _exchange(app=label)
    assert {k[0] for k in denials._streaks} == {label}
    await _exchange(app="a")
    await _exchange(app="b")
    await _exchange(app="b")
    assert {k[0] for k in denials._streaks} == {label, "a", denials._Bucket.TABLE_FULL}
    assert [r["caller"] for r in _rows(recorder)] == [label, "a", "b"]

    denials.write_pending()
    summaries = sorted(
        (s["caller"], s["metadata"]["repeated"], s["metadata"].get("bucket", ""))
        for s in _summaries(recorder)
    )
    assert summaries == sorted([(label, 1, ""), (denials.TABLE_FULL_KEY, 1, "table_full")])


@pytest.mark.asyncio
async def test_a_summary_write_failure_does_not_lose_the_others(recorder, clock, secret_ok) -> None:
    await _exchange(app="a")
    await _exchange(app="a")
    await _exchange(app="b")
    await _exchange(app="b")

    def _fail_for_a(**kw):
        if kw["caller"] == "a":
            raise OSError("disk full")

    recorder.log_api_access.side_effect = _fail_for_a
    denials.write_pending()
    callers = [c.kwargs["caller"] for c in recorder.log_api_access.call_args_list[-2:]]
    assert sorted(callers) == ["a", "b"]


@pytest.mark.asyncio
@pytest.mark.parametrize("warm", [True, False], ids=["warm", "cold"])
async def test_a_cold_sel_writes_the_refusal_rows_off_the_event_loop(
    warm, recorder, clock, secret_ok, monkeypatch
) -> None:
    """A cold ``sel()`` retries its blocking file setup on the calling thread, and the
    route needs no token, so any caller reaches this write. On a cold SEL the refusal's
    own row is written on a worker thread, and that write runs the SEL setup before the
    request audit writes its row. A warm SEL keeps the direct enqueue on the event loop."""
    monkeypatch.setattr("kiro_crew.sel.sel_is_warm", lambda: warm)
    on_loop: list[tuple[str, bool]] = []
    loop_thread = threading.get_ident()
    recorder.log_api_access.side_effect = lambda **row: on_loop.append(
        (row["error"], threading.get_ident() == loop_thread)
    )
    assert (await _exchange()).status == 403
    assert (await _exchange(None)).status == 403
    assert on_loop == [("invalid secret", warm), ("missing X-App-Secret header", warm)]


@pytest.mark.asyncio
@pytest.mark.parametrize("warm", [True, False], ids=["warm", "cold"])
@pytest.mark.parametrize("chain", ["dashboard", "headless"])
async def test_a_cold_sel_writes_the_request_rows_off_the_event_loop(
    chain, warm, recorder, clock, secret_ok, monkeypatch
) -> None:
    """When the SEL setup fails, ``sel()`` stays cold and retries the setup on the calling
    thread at each call. The token route takes no token, so any caller reaches each
    chain's request audit after a refusal. On a cold SEL that audit writes its row on a
    worker thread, for a refusal and for a handler that raises. A warm SEL keeps the
    direct write on the event loop."""
    import kiro_crew.dashboard.server as server

    monkeypatch.setattr(server, "sel", lambda: recorder)
    monkeypatch.setattr(server, "sel_is_warm", lambda: warm)
    monkeypatch.setattr("kiro_crew.sel.sel_is_warm", lambda: warm)
    app, audit = _audit_layer(chain)
    on_loop: list[tuple[str, bool]] = []
    loop_thread = threading.get_ident()
    recorder.log_api_access.side_effect = lambda **row: on_loop.append(
        (row["operation"], threading.get_ident() == loop_thread)
    )

    def _post() -> web.Request:
        return make_mocked_request(
            "POST",
            f"/api/apps/{_APP}/token",
            headers={"X-App-Secret": "wrong"},
            match_info={"name": _APP},
            app=app,
        )

    async def _raises(_request: web.Request) -> web.Response:
        raise RuntimeError("handler failed")

    assert (await audit(_post(), core_mod.api_app_token)).status == 403
    with pytest.raises(RuntimeError, match="handler failed"):
        await audit(_post(), _raises)
    post = f"POST /api/apps/{_APP}/token"
    assert on_loop == [("app_token_exchange", warm), (post, warm), (post, warm)]


def test_a_dropped_summary_counts_every_refusal_it_records(tmp_path, monkeypatch) -> None:
    """The writer counts a batch it gives up on in ``dropped_events``. A summary row
    records ``metadata.repeated`` refusals that have no row of their own, so losing it
    on a full disk must count all of them, as losing their rows would have."""
    import kiro_crew.sel as sel_mod
    from kiro_crew.sel import SecurityEventLog

    monkeypatch.setattr(SecurityEventLog, "_instance", None)
    log = SecurityEventLog(base_dir=tmp_path, sync=True)
    queued: list = []
    monkeypatch.setattr(log, "log", lambda event, critical=False: queued.append(event))
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: log)
    streak = denials._Streak(0.0, 0.0, count=7, first_at="a", last_at="b")
    denials._write_summary((_APP, "invalid secret", None, None), streak)
    log.log_api_access(caller=_APP, operation="app_token_exchange", outcome="denied")

    def _disk_full(*_args, **_kwargs):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(log, "_append_lines_locked", _disk_full)
    monkeypatch.setattr(sel_mod, "_backoff_wait", lambda _secs: None, raising=False)
    log._flush_with_retry(queued)
    assert log.dropped_events == 7 + 1


def test_log_api_access_metadata_cannot_set_forwarded_or_app(monkeypatch) -> None:
    from kiro_crew.sel import SecurityEventLog

    log = object.__new__(SecurityEventLog)
    seen: list = []
    monkeypatch.setattr(log, "log", lambda event, critical=False: seen.append(event), raising=False)
    log.log_api_access(
        caller="x",
        operation="op",
        outcome="denied",
        forwarded=False,
        app="notes",
        metadata={"repeated": 3, "forwarded": True, "app": "other"},
    )
    log.log_api_access(
        caller="x", operation="op", outcome="denied", metadata={"repeated": 1, "app": "other"}
    )
    assert seen[0].metadata == {"repeated": 3, "forwarded": False, "app": "notes"}
    assert seen[1].metadata == {"repeated": 1}


def test_the_suite_guard_clears_what_a_test_counted_when_that_test_ends(monkeypatch) -> None:
    """The per-test guard empties the table at teardown, also when the test imported it.

    A test that counts refusals without ``install()`` arms the flush timer on its own
    event loop. Its counts and that loop must be gone when the test ends, not only when
    the next test on the worker starts.
    """
    from conftest_resets_app_token_denials import _forget_app_token_refusal_streaks as guard

    class Handle:
        cancelled = False

        def cancel(self) -> None:
            self.cancelled = True

    monkeypatch.delitem(sys.modules, denials.__name__)
    run = guard()
    next(run)
    monkeypatch.setitem(sys.modules, denials.__name__, denials)
    denials._streaks[(_APP, "denied", None)] = denials._Streak(0.0, 0.0, count=2)
    handle = Handle()
    denials._flush_handle = handle  # type: ignore[assignment]
    denials._flush_loop = object()  # type: ignore[assignment]
    denials._closed = True
    with pytest.raises(StopIteration):
        next(run)
    assert denials._streaks == {}
    assert handle.cancelled
    assert denials._flush_handle is None
    assert denials._flush_loop is None
    assert denials._closed is False
