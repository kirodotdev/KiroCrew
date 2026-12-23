"""A new owner-enable marker restarts the backend this gateway started.

A backend spawned while the app holds no owner-enable marker has no
``KIROCREW_GATEWAY_ORIGIN`` (``apps/backend.py``, from #38807). Whatever writes the marker, an enable, a
registration or the owner's yes on a grant card, goes through ``grant_host_exec``, which
restarts a backend the gateway itself started, so the new spawn gets the origin. The stop
is bound to the record it inspected, and a listener the gateway only adopted is left alone.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer
from apps_routes_coverage_helpers import APP, _install, _make_app, _setup_env

import kiro_crew.apps.backend as backend_mod
import kiro_crew.apps.routes as routes_mod
from kiro_crew.apps.backend_runtime import tracking
from kiro_crew.apps.host_exec_grants import grant_host_exec, host_exec_granted, revoke_host_exec
from kiro_crew.testing.ids import UNALLOCATABLE_PID

#: What the stop spy was asked to keep tracked on a refusal, and what it answers.
stop_kwargs: list[Any] = []
stop_result: list[bool] = [True]


def _spy_lifecycle(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, bool, Any]]:
    """Record each backend stop/start: the marker at that moment and the ``_expected`` record."""
    calls: list[tuple[str, bool, Any]] = []
    stop_kwargs.clear()
    stop_result[0] = True
    # A gateway on the loopback address, so a spawn has an origin to carry.
    monkeypatch.setenv("KIROCREW_BOUND_PORT", "8123")
    monkeypatch.delenv("KIROCREW_BOUND_HOST", raising=False)

    def stop(name: str, *, _expected: Any = None, _retry_if_serving: Any = None) -> bool:
        calls.append(("stop", host_exec_granted(name), _expected))
        stop_kwargs.append(_retry_if_serving)
        return stop_result[0]

    def start(name: str) -> None:
        calls.append(("start", host_exec_granted(name), None))

    for module in (routes_mod, backend_mod):
        monkeypatch.setattr(module, "stop_app_backend", stop)
        monkeypatch.setattr(module, "start_app_backend", start)
    return calls


def _gateway_started(monkeypatch: pytest.MonkeyPatch) -> tracking.AppProcess:
    record = tracking.AppProcess(app_name=APP, port=4321, proc=SimpleNamespace(pid=UNALLOCATABLE_PID))  # type: ignore[arg-type]
    monkeypatch.setitem(tracking._processes, APP, record)
    return record


async def _enable(client: TestClient) -> None:
    resp = await client.post(f"/api/apps/{APP}/enable")
    assert resp.status == 200, await resp.text()


@pytest.mark.asyncio
async def test_re_enable_that_mints_the_marker_restarts_the_backend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_env(tmp_path, monkeypatch)
    _install(tmp_path)
    calls = _spy_lifecycle(monkeypatch)
    async with TestClient(TestServer(_make_app(dashboard_user="owner"))) as client:
        await _enable(client)
        # An app enabled before the marker existed: enabled on record, no marker.
        revoke_host_exec(APP)
        assert not host_exec_granted(APP)
        record = _gateway_started(monkeypatch)
        calls.clear()

        await _enable(client)

    # Stopped (bound to the record inspected) and started with the marker already in
    # place, so the new spawn gets the gateway origin; the route then starts it once more.
    assert [(kind, marker) for kind, marker, _ in calls] == [
        ("stop", True),
        ("start", True),
        ("start", True),
    ]
    assert calls[0][2] is record


@pytest.mark.asyncio
async def test_re_enable_with_the_marker_already_present_does_not_restart_the_backend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_env(tmp_path, monkeypatch)
    _install(tmp_path)
    calls = _spy_lifecycle(monkeypatch)
    async with TestClient(TestServer(_make_app(dashboard_user="owner"))) as client:
        await _enable(client)
        assert host_exec_granted(APP)
        _gateway_started(monkeypatch)
        calls.clear()

        await _enable(client)

    assert [(kind, marker) for kind, marker, _ in calls] == [("start", True)]


@pytest.mark.asyncio
async def test_re_enable_leaves_an_adopted_listener_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A listener the gateway only adopted is not its process: no stop, the spawn reuses it."""
    _setup_env(tmp_path, monkeypatch)
    _install(tmp_path)
    calls = _spy_lifecycle(monkeypatch)
    async with TestClient(TestServer(_make_app(dashboard_user="owner"))) as client:
        await _enable(client)
        revoke_host_exec(APP)
        adopted = tracking.AppProcess(app_name=APP, port=4321, proc=None, adopted_pids=[4242])
        monkeypatch.setitem(tracking._processes, APP, adopted)
        calls.clear()

        await _enable(client)

    assert [kind for kind, _marker, _ in calls] == ["start"]


def test_a_marker_from_a_grant_card_restarts_the_backend_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every writer of the marker is covered, not only the enable route."""
    _setup_env(tmp_path, monkeypatch)
    _install(tmp_path)
    calls = _spy_lifecycle(monkeypatch)
    record = _gateway_started(monkeypatch)

    assert grant_host_exec(APP)

    assert [kind for kind, _marker, _ in calls] == ["stop", "start"]
    assert calls[0][2] is record
    calls.clear()
    assert grant_host_exec(APP)  # the marker stood already: nothing restarts
    assert calls == []


def test_no_record_means_no_stop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Nothing of this gateway's runs: there is nothing to stop, and nothing is started."""
    _setup_env(tmp_path, monkeypatch)
    _install(tmp_path)
    calls = _spy_lifecycle(monkeypatch)
    monkeypatch.delitem(tracking._processes, APP, raising=False)

    assert grant_host_exec(APP)

    assert calls == []


def test_a_refused_stop_starts_no_second_backend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The stop is asked to keep the record tracked on refusal, and nothing starts beside it."""
    _setup_env(tmp_path, monkeypatch)
    _install(tmp_path)
    calls = _spy_lifecycle(monkeypatch)
    stop_result[0] = False
    _gateway_started(monkeypatch)

    assert grant_host_exec(APP)

    assert [kind for kind, _marker, _ in calls] == ["stop"]
    assert stop_kwargs and stop_kwargs[0]  # a health path: tracking is kept on a refusal


def test_a_backend_still_starting_is_left_to_its_own_spawn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A spawn in flight re-reads the marker before it publishes; the grant does not wait for it."""
    _setup_env(tmp_path, monkeypatch)
    _install(tmp_path)
    calls = _spy_lifecycle(monkeypatch)
    monkeypatch.setitem(tracking._processes, APP, tracking.AppProcess(app_name=APP, starting=True))
    waited: list[str] = []
    monkeypatch.setattr(
        tracking, "_await_inflight_spawn", lambda name, *_a, **_k: waited.append(name)
    )

    assert grant_host_exec(APP)

    assert calls == []
    assert waited == []  # it did not wait out an in-flight spawn


def test_no_gateway_origin_means_the_marker_is_written_and_nothing_restarts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A gateway bound to a specific interface gives no origin: a restart would buy nothing."""
    _setup_env(tmp_path, monkeypatch)
    _install(tmp_path)
    calls = _spy_lifecycle(monkeypatch)
    monkeypatch.setenv("KIROCREW_BOUND_HOST", "10.0.0.5")
    _gateway_started(monkeypatch)

    assert grant_host_exec(APP)

    assert host_exec_granted(APP)
    assert calls == []
