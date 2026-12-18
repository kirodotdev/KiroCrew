"""The SSM and tailnet-direct listeners come back after a failed accept on Windows.

Both are plain ``TCPSite``s, and on Windows one failed ``accept()`` makes the
proactor loop close a LISTEN socket for good (``kiro_crew.dashboard.listener_guard``).
``listener_claims._arm_feature_listener_guards`` gives each a ``ListenerGuard``.

The proactor's two effects are reproduced on every platform: the site's asyncio
``Server`` is closed, so nothing listens on the port, and the loop's exception
handler receives the ``Accept failed on a socket`` report. Windows is selected by
patching ``platform_compat.IS_WINDOWS``, the flag the arming reads.
"""

from __future__ import annotations

import asyncio
import errno
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web

from kiro_crew.dashboard import server as srv
from kiro_crew.dashboard import ssm_gate, tailnet_direct
from kiro_crew.dashboard.listener_guard import ACCEPT_FAILED_MESSAGE, ListenerGuard
from kiro_crew.shared_crew import ssm
from kiro_crew.testing.wait import async_wait_until


async def _ok(_request: web.Request) -> web.Response:
    return web.Response(text="ok")


def _app() -> web.Application:
    app = web.Application()
    app.router.add_get("/", _ok)
    return app


async def _answers(port: int) -> bool:
    """Whether something accepts a TCP connection on ``127.0.0.1:<port>``."""
    try:
        _reader, writer = await asyncio.open_connection("127.0.0.1", port)
    except OSError:
        return False
    writer.close()
    await writer.wait_closed()
    return True


def _fail_one_accept(site: web.BaseSite) -> None:
    """What the proactor loop does after one failed accept: report it, close the listener."""
    server = site._server
    assert server is not None
    server.close()
    loop = asyncio.get_running_loop()
    exc = OSError(64, "The specified network name is no longer available")
    loop.call_exception_handler({"message": ACCEPT_FAILED_MESSAGE, "exception": exc})


async def _start_ssm_site(runner: web.AppRunner, monkeypatch: Any) -> web.BaseSite:
    gate = ssm_gate.SsmGate(port=0)
    answer = ssm.Listener(ssm.STATE_ACTIVE, "", 0)
    monkeypatch.setattr(ssm_gate, "resolve", lambda _cfg, _port: (answer, gate))
    monkeypatch.setattr(ssm, "note_listener", lambda _answer: None)
    sites = await ssm_gate.start_after_bind(
        _app(), runner, SimpleNamespace(ssm_port=0), 1, ssm_gate.GateRef()
    )
    assert len(sites) == 1
    return sites[0]


async def _start_direct_site(runner: web.AppRunner, monkeypatch: Any) -> web.BaseSite:
    # The tailnet address of this machine, played by loopback.
    monkeypatch.setattr(tailnet_direct, "_tailnet_ip", lambda raw: raw)
    gate: Any = SimpleNamespace(owner=SimpleNamespace(addresses=["127.0.0.1"]))
    sites = await tailnet_direct.start_sites(runner, 0, gate)
    assert len(sites) == 1
    return sites[0]


_STARTERS = {"SSM": _start_ssm_site, "tailnet direct": _start_direct_site}


@pytest.fixture
def previous_handler() -> Any:
    """A known loop exception handler, so tests can see the guards hand it back."""
    seen: list[dict[str, Any]] = []

    def _handler(_loop: asyncio.AbstractEventLoop, context: dict[str, Any]) -> None:
        seen.append(context)

    _handler.seen = seen  # type: ignore[attr-defined]
    return _handler


@pytest.mark.asyncio
@pytest.mark.parametrize("name", sorted(_STARTERS))
async def test_listener_keeps_serving_after_failed_accepts(
    name: str, monkeypatch: Any, previous_handler: Any
) -> None:
    """Each failed accept is followed by a rebind on the same port, on both sites."""
    monkeypatch.setattr(srv.platform_compat, "IS_WINDOWS", True)
    loop = asyncio.get_running_loop()
    loop.set_exception_handler(previous_handler)
    runner = web.AppRunner(_app())
    await runner.setup()
    state: Any = SimpleNamespace()
    try:
        site = await _STARTERS[name](runner, monkeypatch)
        srv._arm_feature_listener_guards(state, runner, [site], name)
        [guard] = state._feature_listener_guards
        port = guard.port
        assert port and await _answers(port)

        for incident in (1, 2):
            dead = guard.site
            _fail_one_accept(dead)
            assert not guard.listener_open()
            await async_wait_until(lambda: guard.site is not dead, timeout=5.0)
            assert guard.recoveries == incident
            assert guard.port == port
            assert await _answers(port)

        # The loop's own handler still received both reports.
        assert len(previous_handler.seen) == 2
        assert guard.exit_code == 0
    finally:
        for guard in getattr(state, "_feature_listener_guards", ()):
            guard.stop()
        loop.set_exception_handler(None)
        await runner.cleanup()


@pytest.mark.asyncio
@pytest.mark.parametrize("name", sorted(_STARTERS))
async def test_no_guard_off_windows(name: str, monkeypatch: Any) -> None:
    """The selector loop keeps its listener after a failed accept, so nothing is armed."""
    monkeypatch.setattr(srv.platform_compat, "IS_WINDOWS", False)
    loop = asyncio.get_running_loop()
    before = loop.get_exception_handler()
    runner = web.AppRunner(_app())
    await runner.setup()
    state: Any = SimpleNamespace()
    try:
        site = await _STARTERS[name](runner, monkeypatch)
        srv._arm_feature_listener_guards(state, runner, [site], name)
        assert getattr(state, "_feature_listener_guards", []) == []
        assert loop.get_exception_handler() is before
    finally:
        await runner.cleanup()


@pytest.mark.asyncio
async def test_giving_up_leaves_the_gateway_running(monkeypatch: Any) -> None:
    """A listener that cannot be bound again stays closed; the gateway does not exit."""
    monkeypatch.setattr(srv.platform_compat, "IS_WINDOWS", True)
    runner = web.AppRunner(_app())
    await runner.setup()
    state: Any = SimpleNamespace()
    try:
        site = await _start_ssm_site(runner, monkeypatch)
        srv._arm_feature_listener_guards(state, runner, [site], "SSM")
        [guard] = state._feature_listener_guards
        guard._max_attempts = 1

        async def _refused() -> web.TCPSite:
            raise OSError(errno.EADDRINUSE, "in use")

        monkeypatch.setattr(guard, "_new_site", _refused)
        site._server.close()
        assert await guard.check_now("test") is False
        assert guard.exit_code == 0
        assert not srv.shutdown_event.is_set()
        assert await guard.check_now("again") is True  # stopped: never rebinds again
    finally:
        for guard in getattr(state, "_feature_listener_guards", ()):
            guard.stop()
        await runner.cleanup()


@pytest.mark.asyncio
async def test_shutdown_stops_them_in_reverse_arming_order(
    monkeypatch: Any, previous_handler: Any
) -> None:
    """Cleanup detaches every guard without a rebind and hands back the original handler.

    Arming order at boot is primary, entry, tailnet direct, SSM, secondary. Guards
    chain on the loop's exception handler, so a guard detached out of order would
    stay installed on the loop.
    """
    monkeypatch.setattr(srv.platform_compat, "IS_WINDOWS", True)
    loop = asyncio.get_running_loop()
    loop.set_exception_handler(previous_handler)
    app = _app()
    state: Any = SimpleNamespace()
    srv._register_listener_guard_shutdown(app, state)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        primary_site = web.TCPSite(runner, "127.0.0.1", 0)
        await primary_site.start()
        state._listener_guard = ListenerGuard(runner, primary_site, asyncio.Event())
        state._listener_guard.arm()
        direct = await _start_direct_site(runner, monkeypatch)
        srv._arm_feature_listener_guards(state, runner, [direct], "tailnet direct")
        ssm_site = await _start_ssm_site(runner, monkeypatch)
        srv._arm_feature_listener_guards(state, runner, [ssm_site], "SSM")
        second_site = web.TCPSite(runner, "127.0.0.1", 0)
        await second_site.start()
        state._secondary_listener_guard = ListenerGuard(runner, second_site, asyncio.Event())
        state._secondary_listener_guard.arm()
        guards = [*state._feature_listener_guards]
        assert len(guards) == 2

        await runner.cleanup()

        for guard in guards:
            assert guard._probe_task is None
            assert guard.recoveries == 0
        assert loop.get_exception_handler() is previous_handler
    finally:
        loop.set_exception_handler(None)
