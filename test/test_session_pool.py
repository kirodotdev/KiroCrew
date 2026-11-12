"""Tests for warm session pool (session.pool_size / session.pool_agent).

How the pool fills and which session may claim a warm provider. Reaping is in
``test_session_pool_reaping.py``, refill in ``test_session_pool_refill.py``.
"""

from __future__ import annotations

import asyncio
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from session_pool_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _isolate_config_dir,
    _make_cfg,
    _make_manager,
    _make_provider,
)

from kiro_crew.acp.session_handle import WatchdogSettings
from kiro_crew.start_priority import StartPriority

# _fill_warm_pool


class TestMemberContextAllocation:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "key", ["cron:review", "subagent:review", "memory-consolidation:review:unique"]
    )
    async def test_member_context_captures_native_sources_before_start_without_pool(self, key):
        from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef

        execution = ExecutionContext(
            "review", MemoryStoreRef("member-review", "review"), "member", "kirocrew"
        )
        mgr, factory = _make_manager()
        provider = _make_provider()
        factory.side_effect = None
        factory.return_value = provider
        mgr._drain_and_claim = AsyncMock()
        mgr._ensure_cleanup_task = MagicMock()

        async def start():
            assert provider.memory_mode == "persistent"

        provider.start.side_effect = start
        with patch("kiro_crew.execution_context.read_session_execution", return_value=execution):
            actual, is_new, _ = await mgr.get_or_create(key, agent="kirocrew")
            assert actual is provider and is_new
            mgr.release(key)
            reused, is_new, _ = await mgr.get_or_create(key, agent="kirocrew")
            assert reused is provider and not is_new
            mgr.release(key)
        mgr._drain_and_claim.assert_not_awaited()
        factory.assert_called_once()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", ["incognito", "temporary"])
    async def test_restricted_task_uses_fresh_provider_instead_of_parent_runtime(self, mode):
        from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef

        execution = ExecutionContext(
            "review", MemoryStoreRef("member-review", "review"), "member", "kirocrew", mode
        )
        mgr, _ = _make_manager()
        expected = (_make_provider(), True, False)
        mgr.get_or_create = AsyncMock(return_value=expected)
        mgr._get_or_bootstrap_run_runtime = AsyncMock()
        with patch("kiro_crew.execution_context.read_session_execution", return_value=execution):
            result = await mgr.open_task_session(
                "task:parent", "task:child", agent="review", cwd="/work"
            )
        assert result is expected
        mgr.get_or_create.assert_awaited_once_with(
            "task:child",
            agent="review",
            approval_policy="",
            cwd="/work",
            start_priority=StartPriority.BACKGROUND,
        )
        mgr._get_or_bootstrap_run_runtime.assert_not_awaited()


class TestFillWarmPool:
    @pytest.mark.asyncio
    async def test_fills_to_pool_size(self):
        mgr, factory = _make_manager(pool_size=3)
        await mgr._fill_warm_pool()

        assert mgr._warm_pool.qsize() == 3
        assert factory.call_count == 3
        # Each provider should have been started
        for _ in range(3):
            p, spawn_time = mgr._warm_pool.get_nowait()
            p.start.assert_awaited_once()
            assert spawn_time > 0

    @pytest.mark.asyncio
    async def test_noop_when_pool_size_zero(self):
        mgr, factory = _make_manager(pool_size=0)
        await mgr._fill_warm_pool()

        assert mgr._warm_pool.qsize() == 0
        factory.assert_not_called()

    @pytest.mark.asyncio
    async def test_stops_on_spawn_failure(self):
        mgr, factory = _make_manager(pool_size=3)
        call_count = 0
        failed_providers: list = []

        def _factory(*a, **kw):
            nonlocal call_count
            call_count += 1
            p = _make_provider()
            if call_count == 2:
                p.start = AsyncMock(side_effect=RuntimeError("spawn failed"))
                failed_providers.append(p)
            return p

        factory.side_effect = _factory
        await mgr._fill_warm_pool()

        # Should have 1 successful + 1 failed (breaks loop)
        assert mgr._warm_pool.qsize() == 1
        assert len(failed_providers) == 1
        failed_providers[0].shutdown.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_cancelled_error_cleans_up_via_finally(self):
        mgr, factory = _make_manager(pool_size=1)
        provider = _make_provider()
        provider.start = AsyncMock(side_effect=asyncio.CancelledError)
        # shutdown also raises CancelledError (the real scenario)
        provider.shutdown = AsyncMock(side_effect=asyncio.CancelledError)
        factory.side_effect = lambda *a, **kw: provider

        # The hard kill goes fire-and-forget to `subprocess_executor()`, shared by every
        # test on this xdist worker, so it could queue behind sibling tests. A private
        # executor drained with shutdown(wait=True) also ensures call_args is written:
        # mock bumps call_count first, so waiting on call_count alone races.
        with (
            ThreadPoolExecutor(max_workers=1) as private_executor,
            patch("kiro_crew.session._sync_kill_provider") as mock_kill,
            patch("kiro_crew.session.subprocess_executor", return_value=private_executor),
        ):
            with pytest.raises(asyncio.CancelledError):
                await mgr._fill_warm_pool()
            await asyncio.to_thread(private_executor.shutdown, wait=True)
            mock_kill.assert_called_once_with(provider)
        assert mgr._warm_pool.qsize() == 0


# Liveness drain loop


class TestLivenessDrainLoop:
    @pytest.mark.asyncio
    async def test_dead_provider_discarded_healthy_used(self):
        """Dead providers are drained; first healthy one is used."""
        mgr, _ = _make_manager(pool_agent="kirocrew")

        dead = _make_provider()
        dead.is_process_alive = MagicMock(return_value=False)
        healthy = _make_provider()
        healthy.is_process_alive = MagicMock(return_value=True)

        mgr._warm_pool.put_nowait((dead, time.monotonic()))
        mgr._warm_pool.put_nowait((healthy, time.monotonic()))

        pooled = await mgr._drain_and_claim("kirocrew")

        dead.shutdown.assert_awaited_once()
        assert pooled is healthy

    @pytest.mark.asyncio
    async def test_unanswerable_liveness_probe_is_discarded_fail_closed(self):
        """A provider whose liveness probe fails is discarded, not recycled.

        The ABC defaults ``is_process_alive`` to ``is_alive``, so the only unanswerable
        probe is one that raises; it is treated as dead (WARNING, discard).
        """
        # A TTL far longer than any runner stall keeps ``healthy`` fresh; only
        # ``broken`` is aged past it, explicitly.
        mgr, _ = _make_manager(pool_agent="kirocrew", pool_ttl_secs=3600)

        broken = _make_provider()
        broken.is_process_alive = MagicMock(side_effect=RuntimeError("probe failed"))
        healthy = _make_provider()

        mgr._warm_pool.put_nowait((broken, time.monotonic() - 7200))
        mgr._warm_pool.put_nowait((healthy, time.monotonic()))

        pooled = await mgr._drain_and_claim("kirocrew")

        broken.shutdown.assert_awaited_once()
        assert pooled is healthy


# _claim_from_pool


class TestClaimFromPool:
    @pytest.mark.parametrize(
        "requested_agent",
        [
            pytest.param("kirocrew", id="claim_matching_agent"),
            # None agent means 'use default' — matches pool_agent.
            pytest.param(None, id="claim_none_agent_matches_pool_agent"),
        ],
    )
    def test_claim_of_the_pool_agent(self, requested_agent):
        mgr, _ = _make_manager(pool_agent="kirocrew")
        provider = _make_provider()
        mgr._warm_pool.put_nowait((provider, time.monotonic()))
        result = mgr._claim_from_pool(requested_agent)
        assert result[0] is provider
        assert mgr._warm_pool.qsize() == 0

    def test_claim_empty_agent_matches_empty_pool_agent(self):
        mgr, _ = _make_manager(pool_agent="")
        provider = _make_provider()
        mgr._warm_pool.put_nowait((provider, time.monotonic()))

        result = mgr._claim_from_pool(None)
        assert result[0] is provider

    def test_claim_mismatched_agent_returns_none(self):
        mgr, _ = _make_manager(pool_agent="kirocrew")
        mgr._warm_pool.put_nowait((_make_provider(), time.monotonic()))

        result = mgr._claim_from_pool("custom-agent")
        assert result is None
        assert mgr._warm_pool.qsize() == 1  # not consumed

    def test_claim_empty_pool_returns_none(self):
        mgr, _ = _make_manager()
        result = mgr._claim_from_pool("kirocrew")
        assert result is None

    def test_claim_nonempty_agent_rejected_when_pool_agent_empty(self):
        mgr, _ = _make_manager(pool_agent="")
        mgr._warm_pool.put_nowait((_make_provider(), time.monotonic()))
        result = mgr._claim_from_pool("some-agent")
        assert result is None
        assert mgr._warm_pool.qsize() == 1  # not consumed


class TestPoolAgentResolvesLikeASession:
    """A blank / alias pool agent resolves to the kiro agent a session asks for."""

    def _manager(self, tmp_path, monkeypatch, pool_agent: str):
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.session import SessionManager

        monkeypatch.setenv("HOME", str(tmp_path))
        cfg = KiroCrewConfig.load()
        cfg.session.pool_size = 1
        cfg.session.pool_agent = pool_agent
        factory = MagicMock(side_effect=lambda *a, **kw: _make_provider())
        with patch("kiro_crew.session.default_project_dir", return_value=str(tmp_path)):
            mgr = SessionManager(cfg, provider_factory=factory)
        return mgr, factory

    @pytest.mark.parametrize("pool_agent", ["", "default"])
    def test_default_pool_is_claimed_by_the_resolved_default_agent(
        self, tmp_path, monkeypatch, pool_agent
    ):
        mgr, _ = self._manager(tmp_path, monkeypatch, pool_agent)
        provider = _make_provider()
        mgr._warm_pool.put_nowait((provider, time.monotonic()))

        result = mgr._claim_from_pool("kirocrew")

        assert result is not None and result[0] is provider

    def test_a_kiro_agent_name_the_resolver_cannot_see_is_kept(self, tmp_path, monkeypatch):
        """A name that is not a config alias is a kiro agent already, kept as written."""
        mgr, _ = self._manager(tmp_path, monkeypatch, "project-agent")
        provider = _make_provider()
        mgr._warm_pool.put_nowait((provider, time.monotonic()))

        assert mgr._claim_from_pool("kirocrew") is None
        result = mgr._claim_from_pool("project-agent")
        assert result is not None and result[0] is provider

    def test_a_different_agent_still_misses(self, tmp_path, monkeypatch):
        mgr, _ = self._manager(tmp_path, monkeypatch, "")
        mgr._warm_pool.put_nowait((_make_provider(), time.monotonic()))

        assert mgr._claim_from_pool("custom-agent") is None
        assert mgr._warm_pool.qsize() == 1

    @pytest.mark.asyncio
    async def test_default_pool_prewarms_the_resolved_agent(self, tmp_path, monkeypatch):
        """The pooled process runs the same agent the claiming session asked for."""
        mgr, factory = self._manager(tmp_path, monkeypatch, "")

        await mgr._fill_warm_pool()

        assert factory.call_args.kwargs.get("agent") == "kirocrew"
        claimed = mgr._claim_from_pool("kirocrew")
        assert claimed is not None
        assert mgr._warm_pool.qsize() == 0


# _schedule_replenish


class TestScheduleReplenish:
    @pytest.mark.asyncio
    async def test_replenish_creates_background_task(self):
        mgr, _ = _make_manager(pool_size=1)
        mgr._schedule_replenish()

        assert len(mgr._background_tasks) == 1
        await asyncio.gather(*list(mgr._background_tasks), return_exceptions=True)
        assert mgr._warm_pool.qsize() == 1

    @pytest.mark.asyncio
    async def test_replenish_noop_when_disabled(self):
        mgr, _ = _make_manager(pool_size=0)
        mgr._schedule_replenish()
        assert len(mgr._background_tasks) == 0


# Pool drain on shutdown (close_all)


class TestPoolDrainOnShutdown:
    @pytest.mark.asyncio
    async def test_close_all_shuts_down_pool_providers(self):
        mgr, _ = _make_manager(pool_size=2)
        p1, p2 = _make_provider(), _make_provider()
        mgr._warm_pool.put_nowait((p1, time.monotonic()))
        mgr._warm_pool.put_nowait((p2, time.monotonic()))

        await mgr.close_all()

        p1.shutdown.assert_awaited_once()
        p2.shutdown.assert_awaited_once()
        assert mgr._warm_pool.qsize() == 0


# Config wiring


class TestConfigWiring:
    def test_pool_size_from_config(self):
        mgr, _ = _make_manager(pool_size=5, pool_agent="custom")
        assert mgr._pool_size == 5
        assert mgr._pool_agent == "custom"

    def test_pool_agent_falls_back_to_default_agent(self):
        from kiro_crew.session import SessionManager

        cfg = _make_cfg(pool_size=1, pool_agent="")
        cfg.agent.default_agent = "fallback-agent"
        mgr = SessionManager(cfg)
        assert mgr._pool_agent == "fallback-agent"

    def test_a_blank_pool_agent_is_the_default_template_not_a_same_named_alias(self):
        """A plain session runs ``default_template``; when a crewmate alias spells
        the same name but binds another template, the pool must prewarm what the
        session runs, or every claim misses."""
        from kiro_crew.config.loader import KiroCrewAgentConfig
        from kiro_crew.session import SessionManager

        cfg = _make_cfg(pool_size=1, pool_agent="")
        cfg.agent.default_agent = "atlas"
        cfg.agents["atlas"] = KiroCrewAgentConfig(
            kiro_agent="other-template", workspace="default", memory_store="default"
        )
        mgr = SessionManager(cfg)
        assert mgr._pool_agent == "atlas"

    def test_pool_disabled_by_default(self):
        from kiro_crew.session import SessionManager

        cfg = _make_cfg(pool_size=0)
        mgr = SessionManager(cfg)
        assert mgr._pool_size == 0

    def test_pool_size_capped_at_max(self):
        """pool_size > 10 is clamped to 10."""
        mgr, _ = _make_manager(pool_size=100)
        assert mgr._pool_size == 10


# get_or_create integration with pool


class TestGetOrCreatePoolIntegration:
    @pytest.mark.asyncio
    async def test_claims_from_pool_when_agent_matches(self):
        """get_or_create uses pooled provider, verifies rekey() called."""
        from kiro_crew.providers.acp import AcpProvider

        mgr, factory = _make_manager(pool_agent="kirocrew")
        pooled = _make_provider()
        pooled.__class__ = AcpProvider
        pooled.client = MagicMock()
        pooled.client.resumed = False
        pooled.client._session_id = "fake-sid"
        mgr._drain_and_claim = AsyncMock(return_value=pooled)
        mgr._schedule_replenish = MagicMock()

        provider, is_new, _ = await mgr.get_or_create(
            "test-key", agent="kirocrew", channel_id="ch-1"
        )

        assert provider is pooled
        # crew_agent="" — the caller supplied no canonical crew identity, and
        # the claim must still rebind (a recycled runtime never carries a
        # previous crew's watchdog windows). The watchdog snapshot is resolved
        # off-loop by the claim site and handed in as data.
        assert pooled.client.rekey.call_count == 1
        args, kwargs = pooled.client.rekey.call_args
        assert args == ("test-key", "ch-1")
        assert kwargs["crew_agent"] == ""
        assert isinstance(kwargs["watchdog"], WatchdogSettings)
        mgr._schedule_replenish.assert_called_once()
        factory.assert_not_called()

    @pytest.mark.asyncio
    async def test_claim_forwards_canonical_crew_identity_to_rekey(self):
        """The claiming session's crew_agent kwarg reaches rekey so the pooled
        handle's watchdog windows rebind to the claiming crew — the identity
        travels with the session, not the pool key."""
        from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig
        from kiro_crew.providers.acp import AcpProvider

        def declared_legacy_member():
            cfg = KiroCrewConfig.load()
            # This tests a legacy pooled runtime, not private V2 allocation.
            cfg.agents["pr-reviewer"] = KiroCrewAgentConfig(
                kiro_agent="kirocrew", memory_store="default"
            )
            cfg.save()
            return cfg.agents

        members = await asyncio.to_thread(declared_legacy_member)
        mgr, factory = _make_manager(pool_agent="kirocrew")
        mgr._cfg.agents = members
        pooled = _make_provider()
        pooled.__class__ = AcpProvider
        pooled.client = MagicMock()
        pooled.client.resumed = False
        pooled.client._session_id = "fake-sid"
        mgr._drain_and_claim = AsyncMock(return_value=pooled)
        mgr._schedule_replenish = MagicMock()

        provider, _, _ = await mgr.get_or_create(
            "test-key", agent="kirocrew", channel_id="ch-1", crew_agent="pr-reviewer"
        )

        assert provider is pooled
        args, kwargs = pooled.client.rekey.call_args
        assert args == ("test-key", "ch-1")
        assert kwargs["crew_agent"] == "pr-reviewer"
        assert isinstance(kwargs["watchdog"], WatchdogSettings)

    def test_capability_preparation_refuses_an_undeclared_canonical_member(self):
        from kiro_crew.session_capabilities import CapabilityStartupError, prepare_runtime

        with pytest.raises(CapabilityStartupError, match="capability_member_missing"):
            prepare_runtime("kirocrew", "undeclared-crew", None)

    def test_corrupt_sidecar_refuses_declared_members_with_a_closed_code_only(self):
        """Enrollment lives in the one shared sidecar, so an unreadable file
        cannot prove a declared member is unenrolled: every declared member
        refuses with the closed ``capability_state_unreadable`` code, never a
        raw parser error, while a session that resolves to no crew never reads
        the sidecar and still starts."""
        from kiro_crew import agent_state
        from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig
        from kiro_crew.session_capabilities import CapabilityStartupError, prepare_runtime

        cfg = KiroCrewConfig.load()
        cfg.agents["legacy-member"] = KiroCrewAgentConfig(
            kiro_agent="kirocrew", memory_store="default"
        )
        cfg.save()
        path = agent_state._state_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{", encoding="utf-8")

        with pytest.raises(CapabilityStartupError, match="capability_state_unreadable"):
            prepare_runtime("kirocrew", "legacy-member", None)
        assert prepare_runtime("kirocrew", "", None).member == ""
        assert path.read_text(encoding="utf-8") == "{"

    def test_capability_refusal_names_the_member_it_belongs_to(self):
        """The chat card links to the member's Capabilities pane, so the
        refusal must say whose spec failed; the code stays unchanged."""
        from kiro_crew import session_capabilities
        from kiro_crew.agent_capabilities import CapabilityError
        from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig

        cfg = KiroCrewConfig.load()
        cfg.agents["drifted"] = KiroCrewAgentConfig(kiro_agent="kirocrew", memory_store="default")
        cfg.save()
        with (
            patch.object(
                session_capabilities.agent_state,
                "get_capabilities",
                return_value={"status": "saved"},
            ),
            patch.object(
                session_capabilities,
                "reconcile_member_capabilities",
                side_effect=CapabilityError("materialization_changed"),
            ),
            pytest.raises(CapabilityError) as caught,
        ):
            session_capabilities.prepare_runtime("kirocrew", "drifted", None)
        assert caught.value.code == "materialization_changed"
        assert caught.value.member == "drifted"

    @pytest.mark.asyncio
    async def test_skips_pool_when_resume_sid_set(self):
        """get_or_create skips pool when session has resume_sid."""
        mgr, factory = _make_manager(pool_agent="kirocrew")
        pooled = _make_provider()
        mgr._warm_pool.put_nowait((pooled, time.monotonic()))
        mgr._drain_and_claim = AsyncMock(return_value=pooled)

        mgr._session_map.get = MagicMock(return_value="existing-sid")

        provider, is_new, _ = await mgr.get_or_create("test-key", agent="kirocrew")

        mgr._drain_and_claim.assert_not_awaited()
        factory.assert_called_once()
        assert provider is not pooled, "a resumed session cold-starts"
        assert mgr._warm_pool.qsize() == 1, "the warm provider stays pooled"

    @pytest.mark.asyncio
    async def test_skips_pool_when_cwd_set(self):
        """get_or_create skips pool when caller provides cwd.

        Pooled providers were spawned in the gateway's cwd and cannot be
        re-rooted; a caller requesting cwd must get a fresh cold-start
        process.  Forwarding cwd to the factory is verified separately.
        """
        mgr, factory = _make_manager(pool_agent="kirocrew")
        pooled = _make_provider()
        mgr._warm_pool.put_nowait((pooled, time.monotonic()))
        mgr._drain_and_claim = AsyncMock(return_value=pooled)

        provider, is_new, _ = await mgr.get_or_create(
            "test-key", agent="kirocrew", cwd="/Users/alice/workspace/proj"
        )

        # Pool skipped
        assert provider is not pooled
        assert is_new is True
        assert mgr._warm_pool.qsize() == 1
        mgr._drain_and_claim.assert_not_awaited()
        # Factory called for cold start, cwd forwarded
        factory.assert_called_once()
        assert factory.call_args.kwargs.get("cwd") == "/Users/alice/workspace/proj"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("bridged", [True, False])
    async def test_skips_pool_while_chat_sessions_get_a_crew_oauth_bridge(self, bridged):
        """A pooled child projected its MCP array with no session key, so it holds no
        Crew-owned Connection bridge; a chat that needs one cold-starts."""
        from kiro_crew.connections import crew_oauth

        mgr, factory = _make_manager(pool_agent="kirocrew")
        pooled = _make_provider()
        mgr._warm_pool.put_nowait((pooled, time.monotonic()))
        mgr._drain_and_claim = AsyncMock(return_value=pooled)
        with patch.object(crew_oauth, "bridges_chat_sessions", return_value=bridged):
            provider, _, _ = await mgr.get_or_create("test-key", agent="kirocrew")
        assert (provider is not pooled) is bridged
        assert (mgr._drain_and_claim.await_count == 0) is bridged

    @pytest.mark.asyncio
    async def test_skips_pool_for_a_side_read_only_session(self):
        """A pooled child was started without the Side Chat read-only shape. A
        side key is stateless, so the session cold-starts and the factory
        receives the flag."""
        mgr, factory = _make_manager(pool_agent="kirocrew")
        pooled = _make_provider()
        mgr._warm_pool.put_nowait((pooled, time.monotonic()))
        mgr._drain_and_claim = AsyncMock(return_value=pooled)

        provider, is_new, _ = await mgr.get_or_create(
            "side:parent:1", agent="kirocrew", side_read_only=True
        )

        assert provider is not pooled
        assert is_new is True
        assert mgr._warm_pool.qsize() == 1  # the pooled child is left for a later claim
        mgr._drain_and_claim.assert_not_awaited()
        factory.assert_called_once()
        assert factory.call_args.kwargs.get("side_read_only") is True

    @pytest.mark.asyncio
    async def test_claims_pool_with_model_override_and_switches(self):
        """get_or_create claims pool even with model_override, then calls set_model."""
        from kiro_crew.providers.acp import AcpProvider

        mgr, factory = _make_manager(pool_agent="kirocrew")
        pooled = _make_provider()
        pooled.__class__ = AcpProvider
        pooled.client = MagicMock()
        pooled.client.set_model = AsyncMock()
        pooled.client.resumed = False
        pooled.client._session_id = "fake-sid"
        mgr._drain_and_claim = AsyncMock(return_value=pooled)
        mgr._schedule_replenish = MagicMock()

        with patch.object(type(mgr), "_resolve_agent_model", return_value="default-model"):
            provider, is_new, _ = await mgr.get_or_create(
                "test-key", agent="kirocrew", model="custom-model"
            )

        assert provider is pooled
        mgr._drain_and_claim.assert_awaited_once()
        factory.assert_not_called()
        pooled.client.set_model.assert_awaited_once_with("custom-model")


# TTL expiration


class TestTTLExpiration:
    @pytest.mark.asyncio
    async def test_stale_provider_discarded(self):
        """Provider older than TTL is discarded."""
        mgr, _ = _make_manager(pool_agent="kirocrew", pool_ttl_secs=60)
        stale = _make_provider()
        mgr._warm_pool.put_nowait((stale, time.monotonic() - 120))

        result = await mgr._drain_and_claim("kirocrew")

        assert result is None
        stale.shutdown.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_fresh_provider_used(self):
        """Provider within TTL is used."""
        mgr, _ = _make_manager(pool_agent="kirocrew", pool_ttl_secs=60)
        fresh = _make_provider()
        mgr._warm_pool.put_nowait((fresh, time.monotonic()))

        result = await mgr._drain_and_claim("kirocrew")

        assert result is fresh
        fresh.shutdown.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_ttl_zero_disables_check(self):
        """TTL=0 disables expiration check."""
        mgr, _ = _make_manager(pool_agent="kirocrew", pool_ttl_secs=0)
        old = _make_provider()
        # Very old provider
        mgr._warm_pool.put_nowait((old, time.monotonic() - 10000))

        result = await mgr._drain_and_claim("kirocrew")

        assert result is old
        old.shutdown.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_stale_drain_triggers_replenish(self):
        """Discarding stale providers triggers pool replenish."""
        mgr, _ = _make_manager(pool_agent="kirocrew", pool_ttl_secs=60)
        stale = _make_provider()
        mgr._warm_pool.put_nowait((stale, time.monotonic() - 120))
        mgr._schedule_replenish = MagicMock()

        result = await mgr._drain_and_claim("kirocrew")

        mgr._schedule_replenish.assert_called_once()
        assert result is None, "a stale provider is never handed out"
        assert mgr._warm_pool.empty()

    @pytest.mark.asyncio
    async def test_claim_ttl_discard_logs_info_dead_keeps_warning(self, caplog):
        """The claim path follows the same severity rule as the health
        sweep — a TTL recycle of a healthy provider is INFO, one that also died
        before aging out keeps WARNING. Both are still discarded."""
        import logging

        mgr, _ = _make_manager(pool_agent="kirocrew", pool_ttl_secs=60)
        stale = _make_provider()
        stale.is_process_alive = MagicMock(return_value=True)
        stale_dead = _make_provider()
        stale_dead.is_process_alive = MagicMock(return_value=False)
        mgr._warm_pool.put_nowait((stale, time.monotonic() - 120))
        mgr._warm_pool.put_nowait((stale_dead, time.monotonic() - 120))

        with patch("kiro_crew.session._sync_kill_provider"):
            with caplog.at_level(logging.INFO, logger="kiro_crew.session"):
                result = await mgr._drain_and_claim("kirocrew")

        assert result is None
        ttl_records = [
            r for r in caplog.records if str(r.msg).startswith("Warm pool: %.0fs old provider")
        ]
        # FIFO claim order: healthy-stale first (INFO), dead-stale second (WARNING).
        assert [r.levelname for r in ttl_records] == ["INFO", "WARNING"]
        stale.shutdown.assert_awaited_once()
        stale_dead.shutdown.assert_awaited_once()


# Model-matches-pool-default bypass (effective_model normalization)


class TestModelMatchesPoolDefault:
    """When the dashboard sends model == pool agent's default, treat as None
    so the pool isn't bypassed unnecessarily."""

    @pytest.mark.asyncio
    async def test_pool_claimed_when_model_matches_agent_default(self):
        """model='claude-opus-4.6' matching pool agent default → pool used, no set_model."""
        from kiro_crew.providers.acp import AcpProvider

        mgr, factory = _make_manager(pool_agent="kirocrew")
        pooled = _make_provider()
        pooled.__class__ = AcpProvider
        pooled.client = MagicMock()
        pooled.client.set_model = AsyncMock()
        pooled.client.resumed = False
        pooled.client._session_id = "fake-sid"
        mgr._drain_and_claim = AsyncMock(return_value=pooled)
        mgr._schedule_replenish = MagicMock()

        with patch.object(type(mgr), "_resolve_agent_model", return_value="claude-opus-4.6"):
            provider, is_new, _ = await mgr.get_or_create(
                "test-key", agent="kirocrew", model="claude-opus-4.6"
            )

        assert provider is pooled
        mgr._drain_and_claim.assert_awaited_once()
        factory.assert_not_called()
        pooled.client.set_model.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_pool_claimed_when_model_differs_with_post_switch(self):
        """model='claude-sonnet-4.6' != pool default → pool claimed, set_model called."""
        from kiro_crew.providers.acp import AcpProvider

        mgr, factory = _make_manager(pool_agent="kirocrew")
        pooled = _make_provider()
        pooled.__class__ = AcpProvider
        pooled.client = MagicMock()
        pooled.client.set_model = AsyncMock()
        pooled.client.resumed = False
        pooled.client._session_id = "fake-sid"
        mgr._drain_and_claim = AsyncMock(return_value=pooled)
        mgr._schedule_replenish = MagicMock()

        with patch.object(type(mgr), "_resolve_agent_model", return_value="claude-opus-4.6"):
            provider, is_new, _ = await mgr.get_or_create(
                "test-key", agent="kirocrew", model="claude-sonnet-4.6"
            )

        assert provider is pooled
        mgr._drain_and_claim.assert_awaited_once()
        factory.assert_not_called()
        pooled.client.set_model.assert_awaited_once_with("claude-sonnet-4.6")

    @pytest.mark.asyncio
    async def test_a_pinned_model_cold_starts_on_a_harness_that_launches_its_model(self):
        """A harness that takes its model only at launch refuses set_model, so a
        pinned chat must not claim the pooled process: it cold-starts on the pin."""
        from kiro_crew.agent_sdk.backends import ACP_BACKENDS_MODEL_AT_LAUNCH
        from kiro_crew.providers.acp import AcpProvider

        backend = sorted(ACP_BACKENDS_MODEL_AT_LAUNCH)[0]
        mgr, factory = _make_manager(pool_agent="kirocrew")
        pooled = _make_provider()
        pooled.__class__ = AcpProvider
        pooled.client = MagicMock()
        pooled.client.backend = backend
        pooled.client.set_model = AsyncMock(side_effect=AssertionError("live switch"))
        mgr._drain_and_claim = AsyncMock(return_value=pooled)
        mgr._schedule_replenish = MagicMock()
        mgr._dispatch_hard_kill = MagicMock()

        with patch.object(type(mgr), "_resolve_agent_model", return_value="auto"):
            provider, is_new, _ = await mgr.get_or_create(
                "test-key", agent="kirocrew", model="openai/gpt-4.1"
            )

        assert provider is not pooled
        assert is_new is True
        pooled.client.set_model.assert_not_awaited()
        mgr._dispatch_hard_kill.assert_called_once_with(pooled)
        mgr._schedule_replenish.assert_called()
        factory.assert_called_once()
        assert factory.call_args.kwargs.get("model_override") == "openai/gpt-4.1"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("pool_model", ["auto", ""], ids=["auto", "pool-has-no-model"])
    async def test_the_cold_start_after_a_launch_pin_is_counted_once_as_its_own_decision(
        self, pool_model
    ):
        from kiro_crew.agent_sdk.backends import ACP_BACKENDS_MODEL_AT_LAUNCH
        from kiro_crew.providers.acp import AcpProvider

        mgr, _factory = _make_manager(pool_agent="kirocrew")
        pooled = _make_provider()
        pooled.__class__ = AcpProvider
        pooled.client = MagicMock()
        pooled.client.backend = sorted(ACP_BACKENDS_MODEL_AT_LAUNCH)[0]
        pooled.client.set_model = AsyncMock()
        mgr._drain_and_claim = AsyncMock(return_value=pooled)
        mgr._schedule_replenish = MagicMock()
        mgr._dispatch_hard_kill = MagicMock()
        mgr._record_pool_decision = MagicMock()

        with patch.object(type(mgr), "_resolve_agent_model", return_value=pool_model):
            await mgr.get_or_create("test-key", agent="kirocrew", model="openai/gpt-4.1")

        assert [c.args[0] for c in mgr._record_pool_decision.call_args_list] == [
            "bypass_model_at_launch"
        ]

    @pytest.mark.asyncio
    async def test_an_auto_chat_keeps_a_pool_launched_on_a_named_model(self):
        """The claim sends nothing for ``auto``, so nothing is killed for it either."""
        from kiro_crew.agent_sdk.backends import ACP_BACKENDS_MODEL_AT_LAUNCH
        from kiro_crew.providers.acp import AcpProvider

        mgr, factory = _make_manager(pool_agent="kirocrew")
        pooled = _make_provider()
        pooled.__class__ = AcpProvider
        pooled.client = MagicMock()
        pooled.client.backend = sorted(ACP_BACKENDS_MODEL_AT_LAUNCH)[0]
        pooled.client.set_model = AsyncMock()
        pooled.client.resumed = False
        pooled.client._session_id = "fake-sid"
        mgr._drain_and_claim = AsyncMock(return_value=pooled)
        mgr._schedule_replenish = MagicMock()
        mgr._dispatch_hard_kill = MagicMock()

        with patch.object(type(mgr), "_resolve_agent_model", return_value="openai/gpt-4.1"):
            provider, _, _ = await mgr.get_or_create("test-key", agent="kirocrew", model="auto")

        assert provider is pooled
        factory.assert_not_called()
        mgr._dispatch_hard_kill.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("pool_model", "applies"),
        [("openai/gpt-4.1", True), ("auto", False)],
        ids=["same-as-pool", "another-harness-pin"],
    )
    async def test_a_pin_the_claim_would_not_switch_keeps_the_pooled_process(
        self, pool_model, applies
    ):
        """No kill and no cold start when the claim would leave the model alone."""
        from kiro_crew.agent_sdk.backends import ACP_BACKENDS_MODEL_AT_LAUNCH
        from kiro_crew.providers.acp import AcpProvider

        mgr, factory = _make_manager(pool_agent="kirocrew")
        pooled = _make_provider()
        pooled.__class__ = AcpProvider
        pooled.client = MagicMock()
        pooled.client.backend = sorted(ACP_BACKENDS_MODEL_AT_LAUNCH)[0]
        pooled.client.set_model = AsyncMock()
        pooled.client.resumed = False
        pooled.client._session_id = "fake-sid"
        mgr._drain_and_claim = AsyncMock(return_value=pooled)
        mgr._schedule_replenish = MagicMock()
        mgr._dispatch_hard_kill = MagicMock()

        with (
            patch.object(type(mgr), "_resolve_agent_model", return_value=pool_model),
            patch("kiro_crew.session.model_scope.pin_applies", return_value=applies),
        ):
            provider, _, _ = await mgr.get_or_create(
                "test-key", agent="kirocrew", model="openai/gpt-4.1"
            )

        assert provider is pooled
        factory.assert_not_called()
        mgr._dispatch_hard_kill.assert_not_called()

    @pytest.mark.asyncio
    async def test_an_unpinned_chat_still_claims_the_pool_on_a_launch_model_harness(self):
        from kiro_crew.agent_sdk.backends import ACP_BACKENDS_MODEL_AT_LAUNCH
        from kiro_crew.providers.acp import AcpProvider

        mgr, factory = _make_manager(pool_agent="kirocrew")
        pooled = _make_provider()
        pooled.__class__ = AcpProvider
        pooled.client = MagicMock()
        pooled.client.backend = sorted(ACP_BACKENDS_MODEL_AT_LAUNCH)[0]
        pooled.client.set_model = AsyncMock()
        pooled.client.resumed = False
        pooled.client._session_id = "fake-sid"
        mgr._drain_and_claim = AsyncMock(return_value=pooled)
        mgr._schedule_replenish = MagicMock()

        provider, _, _ = await mgr.get_or_create("test-key", agent="kirocrew")

        assert provider is pooled
        factory.assert_not_called()
        pooled.client.set_model.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_pool_claude_backend_translates_canonical_key_on_switch(self):
        """On the claude backend, a canonical wire key (e.g. opus-4.8-1m) is
        translated to a provider id before set_model — else the adapter
        mis-resolves it. kiro/acp backends still pass the value through."""
        from kiro_crew.providers.acp import AcpProvider

        mgr, factory = _make_manager(pool_agent="kirocrew")
        pooled = _make_provider()
        pooled.__class__ = AcpProvider
        pooled.client = MagicMock()
        pooled.client.backend = "claude"  # marks this an AcpProvider(claude)
        pooled.client.set_model = AsyncMock()
        pooled.client.resumed = False
        pooled.client._session_id = "fake-sid"
        mgr._drain_and_claim = AsyncMock(return_value=pooled)
        mgr._schedule_replenish = MagicMock()

        with patch.object(type(mgr), "_resolve_agent_model", return_value="default-model"):
            provider, _, _ = await mgr.get_or_create(
                "test-key", agent="kirocrew", model="opus-4.8-1m"
            )

        pooled.client.set_model.assert_awaited_once_with("global.anthropic.claude-opus-4-8[1m]")
        assert provider is pooled

    @pytest.mark.asyncio
    async def test_pool_claude_backend_switches_to_an_advertised_bare_alias(self, monkeypatch):
        """On Claude Code a bare alias the backend advertised is sent unchanged, so a
        pooled process on the versioned flagship id compares unequal and is switched
        to the alias."""
        from kiro_crew import model_registry
        from kiro_crew.providers.acp import AcpProvider

        monkeypatch.setattr(
            model_registry,
            "advertised_models",
            lambda provider: ["opus"] if provider == "claude_code" else [],
        )
        mgr, factory = _make_manager(pool_agent="kirocrew")
        pooled = _make_provider()
        pooled.__class__ = AcpProvider
        pooled.client = MagicMock()
        pooled.client.backend = "claude"
        pooled.client.set_model = AsyncMock()
        pooled.client.resumed = False
        pooled.client._session_id = "fake-sid"
        mgr._drain_and_claim = AsyncMock(return_value=pooled)
        mgr._schedule_replenish = MagicMock()

        with patch.object(type(mgr), "_resolve_agent_model", return_value="claude-opus-4.8"):
            await mgr.get_or_create("test-key", agent="kirocrew", model="opus")

        pooled.client.set_model.assert_awaited_once_with("opus")

    @pytest.mark.asyncio
    async def test_pool_claude_backend_folds_an_unadvertised_bare_alias(self, monkeypatch):
        """With no advertised bare alias, 'opus' folds against the claimed session's
        own list onto the pool's claude-opus-5.5 id, so no redundant switch is sent."""
        from kiro_crew import model_registry
        from kiro_crew.providers.acp import AcpProvider

        monkeypatch.setattr(model_registry, "advertised_models", lambda provider: [])
        mgr, factory = _make_manager(pool_agent="kirocrew")
        pooled = _make_provider()
        pooled.__class__ = AcpProvider
        pooled.available_models = MagicMock(
            return_value=[{"modelId": "global.anthropic.claude-opus-5-5[1m]"}]
        )
        pooled.client = MagicMock()
        pooled.client.backend = "claude"
        pooled.client.set_model = AsyncMock()
        pooled.client.resumed = False
        pooled.client._session_id = "fake-sid"
        mgr._drain_and_claim = AsyncMock(return_value=pooled)
        mgr._schedule_replenish = MagicMock()

        with patch.object(type(mgr), "_resolve_agent_model", return_value="claude-opus-5.5"):
            await mgr.get_or_create("test-key", agent="kirocrew", model="opus")

        pooled.client.set_model.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_pool_claim_with_a_bare_opus_pool_pin_skips_the_redundant_switch(
        self, monkeypatch
    ):
        """The pool is itself pinned to bare `opus` and the chat asks for `opus`: the
        claimed session serves only the 4.8 id, so the folded pool pin and the folded
        request are the same model and no redundant set_model is sent."""
        from kiro_crew import model_registry
        from kiro_crew.providers.acp import AcpProvider

        monkeypatch.setattr(
            model_registry,
            "_ADVERTISED_MODELS",
            {"claude_code": ["global.anthropic.claude-opus-5-5[1m]"]},
        )
        mgr, factory = _make_manager(pool_agent="kirocrew")
        pooled = _make_provider()
        pooled.__class__ = AcpProvider
        pooled.available_models = MagicMock(
            return_value=[{"modelId": "global.anthropic.claude-opus-4-8[1m]"}]
        )
        pooled.client = MagicMock()
        pooled.client.backend = "claude"
        pooled.client.set_model = AsyncMock()
        pooled.client.resumed = False
        pooled.client._session_id = "fake-sid"
        mgr._drain_and_claim = AsyncMock(return_value=pooled)
        mgr._schedule_replenish = MagicMock()

        with patch.object(type(mgr), "_resolve_agent_model", return_value="opus"):
            await mgr.get_or_create("test-key", agent="kirocrew", model="opus")

        pooled.client.set_model.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_pool_claude_backend_keeps_a_pool_on_the_newest_advertised_opus(
        self, monkeypatch
    ):
        """A pool already on the newest advertised Opus is not switched for 'opus'."""
        from kiro_crew import model_registry
        from kiro_crew.providers.acp import AcpProvider

        monkeypatch.setattr(
            model_registry,
            "advertised_models",
            lambda provider: (
                ["global.anthropic.claude-opus-4-8[1m]"] if provider == "claude_code" else []
            ),
        )
        mgr, factory = _make_manager(pool_agent="kirocrew")
        pooled = _make_provider()
        pooled.__class__ = AcpProvider
        pooled.client = MagicMock()
        pooled.client.backend = "claude"
        pooled.client.set_model = AsyncMock()
        pooled.client.resumed = False
        pooled.client._session_id = "fake-sid"
        mgr._drain_and_claim = AsyncMock(return_value=pooled)
        mgr._schedule_replenish = MagicMock()

        with patch.object(type(mgr), "_resolve_agent_model", return_value="claude-opus-4.8"):
            await mgr.get_or_create("test-key", agent="kirocrew", model="opus")

        pooled.client.set_model.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_pool_claude_backend_skips_redundant_switch_cross_namespace(self):
        """The short-circuit must work ACROSS namespaces: a canonical wire key
        and the pool agent's kiro model slot that resolve to the SAME provider id
        must NOT trigger a redundant set_model. Requested 'opus-4.8-1m' vs pool
        agent kiro 'claude-opus-4.6' both → the flagship provider id."""
        from kiro_crew.providers.acp import AcpProvider

        mgr, factory = _make_manager(pool_agent="kirocrew")
        pooled = _make_provider()
        pooled.__class__ = AcpProvider
        pooled.client = MagicMock()
        pooled.client.backend = "claude"
        pooled.client.set_model = AsyncMock()
        pooled.client.resumed = False
        pooled.client._session_id = "fake-sid"
        mgr._drain_and_claim = AsyncMock(return_value=pooled)
        mgr._schedule_replenish = MagicMock()

        # pool agent's kiro model 'claude-opus-4.6' translates to the SAME
        # flagship provider id as the requested canonical 'opus-4.8-1m'.
        with patch.object(type(mgr), "_resolve_agent_model", return_value="claude-opus-4.6"):
            provider, _, _ = await mgr.get_or_create(
                "test-key", agent="kirocrew", model="opus-4.8-1m"
            )

        pooled.client.set_model.assert_not_awaited()
        assert provider is pooled, "the pooled provider is claimed as-is"

    @pytest.mark.asyncio
    async def test_pool_skipped_when_model_set_but_pool_disabled(self):
        """pool_size=0 → no model comparison, straight to cold start."""
        mgr, factory = _make_manager(pool_size=0, pool_agent="kirocrew")
        mgr._drain_and_claim = AsyncMock()

        with patch.object(type(mgr), "_resolve_agent_model", return_value="claude-opus-4.6"):
            await mgr.get_or_create("test-key", agent="kirocrew", model="claude-opus-4.6")

        mgr._drain_and_claim.assert_not_awaited()
        factory.assert_called_once()
        assert mgr.has_session("test-key")

    @pytest.mark.asyncio
    async def test_model_match_skipped_when_resume_sid_exists(self):
        """resume_sid takes priority — pool skipped even if model matches."""
        mgr, factory = _make_manager(pool_agent="kirocrew")
        mgr._drain_and_claim = AsyncMock()
        mgr._session_map.get = MagicMock(return_value="existing-sid")

        with patch.object(type(mgr), "_resolve_agent_model", return_value="claude-opus-4.6"):
            await mgr.get_or_create("test-key", agent="kirocrew", model="claude-opus-4.6")

        mgr._drain_and_claim.assert_not_awaited()
        factory.assert_called_once()
        assert mgr.has_session("test-key")

    @pytest.mark.asyncio
    async def test_none_model_still_claims_from_pool(self):
        """model=None (no explicit model) → pool used as before."""
        from kiro_crew.providers.acp import AcpProvider

        mgr, factory = _make_manager(pool_agent="kirocrew")
        pooled = _make_provider()
        pooled.__class__ = AcpProvider
        pooled.client = MagicMock()
        pooled.client.resumed = False
        pooled.client._session_id = "fake-sid"
        mgr._drain_and_claim = AsyncMock(return_value=pooled)
        mgr._schedule_replenish = MagicMock()

        provider, is_new, _ = await mgr.get_or_create("test-key", agent="kirocrew", model=None)

        assert provider is pooled
        mgr._drain_and_claim.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_empty_pool_agent_is_the_default_template(self):
        """No pool_agent configured → the pool is the default TEMPLATE.

        A plain session asks the pool for the default template, so that is
        what the pool prewarms and what the post-claim model check reads.
        """
        from kiro_crew.providers.acp import AcpProvider

        mgr, factory = _make_manager(pool_agent="")
        assert mgr._pool_agent == "kirocrew"
        pooled = _make_provider()
        pooled.__class__ = AcpProvider
        pooled.client = MagicMock()
        pooled.client.set_model = AsyncMock()
        pooled.client.resumed = False
        pooled.client._session_id = "fake-sid"
        mgr._drain_and_claim = AsyncMock(return_value=pooled)
        mgr._schedule_replenish = MagicMock()

        with patch.object(type(mgr), "_resolve_agent_model", return_value="") as mock_resolve:
            await mgr.get_or_create("test-key", agent=None, model="claude-opus-4.6")

        mock_resolve.assert_called_once_with("kirocrew")
        # The template pins no model, so the pool process runs the backend
        # default and the requested model is switched onto it.
        pooled.client.set_model.assert_awaited_once_with("claude-opus-4.6")

    @pytest.mark.asyncio
    async def test_unusable_model_is_withheld_not_raised_on_claim(self):
        """A stale slot model must behave the SAME warm as cold.

        The post-claim re-apply carries an INHERITED
        value, so letting AcpModelUnavailable escape here would kill the claimed
        provider — while an identical cold start quietly withholds. That makes
        the outcome depend on whether a pooled process happened to exist.
        """
        from kiro_crew.providers.acp import AcpProvider

        mgr, factory = _make_manager(pool_agent="kirocrew")
        pooled = _make_provider()
        pooled.__class__ = AcpProvider
        pooled.client = MagicMock()
        pooled.client.set_model = AsyncMock()
        pooled.client.resumed = False
        pooled.client._session_id = "fake-sid"
        # The account can only run sonnet; the slot still asks for opus.
        pooled.available_models = MagicMock(return_value=[{"modelId": "claude-sonnet-4.6"}])
        mgr._drain_and_claim = AsyncMock(return_value=pooled)
        mgr._schedule_replenish = MagicMock()

        with patch.object(type(mgr), "_resolve_agent_model", return_value="claude-sonnet-4.6"):
            provider, _is_new, _resumed = await mgr.get_or_create(
                "test-key", agent="kirocrew", model="claude-opus-4.8"
            )

        # Withheld, not sent — and the claim survives.
        pooled.client.set_model.assert_not_awaited()
        assert provider is pooled

    @pytest.mark.asyncio
    async def test_namespaced_pin_resolves_on_claim_like_a_cold_start(self):
        """A warm claim must run exactly what a cold start of the pin runs.

        The pin has a stale `<namespace>::` qualifier; like a cold start, the claim resolves
        it via resolve_pin_spelling and sends the advertised bare id.
        """
        from kiro_crew.providers.acp import AcpProvider

        mgr, factory = _make_manager(pool_agent="kirocrew")
        pooled = _make_provider()
        pooled.__class__ = AcpProvider
        pooled.client = MagicMock()
        pooled.client.set_model = AsyncMock()
        pooled.client.resumed = False
        pooled.client._session_id = "fake-sid"
        pooled.available_models = MagicMock(return_value=[{"modelId": "z-ai/glm-5.3-flash"}])
        mgr._drain_and_claim = AsyncMock(return_value=pooled)
        mgr._schedule_replenish = MagicMock()

        with patch.object(type(mgr), "_resolve_agent_model", return_value="claude-sonnet-4.6"):
            provider, _is_new, _resumed = await mgr.get_or_create(
                "test-key", agent="kirocrew", model="openrouter::z-ai/glm-5.3-flash"
            )

        # Resolved to the ADVERTISED spelling and sent — not withheld, and not
        # sent under the qualified spelling the backend never advertised.
        pooled.client.set_model.assert_awaited_once_with("z-ai/glm-5.3-flash")
        assert provider is pooled

    @pytest.mark.asyncio
    async def test_pool_claim_resolves_a_bare_opus_against_the_claimed_sessions_list(
        self, monkeypatch
    ):
        """A bare opus pin is folded against the claimed session's own list, not
        the shared cache: the cache still names 5.5 while the session serves
        only 4.7, so the claim sends 4.7 instead of refusing the pin. 4.7 on
        purpose: an early fold onto the registry's own row (5.5 here, 4.8 on
        main's) sends an id the session never advertised and fails."""
        from kiro_crew import model_registry
        from kiro_crew.providers.acp import AcpProvider

        monkeypatch.setattr(
            model_registry,
            "_ADVERTISED_MODELS",
            {"claude_code": ["global.anthropic.claude-opus-5-5[1m]"]},
        )
        mgr, factory = _make_manager(pool_agent="kirocrew")
        pooled = _make_provider()
        pooled.__class__ = AcpProvider
        pooled.client = MagicMock()
        pooled.client.backend = "claude"
        pooled.client.set_model = AsyncMock()
        pooled.client.refresh_available_models = AsyncMock(return_value=[])
        pooled.client.resumed = False
        pooled.client._session_id = "fake-sid"
        pooled.available_models = MagicMock(
            return_value=[{"modelId": "global.anthropic.claude-opus-4-7[1m]"}]
        )
        mgr._drain_and_claim = AsyncMock(return_value=pooled)
        mgr._schedule_replenish = MagicMock()

        with patch.object(type(mgr), "_resolve_agent_model", return_value="claude-sonnet-4.6"):
            await mgr.get_or_create("test-key", agent="kirocrew", model="opus")

        pooled.client.set_model.assert_awaited_once_with("global.anthropic.claude-opus-4-7[1m]")
        assert pooled.client.model_pin_refused == ""

    @pytest.mark.asyncio
    async def test_pool_claim_sends_a_versioned_pin_on_the_claimed_sessions_spelling(
        self, monkeypatch
    ):
        """A versioned pin must be sent on the claimed session's spelling, not folded
        onto the shared cache's: the cache holds the bare id, the session serves the
        dotted [1m] one, so folding onto the cache withholds a pin the session serves."""
        from kiro_crew import model_registry
        from kiro_crew.providers.acp import AcpProvider

        monkeypatch.setattr(
            model_registry,
            "_ADVERTISED_MODELS",
            {"claude_code": ["claude-opus-4-8"]},
        )
        mgr, factory = _make_manager(pool_agent="kirocrew")
        pooled = _make_provider()
        pooled.__class__ = AcpProvider
        pooled.client = MagicMock()
        pooled.client.backend = "claude"
        pooled.client.set_model = AsyncMock()
        pooled.client.refresh_available_models = AsyncMock(return_value=[])
        pooled.client.resumed = False
        pooled.client._session_id = "fake-sid"
        pooled.available_models = MagicMock(
            return_value=[{"modelId": "global.anthropic.claude-opus-4-8[1m]"}]
        )
        mgr._drain_and_claim = AsyncMock(return_value=pooled)
        mgr._schedule_replenish = MagicMock()

        with patch.object(type(mgr), "_resolve_agent_model", return_value="claude-sonnet-4.6"):
            await mgr.get_or_create(
                "test-key", agent="kirocrew", model="global.anthropic.claude-opus-4-8[1m]"
            )

        pooled.client.set_model.assert_awaited_once_with("global.anthropic.claude-opus-4-8[1m]")
        assert pooled.client.model_pin_refused == ""

    @pytest.mark.asyncio
    async def test_pool_claim_sends_a_versioned_pin_when_the_cache_holds_the_1m_spelling(
        self, monkeypatch
    ):
        """The reverse spelling: the shared cache holds the [1m] id, the claimed session
        serves the bare one, and the bare-window pin must still be sent instead of being
        folded onto the cache's 1M spelling and withheld."""
        from kiro_crew import model_registry
        from kiro_crew.providers.acp import AcpProvider

        monkeypatch.setattr(
            model_registry,
            "_ADVERTISED_MODELS",
            {"claude_code": ["claude-opus-4-8[1m]"]},
        )
        mgr, factory = _make_manager(pool_agent="kirocrew")
        pooled = _make_provider()
        pooled.__class__ = AcpProvider
        pooled.client = MagicMock()
        pooled.client.backend = "claude"
        pooled.client.set_model = AsyncMock()
        pooled.client.refresh_available_models = AsyncMock(return_value=[])
        pooled.client.resumed = False
        pooled.client._session_id = "fake-sid"
        pooled.available_models = MagicMock(return_value=[{"modelId": "claude-opus-4-8"}])
        mgr._drain_and_claim = AsyncMock(return_value=pooled)
        mgr._schedule_replenish = MagicMock()

        with patch.object(type(mgr), "_resolve_agent_model", return_value="claude-sonnet-4.6"):
            await mgr.get_or_create("test-key", agent="kirocrew", model="claude-opus-4-8")

        pooled.client.set_model.assert_awaited_once_with("claude-opus-4-8")
        assert pooled.client.model_pin_refused == ""

    @pytest.mark.asyncio
    async def test_pool_claim_with_a_versioned_pool_pin_skips_the_redundant_switch(
        self, monkeypatch
    ):
        """The claimed session already serves the pinned model under its own [1m]
        spelling, so both sides must fold onto it and compare equal — no switch."""
        from kiro_crew import model_registry
        from kiro_crew.providers.acp import AcpProvider

        monkeypatch.setattr(
            model_registry,
            "_ADVERTISED_MODELS",
            {"claude_code": ["claude-opus-4-8[1m]"]},
        )
        mgr, factory = _make_manager(pool_agent="kirocrew")
        pooled = _make_provider()
        pooled.__class__ = AcpProvider
        pooled.client = MagicMock()
        pooled.client.backend = "claude"
        pooled.client.set_model = AsyncMock()
        pooled.client.refresh_available_models = AsyncMock(return_value=[])
        pooled.client.resumed = False
        pooled.client._session_id = "fake-sid"
        pooled.available_models = MagicMock(return_value=[{"modelId": "claude-opus-4-8[1m]"}])
        mgr._drain_and_claim = AsyncMock(return_value=pooled)
        mgr._schedule_replenish = MagicMock()

        with patch.object(type(mgr), "_resolve_agent_model", return_value="claude-opus-4.8"):
            await mgr.get_or_create("test-key", agent="kirocrew", model="claude-opus-4.8")

        pooled.client.set_model.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_pool_claim_with_a_bare_alias_request_and_a_versioned_pool_pin_skips_the_redundant_switch(
        self, monkeypatch
    ):
        """A bare `opus` request and a versioned pool pin naming the same served
        model must fold BOTH sides before comparing — no redundant switch."""
        from kiro_crew import model_registry
        from kiro_crew.providers.acp import AcpProvider

        monkeypatch.setattr(
            model_registry,
            "_ADVERTISED_MODELS",
            {"claude_code": ["claude-opus-4-8[1m]"]},
        )
        mgr, factory = _make_manager(pool_agent="kirocrew")
        pooled = _make_provider()
        pooled.__class__ = AcpProvider
        pooled.client = MagicMock()
        pooled.client.backend = "claude"
        pooled.client.set_model = AsyncMock()
        pooled.client.refresh_available_models = AsyncMock(return_value=[])
        pooled.client.resumed = False
        pooled.client._session_id = "fake-sid"
        pooled.available_models = MagicMock(return_value=[{"modelId": "claude-opus-4-8[1m]"}])
        mgr._drain_and_claim = AsyncMock(return_value=pooled)
        mgr._schedule_replenish = MagicMock()

        with patch.object(type(mgr), "_resolve_agent_model", return_value="claude-opus-4.8"):
            await mgr.get_or_create("test-key", agent="kirocrew", model="opus")

        pooled.client.set_model.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_pool_claim_with_a_versioned_request_and_a_bare_alias_pool_pin_skips_the_redundant_switch(
        self, monkeypatch
    ):
        """The reverse: a versioned request and a bare `opus` pool pin naming the
        same served model must fold BOTH sides before comparing — no switch."""
        from kiro_crew import model_registry
        from kiro_crew.providers.acp import AcpProvider

        monkeypatch.setattr(
            model_registry,
            "_ADVERTISED_MODELS",
            {"claude_code": ["claude-opus-4-8[1m]"]},
        )
        mgr, factory = _make_manager(pool_agent="kirocrew")
        pooled = _make_provider()
        pooled.__class__ = AcpProvider
        pooled.client = MagicMock()
        pooled.client.backend = "claude"
        pooled.client.set_model = AsyncMock()
        pooled.client.refresh_available_models = AsyncMock(return_value=[])
        pooled.client.resumed = False
        pooled.client._session_id = "fake-sid"
        pooled.available_models = MagicMock(return_value=[{"modelId": "claude-opus-4-8[1m]"}])
        mgr._drain_and_claim = AsyncMock(return_value=pooled)
        mgr._schedule_replenish = MagicMock()

        with patch.object(type(mgr), "_resolve_agent_model", return_value="opus"):
            await mgr.get_or_create("test-key", agent="kirocrew", model="claude-opus-4.8")

        pooled.client.set_model.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_pool_claim_with_an_empty_shared_cache_and_a_bare_alias_request_skips_the_redundant_switch(
        self, monkeypatch
    ):
        """With no shared cache, a bare `opus` request and a versioned pool pin
        naming the same served model must fold BOTH sides on the session's own
        list — no redundant switch."""
        from kiro_crew import model_registry
        from kiro_crew.providers.acp import AcpProvider

        monkeypatch.setattr(
            model_registry,
            "_ADVERTISED_MODELS",
            {"claude_code": []},
        )
        mgr, factory = _make_manager(pool_agent="kirocrew")
        pooled = _make_provider()
        pooled.__class__ = AcpProvider
        pooled.client = MagicMock()
        pooled.client.backend = "claude"
        pooled.client.set_model = AsyncMock()
        pooled.client.refresh_available_models = AsyncMock(return_value=[])
        pooled.client.resumed = False
        pooled.client._session_id = "fake-sid"
        pooled.available_models = MagicMock(return_value=[{"modelId": "claude-opus-4-8[1m]"}])
        mgr._drain_and_claim = AsyncMock(return_value=pooled)
        mgr._schedule_replenish = MagicMock()

        with patch.object(type(mgr), "_resolve_agent_model", return_value="claude-opus-4.8"):
            await mgr.get_or_create("test-key", agent="kirocrew", model="opus")

        pooled.client.set_model.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_pool_claim_with_an_empty_shared_cache_and_a_versioned_request_skips_the_redundant_switch(
        self, monkeypatch
    ):
        """The reverse pair on an empty shared cache: a versioned request and a
        bare `opus` pool pin naming the same served model must fold BOTH sides
        on the session's own list — no redundant switch."""
        from kiro_crew import model_registry
        from kiro_crew.providers.acp import AcpProvider

        monkeypatch.setattr(
            model_registry,
            "_ADVERTISED_MODELS",
            {"claude_code": []},
        )
        mgr, factory = _make_manager(pool_agent="kirocrew")
        pooled = _make_provider()
        pooled.__class__ = AcpProvider
        pooled.client = MagicMock()
        pooled.client.backend = "claude"
        pooled.client.set_model = AsyncMock()
        pooled.client.refresh_available_models = AsyncMock(return_value=[])
        pooled.client.resumed = False
        pooled.client._session_id = "fake-sid"
        pooled.available_models = MagicMock(return_value=[{"modelId": "claude-opus-4-8[1m]"}])
        mgr._drain_and_claim = AsyncMock(return_value=pooled)
        mgr._schedule_replenish = MagicMock()

        with patch.object(type(mgr), "_resolve_agent_model", return_value="opus"):
            await mgr.get_or_create("test-key", agent="kirocrew", model="claude-opus-4.8")

        pooled.client.set_model.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_pool_claim_with_a_skewed_shared_cache_and_a_bare_alias_request_skips_the_redundant_switch(
        self, monkeypatch
    ):
        """A shared cache spelled differently from the session's own list (no
        [1m]) must not stop a bare `opus` request and a versioned pool pin of
        one served model from folding equal — no redundant switch."""
        from kiro_crew import model_registry
        from kiro_crew.providers.acp import AcpProvider

        monkeypatch.setattr(
            model_registry,
            "_ADVERTISED_MODELS",
            {"claude_code": ["claude-opus-4-8"]},
        )
        mgr, factory = _make_manager(pool_agent="kirocrew")
        pooled = _make_provider()
        pooled.__class__ = AcpProvider
        pooled.client = MagicMock()
        pooled.client.backend = "claude"
        pooled.client.set_model = AsyncMock()
        pooled.client.refresh_available_models = AsyncMock(return_value=[])
        pooled.client.resumed = False
        pooled.client._session_id = "fake-sid"
        pooled.available_models = MagicMock(return_value=[{"modelId": "claude-opus-4-8[1m]"}])
        mgr._drain_and_claim = AsyncMock(return_value=pooled)
        mgr._schedule_replenish = MagicMock()

        with patch.object(type(mgr), "_resolve_agent_model", return_value="claude-opus-4.8"):
            await mgr.get_or_create("test-key", agent="kirocrew", model="opus")

        pooled.client.set_model.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_pool_claim_with_an_empty_shared_cache_and_a_bare_opus_request_skips_the_redundant_switch_on_5_5(
        self, monkeypatch
    ):
        """Bare `opus` means 5.5 on the Claude backend while the static index still
        reads it as 4.8: on an empty shared cache the pair must still fold equal on
        the session's own list — no redundant switch."""
        from kiro_crew import model_registry
        from kiro_crew.providers.acp import AcpProvider

        monkeypatch.setattr(
            model_registry,
            "_ADVERTISED_MODELS",
            {"claude_code": []},
        )
        mgr, factory = _make_manager(pool_agent="kirocrew")
        pooled = _make_provider()
        pooled.__class__ = AcpProvider
        pooled.client = MagicMock()
        pooled.client.backend = "claude"
        pooled.client.set_model = AsyncMock()
        pooled.client.refresh_available_models = AsyncMock(return_value=[])
        pooled.client.resumed = False
        pooled.client._session_id = "fake-sid"
        pooled.available_models = MagicMock(return_value=[{"modelId": "claude-opus-5-5[1m]"}])
        mgr._drain_and_claim = AsyncMock(return_value=pooled)
        mgr._schedule_replenish = MagicMock()

        with patch.object(type(mgr), "_resolve_agent_model", return_value="claude-opus-5.5"):
            await mgr.get_or_create("test-key", agent="kirocrew", model="opus")

        pooled.client.set_model.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_pool_claim_with_an_empty_shared_cache_and_a_versioned_5_5_request_skips_the_redundant_switch(
        self, monkeypatch
    ):
        """The reverse 5.5 pair on an empty shared cache: a `claude-opus-5.5`
        request and a bare `opus` pool pin fold equal on the session's list."""
        from kiro_crew import model_registry
        from kiro_crew.providers.acp import AcpProvider

        monkeypatch.setattr(
            model_registry,
            "_ADVERTISED_MODELS",
            {"claude_code": []},
        )
        mgr, factory = _make_manager(pool_agent="kirocrew")
        pooled = _make_provider()
        pooled.__class__ = AcpProvider
        pooled.client = MagicMock()
        pooled.client.backend = "claude"
        pooled.client.set_model = AsyncMock()
        pooled.client.refresh_available_models = AsyncMock(return_value=[])
        pooled.client.resumed = False
        pooled.client._session_id = "fake-sid"
        pooled.available_models = MagicMock(return_value=[{"modelId": "claude-opus-5-5[1m]"}])
        mgr._drain_and_claim = AsyncMock(return_value=pooled)
        mgr._schedule_replenish = MagicMock()

        with patch.object(type(mgr), "_resolve_agent_model", return_value="opus"):
            await mgr.get_or_create("test-key", agent="kirocrew", model="claude-opus-5.5")

        pooled.client.set_model.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_pool_claim_with_a_skewed_shared_cache_and_a_bare_opus_request_skips_the_redundant_switch_on_5_5(
        self, monkeypatch
    ):
        """A shared cache spelled without [1m] must not stop a bare `opus` request
        and a `claude-opus-5.5` pool pin of the served 5.5 from folding equal."""
        from kiro_crew import model_registry
        from kiro_crew.providers.acp import AcpProvider

        monkeypatch.setattr(
            model_registry,
            "_ADVERTISED_MODELS",
            {"claude_code": ["claude-opus-5-5"]},
        )
        mgr, factory = _make_manager(pool_agent="kirocrew")
        pooled = _make_provider()
        pooled.__class__ = AcpProvider
        pooled.client = MagicMock()
        pooled.client.backend = "claude"
        pooled.client.set_model = AsyncMock()
        pooled.client.refresh_available_models = AsyncMock(return_value=[])
        pooled.client.resumed = False
        pooled.client._session_id = "fake-sid"
        pooled.available_models = MagicMock(return_value=[{"modelId": "claude-opus-5-5[1m]"}])
        mgr._drain_and_claim = AsyncMock(return_value=pooled)
        mgr._schedule_replenish = MagicMock()

        with patch.object(type(mgr), "_resolve_agent_model", return_value="claude-opus-5.5"):
            await mgr.get_or_create("test-key", agent="kirocrew", model="opus")

        pooled.client.set_model.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_pool_claim_switches_when_a_1m_request_meets_a_200k_pool_pin(self, monkeypatch):
        """The fold must not erase the window: `opus` folding to the 1M id and a
        200K `claude-opus-4-8` pool pin stay different models, so the switch runs."""
        from kiro_crew import model_registry
        from kiro_crew.providers.acp import AcpProvider

        monkeypatch.setattr(
            model_registry,
            "_ADVERTISED_MODELS",
            {"claude_code": []},
        )
        mgr, factory = _make_manager(pool_agent="kirocrew")
        pooled = _make_provider()
        pooled.__class__ = AcpProvider
        pooled.client = MagicMock()
        pooled.client.backend = "claude"
        pooled.client.set_model = AsyncMock()
        pooled.client.refresh_available_models = AsyncMock(return_value=[])
        pooled.client.resumed = False
        pooled.client._session_id = "fake-sid"
        pooled.available_models = MagicMock(return_value=[{"modelId": "claude-opus-4-8[1m]"}])
        mgr._drain_and_claim = AsyncMock(return_value=pooled)
        mgr._schedule_replenish = MagicMock()

        with patch.object(type(mgr), "_resolve_agent_model", return_value="claude-opus-4-8"):
            await mgr.get_or_create("test-key", agent="kirocrew", model="opus")

        pooled.client.set_model.assert_awaited_once_with("claude-opus-4-8[1m]")

    @pytest.mark.asyncio
    async def test_pool_claim_switches_when_a_bare_request_meets_an_unregistered_pool_pin(
        self, monkeypatch
    ):
        """An unregistered pool pin is not taken as the bare request's model."""
        from kiro_crew import model_registry
        from kiro_crew.providers.acp import AcpProvider

        monkeypatch.setattr(
            model_registry,
            "_ADVERTISED_MODELS",
            {"claude_code": []},
        )
        mgr, factory = _make_manager(pool_agent="kirocrew")
        pooled = _make_provider()
        pooled.__class__ = AcpProvider
        pooled.client = MagicMock()
        pooled.client.backend = "claude"
        pooled.client.set_model = AsyncMock()
        pooled.client.refresh_available_models = AsyncMock(return_value=[])
        pooled.client.resumed = False
        pooled.client._session_id = "fake-sid"
        pooled.available_models = MagicMock(return_value=[{"modelId": "claude-opus-4-8[1m]"}])
        mgr._drain_and_claim = AsyncMock(return_value=pooled)
        mgr._schedule_replenish = MagicMock()

        with patch.object(type(mgr), "_resolve_agent_model", return_value="claude-opus-9"):
            await mgr.get_or_create("test-key", agent="kirocrew", model="opus")

        pooled.client.set_model.assert_awaited_once_with("claude-opus-4-8[1m]")

    @pytest.mark.asyncio
    async def test_pool_claim_sends_the_listed_4_8_id_when_a_bare_opus_pool_pin_is_cached(
        self, monkeypatch
    ):
        """A claim for 4.8 must not fold onto a pooled bare `opus` the session lists too.

        The shared cache holds only `opus`, so the explicit 4.8 id folds onto it and
        compares equal: the claim skipped set_model and the session ran its own
        `opus`. The session lists both spellings, so the listed 4.8 id is sent."""
        from kiro_crew import model_registry
        from kiro_crew.providers.acp import AcpProvider

        monkeypatch.setattr(model_registry, "_ADVERTISED_MODELS", {"claude_code": ["opus"]})
        mgr, factory = _make_manager(pool_agent="kirocrew")
        pooled = _make_provider()
        pooled.__class__ = AcpProvider
        pooled.client = MagicMock()
        pooled.client.backend = "claude"
        pooled.client.set_model = AsyncMock()
        pooled.client.refresh_available_models = AsyncMock(return_value=[])
        pooled.client.resumed = False
        pooled.client._session_id = "fake-sid"
        pooled.available_models = MagicMock(
            return_value=[{"modelId": "opus"}, {"modelId": "global.anthropic.claude-opus-4-8[1m]"}]
        )
        mgr._drain_and_claim = AsyncMock(return_value=pooled)
        mgr._schedule_replenish = MagicMock()

        with patch.object(type(mgr), "_resolve_agent_model", return_value="opus"):
            await mgr.get_or_create(
                "test-key", agent="kirocrew", model="global.anthropic.claude-opus-4-8[1m]"
            )

        pooled.client.set_model.assert_awaited_once_with("global.anthropic.claude-opus-4-8[1m]")
        assert pooled.client.model_pin_refused == ""

    @pytest.mark.asyncio
    async def test_pool_claim_sends_the_unprefixed_listed_4_8_id_when_a_bare_opus_pool_pin_is_cached(
        self, monkeypatch
    ):
        """A prefixed 4.8 claim is sent as the session's unprefixed 4.8 id, not folded onto `opus`."""
        from kiro_crew import model_registry
        from kiro_crew.providers.acp import AcpProvider

        monkeypatch.setattr(model_registry, "_ADVERTISED_MODELS", {"claude_code": ["opus"]})
        mgr, factory = _make_manager(pool_agent="kirocrew")
        pooled = _make_provider()
        pooled.__class__ = AcpProvider
        pooled.client = MagicMock()
        pooled.client.backend = "claude"
        pooled.client.set_model = AsyncMock()
        pooled.client.refresh_available_models = AsyncMock(return_value=[])
        pooled.client.resumed = False
        pooled.client._session_id = "fake-sid"
        pooled.available_models = MagicMock(
            return_value=[{"modelId": "opus"}, {"modelId": "claude-opus-4-8[1m]"}]
        )
        mgr._drain_and_claim = AsyncMock(return_value=pooled)
        mgr._schedule_replenish = MagicMock()

        with patch.object(type(mgr), "_resolve_agent_model", return_value="opus"):
            await mgr.get_or_create(
                "test-key", agent="kirocrew", model="global.anthropic.claude-opus-4-8[1m]"
            )

        pooled.client.set_model.assert_awaited_once_with("claude-opus-4-8[1m]")
        assert pooled.client.model_pin_refused == ""

    @pytest.mark.asyncio
    async def test_pool_claim_sends_a_bare_opus_request_the_fresh_list_serves(self, monkeypatch):
        """A claim for `opus` is sent the id a fresh probe lists when the warm list lacks Opus.

        The warm session's list has only Sonnet, so the claim refused the pin
        (model_pin_refused set) although the fresh probe lists 4.8 and the session
        serves it. The probe's 4.8 id is sent, with no refusal recorded."""
        from kiro_crew import model_registry
        from kiro_crew.providers.acp import AcpProvider

        monkeypatch.setattr(model_registry, "_ADVERTISED_MODELS", {"claude_code": []})
        mgr, factory = _make_manager(pool_agent="kirocrew")
        pooled = _make_provider()
        pooled.__class__ = AcpProvider
        pooled.client = MagicMock()
        pooled.client.backend = "claude"
        pooled.client.set_model = AsyncMock()
        pooled.client.refresh_available_models = AsyncMock(
            return_value=[{"modelId": "global.anthropic.claude-opus-4-8[1m]"}]
        )
        pooled.client.resumed = False
        pooled.client._session_id = "fake-sid"
        pooled.available_models = MagicMock(return_value=[{"modelId": "sonnet"}])
        mgr._drain_and_claim = AsyncMock(return_value=pooled)
        mgr._schedule_replenish = MagicMock()

        with patch.object(type(mgr), "_resolve_agent_model", return_value="sonnet"):
            await mgr.get_or_create("test-key", agent="kirocrew", model="opus")

        pooled.client.set_model.assert_awaited_once_with("global.anthropic.claude-opus-4-8[1m]")
        assert pooled.client.model_pin_refused == ""


# Stateless sessions must not claim from pool


class TestStatelessSkipsPool:
    @pytest.mark.asyncio
    async def test_bg_session_skips_pool(self):
        """get_or_create for _bg must not claim from warm pool."""
        mgr, factory = _make_manager(pool_agent="kirocrew")
        pooled = _make_provider()
        mgr._warm_pool.put_nowait((pooled, time.monotonic()))
        mgr._drain_and_claim = AsyncMock(return_value=pooled)

        def _persistent_provider(*_a, **_kw):
            # A real provider reports its privacy mode; the turn after creation
            # checks it against the session's.
            p = _make_provider()
            p.memory_mode = "persistent"
            return p

        factory.side_effect = _persistent_provider
        provider, is_new, _ = await mgr.get_or_create("_bg", agent=None)

        mgr._drain_and_claim.assert_not_awaited()
        factory.assert_called_once()
        assert provider is not pooled
        assert mgr._warm_pool.qsize() == 1

    @pytest.mark.asyncio
    async def test_stateless_prefix_skips_pool(self):
        """Stateless-prefixed keys (cron:, subagent:, etc.) skip pool."""
        for prefix in ("cron:job1", "subagent:abc", "taskrunner:step1"):
            mgr, factory = _make_manager(pool_agent="kirocrew")
            pooled = _make_provider()
            mgr._drain_and_claim = AsyncMock(return_value=pooled)

            provider, _, _ = await mgr.get_or_create(prefix, agent=None)

            mgr._drain_and_claim.assert_not_awaited()
            factory.assert_called_once()
            assert provider is not pooled, prefix


# pool_size=0 must not attempt pool claim


class TestPoolDisabledSkipsClaim:
    @pytest.mark.asyncio
    async def test_pool_size_zero_skips_drain_and_claim(self):
        """pool_size=0 with no resume/model/stateless must still skip pool."""
        mgr, factory = _make_manager(pool_size=0, pool_agent="kirocrew")
        mgr._drain_and_claim = AsyncMock()

        await mgr.get_or_create("test-key", agent="kirocrew")

        mgr._drain_and_claim.assert_not_awaited()
        factory.assert_called_once()
        assert mgr.has_session("test-key")
