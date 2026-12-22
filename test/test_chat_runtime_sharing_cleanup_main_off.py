"""Main's own tests for ``test_chat_runtime_sharing_cleanup.py``, kept as main has them, run with the runtime fabric off.

The branch rewrote or replaced these in that file for the fabric. Each still holds
with the switch off. The module scaffolding is main's, trimmed to what they use.
"""

from __future__ import annotations

import asyncio
import logging

import pytest
from chat_runtime_sharing_helpers import _PlacementProvider, confirming, make_placement
from test_chat_runtime_sharing import (
    FakeRuntime,
    spawner,
)

import kiro_crew.runtime_ownership as ro
from kiro_crew.acp_backends import (
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
)
from kiro_crew.runtime_ownership import RuntimeOwnership


@pytest.fixture(autouse=True)
def _switch_off(_floor_monkeypatch):
    """Main's tests: the runtime fabric stays off here, even in a run that turns it on."""
    _floor_monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")


# ── What a joining session must not do ──


# ── The reset path must not reap a co-tenant's process ──


# ── A failed start on a shared process must not try to kill a co-tenant's process ──


class TestAnOversizedSharedProcessDrains:
    """The RSS ceiling reclaims a shared process by closing it to joins.

    Recycling one co-tenant releases one lease and frees nothing, and the
    recycled chat would rejoin the same process with the same key. Closed, every
    later start founds a new process and this one dies with its last holder.
    """

    def test_the_ceiling_closes_only_a_shared_runtime_over_it(self, monkeypatch):
        from types import SimpleNamespace

        import kiro_crew.session_cleanup_spare as spare

        cleanup = SimpleNamespace(state=SimpleNamespace(rss_max_mb=100))
        closed: list[int] = []
        leases = {1: 1, 2: 3}
        monkeypatch.setattr(ro.RUNTIME_OWNERSHIP, "leases_on_pid", lambda pid: leases[pid])
        monkeypatch.setattr(ro.RUNTIME_OWNERSHIP, "close_to_joins", closed.append)

        assert spare.rss_limit_for(cleanup, 2, 250) == 300  # shared, under: open
        assert spare.rss_limit_for(cleanup, 1, 150) == 100  # unshared, over: no drain
        assert spare.rss_limit_for(cleanup, 2, 350) == 300  # shared, over: closed
        assert closed == [2]

    def test_the_busy_pass_scales_the_ceiling_like_the_idle_pass(self, monkeypatch):
        # At 1.5x the one-session ceiling, a runtime shared by two chats is within
        # its budget; an unshared one is over it and has its leftovers looked at.
        import logging as _logging
        from types import SimpleNamespace

        import kiro_crew.session_cleanup_leftovers as leftovers_mod

        monkeypatch.setattr(ro.RUNTIME_OWNERSHIP, "leases_on_pid", {1: 1, 2: 2}.get)
        monkeypatch.setattr(ro.RUNTIME_OWNERSHIP, "close_to_joins", lambda pid: None)
        monkeypatch.setattr(leftovers_mod, "end_mid_turn_enabled", lambda cfg: False)
        monkeypatch.setattr(leftovers_mod, "can_end_leftovers", lambda: False)
        looked_at: list[int] = []

        async def snapshot(cleanup, pid, loop):
            looked_at.append(pid)

        monkeypatch.setattr(leftovers_mod, "snapshot", snapshot)
        cleanup = SimpleNamespace(
            state=SimpleNamespace(rss_max_mb=100, leftover_noticed={}),
            _owner=SimpleNamespace(_cfg=None),
            _deps=SimpleNamespace(logger=_logging.getLogger("test")),
        )
        busy = [("dashboard:chat-1-1", 1, None), ("dashboard:chat-2-1", 2, None)]

        async def scenario():
            loop = asyncio.get_running_loop()
            await leftovers_mod.report_busy_sessions(
                cleanup, busy, lambda pid: 0, {1: 150, 2: 150}, loop
            )

        asyncio.run(scenario())
        assert looked_at == [1]


# ── The placement on the start path (providers.chat_share) ──


class _PlacedRuntime(FakeRuntime):
    """A runtime the placement may evict a session from and kill."""

    def __init__(self, pid: int = 4242, backend: str = ACP_BACKEND_KIRO) -> None:
        super().__init__(pid)
        self.acp_backend = backend
        self.kills: list[str] = []
        self.terminated: list[str] = []
        self.evicted: list[str] = []

    async def kill(self, *, expected: bool = False, reason: str = "") -> None:
        self.kills.append(reason)
        self._alive = False

    async def terminate_session(self, session_id: str) -> None:
        self.terminated.append(session_id)

    async def evict_session(self, session_id: str) -> bool:
        self.evicted.append(session_id)
        return True


@pytest.fixture
def fresh_table(monkeypatch):
    import kiro_crew.providers.chat_share as share_mod

    table = RuntimeOwnership()
    monkeypatch.setattr(share_mod, "RUNTIME_OWNERSHIP", table)
    # The post-acquisition admission re-read (a KAS key carries no spec): no
    # native subagents, as the fake agents here grant none.
    monkeypatch.setattr(share_mod, "agent_spawns_native_subagents", lambda w, a, b="": False)
    monkeypatch.setattr(share_mod, "agent_pins_tool_surface", lambda w, a, t, **_kw: False)
    return table


class TestChatSharePlacement:
    """``ChatSharePlacement`` driven against a real lease table and fake runtimes."""

    def test_a_founded_start_logs_which_key_fields_kept_it_off(self, fresh_table, caplog):
        # Names and emptiness only: the work directory is the one field that differs.
        own, fresh = _PlacedRuntime(pid=1), _PlacedRuntime(pid=2)
        spawn = spawner(own, fresh)
        ok = confirming(("gen-1", "acct-A", "auto", False, True))
        tree = "/home/u/oss/other-worktree"

        async def scenario():
            b = make_placement(session_key="dashboard:chat-b-1", work_dir=tree)
            b._read_confirmation = ok
            c = make_placement(session_key="dashboard:chat-c-1")
            c._read_confirmation = ok
            await b.place(spawn)
            await c.place(spawn)

        with caplog.at_level(logging.INFO, logger="kiro_crew.providers.chat_share"):
            asyncio.run(scenario())
        lines = [r.getMessage() for r in caplog.records if "founded:" in r.getMessage()]
        assert lines[0].startswith("chat-runtime-sharing founded: no live process in this tree")
        assert "differs from candidate 0 in work_dir(ours=set,theirs=set)" in lines[1]
        assert tree not in "\n".join(lines)


class TestResolveChatShare:
    """The preview gate on the start path: off is one config read and ``None``."""

    def _cfg(self, previews, harnesses=None):
        from types import SimpleNamespace

        agent = SimpleNamespace(chat_runtime_sharing_max_sessions=4)
        if harnesses is not None:
            agent.chat_runtime_sharing_harnesses = harnesses
        return SimpleNamespace(dashboard=SimpleNamespace(feature_previews=previews), agent=agent)

    def _resolve(self, monkeypatch, previews, provider, **kw):
        import kiro_crew.providers.chat_share as share_mod
        from kiro_crew.config import live

        cfg = self._cfg(previews, kw.get("harnesses"))
        monkeypatch.setattr(live, "snapshot", lambda: cfg)
        reads: list[str] = []

        def spec_generation(work_dir, agent):
            reads.append("spec")
            return "gen-1"

        self.kas_probes = 0

        def kas_ready(pin=""):
            self.kas_probes += 1
            return kw.get("kas_ready", False)

        monkeypatch.setattr(share_mod, "agent_spec_generation", spec_generation)
        monkeypatch.setattr(share_mod, "kas_chat_sharing_ready", kas_ready)
        monkeypatch.setattr(
            share_mod, "agent_spawns_native_subagents", lambda w, a, b="": kw.get("native", False)
        )
        monkeypatch.setattr(
            share_mod, "agent_pins_tool_surface", lambda w, a, t, **_kw: kw.get("pinned", False)
        )
        import kiro_crew.sandbox as sandbox_mod

        monkeypatch.setattr(sandbox_mod, "effective_sandbox_mode", lambda mode: mode)
        monkeypatch.setattr(sandbox_mod, "_forward_ssh_auth_sock", lambda mode, hidden: False)
        args = dict(
            work_dir="/w",
            agent="kirocrew",
            sandbox_mode="auto",
            extra_env=kw.get("extra_env", {}),
            mcp_gateway_overlay=None,
            mcp_gateway_socket=None,
            configured_model="",
            launch_agent="",
            remote_workspace=kw.get("remote", False),
        )
        return asyncio.run(share_mod.resolve_chat_share(provider, **args)), reads

    def test_a_kas_refusal_is_counted_under_its_harness(self, monkeypatch):
        import kiro_crew.providers.chat_share as share_mod

        counted: list[tuple] = []
        monkeypatch.setattr(
            share_mod, "record_refused", lambda reason, **kw: counted.append((reason, kw))
        )
        self._resolve(
            monkeypatch,
            {"chat_runtime_sharing": True},
            _PlacementProvider(backend=ACP_BACKEND_KAS),
            harnesses={"kas": False},
        )
        assert counted == [("harness_switched_off", {"backend": ACP_BACKEND_KAS})]

    @pytest.mark.parametrize("agent_turns", [True, False])
    def test_a_claude_chat_shares_whatever_agent_started_turns_says(self, monkeypatch, agent_turns):
        """The shared session handle reads a turn claude starts on its own
        (``session_handle_agent_turns``), so the setting places no claude chat."""
        import kiro_crew.providers.chat_share as share_mod

        real_cfg = self._cfg

        def cfg(previews, harnesses=None):
            c = real_cfg(previews, harnesses)
            c.agent.agent_started_turns = agent_turns
            return c

        monkeypatch.setattr(self, "_cfg", cfg)
        monkeypatch.setattr(share_mod, "_self_signed_era", lambda backend, env=None: "claude:x")
        placement, _ = self._resolve(
            monkeypatch,
            {"chat_runtime_sharing": True},
            _PlacementProvider(backend=ACP_BACKEND_CLAUDE),
            harnesses={"claude": True},
        )
        assert placement is not None

    @pytest.mark.parametrize(
        "mode, env, shares",
        [("auto", "", False), (None, "auto", False), (None, "", True), ("plan", "", True)],
    )
    def test_a_claude_chat_in_auto_permission_mode_keeps_its_own_process(
        self, monkeypatch, caplog, mode, env, shares
    ):
        """Only the per-chat client audits the calls Claude's classifier approves
        unasked, so an ``auto`` chat (its own ask, or the operator's lever) never takes
        the shared process; asking whether says nothing about another mode."""
        import kiro_crew.providers.chat_share as share_mod
        from kiro_crew.agent_sdk.backends_models import CC_PERMISSION_MODE_ENV

        real_cfg = self._cfg

        def cfg(previews, harnesses=None):
            c = real_cfg(previews, harnesses)
            c.agent.agent_started_turns = False
            return c

        monkeypatch.setattr(self, "_cfg", cfg)
        monkeypatch.delenv(CC_PERMISSION_MODE_ENV, raising=False)
        if env:
            monkeypatch.setenv(CC_PERMISSION_MODE_ENV, env)
        monkeypatch.setattr(share_mod, "_self_signed_era", lambda backend, env=None: "claude:x")
        provider = _PlacementProvider(backend=ACP_BACKEND_CLAUDE)
        provider._client._permission_mode = mode
        with caplog.at_level("WARNING"):
            placement, _ = self._resolve(
                monkeypatch, {"chat_runtime_sharing": True}, provider, harnesses={"claude": True}
            )
        assert (placement is not None) is shares
        assert "is not recognised" not in caplog.text
