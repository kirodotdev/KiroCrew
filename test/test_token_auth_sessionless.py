"""Internal-secret calls that name no session, from a caller the kernel does not place on the host.

``dashboard.token_auth_sessionless`` checks such a call with the local owner-token
mint's host-provenance evidence. An app backend this gateway spawned is attributed to
its app and reaches only that app's own paths, in both modes
(``test_app_backend_secret_scope`` sweeps the routes). For any other caller not on the
host, ``"log"`` mode (the default) admits the call and writes one security-log row per
caller and path per window, and ``"enforce"`` refuses with 403 ``session_required``. A
caller whose process cannot be identified is refused in both modes, and on Windows. A
call that names a session or that the agent socket admitted on a capability is never
checked; an identified host caller is never refused. Most tests replace the placement
itself: its kernel evidence is ``member_memory_auth``'s and is pinned there. The last
ones run it whole, on a real loopback connection.
"""

from __future__ import annotations

import asyncio
import os
import socket
import sys
import threading
from collections.abc import Coroutine
from typing import Any
from unittest.mock import MagicMock

import pytest
from aiohttp import web

from kiro_crew.dashboard import token_auth
from kiro_crew.internal_caller_pool import MAX_INTERNAL_CALLER_WORKERS
from kiro_crew.testing.ids import UNALLOCATABLE_PID, unallocatable_pids
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, finished

SECRET = "internal-secret-sessionless"
INTERNAL = frozenset({"/api/crons"})
OWN_PATH = "/api/apps/probe-app/state"
PID_A, PID_B = unallocatable_pids(2)


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def sel_rows(_floor_monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    recorder = MagicMock()
    recorder.log_api_access.side_effect = lambda **kw: rows.append(kw)
    _floor_monkeypatch.setattr(token_auth, "_sel_fn", lambda: recorder)
    return rows


@pytest.fixture
def host(_floor_monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Whether the caller is on the host, and how many times that was asked."""
    answer: dict[str, Any] = {"on_host": False, "asked": 0}

    def _on_host(_request: object) -> bool | str | None:
        answer["asked"] += 1
        return answer["on_host"]

    _floor_monkeypatch.setattr(token_auth, "_caller_placement", _on_host, raising=False)
    return answer


@pytest.fixture(autouse=True)
def _posix(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test here is about a POSIX host; the Windows test rebinds this itself."""
    _floor_monkeypatch.setattr(token_auth, "_platform_has_sandbox", lambda: True)


def _mode(monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    monkeypatch.setattr(token_auth, "sessionless_internal_call_mode", lambda: mode)


def _request(headers: dict[str, str]) -> web.Request:
    req = MagicMock(spec=web.Request)
    req.path = "/api/crons"
    req.method = "GET"
    req.query = {}
    req.cookies = {}
    req.remote = "127.0.0.1"
    req.headers = {"X-Internal-Secret": SECRET, **headers}
    store: dict = {}
    req.__setitem__.side_effect = store.__setitem__
    req.__getitem__.side_effect = store.__getitem__
    req.__contains__.side_effect = store.__contains__
    req.get.side_effect = store.get
    state = MagicMock()
    state._slots = {}
    state.crons._jobs = []
    state.subagents._agents = {}
    req.app = {"state": state}
    return req


@pytest.mark.asyncio
async def _ok(_request: web.Request) -> web.Response:
    return web.Response(text="ok")


@pytest.mark.asyncio
async def _call(headers: dict[str, str]) -> web.StreamResponse:
    mw = token_auth.token_auth_middleware(internal_paths=INTERNAL, internal_secret=SECRET)
    return await mw(_request(headers), _ok)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["log", "enforce"])
async def test_credential_callers_are_logged_and_counted_as_other(
    monkeypatch: pytest.MonkeyPatch, sel_rows: list, host: dict, mode: str
) -> None:
    from kiro_crew.testing.synthetic_credentials import github_classic

    _mode(monkeypatch, mode)
    clock = _Clock()
    credentials = [github_classic(seed=seed) for seed in (1, 2)]
    for credential in credentials:
        refused, _app = await token_auth.sessionless_internal_call_verdict(
            _request({"X-Internal-Caller": credential}),
            "/api/crons",
            capability_granted=False,
            clock=clock,
        )
        assert refused is (mode == "enforce")
    assert host["asked"] == 2
    rows = [r for r in sel_rows if r["operation"] == "internal_auth.sessionless_caller"]
    assert [r["caller"] for r in rows] == ["other"] * (2 if mode == "enforce" else 1)
    assert all(credential not in r["caller"] for credential in credentials for r in rows)
    assert token_auth._SESSIONLESS_COUNTS == ({("other", "/api/crons"): 2} if mode == "log" else {})
    assert token_auth._sessionless_log_last == (
        {("other", "/api/crons"): clock.now} if mode == "log" else {}
    )


@pytest.mark.asyncio
async def test_log_mode_admits_and_writes_one_row_per_window(
    monkeypatch: pytest.MonkeyPatch, sel_rows: list, host: dict
) -> None:
    _mode(monkeypatch, "log")
    first = await _call({"X-Internal-Caller": "kirocrew-dashboard"})
    second = await _call({"X-Internal-Caller": "kirocrew-dashboard"})
    assert (first.status, second.status) == (200, 200)
    rows = [r for r in sel_rows if r["operation"] == "internal_auth.sessionless_caller"]
    assert [(r["outcome"], r["caller"], r["resources"]) for r in rows] == [
        ("would_deny", "kirocrew-dashboard", "/api/crons")
    ]


@pytest.mark.asyncio
async def test_log_mode_looks_up_every_call_but_logs_once_per_window(
    monkeypatch: pytest.MonkeyPatch, sel_rows: list, host: dict
) -> None:
    _mode(monkeypatch, "log")
    host["on_host"] = False
    for _ in range(3):
        assert (await _call({"X-Internal-Caller": "kirocrew-dashboard"})).status == 200
    assert host["asked"] == 3
    assert token_auth._SESSIONLESS_COUNTS[("kirocrew-dashboard", "/api/crons")] == 3
    rows = [r for r in sel_rows if r["operation"] == "internal_auth.sessionless_caller"]
    assert [r["outcome"] for r in rows] == ["would_deny"]


@pytest.mark.asyncio
async def test_concurrent_log_calls_write_one_row(
    monkeypatch: pytest.MonkeyPatch, sel_rows: list
) -> None:
    _mode(monkeypatch, "log")
    clock = _Clock()
    loop = asyncio.get_running_loop()
    lookups: list[asyncio.Future[bool]] = []

    def _lookup(_executor: Any, _func: Any, _request: Any) -> asyncio.Future[bool]:
        future: asyncio.Future[bool] = loop.create_future()
        lookups.append(future)
        # Both requests must reach the lookup before either lookup completes.
        if len(lookups) == 2:
            for pending in lookups:
                pending.set_result(False)
        return future

    monkeypatch.setattr(loop, "run_in_executor", _lookup)
    results = await asyncio.wait_for(
        asyncio.gather(
            *(
                token_auth.sessionless_internal_call_verdict(
                    _request({"X-Internal-Caller": "kirocrew-dashboard"}),
                    "/api/crons",
                    capability_granted=False,
                    clock=clock,
                )
                for _ in range(2)
            )
        ),
        timeout=30,
    )
    assert results == [(False, "")] * 2
    assert len(lookups) == 2
    assert token_auth._SESSIONLESS_COUNTS[("kirocrew-dashboard", "/api/crons")] == 2
    rows = [r for r in sel_rows if r["operation"] == "internal_auth.sessionless_caller"]
    assert [(r["outcome"], r["caller"], r["resources"]) for r in rows] == [
        ("would_deny", "kirocrew-dashboard", "/api/crons")
    ]


@pytest.mark.asyncio
async def test_a_host_call_does_not_hide_a_sandboxed_caller(
    monkeypatch: pytest.MonkeyPatch, sel_rows: list, host: dict
) -> None:
    # Same (caller, path) over the window, first on the host then not: the host call
    # must not consume the window, so the sandboxed call still writes its row.
    _mode(monkeypatch, "log")
    host["on_host"] = True
    assert (await _call({"X-Internal-Caller": "unnamed"})).status == 200
    host["on_host"] = False
    assert (await _call({"X-Internal-Caller": "unnamed"})).status == 200
    rows = [r for r in sel_rows if r["operation"] == "internal_auth.sessionless_caller"]
    assert [r["outcome"] for r in rows] == ["would_deny"]


@pytest.mark.asyncio
async def test_an_on_host_verdict_is_not_cached(
    monkeypatch: pytest.MonkeyPatch, sel_rows: list, host: dict
) -> None:
    # A host caller is re-checked every call: a pid can be reused by a sandboxed
    # process within the window, so an on-host verdict is never cached.
    _mode(monkeypatch, "log")
    host["on_host"] = True
    for _ in range(3):
        assert (await _call({"X-Internal-Caller": "cli"})).status == 200
    assert host["asked"] == 3


@pytest.mark.asyncio
async def test_enforce_mode_looks_up_every_call(
    monkeypatch: pytest.MonkeyPatch, sel_rows: list, host: dict
) -> None:
    _mode(monkeypatch, "enforce")
    host["on_host"] = True
    for _ in range(2):
        assert (await _call({})).status == 200
    assert host["asked"] == 2


@pytest.mark.asyncio
async def test_enforce_mode_refuses_with_session_required(
    monkeypatch: pytest.MonkeyPatch, sel_rows: list, host: dict
) -> None:
    seen: list = []
    monkeypatch.setattr(token_auth, "_start_now_refused", lambda *a: seen.append(a))
    _mode(monkeypatch, "enforce")
    for _ in range(2):
        resp = await _call({})
        assert resp.status == 403
        assert "session_required" in resp.text
    assert len(seen) == 2  # each refusal reaches the Start now record once
    assert host["asked"] == 2
    assert not token_auth._SESSIONLESS_COUNTS
    assert not token_auth._sessionless_log_last
    rows = [r for r in sel_rows if r["operation"] == "internal_auth.sessionless_caller"]
    assert [r["outcome"] for r in rows] == ["denied", "denied"]


@pytest.mark.asyncio
async def test_a_host_caller_is_admitted_without_a_row(
    monkeypatch: pytest.MonkeyPatch, sel_rows: list, host: dict
) -> None:
    _mode(monkeypatch, "enforce")
    host["on_host"] = True
    resp = await _call({})
    assert resp.status == 200
    assert not [r for r in sel_rows if r["operation"] == "internal_auth.sessionless_caller"]


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["", "dashboard:ui"])
async def test_the_ui_surface_key_names_no_session(
    monkeypatch: pytest.MonkeyPatch, sel_rows: list, host: dict, key: str
) -> None:
    _mode(monkeypatch, "enforce")
    resp = await _call({"X-Session-Key": key})
    assert resp.status == 403
    assert host["asked"] == 1


@pytest.mark.asyncio
async def test_a_call_that_names_its_session_is_not_checked(
    monkeypatch: pytest.MonkeyPatch, sel_rows: list, host: dict
) -> None:
    _mode(monkeypatch, "enforce")
    resp = await _call({"X-Session-Key": "dashboard:s1"})
    assert resp.status == 200
    assert host["asked"] == 0


@pytest.mark.asyncio
async def test_a_platform_without_a_sandbox_refuses_no_host_caller(
    monkeypatch: pytest.MonkeyPatch, sel_rows: list, host: dict
) -> None:
    # Looked up all the same: an app backend is told apart on every platform.
    _mode(monkeypatch, "enforce")
    monkeypatch.setattr(token_auth, "_platform_has_sandbox", lambda: False)
    host["on_host"] = True
    assert not (
        await token_auth.sessionless_internal_call_verdict(
            _request({}), "/api/crons", capability_granted=False
        )
    )[0]
    assert host["asked"] == 1
    assert not [r for r in sel_rows if r["operation"] == "internal_auth.sessionless_caller"]


@pytest.mark.asyncio
async def test_a_capability_grant_is_not_checked(
    monkeypatch: pytest.MonkeyPatch, sel_rows: list, host: dict
) -> None:
    _mode(monkeypatch, "enforce")
    assert not (
        await token_auth.sessionless_internal_call_verdict(
            _request({}), "/api/crons", capability_granted=True
        )
    )[0]
    assert host["asked"] == 0


@pytest.mark.asyncio
async def test_the_window_reopens_after_it_passes(
    monkeypatch: pytest.MonkeyPatch, sel_rows: list, host: dict
) -> None:
    _mode(monkeypatch, "log")
    clock = _Clock()
    for step in (0.0, 1.0, token_auth.LOG_WINDOW_SECS):
        clock.now += step
        await token_auth.sessionless_internal_call_verdict(
            _request({}), "/api/crons", capability_granted=False, clock=clock
        )
    rows = [r for r in sel_rows if r["operation"] == "internal_auth.sessionless_caller"]
    assert len(rows) == 2


@pytest.mark.asyncio
async def test_log_counts_and_timestamps_evict_the_same_oldest_pair(
    monkeypatch: pytest.MonkeyPatch, sel_rows: list, host: dict
) -> None:
    _mode(monkeypatch, "log")
    monkeypatch.setattr(token_auth, "_MAX_TRACKED", 2)
    clock = _Clock()
    for caller in ("kirocrew-dashboard", "kirocrew-crew-log", "kirocrew-debug"):
        assert not (
            await token_auth.sessionless_internal_call_verdict(
                _request({"X-Internal-Caller": caller}),
                "/api/crons",
                capability_granted=False,
                clock=clock,
            )
        )[0]
    assert token_auth._SESSIONLESS_COUNTS == {
        ("kirocrew-crew-log", "/api/crons"): 1,
        ("kirocrew-debug", "/api/crons"): 1,
    }
    assert token_auth._sessionless_log_last == {
        ("kirocrew-crew-log", "/api/crons"): clock.now,
        ("kirocrew-debug", "/api/crons"): clock.now,
    }


@pytest.mark.asyncio
async def test_log_mode_waits_for_every_check_in_a_burst(
    monkeypatch: pytest.MonkeyPatch, sel_rows: list
) -> None:
    # No call is admitted before its own lookup answers, however many are in flight.
    _mode(monkeypatch, "log")
    loop = asyncio.get_running_loop()
    lookups: list[asyncio.Future[bool | str]] = []

    def _lookup(_executor: Any, _func: Any, _request: Any) -> asyncio.Future[bool | str]:
        future: asyncio.Future[bool | str] = loop.create_future()
        lookups.append(future)
        return future

    monkeypatch.setattr(loop, "run_in_executor", _lookup)

    def _check() -> Coroutine[Any, Any, tuple[bool, str]]:
        return token_auth.sessionless_internal_call_verdict(
            _request({"X-Internal-Caller": "kirocrew-dashboard"}),
            "/api/crons",
            capability_granted=False,
        )

    burst = 3 * MAX_INTERNAL_CALLER_WORKERS
    held = [asyncio.ensure_future(_check()) for _ in range(burst)]
    for _ in range(100):
        if len(lookups) == burst:
            break
        await asyncio.sleep(0)
    else:
        pytest.fail(f"held checks started {len(lookups)} lookups")
    assert not any(task.done() for task in held)
    for pending in lookups:
        pending.set_result("probe-app")
    results = await finished(asyncio.gather(*held), "the held checks")
    assert results == [(True, "probe-app")] * burst


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["log", "enforce"])
async def test_an_app_backend_call_is_attributed_to_its_app(
    monkeypatch: pytest.MonkeyPatch, sel_rows: list, host: dict, mode: str
) -> None:
    _mode(monkeypatch, mode)
    host["on_host"] = "probe-app"
    verdict = await token_auth.sessionless_internal_call_verdict(
        _request({}), OWN_PATH, capability_granted=False
    )
    assert verdict == (False, "probe-app")
    rows = [r for r in sel_rows if r["operation"] == "internal_auth.sessionless_caller"]
    assert [(r["outcome"], r["error"]) for r in rows] == [
        ("attributed_to_app", "names no session; app=probe-app")
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["log", "enforce"])
async def test_every_refused_app_backend_call_writes_a_row(
    monkeypatch: pytest.MonkeyPatch, sel_rows: list, host: dict, mode: str
) -> None:
    _mode(monkeypatch, mode)
    host["on_host"] = "probe-app"
    for _ in range(2):
        assert (await _call({})).status == 403
    row = ("denied", "names no session; app=probe-app; not one of its own paths")
    assert _sessionless_rows(sel_rows) == [row] * 2


@pytest.mark.asyncio
async def test_a_failed_lookup_raises(monkeypatch: pytest.MonkeyPatch, sel_rows: list) -> None:
    _mode(monkeypatch, "log")

    def _broken(_request: object) -> bool:
        raise RuntimeError("process table unreadable")

    monkeypatch.setattr(token_auth, "_caller_placement", _broken)
    with pytest.raises(RuntimeError):
        await token_auth.sessionless_internal_call_verdict(
            _request({}), "/api/crons", capability_granted=False
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["log", "enforce"])
async def test_the_check_does_not_wait_behind_a_busy_token_mint_pool(
    monkeypatch: pytest.MonkeyPatch, sel_rows: list, host: dict, mode: str
) -> None:
    # Every mint-pool worker blocked, as a burst of slow peer lookups leaves it: the
    # internal-call check must still answer, or it queues the mint behind it.
    from kiro_crew.executors import _MAX_LOCAL_AUTH_WORKERS, local_auth_executor

    _mode(monkeypatch, mode)
    host["on_host"] = True
    release = threading.Event()
    pool = local_auth_executor()
    blockers = [pool.submit(release.wait) for _ in range(_MAX_LOCAL_AUTH_WORKERS)]
    try:
        refused, _app = await finished(
            token_auth.sessionless_internal_call_verdict(
                _request({}), "/api/crons", capability_granted=False
            ),
            "the check with every mint-pool worker blocked",
        )
    finally:
        release.set()
        for blocker in blockers:
            blocker.result(timeout=30)
    assert refused is False
    assert host["asked"] == 1


class TestTheMode:
    def test_unset_reads_as_log(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from kiro_crew.config import live
        from kiro_crew.config.loader import KiroCrewConfig

        monkeypatch.setattr(live, "snapshot", lambda: None)
        monkeypatch.setattr(KiroCrewConfig, "load", staticmethod(KiroCrewConfig))
        assert token_auth.sessionless_internal_call_mode() == "log"

    def test_enforce_on_disk_holds_before_the_watcher_is_primed(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The boot window: no snapshot yet. The operator's on-disk "enforce" must
        # still apply, not the "log" default.
        from dataclasses import replace

        from kiro_crew.config import live
        from kiro_crew.config.loader import KiroCrewConfig

        base = KiroCrewConfig()
        on_disk = replace(
            base, dashboard=replace(base.dashboard, sessionless_internal_calls="enforce")
        )
        monkeypatch.setattr(live, "snapshot", lambda: None)
        monkeypatch.setattr(KiroCrewConfig, "load", staticmethod(lambda: on_disk))
        assert token_auth.sessionless_internal_call_mode() == "enforce"

    def test_an_unreadable_config_reads_as_log(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from kiro_crew.config import live
        from kiro_crew.config.loader import KiroCrewConfig

        def _unreadable() -> KiroCrewConfig:
            raise OSError("config.json unreadable")

        monkeypatch.setattr(live, "snapshot", lambda: None)
        monkeypatch.setattr(KiroCrewConfig, "load", staticmethod(_unreadable))
        assert token_auth.sessionless_internal_call_mode() == "log"

    @pytest.mark.parametrize("value,expected", [("enforce", "enforce"), ("bogus", "log")])
    def test_the_live_value_is_read(
        self, monkeypatch: pytest.MonkeyPatch, value: str, expected: str
    ) -> None:
        from types import SimpleNamespace

        from kiro_crew.config import live

        cfg = SimpleNamespace(dashboard=SimpleNamespace(sessionless_internal_calls=value))
        monkeypatch.setattr(live, "snapshot", lambda: cfg)
        assert token_auth.sessionless_internal_call_mode() == expected

    def test_the_config_default_is_log(self) -> None:
        from kiro_crew.config.sections_dashboard import DashboardConfig

        assert DashboardConfig().sessionless_internal_calls == "log"


def test_an_unpublished_backend_child_is_placed_as_its_app(monkeypatch: pytest.MonkeyPatch) -> None:
    """A backend still starting or stopping is named by its app, before any host check."""
    from kiro_crew import member_memory_auth
    from kiro_crew.apps import backend
    from kiro_crew.dashboard import token_auth_sessionless

    monkeypatch.setattr(
        member_memory_auth, "_request_peer_pids", lambda *_a: frozenset({UNALLOCATABLE_PID})
    )
    monkeypatch.setattr(
        backend, "spawned_child_app", lambda pid: "booting" if pid == UNALLOCATABLE_PID else None
    )
    host_check = MagicMock(return_value=True)
    monkeypatch.setattr(member_memory_auth, "_verified_host_process", host_check)
    monkeypatch.setattr(token_auth_sessionless, "_still_running", lambda _pid, _start: True)
    assert token_auth_sessionless._caller_placement(MagicMock()) == "booting"
    host_check.assert_not_called()


def _sessionless_rows(sel_rows: list[dict[str, Any]]) -> list[tuple[str, str]]:
    return [
        (r["outcome"], r["error"])
        for r in sel_rows
        if r["operation"] == "internal_auth.sessionless_caller"
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("sandbox", [True, False], ids=["posix", "windows"])
@pytest.mark.parametrize("mode", ["log", "enforce"])
async def test_an_unidentified_caller_is_refused(
    monkeypatch: pytest.MonkeyPatch, sel_rows: list, host: dict, mode: str, sandbox: bool
) -> None:
    _mode(monkeypatch, mode)
    monkeypatch.setattr(token_auth, "_platform_has_sandbox", lambda: sandbox)
    host["on_host"] = None
    for _ in range(2):
        resp = await _call({})
        assert resp.status == 403
    # A refusal is recorded each time, never folded into the log-mode window.
    assert (
        _sessionless_rows(sel_rows)
        == [("denied", "names no session; caller process not identified")] * 2
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["log", "enforce"])
async def test_without_a_sandbox_a_caller_placed_in_an_agent_follows_the_mode(
    monkeypatch: pytest.MonkeyPatch, sel_rows: list, host: dict, mode: str
) -> None:
    # On Windows the host check places an agent job member off the host, as a sandbox
    # does elsewhere: an agent's own session-less call (``cron trigger``) is logged in
    # ``"log"`` mode and refused only in ``"enforce"``.
    _mode(monkeypatch, mode)
    monkeypatch.setattr(token_auth, "_platform_has_sandbox", lambda: False)
    host["on_host"] = False
    assert (await _call({})).status == (403 if mode == "enforce" else 200)
    outcome = "denied" if mode == "enforce" else "would_deny"
    assert [row[0] for row in _sessionless_rows(sel_rows)] == [outcome]


@pytest.mark.asyncio
async def test_an_app_backend_writes_one_row_per_window(
    monkeypatch: pytest.MonkeyPatch, sel_rows: list, host: dict
) -> None:
    _mode(monkeypatch, "log")
    host["on_host"] = "probe-app"
    clock = _Clock()
    for step in (0.0, 1.0, token_auth.LOG_WINDOW_SECS):
        clock.now += step
        assert await token_auth.sessionless_internal_call_verdict(
            _request({}), OWN_PATH, capability_granted=False, clock=clock
        ) == (False, "probe-app")
    assert [outcome for outcome, _ in _sessionless_rows(sel_rows)] == ["attributed_to_app"] * 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode,unix,verified,refused",
    [
        ("enforce", True, False, True),
        ("enforce", True, True, False),
        ("enforce", False, False, False),
        ("log", True, False, False),
    ],
)
async def test_enforce_asks_the_host_check_about_a_backend_on_a_unix_socket(
    monkeypatch: pytest.MonkeyPatch,
    sel_rows: list,
    host: dict,
    mode: str,
    unix: bool,
    verified: bool,
    refused: bool,
) -> None:
    """The pid a unix socket names may be a later process's, so its app is not enough."""
    _mode(monkeypatch, mode)
    host["on_host"] = "probe-app"
    monkeypatch.setattr(token_auth, "_caller_on_host", lambda _r: verified)
    monkeypatch.setattr(token_auth, "request_is_unix_socket", lambda _r: unix)
    verdict = await token_auth.sessionless_internal_call_verdict(
        _request({}), OWN_PATH, capability_granted=False
    )
    assert verdict == ((True, "") if refused else (False, "probe-app"))
    expected = "denied" if refused else "attributed_to_app"
    assert [outcome for outcome, _ in _sessionless_rows(sel_rows)] == [expected]


@pytest.mark.parametrize(
    "owners,apps,on_host,expected",
    [
        ((), {}, True, None),
        ((PID_A,), {}, True, True),
        ((PID_A,), {}, False, False),
        ((PID_A, PID_B), {}, True, True),
        ((PID_A, PID_B), {PID_B: "probe-app"}, True, "probe-app"),
        ((PID_A, PID_B), {PID_A: "probe-app", PID_B: "probe-app"}, True, "probe-app"),
        ((PID_A, PID_B), {PID_A: "one", PID_B: "two"}, True, None),
        ((os.getpid(), PID_B), {PID_B: "probe-app"}, True, True),
    ],
)
def test_the_placement_of_every_owner_of_the_connection(
    monkeypatch: pytest.MonkeyPatch,
    owners: tuple[int, ...],
    apps: dict[int, str],
    on_host: bool,
    expected: bool | str | None,
) -> None:
    from kiro_crew import member_memory_auth
    from kiro_crew.apps import backend
    from kiro_crew.dashboard import token_auth_sessionless

    monkeypatch.setattr(member_memory_auth, "_request_peer_pids", lambda *_a: frozenset(owners))
    monkeypatch.setattr(member_memory_auth, "_verified_host_process", lambda _pid: on_host)
    monkeypatch.setattr(backend, "spawned_child_app", apps.get)
    monkeypatch.setattr(token_auth_sessionless, "_still_running", lambda _pid, _start: True)
    request = MagicMock(transport=_Connection(("127.0.0.1", 1), ("127.0.0.1", 2)))
    assert token_auth_sessionless._caller_placement(request) == expected


def test_a_peer_read_that_fails_leaves_the_caller_unidentified(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew import member_memory_auth
    from kiro_crew.dashboard import token_auth_sessionless

    monkeypatch.setattr(member_memory_auth, "_request_peer_pids", MagicMock(side_effect=OSError))
    request = MagicMock(transport=_Connection(("127.0.0.1", 1), ("127.0.0.1", 2)))
    assert token_auth_sessionless._caller_placement(request) is None


def test_an_attribution_read_that_fails_leaves_the_caller_unidentified(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A process that may be an app's is never placed on the host."""
    from kiro_crew import member_memory_auth
    from kiro_crew.apps import backend
    from kiro_crew.dashboard import token_auth_sessionless

    monkeypatch.setattr(member_memory_auth, "_request_peer_pids", lambda *_a: frozenset({PID_A}))
    monkeypatch.setattr(member_memory_auth, "_verified_host_process", lambda _pid: True)
    monkeypatch.setattr(backend, "spawned_child_app", MagicMock(side_effect=OSError))
    request = MagicMock(transport=_Connection(("127.0.0.1", 1), ("127.0.0.1", 2)))
    assert token_auth_sessionless._caller_placement(request) is None


@pytest.mark.parametrize("app", ["", "probe-app"])
@pytest.mark.parametrize("after", [None, "reused"])
def test_a_caller_that_exits_before_it_is_placed_is_unidentified(
    monkeypatch: pytest.MonkeyPatch, app: str, after: str | None
) -> None:
    """An answer about the pid, an app's name or no match, is not one about who left it."""
    from kiro_crew import member_memory_auth
    from kiro_crew.apps import backend
    from kiro_crew.dashboard import token_auth_sessionless

    start_ids: dict[int, str | None] = {PID_A: "first"}

    def lookup(pid: int) -> str:
        start_ids[pid] = after
        return app

    monkeypatch.setattr(member_memory_auth, "_request_peer_pids", lambda *_a: frozenset({PID_A}))
    monkeypatch.setattr(member_memory_auth, "_verified_host_process", lambda _pid: True)
    monkeypatch.setattr(backend, "spawned_child_app", lookup)
    pc = token_auth_sessionless.platform_compat
    monkeypatch.setattr(pc, "get_process_start_id", start_ids.get)
    monkeypatch.setattr(pc, "pid_liveness", lambda _pid: pc.PID_ALIVE)
    monkeypatch.setattr(pc, "pid_is_zombie", lambda _pid: False)
    request = MagicMock(transport=_Connection(("127.0.0.1", 1), ("127.0.0.1", 2)))
    assert token_auth_sessionless._caller_placement(request) is None


@pytest.mark.parametrize("reused_at", ["start_id", "lookup"])
@pytest.mark.parametrize("later", ["other-app", ""])
def test_a_pid_taken_by_another_process_names_neither(
    monkeypatch: pytest.MonkeyPatch, reused_at: str, later: str
) -> None:
    """The caller exits and its pid goes to another app's process, or to a host one."""
    from kiro_crew import member_memory_auth
    from kiro_crew.apps import backend
    from kiro_crew.dashboard import token_auth_sessionless

    reused: list[str] = []

    def start_id(_pid: int) -> str:
        if reused_at == "start_id":
            reused.append(reused_at)
        return "second" if reused else "first"

    def lookup(_pid: int) -> str:
        reused.append("lookup")
        return later

    def owners(*_a: Any) -> frozenset[int]:
        return frozenset() if reused else frozenset({PID_A})

    pc = token_auth_sessionless.platform_compat
    monkeypatch.setattr(member_memory_auth, "_request_peer_pids", owners)
    monkeypatch.setattr(member_memory_auth, "_verified_host_process", lambda _pid: True)
    monkeypatch.setattr(backend, "spawned_child_app", lookup)
    monkeypatch.setattr(pc, "get_process_start_id", start_id)
    monkeypatch.setattr(pc, "pid_liveness", lambda _pid: pc.PID_ALIVE)
    monkeypatch.setattr(pc, "pid_is_zombie", lambda _pid: False)
    request = MagicMock(transport=_Connection(("127.0.0.1", 1), ("127.0.0.1", 2)))
    assert token_auth_sessionless._caller_placement(request) is None
    assert reused[0] == reused_at


@pytest.mark.parametrize("after", [None, "reused"])
@pytest.mark.parametrize("on_host", [True, False])
def test_a_caller_that_exits_during_the_host_check_is_unidentified(
    monkeypatch: pytest.MonkeyPatch, on_host: bool, after: str | None
) -> None:
    """The host check's answer counts only for a process that is still the caller after it."""
    from kiro_crew import member_memory_auth
    from kiro_crew.apps import backend
    from kiro_crew.dashboard import token_auth_sessionless

    start_ids: dict[int, str | None] = {PID_A: "first"}

    def host_check(pid: int) -> bool:
        start_ids[pid] = after
        return on_host

    pc = token_auth_sessionless.platform_compat
    monkeypatch.setattr(member_memory_auth, "_request_peer_pids", lambda *_a: frozenset({PID_A}))
    monkeypatch.setattr(member_memory_auth, "_verified_host_process", host_check)
    monkeypatch.setattr(backend, "spawned_child_app", lambda _pid: None)
    monkeypatch.setattr(pc, "get_process_start_id", start_ids.get)
    monkeypatch.setattr(pc, "pid_liveness", lambda _pid: pc.PID_ALIVE)
    monkeypatch.setattr(pc, "pid_is_zombie", lambda _pid: False)
    request = MagicMock(transport=_Connection(("127.0.0.1", 1), ("127.0.0.1", 2)))
    assert token_auth_sessionless._caller_placement(request) is None


@pytest.mark.parametrize("app", ["", "probe-app"])
def test_an_owner_that_exits_is_not_left_out_of_the_placement(
    monkeypatch: pytest.MonkeyPatch, app: str
) -> None:
    """The owners that remain, the host's or an app's, do not answer for the one that left."""
    from kiro_crew import member_memory_auth
    from kiro_crew.apps import backend
    from kiro_crew.dashboard import token_auth_sessionless

    pc = token_auth_sessionless.platform_compat
    monkeypatch.setattr(pc, "get_tcp_peer_pids", lambda *_a: frozenset({PID_A, PID_B}))
    monkeypatch.setattr(pc, "get_process_start_id", {PID_A: "first"}.get)
    monkeypatch.setattr(pc, "pid_liveness", lambda _pid: pc.PID_ALIVE)
    monkeypatch.setattr(pc, "pid_is_zombie", lambda _pid: False)
    monkeypatch.setattr(member_memory_auth, "_verified_host_process", lambda _pid: True)
    monkeypatch.setattr(backend, "spawned_child_app", {PID_A: app, PID_B: ""}.get)
    request = _request({})
    request.transport = _Connection(("127.0.0.1", 1), ("127.0.0.1", 2))
    assert token_auth_sessionless._caller_placement(request) is None


class _Connection(asyncio.BaseTransport):
    """An accepted loopback connection, as the peer lookup reads it."""

    def __init__(self, server: tuple[str, int], client: tuple[str, int]) -> None:
        super().__init__({"sockname": server, "peername": client})


@pytest.fixture
def loopback() -> Any:
    """``(request transport, caller's socket)`` of a real accepted loopback connection."""
    with socket.create_server(("127.0.0.1", 0)) as listener:
        with socket.create_connection(listener.getsockname()) as caller:
            accepted, _ = listener.accept()
            with accepted:
                yield _Connection(accepted.getsockname(), accepted.getpeername()), caller


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["log", "enforce"])
async def test_this_process_calling_itself_is_admitted(
    monkeypatch: pytest.MonkeyPatch, sel_rows: list, loopback: Any, mode: str
) -> None:
    """The gateway's own calls, and any host process with a connection of its own."""
    _mode(monkeypatch, mode)
    monkeypatch.setattr("kiro_crew.member_memory_auth._verified_host_process", lambda _p: True)
    request = _request({})
    request.transport = loopback[0]
    verdict = await token_auth.sessionless_internal_call_verdict(
        request, "/api/crons", capability_granted=False
    )
    assert verdict == (False, "")
    assert _sessionless_rows(sel_rows) == []


@pytest.mark.asyncio
async def test_a_real_caller_is_placed_until_it_exits(
    monkeypatch: pytest.MonkeyPatch, sel_rows: list, loopback: Any
) -> None:
    """One child process, followed from a connection it shares to its exit.

    Both owners of a shared connection are read (Linux): an app's stays that app's, and a
    host process that is spawning a child is still a host process. A caller that ends
    during the lookup keeps its start id and is unidentified. The owner remembered for the
    connection's first request never stands in for the owners it has now.
    """
    import subprocess

    from kiro_crew import member_memory_auth, platform_compat
    from kiro_crew.apps import backend
    from kiro_crew.dashboard import token_auth_sessionless
    from kiro_crew.testing.wait import wait_until

    linux = sys.platform == "linux"
    # The gateway is some other process here: its own connections are always its own.
    monkeypatch.setattr(token_auth, "os", MagicMock(wraps=os, getpid=lambda: 0))
    monkeypatch.setattr(member_memory_auth, "_verified_host_process", lambda _p: True)
    transport, caller = loopback
    request = _request({})
    request.transport = transport
    child = subprocess.Popen(
        [sys.executable, "-c", "import sys; sys.stdin.read()"],
        stdin=subprocess.PIPE,
        pass_fds=[caller.fileno()] if linux else (),
    )
    try:
        start_id = platform_compat.get_process_start_id(child.pid)
        assert start_id and child.stdin is not None
        if linux:
            own_start = platform_compat.get_process_start_id(os.getpid())
            member_memory_auth._TCP_PEER_BY_TRANSPORT[transport] = (os.getpid(), own_start)
            owners = frozenset({os.getpid(), child.pid})
            assert member_memory_auth._request_peer_pids(request) == owners
            asked = frozenset({child.pid, UNALLOCATABLE_PID})
            assert member_memory_auth._request_peer_pids(request, asked) == {child.pid}
            for mode in ("log", "enforce"):
                _mode(monkeypatch, mode)
                for app in ("probe-app", ""):
                    monkeypatch.setattr(
                        backend, "spawned_child_app", {child.pid: app, os.getpid(): ""}.get
                    )
                    assert await token_auth.sessionless_internal_call_verdict(
                        request, OWN_PATH, capability_granted=False
                    ) == (False, app)

        exited: list[int] = []

        def exits(pid: int) -> None:
            child.stdin.close()
            if sys.platform == "win32":
                child.wait(timeout=FALLBACK_TIMEOUT_SECS)
            else:  # Not reaped: ``wait`` would free the pid.
                wait_until(lambda: platform_compat.pid_is_zombie(pid))
            exited.append(pid)

        with monkeypatch.context() as only_child:
            only_child.setattr(
                member_memory_auth, "_request_peer_pids", lambda *_a: frozenset({child.pid})
            )
            for lookup, expected in ((lambda _pid: None, True), (exits, None)):
                only_child.setattr(backend, "spawned_child_app", lookup)
                placed = await asyncio.to_thread(token_auth_sessionless._caller_placement, request)
                assert placed is expected
        # Checked out here: the lookup answers None for any exception raised inside it.
        assert exited == [child.pid]
        assert platform_compat.get_process_start_id(child.pid) == start_id

        if linux:
            member_memory_auth._TCP_PEER_BY_TRANSPORT[transport] = (child.pid, start_id)
            assert member_memory_auth._request_peer_pids(request) == {os.getpid()}
    finally:
        child.kill()
        child.wait(timeout=FALLBACK_TIMEOUT_SECS)
        if child.stdin is not None:
            child.stdin.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["log", "enforce"])
@pytest.mark.parametrize("sandbox", [True, False], ids=["posix", "windows"])
async def test_a_connection_with_no_readable_owner_is_refused(
    monkeypatch: pytest.MonkeyPatch, sel_rows: list, loopback: Any, mode: str, sandbox: bool
) -> None:
    from kiro_crew import platform_compat

    _mode(monkeypatch, mode)
    monkeypatch.setattr(token_auth, "_platform_has_sandbox", lambda: sandbox)
    monkeypatch.setattr(platform_compat, "get_tcp_peer_pid", lambda *_a: None)
    lookups: list[tuple[Any, ...]] = []

    def _no_owner(*endpoints: Any) -> frozenset[int]:
        lookups.append(endpoints)
        return frozenset()

    monkeypatch.setattr(platform_compat, "get_tcp_peer_pids", _no_owner)
    request = _request({})
    request.transport = loopback[0]
    mw = token_auth.token_auth_middleware(internal_paths=INTERNAL, internal_secret=SECRET)
    assert (await mw(request, _ok)).status == 403
    assert _sessionless_rows(sel_rows) == [
        ("denied", "names no session; caller process not identified")
    ]
    # One reading, never a rescan.
    assert len(lookups) == 1
