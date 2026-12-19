"""Tests for Phase 3 session sharing in SubagentManager.

Validates that when session_sharing=True and the parent session is
ACP/kiro-backed, subagents use a shared AcpRuntime instead of spawning
fresh processes — and that fallback to legacy path works correctly.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew import subagent
from kiro_crew.acp.runtime import AcpRuntimeDead
from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.acp.types import AcpEvent
from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_CODEX,
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
    ACP_BACKEND_OPENCODE,
    ACP_BACKEND_STRANDS,
)
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK
from kiro_crew.subagent import SubagentInfo, SubagentManager
from kiro_crew.testing.wait import async_wait_until, await_until

# ``SubagentManager.spawn`` refuses -- registering no task -- while the host
# looks short of memory, which is the runner's state, not this test's input.
pytestmark = pytest.mark.usefixtures("healthy_host_memory")


@pytest.fixture(autouse=True)
def _close_subagent_managers(close_subagent_managers) -> None:
    """Every manager built here opens tasks.db; close it at teardown, not at GC."""


# Subagent-registry isolation is provided globally by the autouse
# ``_isolate_subagents_dir`` fixture in ``conftest.py`` — no per-file fixture needed.


async def _wait_until_done(info) -> None:
    """Wait for a spawned subagent to finish, deterministically.

    ``info.done`` flips in a background task, so a fixed sleep races it under load;
    polling against a deadline does not.
    """
    await async_wait_until(
        lambda: info.done, describe=lambda: f"subagent {info.id} has not completed"
    )


async def _wait_until_awaited(mock_attr, label: str) -> None:
    """Wait for an async mock to have been awaited, deterministically.

    For TEARDOWN assertions: ``handle.destroy()`` runs after ``info.done`` flips, so
    :func:`_wait_until_done` returning does NOT mean teardown has happened.
    """
    await async_wait_until(
        lambda: mock_attr.await_count, describe=lambda: f"{label} has not been awaited"
    )


def _mock_sessions(*, sharing_eligible: bool = True) -> MagicMock:
    """Create a mock SessionManager with session-sharing support."""
    sessions = MagicMock()
    sessions.get_pid = MagicMock(return_value=None)
    sessions.get_agent = MagicMock(return_value="kirocrew")
    sessions.get_agent_selection = MagicMock(return_value=("template", "kirocrew"))
    sessions.get_approval_policy = MagicMock(return_value="auto")
    sessions.has_session = MagicMock(return_value=True)
    sessions.is_session_sharing_eligible = MagicMock(return_value=sharing_eligible)
    sessions.record_success = MagicMock()
    sessions.release = MagicMock()
    sessions.reset = AsyncMock()
    sessions._pool_cwd = "/home/user/.kirocrew/workspace"

    # Legacy get_or_create path
    legacy_provider = AsyncMock()
    legacy_provider.start = AsyncMock()
    legacy_provider.shutdown = AsyncMock()
    legacy_provider.context_usage_pct = lambda: 0.0
    legacy_provider.session_id = "legacy-session-id"

    async def _empty_stream(*_a, **_kw):
        return
        yield

    legacy_provider.stream = MagicMock(side_effect=lambda *a, **kw: _empty_stream())
    sessions.get_or_create = AsyncMock(return_value=(legacy_provider, True, False))

    # Session-sharing runtime
    mock_handle = MagicMock()
    mock_handle.session_id = "shared-session-abc"
    mock_handle.memory_mode = "persistent"
    mock_handle.is_turn_active = False
    mock_handle.destroy = AsyncMock()

    async def _handle_prompt(msg, timeout=None):
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="shared response")
        yield AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")

    mock_handle.prompt = _handle_prompt
    mock_handle.last_prompt_stats = MagicMock(
        context_pct=10.0, context_used_tokens=1000, context_window_tokens=200000
    )

    mock_runtime = MagicMock()
    mock_runtime.is_alive.return_value = True
    mock_runtime.pid = 12345
    mock_runtime.create_session = AsyncMock(return_value=mock_handle)
    sessions.get_subagent_runtime = AsyncMock(return_value=mock_runtime)

    return sessions


def _mock_ctx_builder_auto() -> MagicMock:
    """Create a mock ContextBuilder with auto-approve."""
    ctx = MagicMock()
    ctx.build_message = MagicMock(return_value=("built_message", None))
    ctx.hooks.on_tool_call = MagicMock()
    ctx.hooks.auto_approve_subagent_spawn = True
    ctx.hooks.auto_approve_subagent_tools = True
    return ctx


def _cfg_patch(session_sharing: bool = True):
    """Patch KiroCrewConfig.load() to return session_sharing flag."""
    cfg = MagicMock()
    cfg.agent.session_sharing = session_sharing
    cfg.agent.spawn_min_memory_gb = 0  # disable memory check
    cfg.agent.subagent_cwd_allowed_roots = ["~/workspace", "~/workplace"]
    cfg.agent.acp_backend = ACP_BACKEND_KIRO
    # The factory's selection: a pin comes back as itself, nothing pinned as "".
    cfg.acp_effective_model = MagicMock(side_effect=lambda _agent, model, **_kw: model or "")
    return patch("kiro_crew.subagent.KiroCrewConfig.load", return_value=cfg)


class TestSessionSharingDecision:
    """Tests for _should_use_session_sharing decision logic."""

    def test_private_crew_target_cannot_share_a_global_parent(self):
        sessions = _mock_sessions(sharing_eligible=True)
        manager = SubagentManager(
            sessions=sessions, ctx_builder=_mock_ctx_builder_auto(), is_yolo=lambda: True
        )
        from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef

        execution = ExecutionContext(
            "review", MemoryStoreRef("member-review", "review"), "member", "kirocrew"
        )
        info = SubagentInfo(
            id="private-review",
            task="review",
            parent_session_key="dashboard:global",
            memory_store="member-review",
            execution_context=execution,
        )
        with _cfg_patch(session_sharing=True):
            assert manager._should_use_session_sharing(info) is False
        sessions.is_session_sharing_eligible.assert_not_called()

    @pytest.mark.asyncio
    async def test_session_sharing_on_eligible_parent(self):
        """Session sharing is used when config=True and parent is eligible."""
        sessions = _mock_sessions(sharing_eligible=True)
        manager = SubagentManager(
            sessions=sessions,
            ctx_builder=_mock_ctx_builder_auto(),
            is_yolo=lambda: True,
        )

        from kiro_crew.subagent import SubagentInfo

        info = SubagentInfo(id="test1", task="hello", parent_session_key="dashboard:slot1")
        with _cfg_patch(session_sharing=True):
            result = manager._should_use_session_sharing(info)
        assert result is True

    @pytest.mark.asyncio
    async def test_session_sharing_off_in_config(self):
        """Session sharing is NOT used when config=False."""
        sessions = _mock_sessions(sharing_eligible=True)
        manager = SubagentManager(
            sessions=sessions,
            ctx_builder=_mock_ctx_builder_auto(),
            is_yolo=lambda: True,
        )

        from kiro_crew.subagent import SubagentInfo

        info = SubagentInfo(id="test2", task="hello", parent_session_key="dashboard:slot1")
        with _cfg_patch(session_sharing=False):
            result = manager._should_use_session_sharing(info)
        assert result is False

    @pytest.mark.asyncio
    async def test_session_sharing_ineligible_parent(self):
        """Session sharing is NOT used when parent is CC-backed."""
        sessions = _mock_sessions(sharing_eligible=False)
        manager = SubagentManager(
            sessions=sessions,
            ctx_builder=_mock_ctx_builder_auto(),
            is_yolo=lambda: True,
        )

        from kiro_crew.subagent import SubagentInfo

        info = SubagentInfo(id="test3", task="hello", parent_session_key="dashboard:slot1")
        with _cfg_patch(session_sharing=True):
            result = manager._should_use_session_sharing(info)
        assert result is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "spawn_kwargs",
        [
            pytest.param({"allowed_tools": ["read"]}, id="allowed_tools"),
            pytest.param({"bare": True}, id="bare"),
        ],
    )
    async def test_allowed_tools_and_bare_keep_the_dedicated_path(self, spawn_kwargs):
        """Main's rule: a CC-specific spawn (``allowed_tools``/``bare``) does not share."""
        sessions = _mock_sessions(sharing_eligible=True)
        manager = SubagentManager(
            sessions=sessions,
            ctx_builder=_mock_ctx_builder_auto(),
            is_yolo=lambda: True,
        )

        from kiro_crew.subagent import SubagentInfo

        info = SubagentInfo(
            id="test4",
            task="hello",
            parent_session_key="dashboard:slot1",
            **spawn_kwargs,
        )
        with _cfg_patch(session_sharing=True):
            result = manager._should_use_session_sharing(info)
        assert result is False

    @pytest.mark.asyncio
    async def test_session_sharing_skipped_no_parent(self):
        """Session sharing is NOT used when there's no parent session key."""
        sessions = _mock_sessions(sharing_eligible=True)
        manager = SubagentManager(
            sessions=sessions,
            ctx_builder=_mock_ctx_builder_auto(),
            is_yolo=lambda: True,
        )

        from kiro_crew.subagent import SubagentInfo

        info = SubagentInfo(id="test5", task="hello", parent_session_key="")
        with _cfg_patch(session_sharing=True):
            result = manager._should_use_session_sharing(info)
        assert result is False

    # main's own test, as main has it; it holds with the runtime fabric on too.
    @pytest.mark.asyncio
    async def test_session_sharing_skipped_for_cc_overrides(self):
        """Session sharing is NOT used when CC-specific kwargs are set."""
        sessions = _mock_sessions(sharing_eligible=True)
        manager = SubagentManager(
            sessions=sessions,
            ctx_builder=_mock_ctx_builder_auto(),
            is_yolo=lambda: True,
        )

        from kiro_crew.subagent import SubagentInfo

        info = SubagentInfo(
            id="test4",
            task="hello",
            parent_session_key="dashboard:slot1",
            allowed_tools=["read"],
        )
        with _cfg_patch(session_sharing=True):
            result = manager._should_use_session_sharing(info)
        assert result is False


#: A model id no catalog lists, so every harness takes it as its own pin.
_PIN = "pin-model-x"


def _pinned_parent(sessions: MagicMock, backend: str = ACP_BACKEND_KIRO, **caps: bool) -> MagicMock:
    """Give *sessions* a live parent on *backend*, and a shared session that records its model.

    The parent answers only the capability question (``capabilities``), as a real
    provider does; *caps* overrides one answer for a harness that lacks it.
    """
    sessions.get_provider = MagicMock(
        return_value=SimpleNamespace(
            capabilities=dataclasses.replace(capabilities_for(backend), **caps)
        )
    )
    runtime = sessions.get_subagent_runtime.return_value
    runtime.acp_backend = backend
    handle = runtime.create_session.return_value
    handle.available_models = [{"modelId": _PIN}]
    handle.model_pin_refused = ""
    handle.set_model = AsyncMock()
    return handle


def _pin_cfg_patch(*, inherited_effort: str = "", role_model: str = "", role_effort: str = ""):
    """``_cfg_patch`` with the three config answers a pinned start reads."""
    cfg = MagicMock()
    cfg.agent.session_sharing = True
    cfg.agent.spawn_min_memory_gb = 0
    cfg.agent.subagent_cwd_allowed_roots = ["~/workspace", "~/workplace"]
    cfg.agent.role_models = {"subagent": role_model} if role_model else {}
    cfg.agent.role_efforts = {"subagent": role_effort} if role_effort else {}
    cfg.agent.acp_backend = ACP_BACKEND_KIRO
    cfg.resolve_session_effort = MagicMock(return_value=inherited_effort)
    # The factory's selection: an in-scope pin comes back as itself.
    cfg.acp_effective_model = MagicMock(side_effect=lambda _agent, model, **_kw: model)
    return patch("kiro_crew.subagent.KiroCrewConfig.load", return_value=cfg)


class TestPinnedModelSharing:
    """A run started on a model shares its parent's runtime where that runtime
    can put one session on it, and takes a process of its own everywhere else."""

    @staticmethod
    def _manager(sessions: MagicMock) -> SubagentManager:
        return SubagentManager(
            sessions=sessions, ctx_builder=_mock_ctx_builder_auto(), is_yolo=lambda: True
        )

    @staticmethod
    def _info(**kwargs) -> SubagentInfo:
        kwargs.setdefault("agent", "kirocrew")
        return SubagentInfo(id="pinned", task="t", parent_session_key="dashboard:slot1", **kwargs)

    @pytest.mark.parametrize(
        "backend",
        [
            pytest.param(ACP_BACKEND_KIRO, id="kiro"),
            pytest.param(ACP_BACKEND_CODEX, id="codex"),
            pytest.param(ACP_BACKEND_KAS, id="kas"),
        ],
    )
    @pytest.mark.parametrize(
        "pin",
        [
            pytest.param({"model": _PIN}, id="per-spawn"),
            pytest.param({"routed_model": _PIN}, id="routed"),
        ],
    )
    def test_a_pinned_run_shares_on_a_per_session_model_backend(self, backend, pin):
        sessions = _mock_sessions(sharing_eligible=True)
        _pinned_parent(sessions, backend)
        with _pin_cfg_patch() as load:
            plan = self._manager(sessions)._sharing_plan(self._info(**pin), cfg=load.return_value)
        assert plan.shared is True
        assert plan.eff_model == _PIN

    def test_a_role_model_shares_like_a_per_spawn_one(self):
        sessions = _mock_sessions(sharing_eligible=True)
        _pinned_parent(sessions)
        with _pin_cfg_patch(role_model=_PIN) as load:
            plan = self._manager(sessions)._sharing_plan(self._info(), cfg=load.return_value)
        assert (plan.eff_model, plan.shared) == (_PIN, True)

    def test_a_backend_without_the_capability_takes_a_dedicated_process(self):
        """Sharing-eligible is not enough: the per-session model is its own answer."""
        sessions = _mock_sessions(sharing_eligible=True)
        _pinned_parent(sessions, takes_model_per_session=False)
        manager = self._manager(sessions)
        with _pin_cfg_patch() as load:
            cfg = load.return_value
            assert manager._sharing_plan(self._info(model=_PIN), cfg=cfg).shared is False
            # The same run without its model would share, so the pin is the reason.
            assert manager._sharing_plan(self._info(), cfg=cfg).shared is True

    def test_a_parent_that_cannot_answer_takes_a_dedicated_process(self):
        """A double with no capability record reads as every capability withheld."""
        sessions = _mock_sessions(sharing_eligible=True)
        with _pin_cfg_patch() as load:
            assert (
                self._manager(sessions)
                ._sharing_plan(self._info(model=_PIN), cfg=load.return_value)
                .shared
                is False
            )

    @pytest.mark.parametrize(
        "effort",
        [
            pytest.param({"info": {"reasoning_effort": "high"}}, id="per-spawn-effort"),
            pytest.param({"cfg": {"role_effort": "high"}}, id="role-effort"),
            pytest.param({"cfg": {"inherited_effort": "high"}}, id="config-default-effort"),
        ],
    )
    def test_an_effort_with_the_model_pin_keeps_the_dedicated_start_on_kiro(self, effort):
        """kiro-cli reads its level from cli.json when its process starts."""
        sessions = _mock_sessions(sharing_eligible=True)
        _pinned_parent(sessions)
        with _pin_cfg_patch(**effort.get("cfg", {})) as load:
            plan = self._manager(sessions)._sharing_plan(
                self._info(model=_PIN, **effort.get("info", {})), cfg=load.return_value
            )
        assert plan.shared is False

    @pytest.mark.parametrize(
        "effort",
        [
            pytest.param({"info": {"reasoning_effort": "high"}}, id="per-spawn-effort"),
            pytest.param({"cfg": {"role_effort": "high"}}, id="role-effort"),
        ],
    )
    @pytest.mark.parametrize(
        ("model", "dropped"),
        [
            pytest.param("claude-haiku-4.5", True, id="takes-no-effort"),
            pytest.param("claude-sonnet-5.5", False, id="takes-effort"),
        ],
    )
    def test_a_level_the_runs_own_process_would_drop_pins_nothing(self, effort, model, dropped):
        """The run (and the receipt) read the verdict off the loop; the admission
        probe, which has none, keeps pricing the start dedicated."""
        sessions = _mock_sessions(sharing_eligible=True)
        _pinned_parent(sessions)
        manager = self._manager(sessions)
        with _pin_cfg_patch(**effort.get("cfg", {})) as load:
            cfg = load.return_value
            info = self._info(model=model, **effort.get("info", {}))
            probe = manager._sharing_plan(info, cfg=cfg)
            drop = subagent._dedicated_start_drops_effort(info, probe, ACP_BACKEND_KIRO)
            plan = manager._sharing_plan(info, cfg=cfg, effort_dropped=bool(drop))
        assert (probe.shared, probe.reason) == (False, "a reasoning-effort pin")
        assert (bool(drop), plan.shared) == (dropped, dropped)
        assert (plan.eff_model, plan.eff_effort) == (model, "high")

    def test_an_unpinned_run_whose_default_model_drops_the_level_shares(self):
        sessions = _mock_sessions(sharing_eligible=True)
        _pinned_parent(sessions)
        manager = self._manager(sessions)
        info = self._info(reasoning_effort="high")
        with (
            _pin_cfg_patch() as load,
            patch("kiro_crew.session._session_model", return_value="claude-haiku-4.5"),
        ):
            cfg = load.return_value
            probe = manager._sharing_plan(info, cfg=cfg)
            drop = subagent._dedicated_start_drops_effort(info, probe, ACP_BACKEND_KIRO)
            plan = manager._sharing_plan(info, cfg=cfg, effort_dropped=bool(drop))
        assert "claude-haiku-4.5" in drop
        assert (plan.eff_model, plan.shared) == ("", True)

    @pytest.mark.parametrize(
        ("start_backend", "require"),
        [
            pytest.param(ACP_BACKEND_STRANDS, (), id="launch-effort-backend"),
            pytest.param(ACP_BACKEND_OPENCODE, (), id="advertised-levels-backend"),
            pytest.param(ACP_BACKEND_KIRO, ("kas",), id="required-run"),
            pytest.param(None, (), id="unresolved-backend"),
        ],
    )
    def test_a_level_the_runs_own_process_may_apply_keeps_the_dedicated_start(
        self, start_backend, require
    ):
        """Judged on the harness that process starts on, not the parent's."""
        sessions = _mock_sessions(sharing_eligible=True)
        _pinned_parent(sessions)
        info = self._info(model="claude-haiku-4.5", reasoning_effort="high", require=require)
        with _pin_cfg_patch() as load:
            plan = self._manager(sessions)._sharing_plan(info, cfg=load.return_value)
            assert subagent._dedicated_start_drops_effort(info, plan, start_backend) == ""
        assert plan.shared is False

    @pytest.mark.asyncio
    async def test_a_run_whose_level_would_be_dropped_starts_on_the_shared_arm(self, caplog):
        sessions = _mock_sessions(sharing_eligible=True)
        handle = _pinned_parent(sessions)
        handle.available_models = [{"modelId": "claude-haiku-4.5"}]
        manager = self._manager(sessions)
        caplog.set_level("WARNING", logger="kiro_crew.subagent")
        with (
            _pin_cfg_patch(role_effort="high"),
            patch("kiro_crew.subagent.Stats"),
            patch("kiro_crew.subagent.sel"),
        ):
            info = manager.spawn(
                "t", parent_session_key="dashboard:slot1", model="claude-haiku-4.5"
            )
            await _wait_until_done(info)

        assert info._session_sharing is True
        sessions.get_or_create.assert_not_awaited()
        said = [r.getMessage() for r in caplog.records if r.name == "kiro_crew.subagent"]
        assert [m for m in said if "reasoning effort 'high' will not be applied" in m] == [
            f"reasoning effort 'high' will not be applied (session subagent:{info.id}) — the "
            "model or harness the sub-agent resolves to takes no effort level, so it runs on "
            "its parent's runtime"
        ]

    def test_a_kept_run_owns_its_process_whatever_its_model(self):
        """``spawn_continue`` of a shared pinned child resumes on a dedicated process,
        where the same pin is applied by the same function."""
        sessions = _mock_sessions(sharing_eligible=True)
        _pinned_parent(sessions)
        with _pin_cfg_patch() as load:
            plan = self._manager(sessions)._sharing_plan(
                self._info(model=_PIN, keep=True), cfg=load.return_value
            )
        assert (plan.eff_model, plan.shared) == (_PIN, False)

    @pytest.mark.asyncio
    async def test_the_shared_session_is_put_on_the_pinned_model(self):
        sessions = _mock_sessions(sharing_eligible=True)
        handle = _pinned_parent(sessions)
        manager = self._manager(sessions)
        with _pin_cfg_patch(), patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
            info = manager.spawn("t", parent_session_key="dashboard:slot1", model=_PIN)
            await _wait_until_done(info)

        assert info._session_sharing is True
        sessions.get_or_create.assert_not_awaited()
        handle.set_model.assert_awaited_once_with(_PIN)
        assert info.requested_model == _PIN

    @pytest.mark.asyncio
    async def test_an_unpinned_shared_session_is_sent_no_model(self):
        sessions = _mock_sessions(sharing_eligible=True)
        handle = _pinned_parent(sessions)
        manager = self._manager(sessions)
        with _pin_cfg_patch(), patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
            info = manager.spawn("t", parent_session_key="dashboard:slot1")
            await _wait_until_done(info)

        assert info._session_sharing is True
        handle.set_model.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_model_write_that_fails_keeps_the_shared_session(self):
        """As on a dedicated start: the run goes on, on the model the session has."""
        sessions = _mock_sessions(sharing_eligible=True)
        handle = _pinned_parent(sessions)
        handle.set_model = AsyncMock(side_effect=RuntimeError("write refused"))
        manager = self._manager(sessions)
        with _pin_cfg_patch(), patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
            info = manager.spawn("t", parent_session_key="dashboard:slot1", model=_PIN)
            await _wait_until_done(info)

        assert info._session_sharing is True
        assert not info.error
        sessions.get_or_create.assert_not_awaited()

    # main's own test, as main has it; it holds with the runtime fabric on too.
    @pytest.mark.parametrize(
        "effort",
        [
            pytest.param({"info": {"reasoning_effort": "high"}}, id="per-spawn-effort"),
            pytest.param({"cfg": {"role_effort": "high"}}, id="role-effort"),
            pytest.param({"cfg": {"inherited_effort": "high"}}, id="config-default-effort"),
        ],
    )
    def test_an_effort_with_the_model_pin_keeps_the_dedicated_start(self, effort):
        """A level is applied when a process starts, never to a session that joins one."""
        sessions = _mock_sessions(sharing_eligible=True)
        _pinned_parent(sessions)
        with _pin_cfg_patch(**effort.get("cfg", {})) as load:
            plan = self._manager(sessions)._sharing_plan(
                self._info(model=_PIN, **effort.get("info", {})), cfg=load.return_value
            )
        assert plan.shared is False


class TestSessionSharingSpawn:
    """Tests for session-sharing subagent spawn and cleanup."""

    @pytest.mark.asyncio
    async def test_private_dedicated_worker_publishes_identity_before_first_tool(
        self, monkeypatch, tmp_path
    ):
        from test_subagent import _mock_ctx_builder_auto_spawn
        from test_subagent import _mock_sessions as dedicated_sessions

        from kiro_crew import context, member_memory_auth
        from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig
        from kiro_crew.memory_stores import provision_member_memory

        specs = tmp_path / "agents"
        specs.mkdir()
        (specs / "kirocrew.json").write_text(
            json.dumps({"name": "kirocrew", "prompt": "review", "tools": []}), encoding="utf-8"
        )
        monkeypatch.setattr("kiro_crew.agent.KIRO_AGENTS_DIR", specs)
        monkeypatch.setattr("kiro_crew.agent_discovery._KIRO_AGENTS_DIR", specs)
        cfg = KiroCrewConfig.load()
        cfg.agents["reviewer"] = KiroCrewAgentConfig(kiro_agent="kirocrew")
        store = await asyncio.to_thread(provision_member_memory, cfg, "reviewer")
        await asyncio.to_thread(cfg.save)
        parent = "dashboard:private-parent"
        await asyncio.to_thread(member_memory_auth.bind_private_session_store, parent, store)
        sessions = dedicated_sessions()
        sessions.get_pid.return_value = os.getpid()
        sessions.get_approval_policy.return_value = "auto"
        provider = sessions.get_or_create.return_value[0]
        provider.context_window_tokens = lambda: 0
        provider.context_used_tokens = lambda: 0
        ctx = _mock_ctx_builder_auto_spawn()
        ctx.conversation_log = None
        manager = SubagentManager(sessions=sessions, ctx_builder=ctx)
        monkeypatch.setattr(context, "prepare_store_vectors", AsyncMock())
        observed = []

        async def stream(*args, **kwargs):
            worker = sessions.get_or_create.call_args.args[0]
            from kiro_crew.execution_context import read_session_execution

            published = await asyncio.to_thread(read_session_execution, worker, required=True)
            assert published.store.store_id == store
            observed.append(worker)
            if False:
                yield

        provider.stream.side_effect = stream
        try:
            info = manager.spawn(
                "Read private context", parent_session_key=parent, memory_store=store
            )
            assert info is not None
            await await_until(
                asyncio.gather(*list(manager._tasks.values())), what="every subagent task finishes"
            )
            assert info.done and not info.error, info.error
            assert observed == [f"subagent:{info.id}"]
        finally:
            await manager.cancel_all()

    @pytest.mark.asyncio
    async def test_dedicated_cleanup_identity_is_published_before_the_timeout_capture(
        self, monkeypatch
    ):
        """A Stop landing on the ``capture_prompt_timeout`` await finds the live
        cleanup identity already published. That capture is the dedicated path's
        first await after the claim; were it to run ahead of the path's only
        ``_publish_identity`` call, a cancel there would leave the tombstone
        without the identity provider-file reclamation requires."""
        from test_subagent import _mock_ctx_builder_auto_spawn
        from test_subagent import _mock_sessions as dedicated_sessions

        from kiro_crew.subagent_manager.run import RunEventCoordinator

        sessions = dedicated_sessions()
        provider = sessions.get_or_create.return_value[0]
        provider.session_id = "sess-dedicated-capture"
        manager = SubagentManager(sessions=sessions, ctx_builder=_mock_ctx_builder_auto_spawn())
        published: list[str] = []
        monkeypatch.setattr(
            RunEventCoordinator,
            "_publish_identity",
            staticmethod(lambda agent_id, **kw: published.append(kw["session_id"])),
        )
        loop = asyncio.get_running_loop()
        seen_at_capture: list[list[str]] = []

        def _capture(client, default):
            # In the to_thread worker: record what the publish had done by now,
            # then land a Stop on the await this call is running under. The
            # cancel is queued before this returns, so it is processed ahead of
            # the worker's result and the run is cancelled at that exact await.
            seen_at_capture.append(list(published))
            info.user_stopped = True
            loop.call_soon_threadsafe(manager._tasks[info.id].cancel)
            return None

        monkeypatch.setattr("kiro_crew.agent_sdk.capture_prompt_timeout", _capture)
        with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
            info = manager.spawn("stopped during the timeout capture")
            assert info is not None
            await asyncio.gather(manager._tasks[info.id], return_exceptions=True)

        assert seen_at_capture == [["sess-dedicated-capture"]]
        assert info.done and info.error == "cancelled"
        provider.stream.assert_not_called()

    @pytest.mark.asyncio
    async def test_shared_session_creates_on_runtime(self):
        """When session sharing is used, create_session is called on the runtime."""
        sessions = _mock_sessions(sharing_eligible=True)
        manager = SubagentManager(
            sessions=sessions,
            ctx_builder=_mock_ctx_builder_auto(),
            is_yolo=lambda: True,
        )

        with (
            _cfg_patch(session_sharing=True),
            patch("kiro_crew.subagent.Stats"),
            patch("kiro_crew.subagent.sel"),
        ):
            info = manager.spawn("test task", parent_session_key="dashboard:slot1")
            assert info is not None
            await _wait_until_done(info)

        sessions.get_subagent_runtime.assert_awaited_once()
        assert sessions.get_subagent_runtime.await_args.args == ("dashboard:slot1",)
        runtime = await sessions.get_subagent_runtime("dashboard:slot1")
        runtime.create_session.assert_awaited_once()
        # get_or_create should NOT have been called
        sessions.get_or_create.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_shared_session_sets_flags(self):
        """Session sharing sets _session_sharing=True and _shared_provider."""
        sessions = _mock_sessions(sharing_eligible=True)
        manager = SubagentManager(
            sessions=sessions,
            ctx_builder=_mock_ctx_builder_auto(),
            is_yolo=lambda: True,
        )

        with (
            _cfg_patch(session_sharing=True),
            patch("kiro_crew.subagent.Stats"),
            patch("kiro_crew.subagent.sel"),
            patch(
                "kiro_crew.messaging.identity.publish_turn_identity", new_callable=AsyncMock
            ) as publish,
        ):
            info = manager.spawn("test task", parent_session_key="dashboard:slot1")
            await _wait_until_done(info)

        assert info._session_sharing is True
        assert info._shared_provider is not None
        assert isinstance(info._shared_provider, AcpSessionProvider)
        publish.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "identity_error",
        [
            OSError("sidecar unavailable"),
            ValueError("malformed protected record"),
            RecursionError("nested protected record"),
        ],
    )
    async def test_shared_identity_persistence_failure_keeps_live_handle(
        self, identity_error: Exception
    ):
        sessions = _mock_sessions(sharing_eligible=True)
        manager = SubagentManager(
            sessions=sessions,
            ctx_builder=_mock_ctx_builder_auto(),
            is_yolo=lambda: True,
        )
        info = SubagentInfo(
            id="shared-persist-fail",
            task="t",
            parent_session_key="dashboard:slot1",
        )

        async def fail_identity_write(func, /, *args, **kwargs):
            if func.__name__ == "private_memory_store_for_session":
                return ""
            raise identity_error

        with (
            patch(
                "kiro_crew.subagent.asyncio.to_thread",
                AsyncMock(side_effect=fail_identity_write),
            ),
            patch("kiro_crew.subagent.update_state", side_effect=OSError("disk full")),
        ):
            provider = await manager._create_shared_session(
                info,
                "subagent:shared-persist-fail",
                "kirocrew",
            )

        assert info._session_sharing is True
        assert info._shared_provider is provider
        assert info._session_id == "shared-session-abc"
        assert info._session_provider == "acp"
        assert info._pid == 12345
        sessions.get_or_create.assert_not_awaited()
        runtime = await sessions.get_subagent_runtime("dashboard:slot1")
        runtime.create_session.assert_awaited_once()
        await provider.shutdown()

    @pytest.mark.asyncio
    async def test_cancelled_identity_writer_still_tombstones_live_session(self):
        from kiro_crew.subagent_persistence import (
            _cleanup_identities_path,
            create_agent_folder,
            read_tombstone,
        )

        sessions = _mock_sessions(sharing_eligible=True)
        manager = SubagentManager(
            sessions=sessions,
            ctx_builder=_mock_ctx_builder_auto(),
            is_yolo=lambda: True,
        )
        info = SubagentInfo(
            id="shared-persist-cancel",
            task="t",
            parent_session_key="dashboard:slot1",
        )
        create_agent_folder(info.id, task=info.task)

        # Model executor saturation: outer cancellation lands after the durable
        # writer is submitted but before it starts. The awaiter must shield and
        # drain that worker before propagating cancellation.
        entered = asyncio.Event()
        release = asyncio.Event()

        async def gated_to_thread(func, /, *args, **kwargs):  # type: ignore[no-untyped-def]
            if func.__name__ == "private_memory_store_for_session":
                return ""
            entered.set()
            await release.wait()
            return func(*args, **kwargs)

        with patch(
            "kiro_crew.subagent.asyncio.to_thread",
            side_effect=gated_to_thread,
        ):
            task = asyncio.ensure_future(
                manager._create_shared_session(
                    info,
                    "subagent:shared-persist-cancel",
                    "kirocrew",
                )
            )
            await entered.wait()
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done(), "identity writer detached on cancellation"
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await task

        assert _cleanup_identities_path(info.id).exists()
        assert info._session_sharing is True
        assert info._shared_provider is not None
        manager._agents[info.id] = info
        manager._tasks[info.id] = MagicMock(done=MagicMock(return_value=False))
        manager._tasks[info.id].cancel = MagicMock()
        with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
            await manager._force_reap(info.id, info, 1.0, reason="reaped")

        tombstone = read_tombstone(info.id) or {}
        assert tombstone["session_id"] == "shared-session-abc"
        assert tombstone["provider"] == "acp"
        runtime = await sessions.get_subagent_runtime("dashboard:slot1")
        handle = runtime.create_session.return_value
        handle.destroy.assert_awaited_once()
        sessions.reset.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_shared_session_cleanup_destroys_handle(self):
        """On completion, shared session calls provider.shutdown() not reset()."""
        sessions = _mock_sessions(sharing_eligible=True)
        manager = SubagentManager(
            sessions=sessions,
            ctx_builder=_mock_ctx_builder_auto(),
            is_yolo=lambda: True,
        )

        with (
            _cfg_patch(session_sharing=True),
            patch("kiro_crew.subagent.Stats"),
            patch("kiro_crew.subagent.sel"),
        ):
            info = manager.spawn("test task", parent_session_key="dashboard:slot1")
            await _wait_until_done(info)

        assert info.done  # completed
        # reset should NOT have been called (shared path skips it)
        sessions.reset.assert_not_awaited()
        # release should NOT have been called
        sessions.release.assert_not_called()
        # The handle's destroy should have been called via shutdown().
        # Teardown runs AFTER info.done, so wait for it rather than assuming the
        # completion task already got there (see _wait_until_awaited).
        runtime = await sessions.get_subagent_runtime("dashboard:slot1")
        handle = await runtime.create_session()
        await _wait_until_awaited(handle.destroy, "handle.destroy")

    @pytest.mark.asyncio
    async def test_a_shared_shutdown_that_never_returns_still_frees_the_slot(self):
        """The slot is released once the bounded shutdown wait runs out."""
        sessions = _mock_sessions(sharing_eligible=True)
        manager = SubagentManager(
            sessions=sessions,
            ctx_builder=_mock_ctx_builder_auto(),
            is_yolo=lambda: True,
        )
        shutdown_started = asyncio.Event()
        shutdown_cancelled = asyncio.Event()

        async def _shutdown_that_never_returns(_provider):
            shutdown_started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                shutdown_cancelled.set()
                raise

        with (
            _cfg_patch(session_sharing=True),
            patch("kiro_crew.subagent.Stats"),
            patch("kiro_crew.subagent.sel"),
            patch("kiro_crew.subagent._RESET_TIMEOUT", 0.2),
            patch.object(AcpSessionProvider, "shutdown", _shutdown_that_never_returns),
        ):
            info = manager.spawn("test task", parent_session_key="dashboard:slot1")
            await _wait_until_done(info)
            await async_wait_until(
                shutdown_started.is_set, describe=lambda: "the shared shutdown never started"
            )
            await async_wait_until(
                lambda: manager._running_count == 0 and info.id not in manager._tasks,
                describe=lambda: f"slot still held: running={manager._running_count}",
            )
            await async_wait_until(
                shutdown_cancelled.is_set, describe=lambda: "the hung shutdown was not cancelled"
            )

        # Cancelling the teardown's shutdown spends no recovery budget.
        assert not info._cancel_retry_used
        # A completed run keeps its clean record; the unfinished close is logged.
        assert info.outcome == "completed"
        assert not info.error

    @pytest.mark.asyncio
    async def test_legacy_path_when_sharing_off(self):
        """When session_sharing=False, legacy get_or_create path is used."""
        sessions = _mock_sessions(sharing_eligible=True)
        manager = SubagentManager(
            sessions=sessions,
            ctx_builder=_mock_ctx_builder_auto(),
            is_yolo=lambda: True,
        )

        with (
            _cfg_patch(session_sharing=False),
            patch("kiro_crew.subagent.Stats"),
            patch("kiro_crew.subagent.sel"),
        ):
            info = manager.spawn("test task", parent_session_key="dashboard:slot1")
            await _wait_until_done(info)

        # Legacy path: get_or_create called, runtime NOT called
        sessions.get_or_create.assert_awaited()
        sessions.get_subagent_runtime.assert_not_awaited()
        assert info._session_sharing is False


class TestSessionSharingFallback:
    """Tests for fallback to legacy path when session sharing fails."""

    @pytest.mark.asyncio
    async def test_fallback_on_runtime_dead(self):
        """When runtime dies during create_session, falls back to legacy path."""
        sessions = _mock_sessions(sharing_eligible=True)
        sessions.get_subagent_runtime = AsyncMock(side_effect=AcpRuntimeDead("process died"))

        manager = SubagentManager(
            sessions=sessions,
            ctx_builder=_mock_ctx_builder_auto(),
            is_yolo=lambda: True,
        )

        with (
            _cfg_patch(session_sharing=True),
            patch("kiro_crew.subagent.Stats"),
            patch("kiro_crew.subagent.sel"),
        ):
            info = manager.spawn("test task", parent_session_key="dashboard:slot1")
            await _wait_until_done(info)

        sessions.get_or_create.assert_awaited()
        assert info._session_sharing is False
        assert info._shared_provider is None

    @pytest.mark.asyncio
    async def test_scope_admission_timeout_ends_the_start_without_a_dedicated_process(self):
        """A companion spawn whose systemd scope was not admitted in time is
        congestion of the user manager: the attempt ends naming it, with no
        dedicated process (another scope on the same manager) and no L3 count."""
        from kiro_crew.acp.runtime import AcpScopeAdmissionTimeout

        sessions = _mock_sessions(sharing_eligible=True)
        sessions.get_subagent_runtime = AsyncMock(
            side_effect=AcpScopeAdmissionTimeout(
                "systemd did not move the agent process (PID 4242) into its scope "
                "kirocrew-rt-test.scope within 60s"
            )
        )
        ladder = MagicMock()
        manager = SubagentManager(
            sessions=sessions,
            ctx_builder=_mock_ctx_builder_auto(),
            is_yolo=lambda: True,
        )

        with (
            _cfg_patch(session_sharing=True),
            patch("kiro_crew.subagent.Stats"),
            patch("kiro_crew.subagent.sel"),
            patch("kiro_crew.recovery.ladder.default_ladder", return_value=ladder),
        ):
            info = manager.spawn("test task", parent_session_key="dashboard:slot1")
            await _wait_until_done(info)

        ladder.observe_failure.assert_not_called()
        sessions.get_or_create.assert_not_awaited()
        assert "start_timeout:" in info.error, info.error
        assert "kirocrew-rt-test.scope" in info.error, info.error

    @pytest.mark.asyncio
    @pytest.mark.parametrize("eligible", [True, False], ids=["fallback", "dedicated-arm"])
    async def test_a_dedicated_start_is_repriced_before_its_process_launches(self, eligible):
        """Admission may have priced the start shared; both dedicated launches --
        the fallback from a dead shared runtime and the plain dedicated arm --
        reserve the process BEFORE ``get_or_create`` starts it."""
        sessions = _mock_sessions(sharing_eligible=eligible)
        sessions.get_subagent_runtime = AsyncMock(side_effect=AcpRuntimeDead("process died"))
        order: list[str] = []
        launch = sessions.get_or_create

        async def _launch(*a, **kw):
            order.append("launch")
            return await launch(*a, **kw)

        sessions.get_or_create = AsyncMock(side_effect=_launch)
        manager = SubagentManager(
            sessions=sessions,
            ctx_builder=_mock_ctx_builder_auto(),
            is_yolo=lambda: True,
        )

        async def _reprice(info):
            order.append("reprice")

        manager._ensure_dedicated_start_priced = _reprice  # type: ignore[method-assign]

        with (
            _cfg_patch(session_sharing=True),
            patch("kiro_crew.subagent.Stats"),
            patch("kiro_crew.subagent.sel"),
        ):
            info = manager.spawn("test task", parent_session_key="dashboard:slot1")
            await _wait_until_done(info)

        assert order[:2] == ["reprice", "launch"]

    @pytest.mark.asyncio
    async def test_fallback_on_create_session_error(self):
        """When create_session fails, falls back to legacy path."""
        sessions = _mock_sessions(sharing_eligible=True)
        # Runtime is fine but create_session raises
        mock_runtime = MagicMock()
        mock_runtime.is_alive.return_value = True
        mock_runtime.pid = 99999
        mock_runtime.create_session = AsyncMock(side_effect=RuntimeError("session limit reached"))
        sessions.get_subagent_runtime = AsyncMock(return_value=mock_runtime)

        manager = SubagentManager(
            sessions=sessions,
            ctx_builder=_mock_ctx_builder_auto(),
            is_yolo=lambda: True,
        )

        with (
            _cfg_patch(session_sharing=True),
            patch("kiro_crew.subagent.Stats"),
            patch("kiro_crew.subagent.sel"),
        ):
            info = manager.spawn("test task", parent_session_key="dashboard:slot1")
            await _wait_until_done(info)

        sessions.get_or_create.assert_awaited()
        assert info._session_sharing is False


class TestSessionSharingReaper:
    """Tests for reaper behavior with session-sharing subagents."""

    @pytest.mark.asyncio
    async def test_force_reap_shared_calls_shutdown(self):
        """Reaper for session-sharing subagents calls shutdown, not reset."""
        sessions = _mock_sessions(sharing_eligible=True)
        manager = SubagentManager(
            sessions=sessions,
            ctx_builder=_mock_ctx_builder_auto(),
            is_yolo=lambda: True,
        )

        from kiro_crew.subagent import SubagentInfo

        mock_provider = AsyncMock()
        mock_provider.shutdown = AsyncMock()
        info = SubagentInfo(
            id="reap1",
            task="long task",
            parent_session_key="dashboard:slot1",
            _session_sharing=True,
            _shared_provider=mock_provider,
        )
        manager._agents["reap1"] = info
        manager._tasks["reap1"] = MagicMock(done=MagicMock(return_value=False))
        manager._tasks["reap1"].cancel = MagicMock()

        with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
            await manager._force_reap("reap1", info, 1800.0)

        mock_provider.shutdown.assert_awaited_once()
        # No dedicated process to kill, so no reset.
        sessions.reset.assert_not_awaited()
        assert info._reap_started is True
        assert "reap1" not in manager._reaps_in_flight

    @pytest.mark.asyncio
    async def test_force_reap_finishes_when_the_shared_shutdown_never_returns(self):
        """A hung shared shutdown is cut at the bound, and the reap finishes and frees the run."""
        sessions = _mock_sessions(sharing_eligible=True)
        manager = SubagentManager(
            sessions=sessions,
            ctx_builder=_mock_ctx_builder_auto(),
            is_yolo=lambda: True,
        )
        shutdown_cancelled = asyncio.Event()

        async def _shutdown_that_never_returns():
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                shutdown_cancelled.set()
                raise

        mock_provider = MagicMock()
        mock_provider.shutdown = _shutdown_that_never_returns
        info = SubagentInfo(
            id="reap-hung",
            task="long task",
            parent_session_key="dashboard:slot1",
            _session_sharing=True,
            _shared_provider=mock_provider,
        )
        run_task = MagicMock(done=MagicMock(return_value=False))
        manager._agents["reap-hung"] = info
        manager._tasks["reap-hung"] = run_task

        with (
            patch("kiro_crew.subagent.Stats"),
            patch("kiro_crew.subagent.sel"),
            patch("kiro_crew.subagent._RESET_TIMEOUT", 0.2),
        ):
            reap = asyncio.ensure_future(manager._force_reap("reap-hung", info, 1800.0))
            try:
                await async_wait_until(
                    reap.done, describe=lambda: "the reap is still awaiting the shared shutdown"
                )
            finally:
                reap.cancel()
            reap.result()
            await async_wait_until(
                shutdown_cancelled.is_set, describe=lambda: "the hung shutdown was not cancelled"
            )

        # The run task is cancelled and its slot freed once the bound runs out.
        run_task.cancel.assert_called_once()
        assert "reap-hung" not in manager._tasks
        assert "reap-hung" not in manager._reaps_in_flight
        assert info.done is True
        # No process of this run's is left and the runtime is the parent's, so the
        # cut shutdown is not a kill failure that would hold the conversation.
        assert not info._kill_unconfirmed
        assert "kill failed" not in (info.error or "")

    @pytest.mark.asyncio
    async def test_force_reap_legacy_calls_reset(self):
        """Reaper for legacy subagents still calls reset (kill process)."""
        sessions = _mock_sessions(sharing_eligible=True)
        manager = SubagentManager(
            sessions=sessions,
            ctx_builder=_mock_ctx_builder_auto(),
            is_yolo=lambda: True,
        )

        from kiro_crew.subagent import SubagentInfo

        info = SubagentInfo(
            id="reap2",
            task="long task",
            parent_session_key="dashboard:slot1",
            _session_sharing=False,
        )
        manager._agents["reap2"] = info
        manager._tasks["reap2"] = MagicMock(done=MagicMock(return_value=False))
        manager._tasks["reap2"].cancel = MagicMock()

        with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
            await manager._force_reap("reap2", info, 1800.0)

        sessions.reset.assert_awaited_once()
        assert sessions.reset.await_args.args[0] == "subagent:reap2"
        assert info._reap_started is True


class TestSessionSharingMultiAgent:
    """Integration tests: multiple subagents on same shared runtime."""

    @pytest.mark.asyncio
    async def test_two_subagents_share_same_runtime(self):
        """Two subagents from same parent both use get_subagent_runtime."""
        sessions = _mock_sessions(sharing_eligible=True)
        manager = SubagentManager(
            sessions=sessions,
            ctx_builder=_mock_ctx_builder_auto(),
            is_yolo=lambda: True,
            max_concurrent=4,
        )
        # Disable stagger so both spawns start immediately
        manager._spawn_stagger_secs = 0.0

        with (
            _cfg_patch(session_sharing=True),
            patch("kiro_crew.subagent.Stats"),
            patch("kiro_crew.subagent.sel"),
        ):
            info1 = manager.spawn("task A", parent_session_key="dashboard:slot1")
            info2 = manager.spawn("task B", parent_session_key="dashboard:slot1")
            await _wait_until_done(info1)
            await _wait_until_done(info2)

        # Both should use session sharing
        assert info1._session_sharing is True
        assert info2._session_sharing is True
        # get_subagent_runtime called twice with same parent key
        assert sessions.get_subagent_runtime.await_count == 2
        calls = sessions.get_subagent_runtime.await_args_list
        assert calls[0].args[0] == "dashboard:slot1"
        assert calls[1].args[0] == "dashboard:slot1"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("host", ["parent", "companion"])
    @pytest.mark.parametrize(
        ("backend", "second_shares"), [(ACP_BACKEND_CODEX, False), (ACP_BACKEND_KIRO, True)]
    )
    async def test_a_codex_process_takes_no_subagent_once_one_has_left_it(
        self, host, backend, second_shares
    ):
        """codex's ``session/close`` leaves the closed session's MCP fleet running.

        So once a subagent has left a codex process, the parent's next subagent
        gets a process of its own instead of adding another fleet there. On the
        parent's own process and on a companion alike; kiro-cli keeps sharing.
        """
        sessions = _mock_sessions(sharing_eligible=True)
        runtime = sessions.get_subagent_runtime.return_value
        runtime.acp_backend = backend
        runtime.subagent_departed = False
        if host == "parent":
            parent_client = MagicMock(spec=AcpSessionProvider)
            parent_client._runtime = runtime
            sessions.get_provider.return_value = MagicMock(client=parent_client)
        else:
            sessions._subagent_runtimes = {"dashboard:slot1": runtime}
        manager = SubagentManager(
            sessions=sessions,
            ctx_builder=_mock_ctx_builder_auto(),
            is_yolo=lambda: True,
        )
        # The second spawn follows the first inside the stagger window, which would
        # queue it and return a placeholder that never completes.
        manager._spawn_stagger_secs = 0.0

        with (
            _cfg_patch(session_sharing=True),
            patch("kiro_crew.subagent.Stats"),
            patch("kiro_crew.subagent.sel"),
        ):
            first = manager.spawn("task A", parent_session_key="dashboard:slot1")
            await _wait_until_done(first)
            handle = runtime.create_session.return_value
            await _wait_until_awaited(handle.destroy, "handle.destroy")
            second = manager.spawn("task B", parent_session_key="dashboard:slot1")
            await _wait_until_done(second)

        assert first._session_sharing is True
        assert second._session_sharing is second_shares
        assert runtime.create_session.await_count == (2 if second_shares else 1)
        assert sessions.get_or_create.await_count == (0 if second_shares else 1)

    @pytest.mark.asyncio
    @pytest.mark.usefixtures("runtime_fabric_on")  # the guard is the fabric's (row 5.97)
    @pytest.mark.parametrize(
        ("backend", "unconfirmed", "in_flight", "shares"),
        [
            (ACP_BACKEND_KIRO, set(), set(), True),
            (ACP_BACKEND_KIRO, {"sess-old"}, set(), False),
            # A sibling's close still on the wire: on its way out, not resident.
            (ACP_BACKEND_KIRO, {"sess-old"}, {"sess-old"}, True),
            (ACP_BACKEND_KIRO, {"sess-old", "sess-stuck"}, {"sess-old"}, False),
            # KAS ends a closed session whether or not its answer beat the bound.
            (ACP_BACKEND_KAS, {"sess-old"}, set(), True),
            (ACP_BACKEND_KAS, {"sess-old", "sess-stuck"}, {"sess-old"}, True),
        ],
        ids=["none", "settled", "in-flight", "one-settled", "kas-settled", "kas-one-settled"],
    )
    @pytest.mark.usefixtures("runtime_fabric_on")  # the guard is the fabric's; main shares
    async def test_a_process_holding_an_unconfirmed_close_takes_no_subagent(
        self, backend, unconfirmed, in_flight, shares
    ):
        """A close the host never confirmed may have left that session resident;
        one still awaiting its answer has not (64 queued sub-agents fell back
        to their own processes behind their siblings' closes). KAS answers a close
        late under load and still ends the session, so its process keeps sharing."""
        sessions = _mock_sessions(sharing_eligible=True)
        runtime = sessions.get_subagent_runtime.return_value
        runtime.acp_backend = backend
        runtime._unconfirmed_teardowns = unconfirmed
        runtime._closes_in_flight = in_flight
        sessions._subagent_runtimes = {"dashboard:slot1": runtime}
        manager = SubagentManager(
            sessions=sessions,
            ctx_builder=_mock_ctx_builder_auto(),
            is_yolo=lambda: True,
        )
        cfg_patch = _cfg_patch(session_sharing=True)
        # No configured session effort: an unpinned KAS start with one is dedicated.
        cfg_patch.kwargs["return_value"].resolve_session_effort.return_value = ""
        with (
            cfg_patch,
            patch("kiro_crew.subagent.Stats"),
            patch("kiro_crew.subagent.sel"),
        ):
            info = manager.spawn("task A", parent_session_key="dashboard:slot1")
            await _wait_until_done(info)
        assert info._session_sharing is shares
        assert runtime.create_session.await_count == (1 if shares else 0)

    @pytest.mark.asyncio
    async def test_two_subagents_different_parents_get_separate_runtimes(self):
        """Subagents from different parents call get_subagent_runtime with their own key."""
        sessions = _mock_sessions(sharing_eligible=True)
        manager = SubagentManager(
            sessions=sessions,
            ctx_builder=_mock_ctx_builder_auto(),
            is_yolo=lambda: True,
            max_concurrent=4,
        )
        manager._spawn_stagger_secs = 0.0

        with (
            _cfg_patch(session_sharing=True),
            patch("kiro_crew.subagent.Stats"),
            patch("kiro_crew.subagent.sel"),
        ):
            info1 = manager.spawn("task A", parent_session_key="dashboard:slot1")
            info2 = manager.spawn("task B", parent_session_key="dashboard:slot2")
            await _wait_until_done(info1)
            await _wait_until_done(info2)

        assert info1._session_sharing is True
        assert info2._session_sharing is True
        # get_subagent_runtime called with different parent keys
        keys = [c.args[0] for c in sessions.get_subagent_runtime.await_args_list]
        assert "dashboard:slot1" in keys
        assert "dashboard:slot2" in keys

    @pytest.mark.asyncio
    async def test_subagent_gets_unique_session_id(self):
        """Each subagent gets its own session from create_session."""
        sessions = _mock_sessions(sharing_eligible=True)
        manager = SubagentManager(
            sessions=sessions,
            ctx_builder=_mock_ctx_builder_auto(),
            is_yolo=lambda: True,
        )

        with (
            _cfg_patch(session_sharing=True),
            patch("kiro_crew.subagent.Stats"),
            patch("kiro_crew.subagent.sel"),
        ):
            info = manager.spawn("test task", parent_session_key="dashboard:slot1")
            await _wait_until_done(info)

        # The provider wraps the handle which has the session_id
        assert info._shared_provider is not None
        assert info._shared_provider.session_id == "shared-session-abc"


class TestSessionSharingParentReset:
    """Tests for cleanup when parent session is reset."""

    @pytest.mark.asyncio
    async def test_release_subagent_runtime_on_parent_reset(self):
        """Verify release_subagent_runtime is called during reset()."""
        # We can't easily test the full reset() without a real session,
        # but we can test that the cleanup code path works correctly
        # by verifying release_subagent_runtime kills the runtime.
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.session import SessionManager

        cfg = KiroCrewConfig.load()
        sm = SessionManager(cfg)

        mock_runtime = MagicMock()
        mock_runtime.is_alive.return_value = True
        mock_runtime.kill = AsyncMock()
        sm._subagent_runtimes["dashboard:slot1"] = mock_runtime
        sm._subagent_runtime_locks["dashboard:slot1"] = asyncio.Lock()

        await sm.release_subagent_runtime("dashboard:slot1")

        # Runtime should be killed
        mock_runtime.kill.assert_awaited_once()
        # Entries should be removed
        assert "dashboard:slot1" not in sm._subagent_runtimes
        assert "dashboard:slot1" not in sm._subagent_runtime_locks

    @pytest.mark.asyncio
    async def test_release_subagent_runtime_noop_when_missing(self):
        """release_subagent_runtime is safe when no runtime exists."""
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.session import SessionManager

        cfg = KiroCrewConfig.load()
        sm = SessionManager(cfg)

        assert await sm.release_subagent_runtime("nonexistent:key") is False

    @pytest.mark.asyncio
    async def test_release_subagent_runtime_handles_kill_failure(self):
        """release_subagent_runtime handles errors from runtime.kill()."""
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.session import SessionManager

        cfg = KiroCrewConfig.load()
        sm = SessionManager(cfg)

        mock_runtime = MagicMock()
        mock_runtime.kill = AsyncMock(side_effect=OSError("process already dead"))
        sm._subagent_runtimes["dashboard:slot1"] = mock_runtime
        sm._subagent_runtime_locks["dashboard:slot1"] = asyncio.Lock()

        await sm.release_subagent_runtime("dashboard:slot1")
        assert "dashboard:slot1" not in sm._subagent_runtimes

    @pytest.mark.asyncio
    async def test_get_subagent_runtime_reuses_alive_runtime(self):
        """get_subagent_runtime returns existing runtime if alive."""
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.session import SessionManager

        cfg = KiroCrewConfig.load()
        sm = SessionManager(cfg)

        # Pre-populate with an alive runtime
        mock_runtime = MagicMock()
        mock_runtime.is_alive.return_value = True
        sm._subagent_runtimes["dashboard:slot1"] = mock_runtime
        sm._subagent_runtime_locks["dashboard:slot1"] = asyncio.Lock()

        mock_session = MagicMock()
        mock_session.agent = "kirocrew"
        sm._sessions["dashboard:slot1"] = mock_session

        result = await sm.get_subagent_runtime("dashboard:slot1")
        assert result is mock_runtime  # reused, not re-spawned

    @pytest.mark.asyncio
    async def test_get_subagent_runtime_attributes_the_dead_runtime_reap(self, monkeypatch):
        """Reaping the dead companion runtime before respawning must say WHO
        ended it. Unattributed, it logged the reported line —
        ``AcpRuntime dead (PID n): killed [returncode=None]`` at WARNING with
        no caller — which an operator cannot tell from an external killer."""
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.session import SessionManager

        sm = SessionManager(KiroCrewConfig.load())
        sm._get_session_agent = lambda k: "kirocrew"  # type: ignore[assignment]

        dead = MagicMock()
        dead.is_alive.return_value = False
        dead.kill = AsyncMock()
        sm._subagent_runtimes["dashboard:slot1"] = dead

        class _LiveRuntime:
            def __init__(self, agent=None, **kwargs):
                pass

            async def spawn(self, start_priority=None):
                pass

            def is_alive(self):
                return True

        monkeypatch.setattr("kiro_crew.acp.runtime.AcpRuntime", _LiveRuntime)
        fresh = await sm.get_subagent_runtime("dashboard:slot1")

        assert isinstance(fresh, _LiveRuntime)
        assert sm._subagent_runtimes["dashboard:slot1"] is fresh
        dead.kill.assert_awaited_once()
        assert dead.kill.await_args.kwargs.get("reason")

    @pytest.mark.asyncio
    async def test_release_subagent_runtime_attributes_the_teardown(self):
        """The release path names itself too: every AcpRuntime kill site does,
        so no death line in the gateway log is left without a caller."""
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.session import SessionManager

        sm = SessionManager(KiroCrewConfig.load())
        runtime = MagicMock()
        runtime.kill = AsyncMock()
        sm._subagent_runtimes["dashboard:slot1"] = runtime
        sm._subagent_runtime_locks["dashboard:slot1"] = asyncio.Lock()

        released = await sm.release_subagent_runtime("dashboard:slot1")

        assert released is True
        assert "dashboard:slot1" not in sm._subagent_runtimes
        runtime.kill.assert_awaited_once()
        assert runtime.kill.await_args.kwargs.get("reason")

    @pytest.mark.asyncio
    async def test_get_subagent_runtime_retries_once_on_spawn_failure(self, monkeypatch):
        """get_subagent_runtime retries spawn once on AcpRuntimeDead (parity with
        get_bg_session): the first spawn dies, the second succeeds -> live runtime.
        The retry loop must catch the failure: a spawn that raised straight
        through without being caught would leave max_retries with no effect."""
        from kiro_crew.acp.runtime import AcpRuntimeDead
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.session import SessionManager

        sm = SessionManager(KiroCrewConfig.load())
        sm._get_session_agent = lambda k: "kirocrew"  # type: ignore[assignment]

        calls = {"n": 0}

        class _FlakyRuntime:
            def __init__(self, agent=None, background_qos=False):
                self._alive = False

            async def spawn(self, start_priority=None):
                calls["n"] += 1
                if calls["n"] == 1:
                    raise AcpRuntimeDead("transient spawn failure")
                self._alive = True

            def is_alive(self):
                return self._alive

        # Inline import in get_subagent_runtime resolves AcpRuntime at call time,
        # so patching the source module is picked up.
        monkeypatch.setattr("kiro_crew.acp.runtime.AcpRuntime", _FlakyRuntime)
        rt = await sm.get_subagent_runtime("dashboard:slot1")
        assert calls["n"] == 2  # retried once after the transient failure
        assert rt.is_alive()
        assert sm._subagent_runtimes["dashboard:slot1"] is rt

    @pytest.mark.asyncio
    async def test_get_subagent_runtime_raises_after_retries_exhausted(self, monkeypatch):
        """When every spawn attempt fails, get_subagent_runtime raises
        AcpRuntimeDead (so the caller falls back to the legacy path) after the
        retry budget is exhausted, and records no runtime."""
        from kiro_crew.acp.runtime import AcpRuntimeDead
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.session import SessionManager

        sm = SessionManager(KiroCrewConfig.load())
        sm._get_session_agent = lambda k: "kirocrew"  # type: ignore[assignment]

        calls = {"n": 0}

        class _DeadRuntime:
            def __init__(self, agent=None, background_qos=False):
                pass

            async def spawn(self, start_priority=None):
                calls["n"] += 1
                raise AcpRuntimeDead("permanent spawn failure")

            def is_alive(self):
                return False

        monkeypatch.setattr("kiro_crew.acp.runtime.AcpRuntime", _DeadRuntime)
        with pytest.raises(AcpRuntimeDead):
            await sm.get_subagent_runtime("dashboard:slot1")
        assert calls["n"] == 2  # initial attempt + one retry
        assert "dashboard:slot1" not in sm._subagent_runtimes

    @pytest.mark.asyncio
    async def test_get_subagent_runtime_brackets_only_its_waits(self, monkeypatch):
        """A waiting start's clock pair brackets the per-parent lock wait and is
        handed to the spawn (which brackets its own admission wait); the spawn's
        own work runs between the brackets, on the caller's running clock, so a
        companion spawn that hangs is still reaped at the startup deadline."""
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.session import SessionManager
        from kiro_crew.start_priority import START_QUEUE_COMPANION, StartPriority

        sm = SessionManager(KiroCrewConfig.load())
        sm._get_session_agent = lambda k: "kirocrew"  # type: ignore[assignment]
        events: list[str] = []
        paused = {"now": False}

        def _queued(queue):
            events.append(f"queued:{queue}")
            paused["now"] = True

        def _acquired(_wait_ms, queue):
            events.append(f"acquired:{queue}")
            paused["now"] = False

        class _Runtime:
            def __init__(self, agent=None, **kwargs):
                self._alive = False

            async def spawn(self, **kwargs):
                assert kwargs == {
                    "start_priority": StartPriority.BACKGROUND,
                    "on_gate_queued": _queued,
                    "on_gate_acquired": _acquired,
                }
                events.append(f"spawn work, paused={paused['now']}")
                self._alive = True

            def is_alive(self):
                return self._alive

        monkeypatch.setattr("kiro_crew.acp.runtime.AcpRuntime", _Runtime)
        lock = sm._subagent_runtime_locks.setdefault("dashboard:slot1", asyncio.Lock())
        await lock.acquire()  # a sibling is spawning the runtime
        waiter = asyncio.ensure_future(
            sm.get_subagent_runtime(
                "dashboard:slot1", on_gate_queued=_queued, on_gate_acquired=_acquired
            )
        )
        await asyncio.sleep(0)
        assert events == [f"queued:{START_QUEUE_COMPANION}"]
        lock.release()
        runtime = await await_until(waiter, what="the queued runtime start acquires the lock")
        assert runtime.is_alive()
        assert events == [
            f"queued:{START_QUEUE_COMPANION}",
            f"acquired:{START_QUEUE_COMPANION}",
            "spawn work, paused=False",
        ]
        assert not lock.locked()

    @pytest.mark.parametrize("via_task_run", [False, True])
    @pytest.mark.asyncio
    async def test_the_companion_spawn_keeps_the_callers_start_priority(
        self, monkeypatch, via_task_run
    ):
        """A task run a person opened reaches the companion runtime when no
        bootstrap provider is configured; its cold start must queue at the spawn
        admission as FOREGROUND, not fall back to the spawn's BACKGROUND default
        behind every subagent start ahead of it."""
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.session import SessionManager
        from kiro_crew.start_priority import StartPriority

        sm = SessionManager(KiroCrewConfig.load())
        sm._get_session_agent = lambda k: "kirocrew"  # type: ignore[assignment]
        sm._provider_factory = None
        seen: list[StartPriority] = []

        class _Runtime:
            def __init__(self, agent=None, **kwargs):
                self._alive = False

            async def spawn(self, *, start_priority, **_kwargs):
                seen.append(start_priority)
                self._alive = True

            def is_alive(self):
                return self._alive

        monkeypatch.setattr("kiro_crew.acp.runtime.AcpRuntime", _Runtime)
        if via_task_run:
            await sm._get_or_bootstrap_run_runtime(
                "taskrunner:run", start_priority=StartPriority.FOREGROUND
            )
        else:
            await sm.get_subagent_runtime("taskrunner:run", start_priority=StartPriority.FOREGROUND)
        assert seen == [StartPriority.FOREGROUND]


@pytest.mark.asyncio
@pytest.mark.parametrize("retiring", [False, True], ids=["open", "marked"])
async def test_a_parent_marked_after_the_plan_hosts_no_new_sub_agent(retiring):
    """The sweep can mark the parent between the sharing plan and the start.

    Its process may then hold the sign-in the owner switched away from, so the start
    takes the companion runtime instead of the parent's own process.
    """
    from kiro_crew.testing.ids import UNALLOCATABLE_PID

    sessions = _mock_sessions(sharing_eligible=True)
    companion = sessions.get_subagent_runtime.return_value
    own = MagicMock()
    own.is_alive.return_value = True
    own.pid = UNALLOCATABLE_PID
    own.create_session = AsyncMock(return_value=companion.create_session.return_value)
    parent_client = MagicMock(spec=AcpSessionProvider)
    parent_client._runtime = own
    sessions.get_provider.return_value = MagicMock(client=parent_client)
    sessions.is_retiring = MagicMock(return_value=retiring)
    manager = SubagentManager(
        sessions=sessions, ctx_builder=_mock_ctx_builder_auto(), is_yolo=lambda: True
    )
    info = SubagentInfo(id="late-mark", task="t", parent_session_key="dashboard:slot1")

    provider = await manager._create_shared_session(info, "subagent:late-mark", "kc")

    host, other = (companion, own) if retiring else (own, companion)
    host.create_session.assert_awaited_once()
    other.create_session.assert_not_awaited()
    sessions.is_retiring.assert_called_with("dashboard:slot1")
    await provider.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("start", ["direct", "late", "replaced"])
async def test_a_parent_marked_while_the_start_waits_hosts_no_new_sub_agent(start, monkeypatch):
    """The sweep can mark the parent while the sub-agent's session/new is in flight.

    The session that then opens on the parent's process, answered at once or adopted
    late, is ended before any turn runs on it, and the run opens on the companion. The
    parent's next turn can replace the marked parent first (no mark left): the run then
    opens on the parent's new process.
    """
    from kiro_crew.acp.runtime import AcpSessionStartTimeout
    from kiro_crew.testing.ids import UNALLOCATABLE_PID

    sessions = _mock_sessions(sharing_eligible=True)
    companion = sessions.get_subagent_runtime.return_value
    own = _mock_sessions().get_subagent_runtime.return_value  # the parent's own process
    own.pid = UNALLOCATABLE_PID
    own.acp_backend = ACP_BACKEND_KIRO
    own.subagent_departed = False
    stale = own.create_session.return_value
    stale.session_id = "opened-on-the-parent"
    parent_client = MagicMock(spec=AcpSessionProvider)
    parent_client._runtime = own
    sessions.get_provider.return_value = MagicMock(client=parent_client)
    marked: list[str] = []
    sessions.is_retiring = MagicMock(side_effect=lambda key: key in marked)
    manager = SubagentManager(
        sessions=sessions, ctx_builder=_mock_ctx_builder_auto(), is_yolo=lambda: True
    )

    successor = _mock_sessions().get_subagent_runtime.return_value  # the parent's next process
    successor.pid = UNALLOCATABLE_PID
    successor.acp_backend = ACP_BACKEND_KIRO
    successor.subagent_departed = False

    def _open_while_the_sweep_marks(**_kwargs):
        marked.append("dashboard:slot1")
        if start == "replaced":
            marked.clear()
            next_client = MagicMock(spec=AcpSessionProvider)
            next_client._runtime = successor
            sessions.get_provider.return_value = MagicMock(client=next_client)
        return stale

    async def _adopted_after_the_mark(info, session_key, _exc):
        marked.append(info.parent_session_key)
        return await manager._bind_shared_handle(info, session_key, own, stale)

    if start != "late":
        own.create_session = AsyncMock(side_effect=_open_while_the_sweep_marks)
    else:
        timed_out = AcpSessionStartTimeout("session/new timed out", collector=MagicMock())
        own.create_session = AsyncMock(side_effect=timed_out)
        monkeypatch.setattr(manager, "_await_late_start", _adopted_after_the_mark)

    with (
        _cfg_patch(session_sharing=True),
        patch("kiro_crew.subagent.Stats"),
        patch("kiro_crew.subagent.sel"),
    ):
        info = manager.spawn("t", parent_session_key="dashboard:slot1")
        await _wait_until_done(info)

    host, other = (successor, companion) if start == "replaced" else (companion, successor)
    assert info._shared_provider._runtime is host
    own.create_session.assert_awaited_once()
    stale.destroy.assert_awaited_once()
    host.create_session.assert_awaited_once()
    other.create_session.assert_not_awaited()
    assert not info.error, info.error


class TestSharedSessionCliDefaultModel:
    """A shared sub-agent on a KAS parent starts on kiro-cli's ``chat.defaultModel``
    for its own folder when Crew pins its agent no model."""

    def _manager(self, monkeypatch, *, backend: str, agent_model: str = ""):
        sessions = _mock_sessions(sharing_eligible=True)
        sessions._cfg.acp_effective_model = MagicMock(return_value=agent_model)
        manager = SubagentManager(
            sessions=sessions, ctx_builder=_mock_ctx_builder_auto(), is_yolo=lambda: True
        )
        runtime = sessions.get_subagent_runtime.return_value
        runtime.acp_backend = backend
        runtime.create_session.return_value.set_model = AsyncMock()
        read_dirs: list[object] = []

        def _cli_default(work_dir=None):
            read_dirs.append(work_dir)
            return "cli-default-model"

        monkeypatch.setattr("kiro_crew.acp.kas_cli_settings.kiro_cli_default_model", _cli_default)
        return manager, sessions, runtime, read_dirs

    @staticmethod
    def _info(name: str) -> SubagentInfo:
        return SubagentInfo(
            id=name, task="t", parent_session_key="dashboard:slot1", cwd="/work/child"
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("agent_model", ["", "auto"])
    async def test_an_unpinned_kas_sub_agent_inherits_its_folders_cli_default(
        self, monkeypatch, agent_model
    ):
        from kiro_crew.acp.types import ACP_BACKEND_KAS

        manager, sessions, runtime, read_dirs = self._manager(
            monkeypatch, backend=ACP_BACKEND_KAS, agent_model=agent_model
        )
        info = self._info("kas-cli-default")
        provider = await manager._create_shared_session(info, "subagent:kas-cli-default", "kc")
        handle = runtime.create_session.return_value
        assert handle.set_model.await_args_list == [((("cli-default-model",)), {"inherit": True})]
        assert read_dirs == ["/work/child"]
        sessions._cfg.acp_effective_model.assert_called_once_with(
            "kc", None, namespace=capabilities_for(ACP_BACKEND_KAS).model_id_namespace
        )
        assert info._shared_provider is provider
        await provider.shutdown()

    @pytest.mark.asyncio
    async def test_a_late_adopted_kas_sub_agent_inherits_it_too(self, monkeypatch):
        from kiro_crew.acp.types import ACP_BACKEND_KAS

        manager, _sessions, runtime, read_dirs = self._manager(monkeypatch, backend=ACP_BACKEND_KAS)
        late = MagicMock(session_id="late-session", memory_mode="persistent")
        late.set_model = AsyncMock()
        adopted: list[bool] = []

        async def _timeout_then_adopt(**kwargs):
            adopted.append(await kwargs["late_adopter"](late))
            raise RuntimeError("session/new timed out")

        runtime.create_session.side_effect = _timeout_then_adopt
        info = self._info("kas-late")
        with pytest.raises(RuntimeError):
            await manager._create_shared_session(info, "subagent:kas-late", "kc")
        assert adopted == [True]
        assert late.set_model.await_args_list == [((("cli-default-model",)), {"inherit": True})]
        assert read_dirs == ["/work/child"]
        await info._late_start_provider.shutdown()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("backend", [ACP_BACKEND_KIRO, ACP_BACKEND_CODEX])
    @pytest.mark.parametrize("agent_model", ["", "spec-model"])
    async def test_other_backends_send_nothing(self, monkeypatch, backend, agent_model):
        manager, sessions, runtime, read_dirs = self._manager(
            monkeypatch, backend=backend, agent_model=agent_model
        )
        provider = await manager._create_shared_session(
            self._info("other-parent"), "subagent:other-parent", "kc"
        )
        runtime.create_session.return_value.set_model.assert_not_awaited()
        sessions._cfg.acp_effective_model.assert_not_called()
        assert read_dirs == []
        await provider.shutdown()

    @pytest.mark.asyncio
    async def test_a_model_crew_pins_is_applied(self, monkeypatch):
        manager, sessions, runtime, read_dirs = self._manager(
            monkeypatch, backend=ACP_BACKEND_KAS, agent_model="spec-model"
        )

        def _resolve(*args, **kwargs):
            # Reading agent files must not block the event loop.
            with pytest.raises(RuntimeError, match="no running event loop"):
                asyncio.get_running_loop()
            return "spec-model"

        sessions._cfg.acp_effective_model.side_effect = _resolve
        apply_model = AsyncMock()
        monkeypatch.setattr("kiro_crew.agent_sdk.drivers.acp.apply_configured_model", apply_model)
        provider = await manager._create_shared_session(
            self._info("kas-spec-model"), "subagent:kas-spec-model", "kc"
        )
        apply_model.assert_awaited_once_with(
            runtime.create_session.return_value, "spec-model", backend=ACP_BACKEND_KAS
        )
        sessions._cfg.acp_effective_model.assert_called_once_with(
            "kc", None, namespace=capabilities_for(ACP_BACKEND_KAS).model_id_namespace
        )
        assert read_dirs == []
        await provider.shutdown()

    @pytest.mark.asyncio
    async def test_a_runs_own_pin_is_not_replaced_by_the_cli_default(self, monkeypatch):
        """The pin was applied in the bind; the inherited default must not follow it."""
        from kiro_crew.acp.types import ACP_BACKEND_KAS

        manager, sessions, runtime, read_dirs = self._manager(
            monkeypatch, backend=ACP_BACKEND_KAS, agent_model="spec-model"
        )
        info = self._info("kas-run-pin")
        info.requested_model = "run-pin"
        with patch("kiro_crew.subagent._apply_shared_start_model", AsyncMock()):
            provider = await manager._create_shared_session(info, "subagent:kas-run-pin", "kc")
        runtime.create_session.return_value.set_model.assert_not_awaited()
        sessions._cfg.acp_effective_model.assert_not_called()
        assert read_dirs == []
        await provider.shutdown()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("resolution_fails", [False, True])
    async def test_a_failed_crew_pin_still_starts_without_a_cli_default(
        self, monkeypatch, resolution_fails
    ):
        manager, sessions, runtime, read_dirs = self._manager(
            monkeypatch, backend=ACP_BACKEND_KAS, agent_model="spec-model"
        )
        if resolution_fails:
            sessions._cfg.acp_effective_model.side_effect = OSError("agent unreadable")
        apply_model = AsyncMock(side_effect=RuntimeError("model not served"))
        monkeypatch.setattr("kiro_crew.agent_sdk.drivers.acp.apply_configured_model", apply_model)
        info = self._info("kas-pin-refused")
        provider = await manager._create_shared_session(info, "subagent:kas-pin-refused", "kc")
        assert info._shared_provider is provider
        assert apply_model.await_count == (0 if resolution_fails else 1)
        runtime.create_session.return_value.set_model.assert_not_awaited()
        assert read_dirs == []
        await provider.shutdown()

    @pytest.mark.asyncio
    async def test_a_refused_cli_default_still_starts_the_sub_agent(self, monkeypatch):
        from kiro_crew.acp.types import ACP_BACKEND_KAS

        manager, _sessions, runtime, _read_dirs = self._manager(
            monkeypatch, backend=ACP_BACKEND_KAS
        )
        handle = runtime.create_session.return_value
        handle.set_model.side_effect = RuntimeError("model not served")
        info = self._info("kas-refused")
        provider = await manager._create_shared_session(info, "subagent:kas-refused", "kc")
        handle.set_model.assert_awaited_once_with("cli-default-model", inherit=True)
        assert info._shared_provider is provider
        await provider.shutdown()


class TestPlacementLogLine:
    """Each run logs once, at INFO, whether it shares and, when it does not, why."""

    @staticmethod
    def _placements(caplog) -> list[str]:
        said = [r.getMessage() for r in caplog.records if r.name == "kiro_crew.subagent"]
        return [m for m in said if " session shared" in m or " session dedicated" in m]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "sharing, expected",
        [
            pytest.param(True, "session shared: on the parent's runtime", id="shared"),
            pytest.param(
                False, "session dedicated: agent.session_sharing is off", id="setting-off"
            ),
        ],
    )
    async def test_a_run_names_its_placement(self, caplog, sharing, expected):
        manager = SubagentManager(
            sessions=_mock_sessions(sharing_eligible=True),
            ctx_builder=_mock_ctx_builder_auto(),
            is_yolo=lambda: True,
        )
        caplog.set_level("INFO", logger="kiro_crew.subagent")
        with (
            _cfg_patch(session_sharing=sharing),
            patch("kiro_crew.subagent.Stats"),
            patch("kiro_crew.subagent.sel"),
        ):
            info = manager.spawn("test task", parent_session_key="dashboard:slot1")
            await _wait_until_done(info)

        assert self._placements(caplog) == [f"Subagent {info.id} {expected}"]

    @pytest.mark.parametrize(
        "info_kwargs, eligible, reason",
        [
            pytest.param({}, True, "", id="shared"),
            pytest.param({"keep": True}, True, "a kept or continued run", id="keep"),
            pytest.param({"reasoning_effort": "high"}, True, "a reasoning-effort pin", id="effort"),
            pytest.param({}, False, "the parent session cannot share its runtime", id="parent"),
            pytest.param(
                {"allowed_tools": ["read"]}, True, "allowed_tools or bare spawn", id="cc-spawn"
            ),
        ],
    )
    def test_the_plan_says_why_it_does_not_share(self, info_kwargs, eligible, reason):
        manager = SubagentManager(
            sessions=_mock_sessions(sharing_eligible=eligible),
            ctx_builder=_mock_ctx_builder_auto(),
            is_yolo=lambda: True,
        )
        info = SubagentInfo(
            id="why",
            task="t",
            parent_session_key="dashboard:slot1",
            agent="kirocrew",
            **info_kwargs,
        )
        with _pin_cfg_patch() as load:
            plan = manager._sharing_plan(info, cfg=load.return_value)

        assert (plan.shared, plan.reason) == (not reason, reason)
