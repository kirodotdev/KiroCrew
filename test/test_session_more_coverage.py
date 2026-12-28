"""Refusal, retry and teardown edges of ``kiro_crew.session`` the suites skip.

The behavioural session suites drive happy paths: a session is created, used,
reset. What they leave untested is the half of ``SessionManager`` that exists
only for things going wrong, and each of those branches is load-bearing:

* **Queue-race guards.** Six drain loops read ``_warm_pool`` with
  ``while not empty(): get_nowait()``. The ``except asyncio.QueueEmpty: break``
  arm is the only thing standing between a concurrent claim and an exception
  escaping a shutdown or config-reload path. It is driven here with a queue
  double that reports non-empty and then refuses to yield — the exact shape a
  racing ``_drain_and_claim`` produces.
* **Teardown that must not raise.** ``close_all``, ``reset`` and
  ``_discard_pool_provider`` each swallow failures from a provider, a runtime
  kill, a child sweep. A swallowed failure is indistinguishable from success
  unless a test makes the failure happen, so every one of those handlers is
  exercised with the underlying call raising.
* **Respawn retries.** ``get_bg_session`` re-spawns a dead ``_bg`` runtime once
  and then gives up. Both halves matter: retrying forever wedges a background
  caller, and not retrying at all drops chat titles on a runtime that died.
* **Delegation surface.** The ``_session_map`` wrappers are one-liners, which is
  why they are worth pinning: a wrong argument order or a dropped keyword is
  invisible at the call site and silently loses a mirror binding.

No test here starts a process, touches the OS sandbox, shells out to git, or
writes outside ``tmp_path``: every provider, runtime and queue is a double, and
the three functions that would reach the OS (``platform_compat.pid_exists``,
``acp.client._get_child_pids``, ``_sync_kill_provider``) are patched at the
chokepoint the product actually calls.
"""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew import platform_compat
from kiro_crew.acp.kas_pin import KAS_PIN_VERSION
from kiro_crew.acp.types import ACP_BACKEND_CLAUDE, ACP_BACKEND_KAS
from kiro_crew.config import KiroCrewConfig
from kiro_crew.messaging.link import UNBIND_REASON_UNSPECIFIED, ChannelLink
from kiro_crew.session import (
    BACKGROUND_KEY,
    FirstTurnState,
    SessionManager,
    _Session,
)
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import async_wait_until


@pytest.fixture
def cfg():
    c = KiroCrewConfig()
    c.session.timeout_secs = 60
    c.session.pool_size = 0
    return c


@pytest.fixture
def mgr(cfg):
    """A manager with no provider factory — nothing can cold-start by accident."""
    return SessionManager(cfg)


def _provider(**attrs):
    """A provider double carrying only the attributes a test names.

    ``SimpleNamespace`` rather than ``MagicMock``: the probe helpers
    (``_provider_has_unfinished_turn`` and friends) accept only an exact
    ``True``, and an auto-generated attribute would make a filter pass for the
    wrong reason.
    """
    base = {
        "shutdown": AsyncMock(),
        "context_usage_pct": lambda: 0.0,
        "cwd": "",
        "is_process_alive": lambda: True,
        # The registry calls this on a race loser before its shutdown.
        "disown_work_dir": lambda: None,
        # ``LLMProvider``'s default: no spawn tier to compare.
        "sandbox_mode": None,
    }
    base.update(attrs)
    return SimpleNamespace(**base)


def _register(mgr: SessionManager, key: str, **kwargs) -> _Session:
    provider = kwargs.pop("provider", None) or _provider()
    sess = _Session(provider=provider, **kwargs)
    mgr._sessions[key] = sess
    return sess


class _RacedQueue:
    """Queue double that reports non-empty and then refuses to yield.

    Models the window a concurrent ``_drain_and_claim`` opens: the drain loops
    check ``empty()`` and call ``get_nowait()`` without holding a lock, so the
    entry can be gone by the time they ask for it.
    """

    def __init__(self, qsize: int = 1) -> None:
        self._qsize = qsize

    def empty(self) -> bool:
        return False

    def qsize(self) -> int:
        return self._qsize

    def get_nowait(self):
        raise asyncio.QueueEmpty

    def put_nowait(self, item) -> None:  # pragma: no cover — nothing was taken
        raise AssertionError("nothing was claimed, so nothing can be returned")


class _Bang(BaseException):
    """A BaseException that is NOT an Exception — the arm below ``except Exception``."""


# ── Session-map delegation ───────────────────────────────────────────────────


class TestSessionMapDelegation:
    """The thin wrappers must forward the caller's arguments verbatim.

    Each one is a single ``return self._session_map.X(...)``, so the only thing
    that can break is the plumbing: a dropped keyword or a swapped positional
    silently loses a link binding instead of failing loudly.
    """

    @pytest.fixture
    def smap(self, mgr):
        fake = MagicMock()
        mgr._session_map = fake
        return fake

    def test_resumable_hint_folds_the_key_before_asking(self, mgr, smap) -> None:
        _register(mgr, "slack:1.2")
        smap.has_hint.return_value = True
        assert mgr.resumable_hint("1.2") is True
        # The bare thread_ts folded onto the live canonical entry.
        smap.has_hint.assert_called_once_with("slack:1.2")

    def test_clear_slack_link_returns_the_maps_verdict(self, mgr, smap) -> None:
        smap.clear_slack_link.return_value = False
        assert mgr.clear_slack_link("dashboard:a") is False
        smap.clear_slack_link.assert_called_once_with("dashboard:a")

    def test_channel_key_for_stem_passes_the_stem_through(self, mgr, smap) -> None:
        smap.channel_key_for_stem.return_value = "channel:slack_C1"
        assert mgr.channel_key_for_stem("channel_slack_C1") == "channel:slack_C1"
        smap.channel_key_for_stem.assert_called_once_with("channel_slack_C1")

    @pytest.mark.parametrize(
        "kwargs, accepts_inbound, reason, nonce",
        [
            pytest.param(
                {"accepts_inbound": True},
                True,
                UNBIND_REASON_UNSPECIFIED,
                None,
                id="forwards_accepts_inbound_as_a_keyword",
            ),
            pytest.param(
                {"reason": "origin_rebind"},
                False,
                "origin_rebind",
                None,
                id="forwards_a_callers_reason",
            ),
            pytest.param(
                {"nonce": ""}, False, UNBIND_REASON_UNSPECIFIED, "", id="forwards_a_restored_nonce"
            ),
        ],
    )
    def test_set_mirror_link(self, mgr, smap, kwargs, accepts_inbound, reason, nonce) -> None:
        """The unbind reason rides along on the same call: a rebind through this
        wrapper can displace an inbound binding, and the map's audit is what
        records which caller did it."""
        link = ChannelLink(channel_type="discord", channel_id="C9")
        assert mgr.set_mirror_link("dashboard:a", link, **kwargs) is None
        smap.set_mirror_link.assert_called_once_with(
            "dashboard:a", link, accepts_inbound=accepts_inbound, reason=reason, nonce=nonce
        )

    def test_get_mirror_link_returns_the_stored_link(self, mgr, smap) -> None:
        link = ChannelLink(channel_type="discord", channel_id="C9")
        smap.get_mirror_link.return_value = link
        assert mgr.get_mirror_link("dashboard:a") is link

    def test_mirror_accepts_inbound_is_the_maps_answer(self, mgr, smap) -> None:
        smap.mirror_accepts_inbound.return_value = True
        assert mgr.mirror_accepts_inbound("dashboard:a") is True
        smap.mirror_accepts_inbound.assert_called_once_with("dashboard:a")

    def test_batched_save_hands_back_the_maps_context_manager(self, mgr, smap) -> None:
        sentinel = MagicMock()
        smap.batched_save.return_value = sentinel
        assert mgr.batched_save() is sentinel

    def test_find_mirror_sessions_forwards_inbound_only(self, mgr, smap) -> None:
        link = ChannelLink(channel_type="discord", channel_id="C9")
        smap.find_mirror_sessions.return_value = ["dashboard:a"]
        assert mgr.find_mirror_sessions(link, inbound_only=True) == ["dashboard:a"]
        smap.find_mirror_sessions.assert_called_once_with(link, inbound_only=True)

    def test_mirror_claim_blockers_forwards_key_link_and_flag(self, mgr, smap) -> None:
        link = ChannelLink(channel_type="discord", channel_id="C9")
        smap.mirror_claim_blockers.return_value = ["dashboard:b"]
        assert mgr.mirror_claim_blockers("dashboard:a", link, accepts_inbound=True) == [
            "dashboard:b"
        ]
        smap.mirror_claim_blockers.assert_called_once_with(
            "dashboard:a", link, accepts_inbound=True
        )

    def test_clear_mirror_link_returns_whether_one_was_present(self, mgr, smap) -> None:
        smap.clear_mirror_link.return_value = True
        assert mgr.clear_mirror_link("dashboard:a") is True

    def test_clear_mirror_links_at_returns_the_cleared_keys(self, mgr, smap) -> None:
        link = ChannelLink(channel_type="discord", channel_id="C9")
        smap.clear_mirror_links_at.return_value = ["dashboard:a", "dashboard:b"]
        assert mgr.clear_mirror_links_at(link) == ["dashboard:a", "dashboard:b"]

    def test_max_generation_returns_the_persisted_high_water_mark(self, mgr, smap) -> None:
        smap.max_generation.return_value = 7
        assert mgr.max_generation("unified:kirocrew") == 7
        smap.max_generation.assert_called_once_with("unified:kirocrew")


class TestMirrorOptOut:
    def test_a_key_with_no_generation_suffix_has_no_legacy_row_to_check(self, mgr) -> None:
        """When bucket and generation key are the SAME string there is no
        legacy row, so the read must answer False without a promoting write."""
        with patch.object(mgr._session_map, "batched_save") as batched:
            assert mgr.mirror_opt_out("dashboard:abc") is False
        batched.assert_not_called()

    def test_a_refusal_stored_on_the_bucket_is_honoured(self, mgr) -> None:
        mgr.set_mirror_opt_out("dashboard:abc", True)
        assert mgr.mirror_opt_out("dashboard:abc") is True


# ── Cancel / callback registration ───────────────────────────────────────────


class TestCancelAndCallbacks:
    @pytest.mark.asyncio
    async def test_cancel_current_on_an_unknown_key_reports_no_turn(self, mgr) -> None:
        assert await mgr.cancel_current("dashboard:ghost") == "no_turn"

    def test_replacing_a_recycle_callback_warns(self, mgr, caplog) -> None:
        async def cb(key, *, reason):  # pragma: no cover — never invoked
            return None

        mgr.set_recycle_callback(cb)
        with caplog.at_level("WARNING", logger="kiro_crew.session"):
            mgr.set_recycle_callback(cb)
        assert "Recycle callback already registered" in caplog.text
        assert mgr._on_recycled is cb

    @pytest.mark.asyncio
    async def test_a_raising_recycle_callback_never_escapes(self, mgr, caplog) -> None:
        cb = AsyncMock(side_effect=RuntimeError("boom"))
        mgr.set_recycle_callback(cb)
        with caplog.at_level(logging.ERROR, logger="kiro_crew.session"):
            await mgr._fire_recycle_callback("dashboard:a", reason="rss")
        cb.assert_awaited_once_with("dashboard:a", reason="rss")
        assert "Recycle callback failed for dashboard:a" in caplog.messages


# ── _resolve_agent_model ──────────────────────────────────────


class TestResolveAgentModel:
    @pytest.fixture(autouse=True)
    def _clear_class_cache(self):
        SessionManager._agent_model_cache = {}
        yield
        SessionManager._agent_model_cache = {}

    def test_a_missing_agents_dir_resolves_to_auto(self, tmp_path) -> None:
        """``stat()`` on an absent dir raises OSError; mtime 0.0 must be used as
        the cache stamp rather than the lookup blowing up."""
        missing = tmp_path / "nope"
        with patch("kiro_crew.session.kiro_agents_dir_path", return_value=missing):
            assert SessionManager._resolve_agent_model("researcher") == "auto"
        assert SessionManager._agent_model_cache["researcher"][1] == 0.0

    @pytest.mark.parametrize(
        "file_text, expected",
        [
            # A hand-edited agent JSON with a syntax error must not take the whole
            # resolver down — every other agent's model would stop resolving.
            pytest.param("{not json", "auto", id="an_unparsable_agent_file_is_skipped_not_fatal"),
            pytest.param(
                '{"name": "researcher", "model": "sonnet-9"}',
                "sonnet-9",
                id="a_readable_agent_file_supplies_its_pinned_model",
            ),
        ],
    )
    def test_agent_file_model_resolution(self, tmp_path, file_text, expected) -> None:
        agents = tmp_path / "agents"
        agents.mkdir()
        (agents / "researcher.json").write_text(file_text, encoding="utf-8")
        with patch("kiro_crew.session.kiro_agents_dir_path", return_value=agents):
            assert SessionManager._resolve_agent_model("researcher") == expected

    def test_a_raising_spec_reader_falls_back_to_auto(self, tmp_path) -> None:
        agents = tmp_path / "agents"
        agents.mkdir()
        (agents / "researcher.json").write_text('{"name": "researcher"}', encoding="utf-8")
        with (
            patch("kiro_crew.session.kiro_agents_dir_path", return_value=agents),
            patch("kiro_crew.session._read_agent_spec", side_effect=RuntimeError("bad spec")),
        ):
            assert SessionManager._resolve_agent_model("researcher") == "auto"


# ── Runtime PID probes ───────────────────────────────────────────────────────


class TestRuntimePidProbes:
    def test_the_row_carries_the_backend_session_id_only_within_its_bound(self, mgr) -> None:
        # The id is backend-authored and retained on every Sessions poll, so it is
        # bounded where it is retained: an oversize one is carried as None, never
        # truncated to a string that would name a different crew log unit.
        from kiro_crew.validation import MAX_ACP_SESSION_ID_LEN

        _register(
            mgr, "dashboard:fits", provider=_provider(session_id="s" * MAX_ACP_SESSION_ID_LEN)
        )
        _register(
            mgr, "dashboard:long", provider=_provider(session_id="s" * (MAX_ACP_SESSION_ID_LEN + 1))
        )
        _register(mgr, "dashboard:empty", provider=_provider(session_id=""))
        _register(mgr, "dashboard:none", provider=_provider())
        rows = {r["key"]: r for r in mgr.runtime_pids()}
        assert rows["dashboard:fits"]["sid"] == "s" * MAX_ACP_SESSION_ID_LEN
        assert rows["dashboard:long"]["sid"] is None
        assert rows["dashboard:empty"]["sid"] is None
        assert rows["dashboard:none"]["sid"] is None

    def test_a_runtime_reporting_a_nonpositive_pid_is_omitted(self, mgr) -> None:
        mgr._bg_runtime = SimpleNamespace(is_alive=lambda: True, pid=0, _spawn_monotonic=1.0)
        assert [r for r in mgr.runtime_pids() if r["key"] == "Background runtime"] == []

    def test_a_raising_liveness_probe_drops_only_that_row(self, mgr) -> None:
        def boom():
            raise RuntimeError("probe exploded")

        mgr._bg_runtime = SimpleNamespace(is_alive=boom, pid=42)
        mgr._subagent_runtimes["dashboard:a"] = SimpleNamespace(
            is_alive=lambda: True, pid=99, _spawn_monotonic=None
        )
        rows = mgr.runtime_pids()
        labels = {r["key"] for r in rows}
        assert "Background runtime" not in labels
        assert "Subagent runtime (dashboard:a)" in labels

    def test_a_raising_bg_probe_does_not_break_the_sweep_shield(self, mgr) -> None:
        def boom():
            raise RuntimeError("probe exploded")

        mgr._bg_runtime = SimpleNamespace(is_alive=boom, pid=42)
        mgr._subagent_runtimes["dashboard:a"] = SimpleNamespace(is_alive=lambda: True, pid=99)
        assert mgr._companion_runtime_pids() == {99}


# ── Warm-pool queue races ────────────────────────────────────────────────────


class TestWarmPoolQueueRaces:
    def test_claim_loses_the_entry_between_check_and_take(self, mgr) -> None:
        mgr._warm_pool = _RacedQueue()
        mgr._pool_agent = "kirocrew"
        assert mgr._claim_from_pool("kirocrew") is None

    def test_pool_pid_peek_survives_a_lost_entry(self, mgr) -> None:
        mgr._warm_pool = _RacedQueue()
        mgr._pool_sweep_pids.add(77)
        assert mgr._pool_pids() == {77}

    @pytest.mark.asyncio
    async def test_drain_warm_pool_survives_a_lost_entry(self, mgr) -> None:
        mgr._warm_pool = _RacedQueue()
        assert await mgr.drain_warm_pool() == []

    @pytest.mark.asyncio
    async def test_refresh_defaults_survives_a_lost_entry(self, mgr) -> None:
        mgr._warm_pool = _RacedQueue()
        mgr._discard_pool_provider = AsyncMock()
        with (
            patch.object(mgr, "start_pool", AsyncMock()) as start_pool,
            patch("kiro_crew.session.build_provider_factory", return_value=MagicMock()),
        ):
            await mgr.refresh_defaults()
        mgr._discard_pool_provider.assert_not_called()
        start_pool.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_reload_provider_factory_survives_a_lost_entry(self, mgr) -> None:
        mgr._warm_pool = _RacedQueue()
        mgr._discard_pool_provider = AsyncMock()
        stale = _register(mgr, "dashboard:a")
        with (
            patch.object(mgr, "start_pool", AsyncMock()),
            patch("kiro_crew.session.build_provider_factory", return_value=MagicMock()),
        ):
            await mgr.reload_provider_factory()
        assert mgr._sessions == {}
        stale.provider.shutdown.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_health_sweep_survives_a_lost_entry(self, mgr) -> None:
        mgr._pool_size = 1
        mgr._warm_pool = _RacedQueue()
        mgr._fill_warm_pool = AsyncMock()
        mgr._discard_pool_provider = AsyncMock()
        mgr._pool_sweep_pids.add(77)
        await mgr._sweep_warm_pool_once()
        mgr._discard_pool_provider.assert_not_called()
        assert mgr._pool_sweep_pids == set(), "the sweep shield is cleared"

    @pytest.mark.asyncio
    async def test_health_sweep_no_ops_when_the_pool_is_disabled(self, mgr) -> None:
        """With ``pool_size == 0`` the sweep must not even look at the queue —
        reading it would make a disabled pool pay for a sweep it cannot use."""

        class _Tripwire(_RacedQueue):
            def qsize(self) -> int:
                raise AssertionError("the sweep read the queue on a disabled pool")

        mgr._pool_size = 0
        mgr._warm_pool = _Tripwire()
        await mgr._sweep_warm_pool_once()

    @pytest.mark.asyncio
    async def test_a_raising_liveness_probe_counts_as_dead(self, mgr) -> None:
        """The probe is the ONLY liveness signal; a provider that cannot answer
        must be discarded, not re-enqueued as healthy."""

        def boom():
            raise RuntimeError("rpc wedged")

        dead = _provider(is_process_alive=boom, exit_code=None)
        mgr._pool_size = 1
        mgr._pool_ttl_secs = 0
        await mgr._warm_pool.put((dead, 0.0))
        mgr._fill_warm_pool = AsyncMock()
        mgr._discard_pool_provider = AsyncMock()
        await mgr._sweep_warm_pool_once()
        assert mgr._warm_pool.qsize() == 0  # not re-enqueued as healthy
        mgr._discard_pool_provider.assert_awaited_once()
        assert mgr._discard_pool_provider.await_args.args[0] is dead


class TestPoolHealthLoop:
    @pytest.mark.asyncio
    async def test_a_failing_sweep_is_logged_and_the_loop_keeps_going(self, mgr) -> None:
        """A sweep failure must not end the loop — the pool would then never be
        swept again for the gateway's whole lifetime."""
        mgr._POOL_HEALTH_INTERVAL = 0
        sweep = AsyncMock(side_effect=[RuntimeError("sweep blew up"), asyncio.CancelledError])
        mgr._sweep_warm_pool_once = sweep
        with pytest.raises(asyncio.CancelledError):
            await mgr._pool_health_loop()
        assert sweep.await_count == 2


class TestPoolDecisionMetric:
    def test_a_failing_recorder_never_reaches_the_caller(self, mgr, caplog) -> None:
        with patch("kiro_crew.session.get_recorder", side_effect=RuntimeError("no otel")):
            with caplog.at_level(logging.DEBUG, logger="kiro_crew.session"):
                mgr._record_pool_decision("hit", "dashboard:a")
        assert "pool decision metric emit failed" in caplog.messages


# ── Pool provider discard ────────────────────────────────────────────────────


class TestDiscardPoolProvider:
    @pytest.mark.asyncio
    async def test_a_base_exception_during_shutdown_still_dispatches_the_kill(self, mgr) -> None:
        """A non-``Exception`` BaseException (a cancellation-class escape) must
        not skip the hard kill — the provider would leak its whole process tree."""

        async def shutdown():
            raise _Bang()

        provider = _provider(shutdown=shutdown)
        with patch("kiro_crew.session._sync_kill_provider") as killer:
            with pytest.raises(_Bang):
                await mgr._discard_pool_provider(provider, "unit")
        # Dispatched to the executor; wait on the field the assertion reads.
        # MagicMock sets call_args *after* it bumps call_count, so waiting on
        # call_count can return while call_args is still None on a slow runner.
        await async_wait_until(lambda: killer.call_args is not None)
        assert killer.call_args.args[0] is provider

    @pytest.mark.asyncio
    async def test_an_unanswerable_liveness_probe_reads_as_dead(self, mgr) -> None:
        """With no tracked PID the provider's own view is the fallback; a raising
        probe must resolve to "gone" rather than trigger a kill on nothing."""

        def boom():
            raise RuntimeError("wedged")

        provider = _provider(is_process_alive=boom)
        with patch("kiro_crew.session._sync_kill_provider") as killer:
            await mgr._discard_pool_provider(provider, "unit")
        assert killer.call_count == 0


# ── Stale-session eviction ───────────────────────────────────────────────────


class TestEvictStaleSession:
    @pytest.mark.asyncio
    async def test_a_failing_shutdown_still_leaves_the_entry_evicted(self, mgr) -> None:
        sess = _register(
            mgr, "task:step1", provider=_provider(shutdown=AsyncMock(side_effect=OSError))
        )
        await mgr._evict_stale_session("task:step1", sess)
        assert "task:step1" not in mgr._sessions

    @pytest.mark.asyncio
    async def test_an_entry_owned_by_someone_else_is_left_alone(self, mgr) -> None:
        ours = _Session(provider=_provider())
        theirs = _register(mgr, "task:step1")
        await mgr._evict_stale_session("task:step1", ours)
        assert mgr._sessions["task:step1"] is theirs
        ours.provider.shutdown.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_eviction_unlinks_temp_files_from_the_session_queue(self, mgr, tmp_path) -> None:
        img = tmp_path / "img.png"
        img.write_bytes(b"fake")
        sess = _register(mgr, "task:step1")
        sess.queue.append(("ts1", "queued", {"image_temp_paths": [str(img)]}))
        await mgr._evict_stale_session("task:step1", sess)
        assert not img.exists()


# ── Background provider dispatch ─────────────────────────────────────────────


class TestBackgroundProviderDispatch:
    def test_an_unreadable_backend_setting_defaults_to_the_kiro_backend(self, mgr) -> None:
        """``_bg`` must keep working when the config object cannot answer — the
        alternative is losing chat titles and consolidation to a config edge."""

        class _Boom:
            @property
            def acp_backend(self):
                raise RuntimeError("config exploded")

        mgr._cfg = SimpleNamespace(agent=_Boom())
        assert mgr._bg_backend_supports_runtime() is True

    def test_a_non_string_backend_defaults_to_the_kiro_backend(self, mgr) -> None:
        """A non-string value degrades to the floor backend for dispatch,
        mirroring the loader's ``_normalize_acp_backend`` posture."""
        mgr._cfg = SimpleNamespace(agent=SimpleNamespace(acp_backend=object()))
        assert mgr._bg_backend_supports_runtime() is True

    def test_a_runtime_incapable_backend_falls_through_to_the_provider_path(self, mgr) -> None:
        """A backend outside ACP_BACKENDS_ACP_RUNTIME must dispatch to the
        provider-backed ``_Session`` path even while agent.provider reads
        "acp" — the predicate is keyed on acp_backend, never on provider."""
        mgr._cfg = SimpleNamespace(
            agent=SimpleNamespace(provider="acp", acp_backend=ACP_BACKEND_CLAUDE)
        )
        assert mgr._bg_backend_supports_runtime() is False

    def test_the_kas_backend_is_runtime_capable(self, mgr) -> None:
        mgr._cfg = SimpleNamespace(agent=SimpleNamespace(acp_backend=ACP_BACKEND_KAS))
        assert mgr._bg_backend_supports_runtime() is True

    @pytest.mark.asyncio
    async def test_ensure_background_no_ops_without_a_factory(self, mgr) -> None:
        await mgr._ensure_background()
        assert BACKGROUND_KEY not in mgr._sessions

    @pytest.mark.asyncio
    async def test_losing_the_background_race_shuts_the_duplicate_down(self, cfg) -> None:
        """Two concurrent ``_ensure_background`` calls must leave ONE registered
        provider and no orphan: the loser tears its own provider down."""
        winner = _provider()
        loser = _provider()

        async def _start():
            # A racing coroutine registered the key while we were starting.
            mgr._sessions[BACKGROUND_KEY] = _Session(
                provider=winner, first_turn=FirstTurnState.NOTHING_ARMED
            )

        loser.start = _start
        mgr = SessionManager(cfg, provider_factory=lambda *a, **k: loser)
        await mgr._ensure_background()
        assert mgr._sessions[BACKGROUND_KEY].provider is winner
        loser.shutdown.assert_awaited_once()


class TestGetBgSessionRespawn:
    """``get_bg_session`` retries a dead ``_bg`` runtime exactly once."""

    @pytest.fixture
    def fake_runtime_cls(self):
        import kiro_crew.acp.runtime as runtime_mod

        created: list[object] = []

        class _FakeRuntime:
            def __init__(self, **kwargs) -> None:
                self.kwargs = kwargs
                self.pid = 4242
                created.append(self)

            async def spawn(self, start_priority=None) -> None:
                return None

            def is_alive(self) -> bool:
                return True

            def has_active_sessions(self) -> bool:
                return True

            async def create_session(self, **kwargs):
                return SimpleNamespace(session_id="sid-fresh", kas_memory_mode="")

            async def kill(  # pragma: no cover — replacement only
                self, *, expected: bool = False, reason: str = ""
            ) -> None:
                return None

        with patch.object(runtime_mod, "AcpRuntime", _FakeRuntime):
            yield created

    @pytest.mark.asyncio
    async def test_a_dead_runtime_is_reaped_before_being_replaced(
        self, mgr, fake_runtime_cls
    ) -> None:
        """Overwriting without ``kill()`` would leak the process AND its
        sweep-protected PID, so the reap must happen even when it fails."""
        doomed = SimpleNamespace(
            is_alive=lambda: False,
            pid=11,
            kill=AsyncMock(side_effect=RuntimeError("kill failed")),
        )
        mgr._bg_runtime = doomed
        handle = await mgr.get_bg_session()
        assert handle.session_id == "sid-fresh"
        doomed.kill.assert_awaited_once()
        assert len(fake_runtime_cls) == 1
        assert mgr._bg_runtime is fake_runtime_cls[0]

    @pytest.mark.asyncio
    async def test_a_still_live_runtime_that_keeps_failing_gives_up_after_one_retry(
        self, mgr, fake_runtime_cls
    ) -> None:
        from kiro_crew.acp.runtime import AcpRuntimeDead

        create = AsyncMock(side_effect=AcpRuntimeDead("gone"))
        mgr._bg_runtime = SimpleNamespace(
            is_alive=lambda: True,
            has_active_sessions=lambda: True,
            _is_stale=AsyncMock(return_value=None),  # healthy, so never displaced
            sandbox_mode=mgr._cfg.agent.sandbox,
            pid=UNALLOCATABLE_PID,
            create_session=create,
            kill=AsyncMock(),
        )
        with pytest.raises(AcpRuntimeDead):
            await mgr.get_bg_session()
        # One initial attempt plus exactly one retry — not an unbounded loop.
        assert create.await_count == 2
        assert fake_runtime_cls == []

    @pytest.mark.asyncio
    async def test_a_runtime_that_dies_mid_create_is_reaped_and_respawned(
        self, mgr, fake_runtime_cls
    ) -> None:
        from kiro_crew.acp.runtime import AcpRuntimeDead

        alive = [True]

        async def create_session(**kwargs):
            alive[0] = False
            raise AcpRuntimeDead("died mid-create")

        doomed = SimpleNamespace(
            is_alive=lambda: alive[0],
            has_active_sessions=lambda: True,
            _is_stale=AsyncMock(return_value=None),  # healthy, so never displaced
            sandbox_mode=mgr._cfg.agent.sandbox,
            pid=UNALLOCATABLE_PID,
            create_session=create_session,
            kill=AsyncMock(side_effect=RuntimeError("kill failed")),
        )
        mgr._bg_runtime = doomed
        handle = await mgr.get_bg_session()
        assert handle.session_id == "sid-fresh"
        doomed.kill.assert_awaited_once()
        assert len(fake_runtime_cls) == 1


# ── reset() teardown ─────────────────────────────────────────────────────────


@pytest.fixture
def no_child_scan():
    """Neutralize the three ``acp.client`` helpers ``reset`` calls.

    They read ``/proc`` (or spawn ``ps``/``pgrep`` on macOS) and are the reason
    a naive reset test cannot run on a CI runner.
    """
    with (
        patch("kiro_crew.acp.client._get_child_pids", return_value=[]),
        patch("kiro_crew.acp.client._capture_child_records", return_value={}),
        patch("kiro_crew.acp.client._kill_escaped_children") as sweep,
    ):
        yield sweep


class TestResetTeardown:
    @pytest.mark.asyncio
    async def test_an_ephemeral_claude_process_supplies_the_pid_to_verify(
        self, mgr, no_child_scan, monkeypatch
    ) -> None:
        """With neither an ACP client nor a long-lived ``_proc``, the ephemeral
        ``_active_proc`` is the only handle to the process — reset must find it,
        or the post-shutdown liveness check silently probes nothing."""
        probed: list[int] = []
        monkeypatch.setattr(platform_compat, "pid_exists", lambda pid: probed.append(pid) or False)
        provider = _provider(_active_proc=SimpleNamespace(returncode=None, pid=4242))
        _register(mgr, "dashboard:a", provider=provider)

        assert await mgr.reset("dashboard:a") is True
        assert probed == [4242]

    @pytest.mark.asyncio
    async def test_a_survivor_whose_tree_and_pid_kills_both_fail_is_not_fatal(
        self, mgr, no_child_scan, monkeypatch
    ) -> None:
        monkeypatch.setattr(platform_compat, "pid_exists", lambda pid: True)
        tree = AsyncMock(side_effect=OSError("no such pgid"))
        single = AsyncMock(side_effect=ProcessLookupError)
        monkeypatch.setattr(platform_compat, "kill_process_tree_async", tree)
        monkeypatch.setattr(platform_compat, "kill_pid_async", single)
        provider = _provider(_proc=SimpleNamespace(returncode=None, pid=4242))
        _register(mgr, "dashboard:a", provider=provider)

        assert await mgr.reset("dashboard:a") is True
        tree.assert_awaited_once()
        single.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_a_failing_child_sweep_is_logged_not_raised(
        self, mgr, no_child_scan, monkeypatch
    ) -> None:
        monkeypatch.setattr(platform_compat, "pid_exists", lambda pid: False)
        no_child_scan.side_effect = RuntimeError("sweep exploded")
        provider = _provider(
            _client=SimpleNamespace(_pid=4242, _child_pids={99: object()}),
        )
        _register(mgr, "dashboard:a", provider=provider)

        assert await mgr.reset("dashboard:a") is True
        assert no_child_scan.called

    @pytest.mark.asyncio
    async def test_a_failing_subagent_runtime_release_still_completes_the_reset(
        self, mgr, no_child_scan
    ) -> None:
        _register(mgr, "dashboard:a")
        mgr._subagent_runtimes["dashboard:a"] = SimpleNamespace()
        mgr.release_subagent_runtime = AsyncMock(side_effect=RuntimeError("runtime wedged"))

        assert await mgr.reset("dashboard:a") is True
        assert "dashboard:a" not in mgr._sessions
        mgr.release_subagent_runtime.assert_awaited_once_with("dashboard:a")


# ── Drain of unfinished turns ────────────────────────────────────────────────


class TestDrainActiveTurns:
    @pytest.mark.asyncio
    async def test_every_uncooperative_shape_is_counted_and_none_escapes(self, mgr) -> None:
        """Four ways a provider can refuse to reach a safe boundary. Each is
        swallowed per-provider, and all four still count as drained so the
        caller's log reflects what it waited on."""
        no_cancel = _provider(has_unfinished_turn=lambda: True, cancel=None)
        raising = _provider(
            has_unfinished_turn=lambda: True,
            cancel=AsyncMock(side_effect=RuntimeError("cancel exploded")),
        )
        waiter_timeout = _provider(
            has_unfinished_turn=lambda: True,
            cancel=AsyncMock(return_value="no_turn"),
            wait_turn_done=AsyncMock(side_effect=asyncio.TimeoutError),
        )
        waiter_broken = _provider(
            has_unfinished_turn=lambda: True,
            cancel=AsyncMock(return_value="no_turn"),
            wait_turn_done=AsyncMock(side_effect=RuntimeError("waiter exploded")),
        )
        for i, p in enumerate((no_cancel, raising, waiter_timeout, waiter_broken)):
            _register(mgr, f"dashboard:{i}", provider=p)

        assert await mgr.drain_active_turns(timeout=0.05) == 4
        waiter_timeout.wait_turn_done.assert_awaited_once()
        waiter_broken.wait_turn_done.assert_awaited_once()


# ── close_all ────────────────────────────────────────────────────────────────


class TestCloseAll:
    @pytest.mark.asyncio
    async def test_every_teardown_step_can_fail_and_shutdown_still_completes(self, mgr) -> None:
        """Shutdown is the last chance to release kiro-cli's native session
        locks, so no single failing step may abort the rest of it."""
        mgr.drain_active_turns = AsyncMock(side_effect=RuntimeError("drain exploded"))
        bg = SimpleNamespace(kill=AsyncMock(side_effect=RuntimeError("bg kill failed")))
        mgr._bg_runtime = bg
        mgr._subagent_runtimes["dashboard:a"] = SimpleNamespace()
        mgr.release_subagent_runtime = AsyncMock(side_effect=RuntimeError("release failed"))
        sess = _register(
            mgr, "dashboard:a", provider=_provider(shutdown=AsyncMock(side_effect=OSError))
        )

        await mgr.close_all()

        bg.kill.assert_awaited_once()
        assert mgr._bg_runtime is None
        assert mgr._sessions == {}
        sess.provider.shutdown.assert_awaited_once()
        assert mgr._closing is True

    @pytest.mark.asyncio
    async def test_the_pool_drain_survives_a_lost_entry(self, mgr) -> None:
        mgr.drain_active_turns = AsyncMock(return_value=0)
        mgr._warm_pool = _RacedQueue()
        await mgr.close_all()
        assert mgr._sessions == {}


# ── release(cleanup=True) ────────────────────────────────────────────────────


class TestReleaseCleanup:
    def test_an_unreadable_session_id_does_not_block_the_release(self, mgr) -> None:
        """The semaphore release is the important half: skipping it on a failed
        cleanup probe would wedge the key for the rest of the process."""

        class _Provider(SimpleNamespace):
            @property
            def session_id(self):
                raise RuntimeError("no session id")

        sess = _register(mgr, "subagent:run1", provider=_Provider())
        sess.semaphore._value = 0
        mgr.release("subagent:run1", cleanup=True)
        assert sess.semaphore._value == 1


# ── stop_turn hooks ──────────────────────────────────────────────────────────


class TestStopTurnHooks:
    @pytest.mark.asyncio
    async def test_a_failing_soft_hook_still_reports_a_soft_stop(self, mgr) -> None:
        provider = _provider(cancel=AsyncMock(return_value="acked"))
        sess = _register(mgr, "dashboard:a", provider=provider)
        outcome = await mgr.stop_turn(
            "dashboard:a", on_soft=AsyncMock(side_effect=RuntimeError("hook exploded"))
        )
        assert outcome == "soft"
        assert sess.prev_turn_cancelled is True

    @pytest.mark.asyncio
    async def test_a_failing_hard_hook_still_reports_a_hard_stop(self, mgr, no_child_scan) -> None:
        provider = _provider(
            cancel=AsyncMock(return_value="acked"),
            runtime_abort_target=lambda: None,
        )
        _register(mgr, "dashboard:a", provider=provider)
        outcome = await mgr.stop_turn(
            "dashboard:a",
            force=True,
            on_hard=AsyncMock(side_effect=RuntimeError("hook exploded")),
        )
        assert outcome == "hard"
        assert "dashboard:a" not in mgr._sessions
        # The eager respawn task has no factory to use; drain it so the loop
        # does not report a pending task at teardown.
        await asyncio.gather(*mgr._background_tasks, return_exceptions=True)


# ── recycle_background refusals ──────────────────────────────────────────────


class TestRecycleBackgroundRefusals:
    @pytest.mark.asyncio
    async def test_a_dead_background_provider_is_not_recycled_under_us(self, mgr) -> None:
        """``_reacquire_and_validate`` failing means we own nothing — tearing
        anything down here would kill a session another path already owns."""
        provider = _provider(is_process_alive=lambda: False)
        sess = _register(mgr, BACKGROUND_KEY, provider=provider)
        await mgr.recycle_background()
        assert mgr._sessions[BACKGROUND_KEY] is sess
        assert sess.semaphore._value == 1

    @pytest.mark.asyncio
    async def test_a_full_background_session_with_no_factory_keeps_its_provider(self, mgr) -> None:
        provider = _provider(context_usage_pct=lambda: 88.0)
        sess = _register(mgr, BACKGROUND_KEY, provider=provider)
        await mgr.recycle_background()
        assert sess.provider is provider
        provider.shutdown.assert_not_awaited()
        assert sess.semaphore._value == 1

    @pytest.mark.asyncio
    async def test_a_failing_shutdown_of_the_replaced_provider_is_swallowed(self, cfg) -> None:
        old = _provider(
            context_usage_pct=lambda: 88.0,
            shutdown=AsyncMock(side_effect=OSError("shutdown exploded")),
        )
        new = _provider(start=AsyncMock())
        mgr = SessionManager(cfg, provider_factory=lambda *a, **k: new)
        sess = _register(mgr, BACKGROUND_KEY, provider=old)

        await mgr.recycle_background()

        assert sess.provider is new
        old.shutdown.assert_awaited_once()
        assert sess.semaphore._value == 1


# ── open_task_session ────────────────────────────────────────────────────────


class TestOpenTaskSession:
    @pytest.mark.asyncio
    async def test_reusing_a_live_session_adopts_the_callers_approval_policy(self, mgr) -> None:
        """A later step of the same run may escalate to auto-approval; the
        reused session must adopt it rather than keep the first step's policy."""
        sess = _register(mgr, "taskrunner:run1:step2", approval_policy="")
        provider, is_new, resumed = await mgr.open_task_session(
            "taskrunner:run1", "taskrunner:run1:step2", approval_policy="auto"
        )
        assert (provider, is_new, resumed) == (sess.provider, False, False)
        assert sess.approval_policy == "auto"
        mgr.release("taskrunner:run1:step2")

    @pytest.mark.asyncio
    async def test_losing_the_cold_start_race_tears_down_the_duplicate(self, mgr) -> None:
        """Two steps cold-starting the same key must leave ONE registered
        session; the loser terminates its own extra session on the shared
        runtime even when that teardown fails."""
        key = "taskrunner:run1:step2"
        winner_provider = _provider()

        async def create_session(**kwargs):
            # A racing step registered the key while our RPC was in flight.
            mgr._sessions[key] = _Session(
                provider=winner_provider, first_turn=FirstTurnState.NOTHING_ARMED
            )
            return SimpleNamespace(session_id="sid-dup", kas_memory_mode="")

        runtime = SimpleNamespace(create_session=create_session)
        mgr._get_or_bootstrap_run_runtime = AsyncMock(return_value=runtime)

        dup = _provider(shutdown=AsyncMock(side_effect=RuntimeError("terminate failed")))
        with patch(
            "kiro_crew.acp.session_provider.AcpSessionProvider",
            side_effect=lambda handle, rt, **_kw: dup,
        ):
            provider, is_new, resumed = await mgr.open_task_session("taskrunner:run1", key)

        assert (provider, is_new, resumed) == (winner_provider, False, False)
        dup.shutdown.assert_awaited_once()
        assert mgr._sessions[key].provider is winner_provider
        mgr.release(key)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("case", "agent", "model", "effort", "bad_option"),
    [
        ("bot-pin", "dev-bot", "gpt-6.2-sol", "xhigh", ""),
        ("crew-defaults", None, "gpt-6.3-astra", "low", ""),
        ("effort-only", "dev-bot", "gpt-6.3-astra", "xhigh", ""),
        ("unsupported-effort", "dev-bot", "gpt-6.2-sol", "", ""),
        ("missing-effort-option", "dev-bot", "gpt-6.2-sol", "", ""),
        ("no-pins", None, "", "", ""),
        ("refused-model", "dev-bot", "gpt-6.2-sol", "xhigh", "model"),
        ("model-transport", "dev-bot", "gpt-6.2-sol", "xhigh", "model"),
        ("refresh-model", "dev-bot", "gpt-6.2-sol", "xhigh", ""),
        ("refused-effort", "dev-bot", "gpt-6.2-sol", "xhigh", "reasoning_effort"),
        ("effort-readback", "dev-bot", "gpt-6.2-sol", "xhigh", "reasoning_effort"),
    ],
)
async def test_taskrunner_codex_applies_model_and_effort_before_returning(
    cfg, mgr, monkeypatch, case, agent, model, effort, bad_option
):
    from kiro_crew.acp.client import AcpError, AcpProcessDied
    from kiro_crew.acp.session_handle import AcpSessionHandle, WatchdogSettings
    from kiro_crew.config.loader import KiroCrewAgentConfig
    from kiro_crew.session_capabilities import CapabilityPreparation

    cfg.agent.acp_backend = "codex"
    auto_model = case in ("effort-only", "no-pins")
    cfg.agent.model = "auto" if auto_model else "gpt-6.3-astra"
    cfg.agent.reasoning_effort = "" if auto_model else "low"
    cfg.agents["dev-bot"] = KiroCrewAgentConfig(
        model="auto" if auto_model else "gpt-6.2-sol",
        reasoning_effort="max" if case == "unsupported-effort" else "xhigh",
    )
    key = "taskrunner:run7:task1"
    runtime = MagicMock(acp_backend="codex")
    handle = AcpSessionHandle(
        session_id="sid-step",
        queue=asyncio.Queue(),
        runtime=runtime,
        watchdog=WatchdogSettings(),
    )
    options = [
        {
            "id": "model",
            "type": "select",
            "currentValue": "gpt-6.3-astra",
            "options": [{"value": "gpt-6.3-astra"}, {"value": "gpt-6.2-sol"}],
        },
        {
            "id": "reasoning_effort",
            "type": "select",
            "currentValue": "medium",
            "options": [{"value": level} for level in ("low", "medium", "xhigh")],
        },
    ]
    if case == "missing-effort-option":
        options.pop()
    if case == "refresh-model":
        target = options[0]["options"].pop()

        async def refresh_models(*, force):
            assert force is True
            options[0]["options"].append(target)
            handle.store_session_config({"configOptions": options})
            return handle.available_models

        monkeypatch.setattr(handle, "refresh_available_models", refresh_models)
    handle.store_session_config({"configOptions": options})
    writes = []

    async def set_config_option(option, value):
        assert key not in mgr._sessions
        selected = next(record for record in options if record["id"] == option)
        assert value in [candidate["value"] for candidate in selected["options"]]
        if option == bad_option:
            if case == "model-transport":
                raise AcpProcessDied("Codex disconnected")
            if case != "effort-readback":
                raise AcpError("Invalid params", code=-32602)
            # A successful reply can still show the previous setting.
            return
        selected["currentValue"] = value
        writes.append((option, value))

    monkeypatch.setattr(handle, "set_config_option", set_config_option)
    monkeypatch.setattr(
        "kiro_crew.session_capabilities.prepare_runtime",
        lambda agent, *_: CapabilityPreparation(agent or ""),
    )
    provider = _provider()
    monkeypatch.setattr(
        "kiro_crew.session._load_acp_session_provider_type",
        lambda: lambda *args, **kwargs: provider,
    )
    runtime.create_session = AsyncMock(return_value=handle)
    mgr._get_or_bootstrap_run_runtime = AsyncMock(return_value=runtime)
    mgr._bg_backend_supports_runtime = lambda: True

    if bad_option:
        error = (
            pytest.raises(AcpProcessDied, match="Codex disconnected")
            if case == "model-transport"
            else pytest.raises(ValueError, match="could not apply the Task Runner")
        )
        with error:
            await mgr.open_task_session("taskrunner:run7:runtime", key, agent=agent)
        assert key not in mgr._sessions
        provider.shutdown.assert_awaited_once()
        return

    _, is_new, _ = await mgr.open_task_session("taskrunner:run7:runtime", key, agent=agent)
    try:
        assert is_new
        expected = [] if auto_model else [("model", model)]
        if effort:
            expected.append(("reasoning_effort", effort))
        assert writes == expected
        assert options[0]["currentValue"] == (model or "gpt-6.3-astra")
        if len(options) > 1:
            assert options[1]["currentValue"] == (effort or "medium")
    finally:
        mgr.release(key)


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["taskrunner:run8:task1", "taskrunner:run8:task1:review"])
@pytest.mark.parametrize(
    ("case", "writes"),
    [
        ("spec-pin", [("model", "claude-opus-5.5"), ("effortLevel", "max")]),
        ("member-pin", [("model", "claude-opus-5.5"), ("effortLevel", "low")]),
        ("crew-default", [("model", "claude-sonnet-5.5"), ("effortLevel", "max")]),
        ("cli-default", [("model", "claude-sonnet-5.5"), ("effortLevel", "max")]),
        ("no-pins", []),
        ("unserved-model", []),
        ("level-not-offered", [("model", "claude-opus-5.5"), ("effortLevel", "high")]),
        ("refused-effort", [("model", "claude-opus-5.5")]),
    ],
)
async def test_taskrunner_kas_session_starts_on_the_chats_model_and_effort(
    cfg, mgr, monkeypatch, key, case, writes
):
    """A run's step and review sessions on KAS take the pins a chat takes, before
    anyone can send them a prompt. A pin that does not land never ends the run."""
    from kiro_crew.acp.client import AcpError
    from kiro_crew.acp.session_handle import AcpSessionHandle, WatchdogSettings
    from kiro_crew.config.loader import KiroCrewAgentConfig
    from kiro_crew.session_capabilities import CapabilityPreparation

    unpinned = case in ("cli-default", "no-pins")
    cfg.agent.acp_backend = ACP_BACKEND_KAS
    cfg.agent.model = "auto" if unpinned else "claude-sonnet-5.5"
    cfg.agent.reasoning_effort = "max"
    pinned = ("spec-pin", "level-not-offered", "refused-effort")
    specs = dict.fromkeys(pinned, "claude-opus-5.5")
    specs["unserved-model"] = "claude-not-served"
    monkeypatch.setattr(
        type(cfg),
        "_resolve_named_agent_model",
        staticmethod(lambda agent, agents_dir=None: specs.get(case, "")),
    )
    if case == "member-pin":
        cfg.agents["custom"] = KiroCrewAgentConfig(model="claude-opus-5.5", reasoning_effort="low")
    monkeypatch.setattr(
        "kiro_crew.acp.kas_cli_settings.kiro_cli_default_model",
        lambda work_dir=None: "claude-sonnet-5.5" if case == "cli-default" else "",
    )
    monkeypatch.setattr(
        "kiro_crew.session_capabilities.prepare_runtime",
        lambda agent, *_: CapabilityPreparation(agent if agent in cfg.agents else ""),
    )
    runtime = MagicMock(acp_backend=ACP_BACKEND_KAS, defers_mcp_tools=False)
    runtime._harness = SimpleNamespace(bundle_engine_version=KAS_PIN_VERSION)
    handle = AcpSessionHandle(
        session_id="sid-step", queue=asyncio.Queue(), runtime=runtime, watchdog=WatchdogSettings()
    )
    model = {
        "id": "model",
        "type": "select",
        "currentValue": "auto",
        "options": [{"value": m} for m in ("auto", "claude-opus-5.5", "claude-sonnet-5.5")],
    }
    handle.store_session_config({"configOptions": [model]})
    written = []
    levels = ["low", "medium", "high"] + ([] if case == "level-not-offered" else ["max"])

    async def set_config_option(option, value):
        assert key not in mgr._sessions
        if option == "effortLevel" and value not in levels:
            raise AcpError("Invalid params", code=-32602)
        if option == "effortLevel" and case == "refused-effort":
            raise AcpError("KAS is busy", code=-32603)
        written.append((option, value))
        if option == "model":
            # KAS offers its effort select only once a concrete model is set.
            effort = {
                "id": "effortLevel",
                "type": "select",
                "currentValue": "medium",
                "options": [{"value": level} for level in levels],
            }
            handle.store_session_config(
                {"configOptions": [{**model, "currentValue": value}, effort]}
            )

    monkeypatch.setattr(handle, "set_config_option", set_config_option)
    provider = _provider()
    monkeypatch.setattr(
        "kiro_crew.session._load_acp_session_provider_type",
        lambda: lambda *args, **kwargs: provider,
    )
    runtime.create_session = AsyncMock(return_value=handle)
    mgr._get_or_bootstrap_run_runtime = AsyncMock(return_value=runtime)
    mgr._bg_backend_supports_runtime = lambda: True

    _, is_new, _ = await mgr.open_task_session("taskrunner:run8:runtime", key, agent="custom")
    try:
        assert is_new
        assert written == writes
        assert handle.model_pin_refused == ("claude-not-served" if case == "unserved-model" else "")
        provider.shutdown.assert_not_awaited()
    finally:
        mgr.release(key)


class TestTaskStepCliDefaultModel:
    """A run's step session on a KAS runtime starts on kiro-cli's
    ``chat.defaultModel`` when nothing pins a model."""

    async def _open(
        self,
        mgr,
        monkeypatch,
        *,
        backend: str,
        agent_model: str = "",
        cwd: str | None = "/work/step",
        host: bool = False,
    ):
        key = "taskrunner:run7:step1"
        held: list[bool] = []

        async def _set_model(model, *, inherit=False):
            # Nobody else can run a turn while the model is applied: the session is
            # not registered yet, or (on a chat's process) the step owns its turn.
            session = mgr._sessions.get(key)
            held.append(session is None or session.semaphore.locked())

        handle = SimpleNamespace(
            session_id="sid-step",
            kas_memory_mode="",
            set_model=AsyncMock(side_effect=_set_model),
            get_valid_effort_levels=lambda: [],
        )

        async def create_session(**kwargs):
            return handle

        # A run engine at the pin: a KAS run runtime below the sharing floor gives
        # each step its own process instead.
        runtime = SimpleNamespace(
            create_session=create_session,
            acp_backend=backend,
            _work_dir="/work/run",
            _harness=SimpleNamespace(
                bundle_engine_version=KAS_PIN_VERSION, relay_engine_version=""
            ),
        )
        mgr._get_or_bootstrap_run_runtime = AsyncMock(return_value=runtime)
        read_dirs: list[object] = []

        def _cli_default(work_dir=None):
            read_dirs.append(work_dir)
            return "cli-default-model"

        monkeypatch.setattr("kiro_crew.acp.kas_cli_settings.kiro_cli_default_model", _cli_default)
        monkeypatch.setattr(mgr._cfg, "acp_effective_model", lambda *_a, **_kw: agent_model)
        monkeypatch.setattr(
            "kiro_crew.session._load_acp_session_provider_type",
            lambda: lambda h, rt, **_kw: _provider(),
        )
        await mgr.open_task_session(
            "taskrunner:run7", key, agent="kirocrew", cwd=cwd, runtime=runtime if host else None
        )
        mgr.release(key)
        return handle, read_dirs, held

    @pytest.mark.asyncio
    @pytest.mark.parametrize("host", [False, True])
    async def test_an_unpinned_kas_step_inherits_the_cli_default(
        self, mgr, monkeypatch, host
    ) -> None:
        handle, read_dirs, held = await self._open(
            mgr, monkeypatch, backend=ACP_BACKEND_KAS, host=host
        )
        assert handle.set_model.await_args_list == [((("cli-default-model",)), {"inherit": True})]
        assert read_dirs == ["/work/step"]
        assert held == [True]

    @pytest.mark.asyncio
    async def test_a_step_with_no_folder_reads_the_runtimes(self, mgr, monkeypatch) -> None:
        _handle, read_dirs, _held = await self._open(
            mgr, monkeypatch, backend=ACP_BACKEND_KAS, cwd=None
        )
        assert read_dirs == ["/work/run"]

    @pytest.mark.asyncio
    async def test_a_kiro_step_sends_nothing(self, mgr, monkeypatch) -> None:
        from kiro_crew.acp.types import ACP_BACKEND_KIRO

        handle, read_dirs, _held = await self._open(mgr, monkeypatch, backend=ACP_BACKEND_KIRO)
        handle.set_model.assert_not_awaited()
        assert read_dirs == []

    @pytest.mark.asyncio
    async def test_a_workflow_steps_pin_is_left_to_its_caller(self, mgr, monkeypatch) -> None:
        handle, read_dirs, _held = await self._open(
            mgr, monkeypatch, backend=ACP_BACKEND_KAS, agent_model="crew-default-model", host=True
        )
        handle.set_model.assert_not_awaited()
        assert read_dirs == []


# ── Signal escalation ────────────────────────────────────────────────────────


class TestResetSignalEscalation:
    """No ``skipif`` here on purpose: ``platform_compat.SIGKILL`` is defined on
    every platform (it falls back to the raw ``9`` where ``signal.SIGKILL`` is
    absent), and the kill entry points are doubles, so the assertion is about
    the product's escalation decision rather than about OS signal delivery."""

    @pytest.mark.asyncio
    async def test_a_surviving_process_is_force_killed_with_sigkill(
        self, mgr, no_child_scan, monkeypatch
    ) -> None:
        monkeypatch.setattr(platform_compat, "pid_exists", lambda pid: True)
        tree = AsyncMock()
        monkeypatch.setattr(platform_compat, "kill_process_tree_async", tree)
        provider = _provider(_client=SimpleNamespace(_pid=4242, _child_pids=None))
        _register(mgr, "dashboard:a", provider=provider)

        assert await mgr.reset("dashboard:a") is True
        tree.assert_awaited_once_with(4242, platform_compat.SIGKILL)
