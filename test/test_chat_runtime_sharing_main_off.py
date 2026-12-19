"""Main's own tests for ``test_chat_runtime_sharing.py``, kept as main has them, run with the runtime fabric off.

The branch rewrote or replaced these in that file for the fabric. Each still holds
with the switch off. The module scaffolding is main's, trimmed to what they use.
"""

from __future__ import annotations

import pytest

from kiro_crew.acp.chat_runtime_sharing import (
    ChatRuntimeKey,
    chat_runtime_cap,
    chat_sharing_ineligible_reason,
    eligible_for_chat_sharing,
)
from kiro_crew.acp_backends import (
    ACP_BACKEND_CODEX,
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
    ACP_BACKENDS_CHAT_RUNTIME_SHARING,
)


@pytest.fixture(autouse=True)
def _switch_off(_floor_monkeypatch):
    """Main's tests: the runtime fabric stays off here, even in a run that turns it on."""
    _floor_monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")


#: The arguments that make a start shareable on the backend axis: KAS with its own
#: switch on, on an engine ``kas_chat_sharing_ready`` accepts.
_SHAREABLE = {"backend": ACP_BACKEND_KAS, "kas_engine_ready": True, "harness_enabled": True}


class FakeRuntime:
    """Stands in for ``AcpRuntime``: the table only probes ``is_alive``/``pid``."""

    def __init__(self, pid: int = 4242) -> None:
        self.pid = pid
        self._alive = True

    def is_alive(self) -> bool:
        return self._alive

    def die(self) -> None:
        self._alive = False


def spawner(*runtimes: FakeRuntime):
    """An ``acquire`` spawn callback handing back *runtimes* in order."""
    pending = list(runtimes)
    calls: list[FakeRuntime] = []

    async def spawn() -> FakeRuntime:
        rt = pending.pop(0)
        calls.append(rt)
        return rt

    spawn.calls = calls  # type: ignore[attr-defined]
    return spawn


def a_key(**overrides) -> ChatRuntimeKey:
    base = dict(
        work_dir="/home/u/.kirocrew/workspace",
        agent="kirocrew",
        sandbox_mode="auto",
        extra_env={"A": "1", "B": "2"},
        acp_backend="kiro",
        tool_search=None,
        memory_mode="persistent",
        mcp_gateway_overlay=None,
        mcp_gateway_socket=None,
    )
    base.update(overrides)
    return ChatRuntimeKey.build(**base)


# ── Who may share ──


class TestChatSharingEligibility:
    """Only a dashboard chat slot in persistent memory mode may share."""

    def test_a_codex_chat_shares_with_no_engine_gate(self):
        """codex is a member on its own measurement, not through subagent sharing.

        Its chat teardown is ``session/close``, which keeps the rollout ``session/load``
        replays, and its turns run in parallel: both are measured on the real adapter
        in ``test_codex_chat_runtime_sharing_real.py``. The KAS engine gate is KAS's
        own and is not asked of a codex start.
        """
        assert ACP_BACKEND_CODEX in ACP_BACKENDS_CHAT_RUNTIME_SHARING
        args = dict(
            session_key="dashboard:chat-12-1790000000",
            memory_mode="persistent",
            sharing_enabled=True,
            backend=ACP_BACKEND_CODEX,
            member_context=False,
            harness_enabled=True,
        )
        assert chat_sharing_ineligible_reason(**args) == ""
        assert eligible_for_chat_sharing(**args)
        # Its own switch off (the default) refuses it.
        assert chat_sharing_ineligible_reason(**{**args, "harness_enabled": False}) == (
            "harness_switched_off"
        )
        # Every other rule still applies to it.
        assert chat_sharing_ineligible_reason(**{**args, "memory_mode": "incognito"}) == (
            "memory_mode_not_shareable"
        )
        assert chat_sharing_ineligible_reason(**{**args, "session_key": "cron:nightly"}) == (
            "origin_not_dashboard"
        )


class TestTheCapIsGovernedByTheSwitch:
    """G1: sharing off is cap 1, whatever the stored number says."""

    @pytest.mark.parametrize("nonsense", [0, -1, -100])
    def test_a_cap_below_one_reads_as_one_rather_than_zero(self, nonsense):
        """A zero cap would make every acquisition spawn AND refuse to serve.

        The loader clamps this already; the floor here is the second line of the
        same defence, and it lands on the behaviour that shipped before sharing.
        """
        assert chat_runtime_cap(sharing_enabled=True, configured=nonsense) == 1

    def test_the_default_config_ships_sharing_off(self):
        from kiro_crew.acp.chat_runtime_sharing import chat_runtime_sharing_enabled
        from kiro_crew.config.loader import KiroCrewConfig

        cfg = KiroCrewConfig()
        assert chat_runtime_sharing_enabled(cfg) is False
        assert cfg.agent.chat_runtime_sharing_max_sessions == 10
        assert (
            chat_runtime_cap(
                sharing_enabled=chat_runtime_sharing_enabled(cfg),
                configured=cfg.agent.chat_runtime_sharing_max_sessions,
            )
            == 1
        )

    @pytest.mark.parametrize(
        "previews,on",
        [
            ({}, False),
            ({"chat_runtime_sharing": False}, False),
            ({"chat_runtime_sharing": "true"}, False),
            ({"chat_runtime_sharing": 1}, False),
            ({"chat_runtime_sharing": True}, True),
        ],
    )
    def test_only_a_true_preview_turns_sharing_on(self, previews, on):
        from types import SimpleNamespace

        from kiro_crew.acp.chat_runtime_sharing import chat_runtime_sharing_enabled

        cfg = SimpleNamespace(dashboard=SimpleNamespace(feature_previews=previews))
        assert chat_runtime_sharing_enabled(cfg) is on

    def test_an_lts_build_reads_a_stored_true_as_off(self, monkeypatch):
        # An LTS build locks every preview off; a true carried over from another
        # build must not share a process there. Reading the raw mapping fails this.
        from types import SimpleNamespace

        import kiro_crew.edition_locks as edition_locks
        from kiro_crew.acp.chat_runtime_sharing import chat_runtime_sharing_enabled

        cfg = SimpleNamespace(
            dashboard=SimpleNamespace(feature_previews={"chat_runtime_sharing": True})
        )
        monkeypatch.setattr("kiro_crew.edition.EDITION", "lts")
        edition_locks.reset_logged()
        assert chat_runtime_sharing_enabled(cfg) is False
        monkeypatch.setattr("kiro_crew.edition.EDITION", "oss")
        assert chat_runtime_sharing_enabled(cfg) is True


# ── Which process ──


# ── Two sessions on one process ──


# ── What codex adds to the child's env at spawn ──


# ── The teardown of a session that shares its process ──


class KillableRuntime(FakeRuntime):
    """A runtime that records whether anything killed it."""

    def __init__(self, pid: int = 4242) -> None:
        super().__init__(pid)
        self.kills: list[str] = []
        self.acp_backend = ACP_BACKEND_KIRO
        # Written by the provider's memory_mode setter for a non-persistent mode.
        self.recording_allowed = True

    async def kill(self, *, expected: bool = False, reason: str = "") -> None:
        self.kills.append(reason)
        self._alive = False


class FakeHandle:
    """The handle methods the shared shutdown arm reaches."""

    def __init__(self) -> None:
        self.destroyed = 0
        self.cancelled = 0
        self.is_turn_active = False
        self.keep_transcript = False
        # The provider's ``memory_mode`` is a view onto the handle's.
        self.memory_mode = "persistent"

    async def destroy(self) -> None:
        self.destroyed += 1

    async def cancel(self) -> None:
        self.cancelled += 1


def shared_provider(runtime, session_key: str, lease: str):
    """A provider that releases exactly the lease it was handed."""
    from kiro_crew.acp.session_provider import AcpSessionProvider

    handle = FakeHandle()
    provider = AcpSessionProvider(
        handle,  # type: ignore[arg-type]
        runtime,
        owns_runtime=True,
        runtime_lease=lease,
        shared_runtime=True,
        session_key=session_key,
    )
    provider.memory_mode = "persistent"
    return provider, handle
