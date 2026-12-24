"""A ``/compact`` Crew sends KAS is waited out to the engine's limit and not retried at once.

KAS runs a manual ``/compact`` as one summarization call under a fixed engine
timeout. Two rules follow (``session_compaction_kas_budget``):

* a summary KAS finishes after the host's compaction budget, but inside the
  engine limit plus its session load, counts as a success;
* a ``/compact`` that ran out the engine's clock holds the next attempt until the
  context grows ``KAS_TIMEOUT_BACKOFF_GROWTH_PCT_POINTS`` more or
  ``KAS_TIMEOUT_BACKOFF_SECS`` pass, not just the 60 s failure cooldown.

Every other backend keeps the host budget and gets no backoff.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew import session_compaction_kas_budget as kas_budget
from kiro_crew.acp.types import EVENT_COMPACTION_STATUS, AcpEvent
from kiro_crew.acp_backends import ACP_BACKEND_KAS, ACP_BACKEND_KIRO
from kiro_crew.config import KiroCrewConfig
from kiro_crew.session import SessionManager
from kiro_crew.testing.wait import async_wait_until, finished, until_parked

KEY = "dashboard:kas-compact-timeout-backoff"


@pytest.fixture
def cfg() -> KiroCrewConfig:
    c = KiroCrewConfig()
    c.session.timeout_secs = 2
    c.session.autocompact_pct = 90.0
    return c


class _Kas:
    def __init__(self, pct: float) -> None:
        self.pct = pct
        #: Statuses the ``/compact`` stream yields, in order.
        self.statuses: list[str] = ["completed"]
        #: When set, the stream waits on it before its first status.
        self.hold: asyncio.Event | None = None
        self.compacts = 0


def _factory(kas: _Kas):
    def factory(session_key=None, agent=None, channel_id=None, **kwargs):
        m = AsyncMock()
        m.start = AsyncMock()
        m.shutdown = AsyncMock()
        m.is_process_alive = lambda: True
        m.has_active_turn = lambda: False
        m.context_usage_pct = lambda: kas.pct
        m.context_usage_unknown = lambda: False
        m.manual_compact_unsupported_backend = None
        m.harness_managed_compaction_backend = ACP_BACKEND_KAS
        m.compaction_unmanaged_backend = None
        m.compaction_self_managed = True
        m.harness_compact_verb_advertised = True

        async def _stream(_cmd):
            kas.compacts += 1
            if kas.hold is not None:
                await kas.hold.wait()
            for status in kas.statuses:
                yield AcpEvent(kind=EVENT_COMPACTION_STATUS, text=status)
            if "completed" in kas.statuses:
                kas.pct = 5.0

        m.stream_command = MagicMock(side_effect=_stream)
        m.wait_for_compaction = AsyncMock(return_value={"type": "timeout"})
        return m

    return factory


@contextlib.asynccontextmanager
async def _managed(cfg: KiroCrewConfig, kas: _Kas):
    mgr = SessionManager(cfg, provider_factory=_factory(kas))
    try:
        yield mgr
    finally:
        if kas.hold is not None:
            kas.hold.set()
        await mgr.close_all()


async def _live(mgr: SessionManager, key: str = KEY) -> Any:
    provider, _, _ = await mgr.get_or_create(key)
    mgr.release(key)
    # An explicit threshold: the only way Crew sends KAS ``/compact`` itself.
    mgr.set_autocompact_pct(key, 20.0)
    return provider


def _cooldown_elapsed(mgr: SessionManager) -> None:
    """What the 60 s failure cooldown running out leaves behind."""
    mgr._compact_cooldown_until[KEY] = 0.0


@pytest.fixture
def every_failure_ran_out_the_engine_clock(monkeypatch) -> None:
    # Any elapsed time is at the engine's limit, so a reported failure is a timeout.
    monkeypatch.setattr(kas_budget, "KAS_COMPACT_ENGINE_LIMIT_SECS", 0.0)


@pytest.mark.usefixtures("every_failure_ran_out_the_engine_clock")
class TestTimeoutArmsTheLongBackoff:

    @pytest.mark.asyncio
    async def test_a_timeout_holds_the_retry_past_the_failure_cooldown(self, cfg) -> None:
        kas = _Kas(40.0)
        kas.statuses = ["failed"]
        async with _managed(cfg, kas) as mgr:
            await _live(mgr)
            assert await mgr.compact_if_needed(KEY) == "failed"
            _cooldown_elapsed(mgr)

            kas.pct = 44.0
            assert await mgr.compact_if_needed(KEY) == "cooldown"
            assert kas.compacts == 1, "no second /compact inside the backoff"

    @pytest.mark.asyncio
    async def test_ten_more_points_release_the_backoff(self, cfg) -> None:
        kas = _Kas(40.0)
        kas.statuses = ["failed"]
        async with _managed(cfg, kas) as mgr:
            await _live(mgr)
            assert await mgr.compact_if_needed(KEY) == "failed"
            _cooldown_elapsed(mgr)

            kas.pct = 50.0
            kas.statuses = ["completed"]
            assert await mgr.compact_if_needed(KEY) == "ok"
            assert kas.compacts == 2
            assert KEY not in mgr._compaction.state.timeout_backoff

    @pytest.mark.asyncio
    async def test_thirty_minutes_release_the_backoff(self, cfg) -> None:
        kas = _Kas(40.0)
        kas.statuses = ["failed"]
        async with _managed(cfg, kas) as mgr:
            await _live(mgr)
            assert await mgr.compact_if_needed(KEY) == "failed"
            _cooldown_elapsed(mgr)
            backoffs = mgr._compaction.state.timeout_backoff
            assert backoffs[KEY].until - time.monotonic() > kas_budget.KAS_TIMEOUT_BACKOFF_SECS - 60
            backoffs[KEY] = dataclasses.replace(backoffs[KEY], until=time.monotonic() - 1)

            kas.statuses = ["completed"]
            assert await mgr.compact_if_needed(KEY) == "ok"
            assert KEY not in backoffs

    @pytest.mark.asyncio
    async def test_a_new_provider_on_the_key_is_not_held(self, cfg) -> None:
        kas = _Kas(40.0)
        kas.statuses = ["failed"]
        async with _managed(cfg, kas) as mgr:
            await _live(mgr)
            assert await mgr.compact_if_needed(KEY) == "failed"
            _cooldown_elapsed(mgr)
            backoffs = mgr._compaction.state.timeout_backoff
            backoffs[KEY] = dataclasses.replace(backoffs[KEY], provider=object())

            kas.statuses = ["completed"]
            assert await mgr.compact_if_needed(KEY) == "ok"

    @pytest.mark.asyncio
    async def test_destroy_releases_only_its_timeout_backoff(self, cfg) -> None:
        kas = _Kas(40.0)
        kas.statuses = ["failed"]
        other_key = f"{KEY}-other"
        async with _managed(cfg, kas) as mgr:
            backoffs = mgr._compaction.state.timeout_backoff
            for key in (KEY, other_key):
                provider = await _live(mgr, key)
                assert await mgr.compact_if_needed(key) == "failed"
                assert backoffs[key].provider is provider

            await mgr.destroy(KEY)
            assert set(backoffs) == {other_key}

    @pytest.mark.asyncio
    async def test_close_all_releases_timeout_backoffs(self, cfg) -> None:
        kas = _Kas(40.0)
        kas.statuses = ["failed"]
        async with _managed(cfg, kas) as mgr:
            provider = await _live(mgr)
            assert await mgr.compact_if_needed(KEY) == "failed"
            assert mgr._compaction.state.timeout_backoff[KEY].provider is provider

        assert not mgr._compaction.state.timeout_backoff


class TestRefusalKeepsTheShortCooldown:
    @pytest.mark.asyncio
    async def test_a_quick_failure_retries_after_the_cooldown(self, cfg) -> None:
        """KAS refuses the verb at once while it summarizes: that is not a timeout."""
        kas = _Kas(40.0)
        kas.statuses = ["failed"]
        async with _managed(cfg, kas) as mgr:
            await _live(mgr)
            assert await mgr.compact_if_needed(KEY) == "failed"
            assert KEY not in mgr._compaction.state.timeout_backoff
            _cooldown_elapsed(mgr)

            assert await mgr.compact_if_needed(KEY) == "failed"
            assert kas.compacts == 2


class TestLateKasSuccessCounts:
    @pytest.mark.asyncio
    async def test_a_summary_finished_past_the_host_budget_is_a_success(self, cfg) -> None:
        # The host budget runs out almost at once; the engine's limit plus its load
        # grace does not.
        host_budget = 0.01
        cfg.session.compact_wait_secs = host_budget
        kas = _Kas(40.0)
        kas.hold = asyncio.Event()
        async with _managed(cfg, kas) as mgr:
            await _live(mgr)
            mgr._compaction._deps = dataclasses.replace(
                mgr._compaction._deps, compact_result_wait_margin_secs=0.0
            )
            callback = AsyncMock()
            mgr.set_compact_callback(callback)
            started = time.monotonic()
            task = asyncio.ensure_future(mgr.compact_if_needed(KEY))
            await until_parked(kas.hold)

            # Well past the host budget the compaction is still being waited for.
            # Before this rule the outer wait cut it there and reported a failure.
            await async_wait_until(lambda: time.monotonic() - started > 10 * host_budget)
            assert not task.done(), "cut at the host budget"

            kas.hold.set()
            assert await finished(task, what="the late KAS compaction") == "ok"
            assert callback.await_args.kwargs["success"] is True
            assert KEY not in mgr._compaction.state.timeout_backoff


def _provider(backend: str | None) -> SimpleNamespace:
    return SimpleNamespace(harness_managed_compaction_backend=backend)


class TestOtherBackendsUnchanged:
    @pytest.mark.parametrize("backend", [None, ACP_BACKEND_KIRO, "claude"])
    def test_budget_is_the_host_budget(self, backend) -> None:
        assert kas_budget.compact_run_budget_secs(_provider(backend), 120.0) == 120.0

    @pytest.mark.parametrize("backend", [None, ACP_BACKEND_KIRO, "claude"])
    def test_no_failure_is_a_timeout(self, backend) -> None:
        assert kas_budget.failed_by_timeout(_provider(backend), 10_000.0) is False

    def test_kas_budget_covers_the_engine_limit_and_load(self) -> None:
        floor = kas_budget.KAS_COMPACT_ENGINE_LIMIT_SECS + kas_budget.KAS_COMPACT_LOAD_GRACE_SECS
        assert kas_budget.compact_run_budget_secs(_provider(ACP_BACKEND_KAS), 300.0) == floor
        assert kas_budget.compact_run_budget_secs(_provider(ACP_BACKEND_KAS), 900.0) == 900.0

    def test_kas_failure_is_a_timeout_only_at_the_engine_limit(self) -> None:
        kas = _provider(ACP_BACKEND_KAS)
        limit = kas_budget.KAS_COMPACT_ENGINE_LIMIT_SECS
        assert kas_budget.failed_by_timeout(kas, limit - 1) is False
        assert kas_budget.failed_by_timeout(kas, limit) is True


@pytest.mark.parametrize("ran_out_of_time", [False, True], ids=["failed", "timed-out"])
@pytest.mark.asyncio
async def test_only_a_failure_that_is_not_a_timeout_is_retried_after_the_cooldown(
    cfg, monkeypatch, ran_out_of_time
):
    """A timeout holds the next attempt far longer than the cooldown, so it arms none."""
    monkeypatch.setattr(
        "kiro_crew.session_compaction.failed_by_timeout", lambda *_a: ran_out_of_time
    )
    kas = _Kas(pct=92.0)
    kas.statuses = ["failed"]
    async with _managed(cfg, kas) as mgr:
        await _live(mgr)
        assert await mgr.compact_if_needed(KEY) == "failed"
        assert mgr._compaction.retry.pending(KEY) is not ran_out_of_time
