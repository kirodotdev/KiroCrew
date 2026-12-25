"""The shared background runtime is recycled even when nobody reuses it.

``_is_stale()``'s ceilings (6 h uptime, the background RSS ceiling) were only ever evaluated on
the reuse path in ``get_bg_session``, and the shared runtime's pid is shielded
from the periodic orphan sweep for its whole life. A runtime that stopped being
reused was therefore never asked the question again and never reaped by anything
else: it lived until the gateway restarted. Observed on an operator host as 11
agent runtimes holding 6.0 GB, six of them 14.5 h old, against 4 live slots.

These tests pin the periodic caller that asks off the reuse path, and the two
properties that keep it safe: it never touches a runtime with a live or
initializing session, and it PARKS rather than kills, because ``get_bg_session``
pins the runtime under the lock and only raises
``_session_inits_in_flight`` after releasing it.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from test_update_provider import _UNALLOCATABLE_PID

from kiro_crew.config import KiroCrewConfig
from kiro_crew.session import SessionManager
from kiro_crew.testing.clock import ManualClock


@pytest.fixture
def cfg():
    c = KiroCrewConfig()
    c.session.timeout_secs = 2
    return c


def _provider_factory():
    def factory(session_key=None, agent=None, channel_id=None, **kwargs):
        m = AsyncMock()
        m.start = AsyncMock()
        m.memory_mode = kwargs.get("memory_mode", "persistent")
        m.shutdown = AsyncMock()
        m.is_process_alive = lambda: True
        m.context_usage_pct = lambda: 0.0
        m.has_active_turn = lambda: False
        return m

    return factory


def _runtime(*, busy: bool, stale: str | None, alive: bool = True):
    rt = AsyncMock()
    rt.pid = _UNALLOCATABLE_PID
    rt.is_alive = lambda: alive
    rt.has_active_or_initializing_sessions = lambda: busy
    rt._is_stale = AsyncMock(return_value=stale)
    rt.kill = AsyncMock()
    return rt


@pytest.mark.asyncio
async def test_an_idle_stale_runtime_is_parked_and_the_slot_freed(cfg):
    mgr = SessionManager(cfg, provider_factory=_provider_factory())
    rt = _runtime(busy=False, stale="rss")
    mgr._bg_runtime = rt

    assert await mgr._reap_idle_stale_bg_runtime() is True

    assert mgr._bg_runtime is None
    assert mgr._draining_bg_runtimes == [rt]
    # Parked, NOT killed here: get_bg_session pins the runtime under the lock
    # and releases it before create_session raises _session_inits_in_flight, so
    # a kill in that window would surface as AcpRuntimeDead on an innocent
    # caller. The drain reaper kills it on a later tick.
    rt.kill.assert_not_awaited()
    await mgr.close_all()


@pytest.mark.asyncio
async def test_a_busy_runtime_is_left_alone(cfg):
    """A co-tenant session must never be displaced by this sweep."""
    mgr = SessionManager(cfg, provider_factory=_provider_factory())
    rt = _runtime(busy=True, stale="age")
    mgr._bg_runtime = rt

    assert await mgr._reap_idle_stale_bg_runtime() is False

    assert mgr._bg_runtime is rt
    assert mgr._draining_bg_runtimes == []
    rt.kill.assert_not_awaited()
    await mgr.close_all()


@pytest.mark.asyncio
async def test_a_fresh_idle_runtime_is_left_alone(cfg):
    """The false-positive guard: idle is not a reason to recycle, staleness is."""
    mgr = SessionManager(cfg, provider_factory=_provider_factory())
    rt = _runtime(busy=False, stale=None)
    mgr._bg_runtime = rt

    assert await mgr._reap_idle_stale_bg_runtime() is False

    assert mgr._bg_runtime is rt
    await mgr.close_all()


@pytest.mark.asyncio
async def test_an_unanswerable_session_probe_preserves_the_runtime(cfg):
    """Fail toward keeping work: a probe that raises must not retire anything."""
    mgr = SessionManager(cfg, provider_factory=_provider_factory())
    rt = _runtime(busy=False, stale="rss")
    rt.has_active_or_initializing_sessions = MagicMock(side_effect=RuntimeError("no answer"))
    mgr._bg_runtime = rt

    assert await mgr._reap_idle_stale_bg_runtime() is False

    assert mgr._bg_runtime is rt
    await mgr.close_all()


@pytest.mark.asyncio
async def test_an_unanswerable_staleness_probe_preserves_the_runtime(cfg):
    mgr = SessionManager(cfg, provider_factory=_provider_factory())
    rt = _runtime(busy=False, stale=None)
    rt._is_stale = AsyncMock(side_effect=OSError("/proc unreadable"))
    mgr._bg_runtime = rt

    assert await mgr._reap_idle_stale_bg_runtime() is False

    assert mgr._bg_runtime is rt
    await mgr.close_all()


@pytest.mark.asyncio
async def test_a_slot_replaced_while_the_probe_awaited_is_not_retired(cfg):
    """The staleness probe awaits an executor, so the slot can move under it.

    Retiring on that stale reading would park a runtime that is now somebody
    else's live shared process.
    """
    mgr = SessionManager(cfg, provider_factory=_provider_factory())
    old = _runtime(busy=False, stale="age")
    replacement = _runtime(busy=False, stale=None)

    async def _stale_then_swap():
        mgr._bg_runtime = replacement
        return "age"

    old._is_stale = AsyncMock(side_effect=_stale_then_swap)
    mgr._bg_runtime = old

    assert await mgr._reap_idle_stale_bg_runtime() is False

    assert mgr._bg_runtime is replacement
    assert mgr._draining_bg_runtimes == []
    await mgr.close_all()


@pytest.mark.asyncio
async def test_a_closing_manager_parks_nothing(cfg):
    """Parking after the shutdown sweep would strand a shielded process."""
    mgr = SessionManager(cfg, provider_factory=_provider_factory())
    rt = _runtime(busy=False, stale="rss")
    mgr._bg_runtime = rt
    mgr._closing = True

    assert await mgr._reap_idle_stale_bg_runtime() is False

    assert mgr._draining_bg_runtimes == []
    mgr._closing = False
    await mgr.close_all()


@pytest.mark.asyncio
async def test_a_dead_runtime_is_not_this_sweeps_business(cfg):
    mgr = SessionManager(cfg, provider_factory=_provider_factory())
    rt = _runtime(busy=False, stale="rss", alive=False)
    mgr._bg_runtime = rt

    assert await mgr._reap_idle_stale_bg_runtime() is False
    await mgr.close_all()


@pytest.mark.asyncio
async def test_the_watchdog_hook_runs_the_sweep_with_nothing_parked(cfg):
    """The sweep runs even when the drain list is empty.

    Gating the whole hook body on a non-empty drain list would run the periodic
    caller only on a gateway that already had a parked runtime -- i.e. never, on
    the idle host where the unbounded growth was measured.
    """
    mgr = SessionManager(cfg, provider_factory=_provider_factory())
    assert mgr._draining_bg_runtimes == []

    with patch.object(mgr, "_reap_idle_stale_bg_runtime", AsyncMock(return_value=True)) as sweep:
        await mgr._bg_drain_reap_hook()

    sweep.assert_awaited_once()
    await mgr.close_all()


@pytest.mark.asyncio
async def test_a_failing_sweep_does_not_break_the_hook(cfg):
    mgr = SessionManager(cfg, provider_factory=_provider_factory())

    with patch.object(
        mgr, "_reap_idle_stale_bg_runtime", AsyncMock(side_effect=RuntimeError("boom"))
    ):
        await mgr._bg_drain_reap_hook()  # must not raise

    await mgr.close_all()


@pytest.mark.asyncio
async def test_the_hook_still_reaps_drained_runtimes(cfg):
    """The pre-existing behaviour, kept intact alongside the new pass."""
    mgr = SessionManager(cfg, provider_factory=_provider_factory())
    drained = _runtime(busy=False, stale=None)
    mgr._draining_bg_runtimes = [drained]

    await mgr._bg_drain_reap_hook()

    drained.kill.assert_awaited_once()
    assert mgr._draining_bg_runtimes == []
    await mgr.close_all()


@pytest.mark.asyncio
async def test_an_empty_kas_runtime_is_parked_after_two_minutes(
    cfg, monkeypatch, runtime_fabric_on
):
    """An empty engine still holds ~224 MB: KAS's is parked once empty that long."""
    import kiro_crew.session_background as bg
    import kiro_crew.session_background_fabric as bg_fabric
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS

    clock = ManualClock(monotonic_start=1000.0)
    clock.install(monkeypatch, bg)
    clock.install(monkeypatch, bg_fabric)
    mgr = SessionManager(cfg, provider_factory=_provider_factory())
    rt = _runtime(busy=False, stale=None)
    rt.acp_backend = ACP_BACKEND_KAS
    mgr._bg_runtime = rt

    assert await mgr._reap_idle_stale_bg_runtime() is False  # the clock starts
    clock.advance(bg_fabric.BG_EMPTY_RETIRE_SECS - 1)
    assert await mgr._reap_idle_stale_bg_runtime() is False
    clock.advance(2)
    assert await mgr._reap_idle_stale_bg_runtime() is True
    assert mgr._draining_bg_runtimes == [rt]
    rt.kill.assert_not_awaited()
    await mgr.close_all()


@pytest.mark.asyncio
async def test_off_an_empty_kas_runtime_is_kept_as_on_main(cfg, monkeypatch):
    """Main keeps an empty background engine until its age or memory ceiling."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    import kiro_crew.session_background as bg
    import kiro_crew.session_background_fabric as bg_fabric
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS

    clock = ManualClock(monotonic_start=1000.0)
    clock.install(monkeypatch, bg)
    clock.install(monkeypatch, bg_fabric)
    mgr = SessionManager(cfg, provider_factory=_provider_factory())
    rt = _runtime(busy=False, stale=None)
    rt.acp_backend = ACP_BACKEND_KAS
    mgr._bg_runtime = rt

    assert await mgr._reap_idle_stale_bg_runtime() is False
    clock.advance(bg_fabric.BG_EMPTY_RETIRE_SECS + 1)
    assert await mgr._reap_idle_stale_bg_runtime() is False
    assert mgr._draining_bg_runtimes == []
    await mgr.close_all()


@pytest.mark.asyncio
async def test_a_session_on_the_runtime_restarts_its_empty_clock(
    cfg, monkeypatch, runtime_fabric_on
):
    import kiro_crew.session_background as bg
    import kiro_crew.session_background_fabric as bg_fabric
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS

    clock = ManualClock(monotonic_start=1000.0)
    clock.install(monkeypatch, bg)
    clock.install(monkeypatch, bg_fabric)
    mgr = SessionManager(cfg, provider_factory=_provider_factory())
    busy = [False]
    rt = _runtime(busy=False, stale=None)
    rt.has_active_or_initializing_sessions = lambda: busy[0]
    rt.acp_backend = ACP_BACKEND_KAS
    mgr._bg_runtime = rt

    assert await mgr._reap_idle_stale_bg_runtime() is False
    clock.advance(bg_fabric.BG_EMPTY_RETIRE_SECS - 10)
    busy[0] = True
    assert await mgr._reap_idle_stale_bg_runtime() is False
    busy[0] = False
    clock.advance(20)
    assert await mgr._reap_idle_stale_bg_runtime() is False  # empty again from here
    assert mgr._bg_runtime is rt
    await mgr.close_all()


@pytest.mark.asyncio
async def test_a_session_between_two_sweeps_restarts_the_empty_clock(
    cfg, monkeypatch, runtime_fabric_on
):
    """No sweep sees a short session, so choosing the runtime for it starts the time over."""
    import kiro_crew.session_background as bg
    import kiro_crew.session_background_fabric as bg_fabric
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS

    clock = ManualClock(monotonic_start=1000.0)
    clock.install(monkeypatch, bg)
    clock.install(monkeypatch, bg_fabric)
    mgr = SessionManager(cfg, provider_factory=_provider_factory())
    monkeypatch.setattr(mgr, "_bg_backend_supports_runtime", lambda: True)
    monkeypatch.setattr(mgr, "_configured_bg_backend_raw", lambda: ACP_BACKEND_KAS)
    monkeypatch.setattr(bg, "sandbox_tier_tightened", lambda *_a: False)
    rt = _runtime(busy=False, stale=None)
    rt.acp_backend = ACP_BACKEND_KAS
    rt.create_session = AsyncMock(return_value=object())
    mgr._bg_runtime = rt

    assert await mgr._reap_idle_stale_bg_runtime() is False
    clock.advance(bg_fabric.BG_EMPTY_RETIRE_SECS - 1)
    await mgr.get_bg_session()
    rt.create_session.assert_awaited_once()
    clock.advance(2)
    assert await mgr._reap_idle_stale_bg_runtime() is False
    clock.advance(bg_fabric.BG_EMPTY_RETIRE_SECS)
    assert await mgr._reap_idle_stale_bg_runtime() is True
    await mgr.close_all()


# ── The RSS ceiling the real runtime is built with ───────────────────────────
#
# The tests above stub ``_is_stale``. These build the runtime through
# ``get_bg_session`` itself, so the ceiling it is constructed with and the real
# ``_is_stale`` are what decide. Only the process is faked: its spawn, its tree
# RSS reading and its handle count.

#: A fresh kirocrew-lite tree on KAS, measured on an operator host 153 s after
#: spawn: python 23 MB, kiro-cli 123 MB, node 524 MB.
_FRESH_KAS_TREE_MB = 670.0
#: Past the first RSS probe, where every one of 222 parked runtimes in that
#: host's log was retired (323-340 s after spawn).
_AGE_AT_FIRST_PROBE_SECS = 325.0


def _build_real_runtimes(monkeypatch, tree_mb: float) -> list:
    """Patch the ``AcpRuntime`` ``get_bg_session`` builds; return what it built."""
    import time

    from kiro_crew.acp import runtime_liveness
    from kiro_crew.acp.runtime import AcpRuntime

    assert _AGE_AT_FIRST_PROBE_SECS > runtime_liveness._RSS_PROBE_MIN_AGE_SECS
    built: list = []

    def build(**kwargs):
        rt = AcpRuntime(**kwargs)

        async def spawn(**_kw):
            # The one step of the real spawn that touches the ceilings.
            policy = rt._harness.reclaim_policy(
                max_age_secs=rt._max_age_secs, max_rss_mb=rt._max_rss_mb
            )
            rt._max_age_secs, rt._max_rss_mb = policy.max_age_secs, policy.max_rss_mb
            rt._pid = _UNALLOCATABLE_PID
            rt._spawn_monotonic = time.monotonic() - _AGE_AT_FIRST_PROBE_SECS

        rt.spawn = spawn
        rt.is_alive = lambda: True
        rt.create_session = AsyncMock(return_value=object())
        rt.kill = AsyncMock()
        built.append(rt)
        return rt

    monkeypatch.setattr("kiro_crew.acp.runtime.AcpRuntime", build)
    monkeypatch.setattr(
        runtime_liveness.runtime_process_tree,
        "_get_rss_tree_mb",
        lambda pid, depth=None: tree_mb,
    )
    monkeypatch.setattr(
        runtime_liveness.platform_compat, "proc_handle_count_for_pid", lambda pid: None
    )
    return built


@pytest.fixture
def kas_cfg(cfg):
    """The kiro-family backend that passes the ceiling through to the runtime."""
    from kiro_crew.acp.types import ACP_BACKEND_KAS

    cfg.agent.acp_backend = ACP_BACKEND_KAS
    return cfg


@pytest.mark.asyncio
async def test_the_idle_sweep_keeps_a_healthy_fresh_kas_tree(kas_cfg, monkeypatch):
    """A fresh tree over 500 MiB is the runtime's normal size, not growth.

    Judged against the 500 MiB ``AcpRuntime`` default, it was parked at its first
    RSS probe, about 325 s after every spawn: 265 cold starts a day on one host.
    """
    mgr = SessionManager(kas_cfg, provider_factory=_provider_factory())
    built = _build_real_runtimes(monkeypatch, _FRESH_KAS_TREE_MB)
    try:
        await mgr.get_bg_session()
        assert len(built) == 1

        assert await built[0]._is_stale() is None
        assert await mgr._reap_idle_stale_bg_runtime() is False
        assert mgr._bg_runtime is built[0]
        assert mgr._draining_bg_runtimes == []
    finally:
        await mgr.close_all()


@pytest.mark.asyncio
async def test_reuse_keeps_a_healthy_fresh_kas_tree(kas_cfg, monkeypatch):
    """The reuse path in ``get_bg_session`` asks the same ``_is_stale``."""
    mgr = SessionManager(kas_cfg, provider_factory=_provider_factory())
    built = _build_real_runtimes(monkeypatch, _FRESH_KAS_TREE_MB)
    try:
        await mgr.get_bg_session()
        await mgr.get_bg_session()

        assert len(built) == 1
        assert mgr._bg_runtime is built[0]
        assert mgr._draining_bg_runtimes == []
    finally:
        await mgr.close_all()


@pytest.mark.asyncio
async def test_a_tree_past_the_background_ceiling_is_still_recycled(kas_cfg, monkeypatch):
    """Growth past ``BACKGROUND_RSS_FALLBACK_MB`` still retires the runtime."""
    from kiro_crew.session_background import BACKGROUND_RSS_FALLBACK_MB

    mgr = SessionManager(kas_cfg, provider_factory=_provider_factory())
    built = _build_real_runtimes(monkeypatch, BACKGROUND_RSS_FALLBACK_MB + 1.0)
    try:
        await mgr.get_bg_session()

        assert await mgr._reap_idle_stale_bg_runtime() is True
        assert mgr._bg_runtime is None
        assert mgr._draining_bg_runtimes == [built[0]]

        # And the reuse path displaces it the same way.
        await mgr.get_bg_session()
        await mgr.get_bg_session()
        assert len(built) == 3
        assert mgr._bg_runtime is built[2]
    finally:
        await mgr.close_all()


@pytest.mark.asyncio
async def test_a_lower_watchdog_ceiling_applies_to_the_runtime(kas_cfg, monkeypatch):
    """``session.watchdog_rss_max_mb`` below the fallback is the ceiling, as after a turn."""
    kas_cfg.session.watchdog_rss_max_mb = 600
    mgr = SessionManager(kas_cfg, provider_factory=_provider_factory())
    built = _build_real_runtimes(monkeypatch, _FRESH_KAS_TREE_MB)
    try:
        await mgr.get_bg_session()

        assert await built[0]._is_stale() == "rss"
        assert await mgr._reap_idle_stale_bg_runtime() is True
    finally:
        await mgr.close_all()
