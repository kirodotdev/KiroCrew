"""The idle sweep ends the background session ``_bg`` where it is started on first use.

On a backend with the shared background runtime no person waits on ``_bg``, so an
idle one ends on the idle limit of a chat and the next background turn starts it
again. The first tests run a real ``SessionManager`` over the packaged fake KAS
engine as a real child process; the rest stage one race each on fake providers.
"""

from __future__ import annotations

import asyncio
import threading
from unittest.mock import AsyncMock, patch

import pytest
from test_consolidation_fresh_conversation import _USAGE_TARGET, _real_manager, _requests

from kiro_crew.config import KiroCrewConfig
from kiro_crew.llm_helpers import background_turn, stream_and_collect
from kiro_crew.platform_compat import pid_exists
from kiro_crew.session import BACKGROUND_KEY, HEARTBEAT_KEY, SessionManager

pytestmark = pytest.mark.usefixtures("ample_host_free_memory")


@pytest.fixture(autouse=True, params=["off", "fabric-on"])
def _both_sweeps(request):
    """Main's sweep, and the one ``idle_sweep_fabric`` runs with the runtime fabric on."""
    if request.param == "fabric-on":
        request.getfixturevalue("runtime_fabric_on")


_TIMEOUT = 60
_HANG_SECS = 30  # a regression fails by name instead of hanging the worker

# Each of these tests starts real engine processes: one worker runs them in turn.
_real_engine = pytest.mark.xdist_group("background-idle-end-engine")


def _make_idle(mgr: SessionManager, key: str = BACKGROUND_KEY) -> None:
    mgr._sessions[key].last_used -= _TIMEOUT * 10


async def _turn(mgr: SessionManager, prompt: str) -> None:
    with patch(_USAGE_TARGET, new=AsyncMock()):
        async with background_turn(mgr, task="test") as client:
            await stream_and_collect(client, prompt)


@_real_engine
@pytest.mark.asyncio
async def test_an_idle_background_process_is_gone_and_the_next_turn_starts_one(
    tmp_path, monkeypatch
):
    mgr, store = _real_manager(tmp_path, monkeypatch)
    expired: list[str] = []
    mgr.on_session_expire = expired.append
    try:
        await _turn(mgr, "first")
        old_pid = mgr.get_pid(BACKGROUND_KEY)
        assert old_pid and pid_exists(old_pid)
        _make_idle(mgr)

        await mgr._expire_idle(_TIMEOUT)

        assert BACKGROUND_KEY not in mgr._sessions
        assert not pid_exists(old_pid)
        assert expired == [], "a memory pass was started for the background session"

        await _turn(mgr, "second")
        assert mgr.get_pid(BACKGROUND_KEY) not in (None, old_pid)
        assert len(_requests(store)) == 2
    finally:
        await mgr.close_all()


@_real_engine
@pytest.mark.asyncio
async def test_a_turn_that_arrives_while_the_process_ends_runs_once_on_a_new_one(
    tmp_path, monkeypatch
):
    mgr, store = _real_manager(tmp_path, monkeypatch)
    ending, finish = asyncio.Event(), asyncio.Event()
    try:
        await _turn(mgr, "first")
        old_pid = mgr.get_pid(BACKGROUND_KEY)
        provider = mgr._sessions[BACKGROUND_KEY].provider
        shutdown = provider.shutdown

        async def _slow_shutdown() -> None:
            ending.set()
            await finish.wait()
            await shutdown()

        monkeypatch.setattr(provider, "shutdown", _slow_shutdown)
        _make_idle(mgr)
        sweep = asyncio.create_task(mgr._expire_idle(_TIMEOUT))
        await asyncio.wait_for(ending.wait(), _HANG_SECS)  # the sweep is ending it

        await asyncio.wait_for(_turn(mgr, "arrived late"), _HANG_SECS)
        finish.set()
        await asyncio.wait_for(sweep, _HANG_SECS)

        late = [r for r in _requests(store) if "arrived late" in str(r)]
        assert len(late) == 1
        assert mgr.get_pid(BACKGROUND_KEY) not in (None, old_pid)
        assert not pid_exists(old_pid)
    finally:
        finish.set()
        await mgr.close_all()


def _fake_manager(backend: str = "kas") -> tuple[SessionManager, list[AsyncMock]]:
    started: list[AsyncMock] = []

    def factory(session_key=None, agent=None, channel_id=None, **kwargs):
        provider = AsyncMock()
        provider.is_process_alive = lambda: True
        provider.context_usage_pct = lambda: 0.0
        provider.has_active_turn = lambda: False
        provider.runtime_abort_target = lambda: None
        provider.sandbox_mode = "off"
        provider.memory_mode = "persistent"
        started.append(provider)
        return provider

    cfg = KiroCrewConfig()
    cfg.agent.acp_backend = backend
    cfg.agent.sandbox = "off"
    return SessionManager(cfg, provider_factory=factory), started


@pytest.mark.asyncio
async def test_a_claim_that_saw_the_session_live_keeps_it():
    """The claim passed the live check; the sweep's reset comes before its permit."""
    mgr, started = _fake_manager()
    await mgr.get_or_create(BACKGROUND_KEY)
    mgr.release(BACKGROUND_KEY)
    _make_idle(mgr)
    loop = asyncio.get_running_loop()
    reached, go_on = asyncio.Event(), threading.Event()
    claims: list[asyncio.Task] = []
    real_reset = mgr.reset

    def _held_read(_key):
        loop.call_soon_threadsafe(reached.set)
        assert go_on.wait(_HANG_SECS)
        return None

    async def _claim_first(key, **kwargs):
        claims.append(asyncio.create_task(mgr.get_or_create(BACKGROUND_KEY)))
        await asyncio.wait_for(reached.wait(), _HANG_SECS)
        try:
            return await real_reset(key, **kwargs)
        finally:
            go_on.set()

    try:
        with patch("kiro_crew.execution_context.read_session_execution", _held_read):
            mgr.reset = _claim_first  # type: ignore[method-assign]
            await mgr._expire_idle(_TIMEOUT)
            assert claims, "the sweep did not elect the idle background session"
            provider, _new, _resumed = await asyncio.wait_for(claims[0], _HANG_SECS)
        assert provider is started[0]
        assert len(started) == 1
        mgr.release(BACKGROUND_KEY)
    finally:
        mgr.reset = real_reset  # type: ignore[method-assign]
        await mgr.close_all()


@pytest.mark.asyncio
async def test_two_turns_at_once_after_the_end_start_one_process():
    mgr, started = _fake_manager()

    async def _claim() -> object:
        provider, _new, _resumed = await mgr.get_or_create(BACKGROUND_KEY)
        mgr.release(BACKGROUND_KEY)
        return provider

    try:
        await _claim()
        _make_idle(mgr)
        await mgr._expire_idle(_TIMEOUT)
        assert BACKGROUND_KEY not in mgr._sessions

        first, second = await asyncio.gather(_claim(), _claim())

        assert first is second is started[1]
        assert len(started) == 2
    finally:
        await mgr.close_all()


@pytest.mark.asyncio
async def test_a_running_background_turn_is_not_cut():
    mgr, started = _fake_manager()
    try:
        await mgr.get_or_create(BACKGROUND_KEY)  # holds the permit
        _make_idle(mgr)
        await mgr._expire_idle(_TIMEOUT)
        assert mgr._sessions[BACKGROUND_KEY].provider is started[0]
        started[0].shutdown.assert_not_awaited()
        mgr.release(BACKGROUND_KEY)
        await mgr._expire_idle(_TIMEOUT * 100)
        assert BACKGROUND_KEY in mgr._sessions, "a session inside its timeout was ended"
    finally:
        await mgr.close_all()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("backend", "key"),
    [("claude", BACKGROUND_KEY), ("claude", HEARTBEAT_KEY), ("kas", HEARTBEAT_KEY)],
)
async def test_every_other_persistent_session_is_kept(backend, key):
    mgr, started = _fake_manager(backend)
    try:
        await mgr.get_or_create(key)
        mgr.release(key)
        _make_idle(mgr, key)
        await mgr._expire_idle(_TIMEOUT)
        assert key in mgr._sessions
        started[0].shutdown.assert_not_awaited()
    finally:
        await mgr.close_all()
