"""What waits for a starting app's backend to answer, and what it reads afterwards.

An app's start ends with its backend spawned, and the backend can need seconds more
before it answers. A caller that needs the backend waits for its first health verdict,
bounded, and only then reads what may change while it waited: whether the app is still
enabled, and what it was granted. The backend is a record in the process table; the test
gives the verdict by hand.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from app_boot_helpers import APP, Start, row, silent_backend, start_over

from kiro_crew.apps import backend, boot_start, job_routes, routes, routes_proxy
from kiro_crew.dashboard.handlers import source_providers
from kiro_crew.testing.wait import async_wait_until, await_until, until_parked


class _Clock:
    """The clock ``boot_start`` measures its waits with. It moves when the test says so."""

    def __init__(self) -> None:
        self.now = 100.0
        self.naps = 0
        self.on_nap: dict[int, Any] = {}

    def monotonic(self) -> float:
        return self.now

    def sleep(self, secs: float) -> None:
        self.now += secs
        self.naps += 1
        self.on_nap.get(self.naps, lambda: None)()


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    clock = _Clock()
    monkeypatch.setattr(boot_start, "time", clock)
    return clock


@pytest.fixture
def asks(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """Every answer a wait got about a backend, so a test can tell it is still held."""
    seen: list[bool] = []
    has_verdict = boot_start._has_verdict

    def _asked(name: str, **kwargs: Any) -> bool:
        seen.append(has_verdict(name, **kwargs))
        return seen[-1]

    monkeypatch.setattr(boot_start, "_has_verdict", _asked)
    monkeypatch.setattr(boot_start, "_POLL_SECS", 0)
    return seen


async def _held(asks: list[bool], task: asyncio.Task[Any]) -> None:
    before = len(asks)
    await async_wait_until(lambda: len(asks) > before + 1 or task.done())
    assert not task.done() and asks[-1] is False


@pytest.fixture
def proxied(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """What the proxy reads: the app's switch, and each port lookup it went on to."""
    seen = SimpleNamespace(enabled=True, resolved=[])
    monkeypatch.setattr(routes, "is_app_enabled", lambda _n: seen.enabled)
    monkeypatch.setattr(routes, "get_app_manifest", lambda _n: None)
    monkeypatch.setattr(
        routes_proxy, "_resolve_app_backend_url", lambda n: seen.resolved.append(n) or None
    )
    return seen


def _proxy() -> asyncio.Task[web.StreamResponse]:
    request = make_mocked_request(
        "GET", f"/apps/{APP}/api/items", match_info={"name": APP, "path": "items"}
    )
    return asyncio.create_task(routes_proxy.handle_app_api_proxy(request))


# ── how long ─────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_proxied_request_waits_until_the_backend_answers(
    monkeypatch: pytest.MonkeyPatch, asks: list[bool], proxied: SimpleNamespace
) -> None:
    """The spawn settled and the start is over, but nothing listens yet: a request let
    through now would be told that the app has no backend."""
    record = silent_backend(monkeypatch)
    await Start().begin(APP).finish()
    asked = _proxy()
    await _held(asks, asked)
    assert proxied.resolved == []
    record.healthy = True
    await await_until(asked)
    assert proxied.resolved == [APP]


@pytest.mark.asyncio
async def test_a_backend_that_is_late_gets_a_retryable_503_until_it_is_given_up_on(
    monkeypatch: pytest.MonkeyPatch, clock: _Clock, asks: list[bool], proxied: SimpleNamespace
) -> None:
    silent_backend(monkeypatch)
    await Start().begin(APP).finish()
    asked = _proxy()
    await _held(asks, asked)
    clock.now += boot_start.START_WAIT_SECS
    late = await await_until(asked)
    assert isinstance(late, web.Response) and late.text is not None
    assert (late.status, json.loads(late.text)["code"]) == (503, "app_starting")
    assert late.headers["Retry-After"] == str(boot_start.RETRY_AFTER_SECS)
    assert proxied.resolved == []
    clock.now += boot_start._VERDICT_WAIT_SECS
    assert (await await_until(_proxy())).status == 502, "it is one that does not answer now"


@pytest.mark.asyncio
@pytest.mark.parametrize("port", ["9150", "auto"])
async def test_a_fixed_port_is_reached_once_its_backend_answers_anything(
    monkeypatch: pytest.MonkeyPatch, asks: list[bool], proxied: SimpleNamespace, port: str
) -> None:
    """Its health path may sit behind its own sign-in or be missing, and it never gets
    healthy. The proxy dials such a port from the manifest, so it has one to go to; a
    backend on an automatic port is reached only once it is healthy."""
    record = silent_backend(monkeypatch)
    start = Start()
    boot_start.arm([row(APP, backend={"entryPoint": "server.py", "port": port})])
    boot_start.begin(start.spawn, start.load)
    await start.finish()
    asked = _proxy()
    await _held(asks, asked)
    record.answered = True
    if port == "auto":
        await _held(asks, asked)
        record.healthy = True
    await await_until(asked)
    assert proxied.resolved == [APP]


@pytest.mark.asyncio
async def test_a_backend_that_failed_its_startup_poll_is_not_waited_for(
    monkeypatch: pytest.MonkeyPatch, proxied: SimpleNamespace
) -> None:
    silent_backend(monkeypatch).mcp_healthy = False
    await Start().begin(APP).finish()
    assert (await await_until(_proxy())).status == 502
    assert proxied.resolved == [APP]


@pytest.mark.asyncio
async def test_a_backend_restarted_after_it_was_up_is_not_a_starting_one(
    monkeypatch: pytest.MonkeyPatch, proxied: SimpleNamespace
) -> None:
    """The first verdict ends the start. A later crash and restart is the supervisor's,
    and a request meets it the way it always does."""
    silent_backend(monkeypatch).healthy = True
    await Start().begin(APP).finish()
    assert not boot_start.is_starting(APP, backend=True)
    silent_backend(monkeypatch)
    assert not boot_start.is_starting(APP, backend=True)


def test_a_memory_provider_call_waits_for_the_backend_inside_its_own_deadline(
    monkeypatch: pytest.MonkeyPatch, clock: _Clock
) -> None:
    """The first chat after a start can ask before the provider's backend answers."""
    record = silent_backend(monkeypatch)
    start = boot_start.AppStart([APP])
    monkeypatch.setattr(boot_start, "_current", start)
    clock.on_nap = {2: lambda: start.end(APP), 4: lambda: setattr(record, "healthy", True)}
    assert boot_start.block_until_started(APP, 5.0) is True
    assert clock.naps == 4
    late = boot_start.AppStart(["late", "never"])
    monkeypatch.setattr(boot_start, "_current", late)
    silent_backend(monkeypatch, "late")
    late.end("late")
    asked = clock.now
    assert boot_start.block_until_started("late", 1.0) is False
    assert boot_start.block_until_started("never", 1.0) is False
    assert clock.now - asked == pytest.approx(2.0, abs=4 * boot_start._POLL_SECS)
    assert boot_start.block_until_started("another-app", 1.0) is True


@pytest.mark.asyncio
async def test_a_memory_provider_call_starts_the_provider_s_app(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The call runs on a worker thread, and the app starts on the gateway's loop."""
    start = Start().begin(APP, "nobody-asks")
    asked = asyncio.create_task(
        asyncio.to_thread(boot_start.block_until_started, APP, 3600.0)  # flake-ok: not waited out
    )
    await until_parked(start.spawn_may_end)
    start.let_go()
    assert await await_until(asked) is True
    assert start.loads == [APP]


@pytest.mark.asyncio
async def test_a_job_waits_for_its_app_s_backend_too(
    monkeypatch: pytest.MonkeyPatch, asks: list[bool]
) -> None:
    """It would otherwise run against a backend that is not up."""
    record = silent_backend(monkeypatch)
    await Start().begin(APP).finish()
    job = asyncio.create_task(boot_start.bring_up_for_job(APP))
    await _held(asks, job)
    record.healthy = True
    assert await await_until(job) is True


# ── what is read afterwards ──────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_an_app_turned_off_during_the_wait_gets_no_signed_request(
    proxied: SimpleNamespace,
) -> None:
    """``kirocrew app disable`` in another process. Its backend was never spawned, so a
    fixed port it declares belongs to whoever took it."""
    start = Start().begin(APP)
    asked = _proxy()
    await until_parked(start_over())
    proxied.enabled = False
    start.let_go()
    refused = await await_until(asked)
    assert isinstance(refused, web.Response) and refused.text is not None
    assert (refused.status, json.loads(refused.text)["code"]) == (403, "app_not_enabled")
    assert proxied.resolved == []


@pytest.mark.asyncio
async def test_a_job_route_reads_the_switch_and_the_grant_after_the_wait(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    granted = {"answer": (True, True)}
    monkeypatch.setattr(job_routes, "_enabled_and_permitted", lambda _n: granted["answer"])
    monkeypatch.setattr(job_routes, "_audit", lambda *_a, **_kw: None)
    monkeypatch.setattr(source_providers, "is_owner_dashboard_request", lambda _r: True)
    monkeypatch.setattr(
        job_routes, "get_sdk", lambda _n: pytest.fail("reached the job runtime of a disabled app")
    )
    request = make_mocked_request("GET", f"/api/apps/{APP}/_jobs/active", match_info={"app": APP})
    start = Start().begin(APP)
    asked = asyncio.create_task(job_routes._guarded(AsyncMock())(request))
    await until_parked(start_over())
    granted["answer"] = (False, False)
    start.let_go()
    refused = await await_until(asked)
    assert isinstance(refused, web.Response) and refused.text is not None
    assert (refused.status, json.loads(refused.text)["code"]) == (403, "app_disabled")


@pytest.mark.asyncio
async def test_a_web_origin_reads_the_switch_after_the_wait(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.apps import app_web_origin, manager

    enabled = {APP: True}
    monkeypatch.setattr(
        manager,
        "get_app_manifest",
        lambda _n: SimpleNamespace(backend=SimpleNamespace(webOrigin=1)),
    )
    monkeypatch.setattr(manager, "is_app_enabled", enabled.__getitem__)
    monkeypatch.setattr(backend, "get_app_backend_port", lambda _n: 9123)
    start = Start().begin(APP)
    asked = asyncio.create_task(app_web_origin._backend_port(APP))
    await until_parked(start_over())
    enabled[APP] = False
    start.let_go()
    assert await await_until(asked) is None


@pytest.mark.asyncio
async def test_a_tool_call_is_resolved_again_after_the_wait(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The owner's approval of a third-party tool can go while the call waits."""
    from kiro_crew.dashboard.handlers import app_agent_tools as handler

    tool = SimpleNamespace(
        app=APP, route="tools/x", third_party=False, decl=SimpleNamespace(strict_session=False)
    )
    resolve = MagicMock(side_effect=[(tool, True, True), (None, False, False)])
    monkeypatch.setattr(handler, "_resolve", resolve)
    monkeypatch.setattr(handler.app_agent_tools, "build_tool_schema", lambda _t: {})
    monkeypatch.setattr(handler, "validate_tool_args", lambda args, _schema: args)
    request = make_mocked_request("POST", "/api/app-tools/call")
    request["internal_auth"] = True
    monkeypatch.setattr(
        type(request), "json", AsyncMock(return_value={"tool": "x", "arguments": {}})
    )
    start = Start().begin(APP)
    asked = asyncio.create_task(handler.api_app_agent_tool_call(request))
    await until_parked(start_over())
    start.let_go()
    refused = await await_until(asked)
    assert isinstance(refused, web.Response) and refused.text is not None
    assert (refused.status, json.loads(refused.text)["code"]) == (404, "unknown_tool")


@pytest.mark.asyncio
async def test_a_frame_s_grant_is_read_again_after_the_wait(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The dashboard mints a frame as soon as it opens, and the owner can revoke the point
    it was minted for while its first fetch waits for the app."""
    from kiro_crew.apps import app_frame

    monkeypatch.setattr(app_frame, "_capability_point", lambda *_a: ("linkPreviews", "p"))
    entries = MagicMock(side_effect=[("frame.js", True), None])
    monkeypatch.setattr(app_frame, "_point_entry", entries)
    request = make_mocked_request(
        "GET",
        f"{app_frame.FETCH_PREFIX}{APP}/items",
        headers={app_frame.CAPABILITY_HEADER: "c"},
        match_info={"name": APP, "path": "items"},
    )
    start = Start().begin(APP)
    asked = asyncio.create_task(app_frame.handle_app_frame_fetch(request))
    await until_parked(start_over())
    start.let_go()
    refused = await await_until(asked)
    assert isinstance(refused, web.Response) and refused.text is not None
    assert (refused.status, json.loads(refused.text)["code"]) == (401, "capability_invalid")
