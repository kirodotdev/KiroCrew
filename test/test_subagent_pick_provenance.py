"""The pick a sub-agent run records is the id its ORIGINAL request was sent for.

The retry that adopts a substitute after a refused ``session/new`` replaces the
client's live ``_model``; the recorded pick must not follow it. A shared-runtime
run records its pick too, and every frame that already carries ``backend`` (the
spawn frame, the done frame, the reconnect snapshot) carries ``picked_model``
with it.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from redaction_structured_cases import aws_key_id
from subagent_stop_reason_helpers import (
    _await_run,
    _complete,
    _done_event,
    _manager,
    _mock_sessions,
    _spy_events,
    _text,
    _wait_writers_landed,
)
from test_acp_backend_failover_runtime import _CHAIN, _refusal, _run_refused_first
from test_subagent_provenance_write import _mock_ctx_builder
from test_subagent_provenance_write import _mock_sessions as _prov_sessions

from kiro_crew import acp_failover_chain
from kiro_crew.acp.client import ACP_BACKEND_CLAUDE, AcpClient
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KIRO
from kiro_crew.config.loader import AgentConfig, KiroCrewConfig
from kiro_crew.dashboard.ws import build_subagent_snapshot
from kiro_crew.execution_context import execution_for_store
from kiro_crew.subagent import SubagentInfo, SubagentManager
from kiro_crew.subagent_manager import turn_session
from kiro_crew.subagent_persistence import create_agent_folder, read_state, update_state
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.synthetic_credentials import aws_secret

pytestmark = pytest.mark.usefixtures("healthy_host_memory")

_PIN = "opus"
_SUBSTITUTE = "claude-sonnet-4-6[1m]"
# A pick the caller pinned raw (the refused-session/new path records it verbatim).
_LEAKY_PIN = f"{aws_key_id()} {aws_secret()}"


@pytest.fixture
def registry(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    """The run registry below *tmp_path*, on the module that reads it."""
    root = tmp_path / "subagents"
    root.mkdir()
    monkeypatch.setattr("kiro_crew.subagent_persistence_layout._SUBAGENTS_DIR", root)
    return root


@pytest.fixture(autouse=True)
def _close_subagent_managers(close_subagent_managers):
    """Every manager built here is closed at teardown; the body is in ``conftest``."""


def _claude_client(model: str) -> AcpClient:
    client = AcpClient(acp_backend=ACP_BACKEND_CLAUDE)
    client._session_id = "sess-1"
    client._model = model
    client._available_models = [{"modelId": "claude-opus-4-8[1m]"}, {"modelId": _SUBSTITUTE}]
    return client


async def _persist_spawn(
    client: Any, agent_id: str, manager: Any, *, picked: str = "", pin: str = _PIN
) -> SubagentInfo:
    """Run the real ``persist_spawn_records`` for a run whose folder exists on disk."""
    info = SubagentInfo(execution_context=execution_for_store(""), id=agent_id, task="pick task")
    info.model = pin
    info.requested_model = pin
    info.picked_model = picked
    create_agent_folder(agent_id, task="pick task", parent_session="dashboard:default")
    manager._agents[info.id] = info
    with patch("kiro_crew.subagent.sel"):
        await turn_session.persist_spawn_records(
            manager._run_events, info, f"subagent:{info.id}", "", client
        )
    return info


def _prov_manager() -> SubagentManager:
    return SubagentManager(
        sessions=_prov_sessions(served_model=""),
        ctx_builder=_mock_ctx_builder(),
        is_yolo=lambda: True,
    )


class TestTheRetryDoesNotBecomeThePick:
    """A dedicated claude transport that re-issued session/new naming the substitute
    still records the id the original request was sent for."""

    @pytest.mark.asyncio
    async def test_a_refused_session_new_keeps_the_original_pick(self, registry: Any) -> None:
        client = _claude_client(_PIN)

        # The seams the reissue reaches outside the model walk: the seed write
        # fails (caught), the wire answers the retry with a live session.
        def _no_seed() -> None:
            raise OSError("no seed in the test")

        client._write_claude_local_settings = _no_seed
        client._resolve_session_mcp_servers = lambda: []
        client._harness_session_mcp_servers = lambda: []
        client._adapter_session_mcp_servers = lambda: []
        client._pooled_mcp_servers = lambda: []
        client._prepare_claude_held_asks = AsyncMock()
        client._harness_session_meta = lambda servers: {}
        client._begin_session_report = lambda servers: None
        client._guard_unresolved_mcp_refs = lambda servers: None
        client._send_request = AsyncMock(return_value="req-1")
        client._wait_for_response = AsyncMock(return_value={"sessionId": "retry-sid"})

        await client._reissue_naming_model({"mcpServers": []}, _SUBSTITUTE)
        assert client._model == _SUBSTITUTE  # the retry replaced the live model

        provider = MagicMock()
        provider.served_model = _SUBSTITUTE
        provider.client = client
        info = await _persist_spawn(provider, "retry01", _prov_manager())

        # The pick for the original request was never picked past the bare
        # alias before the refusal, so it stays the alias (or empty) -- never
        # the substitute, which row 2 of the downgrade table turns into a note.
        assert info.picked_model in ("", _PIN)
        assert read_state(info.id)["picked_model"] in ("", _PIN)
        assert info.served_model_downgrade == f"model {_SUBSTITUTE} (asked for {_PIN})"


class TestARetryNamingThePinsOwnVersionedIdRecordsIt:
    """A retry that names the original pin's own versioned id (the pin is served)
    records that id as the pick, and a later substitute retry keeps it -- so a
    second refusal's move onto the offered version gets its downgrade note."""

    @pytest.mark.asyncio
    async def test_the_versioned_pin_id_is_recorded_and_kept(self, registry: Any) -> None:
        versioned_pin = "global.anthropic.claude-opus-5-5[1m]"
        offered = "global.anthropic.claude-opus-4-8[1m]"
        client = _claude_client(_PIN)

        # The seams the reissue reaches outside the model walk: the seed write
        # fails (caught), the wire answers every retry with a live session.
        def _no_seed() -> None:
            raise OSError("no seed in the test")

        client._write_claude_local_settings = _no_seed
        client._resolve_session_mcp_servers = lambda: []
        client._harness_session_mcp_servers = lambda: []
        client._adapter_session_mcp_servers = lambda: []
        client._pooled_mcp_servers = lambda: []
        client._prepare_claude_held_asks = AsyncMock()
        client._harness_session_meta = lambda servers: {}
        client._begin_session_report = lambda servers: None
        client._guard_unresolved_mcp_refs = lambda servers: None
        client._send_request = AsyncMock(return_value="req-1")
        client._wait_for_response = AsyncMock(return_value={"sessionId": "retry-sid"})

        # The first retry names the pin's own versioned id, what
        # _substitution_retry_model returns when the backend serves the pin.
        await client._reissue_naming_model({"mcpServers": []}, versioned_pin)
        # The versioned pin was refused too: the fallback names the offered model.
        await client._reissue_naming_model({"mcpServers": []}, offered)
        assert client._model == offered  # the retry replaced the live model
        assert client.picked_model == versioned_pin

        provider = MagicMock()
        provider.served_model = offered
        provider.client = client
        info = await _persist_spawn(provider, "pinretry01", _prov_manager())
        assert info.picked_model == versioned_pin
        assert read_state(info.id)["picked_model"] == versioned_pin
        assert info.served_model_downgrade == f"model {offered} (asked for {_PIN})"

    @pytest.mark.asyncio
    async def test_a_window_suffixed_pin_records_the_versioned_pick_and_notes_the_move(
        self, registry: Any
    ) -> None:
        """A window-suffixed pin is still a family, so the versioned id the first retry names is the pick and the second refusal's move onto 4.8 gets its note."""
        versioned_pin = "global.anthropic.claude-opus-5-5[1m]"
        offered = "global.anthropic.claude-opus-4-8[1m]"
        client = _claude_client("opus[1m]")

        # The seams the reissue reaches outside the model walk: the seed write
        # fails (caught), the wire answers every retry with a live session.
        def _no_seed() -> None:
            raise OSError("no seed in the test")

        client._write_claude_local_settings = _no_seed
        client._resolve_session_mcp_servers = lambda: []
        client._harness_session_mcp_servers = lambda: []
        client._adapter_session_mcp_servers = lambda: []
        client._pooled_mcp_servers = lambda: []
        client._prepare_claude_held_asks = AsyncMock()
        client._harness_session_meta = lambda servers: {}
        client._begin_session_report = lambda servers: None
        client._guard_unresolved_mcp_refs = lambda servers: None
        client._send_request = AsyncMock(return_value="req-1")
        client._wait_for_response = AsyncMock(return_value={"sessionId": "retry-sid"})

        # The first retry names the pin's own family, as a window-suffixed pin is
        # still a family; the second refusal moves the session onto 4.8.
        await client._reissue_naming_model({"mcpServers": []}, versioned_pin)
        await client._reissue_naming_model({"mcpServers": []}, offered)
        assert client._model == offered  # the retry replaced the live model
        assert client.picked_model == versioned_pin

        provider = MagicMock()
        provider.served_model = offered
        provider.client = client
        info = await _persist_spawn(provider, "pinwin01", _prov_manager(), pin="opus[1m]")
        assert info.picked_model == versioned_pin
        assert read_state(info.id)["picked_model"] == versioned_pin
        assert info.served_model_downgrade == f"model {offered} (asked for opus[1m])"

    @pytest.mark.asyncio
    async def test_a_pin_id_equal_to_the_offered_substitute_is_the_pick(
        self, registry: Any
    ) -> None:
        client = _claude_client(_PIN)

        # The seams the reissue reaches outside the model walk: the seed write
        # fails (caught), the wire answers every retry with a live session.
        def _no_seed() -> None:
            raise OSError("no seed in the test")

        client._write_claude_local_settings = _no_seed
        client._resolve_session_mcp_servers = lambda: []
        client._harness_session_mcp_servers = lambda: []
        client._adapter_session_mcp_servers = lambda: []
        client._pooled_mcp_servers = lambda: []
        client._prepare_claude_held_asks = AsyncMock()
        client._harness_session_meta = lambda servers: {}
        client._begin_session_report = lambda servers: None
        client._guard_unresolved_mcp_refs = lambda servers: None
        client._send_request = AsyncMock(return_value="req-1")
        client._wait_for_response = AsyncMock(return_value={"sessionId": "retry-sid"})
        # What the transport recorded from the advisory: the offered substitute
        # IS the pin's own versioned id -- the backend serves the bare pin.
        client._last_substitution_model = "claude-opus-5-5"

        # The retry names the pin's own id; the refused pin falls back onto 4.8.
        with patch(
            "kiro_crew.model_registry.advertised_models",
            lambda provider: ["claude-opus-5-5"] if provider == "claude_code" else [],
        ):
            await client._reissue_naming_model({"mcpServers": []}, "claude-opus-5-5")
            assert client.picked_model == "claude-opus-5-5"
            await client._reissue_naming_model({"mcpServers": []}, "claude-opus-4-8")
        assert client.picked_model == "claude-opus-5-5"  # the pick survives the move

        provider = MagicMock()
        provider.served_model = "claude-opus-4-8"
        provider.client = client
        info = await _persist_spawn(provider, "pinsub01", _prov_manager())
        assert info.picked_model == "claude-opus-5-5"
        assert read_state(info.id)["picked_model"] == "claude-opus-5-5"
        assert info.served_model_downgrade == "model claude-opus-4-8 (asked for opus)"


class TestASubstituteOfThePinsOwnFamilyIsNotThePick:
    """The retry naming the advisory's substitute itself (the pin is not served)
    must not make that substitute the pick -- even one of the pin's own family."""

    @pytest.mark.asyncio
    async def test_a_same_family_substitute_retry_keeps_the_pick_bare(self) -> None:
        client = _claude_client(_PIN)

        # The seams the reissue reaches outside the model walk: the seed write
        # fails (caught), the wire answers the retry with a live session.
        def _no_seed() -> None:
            raise OSError("no seed in the test")

        client._write_claude_local_settings = _no_seed
        client._resolve_session_mcp_servers = lambda: []
        client._harness_session_mcp_servers = lambda: []
        client._adapter_session_mcp_servers = lambda: []
        client._pooled_mcp_servers = lambda: []
        client._prepare_claude_held_asks = AsyncMock()
        client._harness_session_meta = lambda servers: {}
        client._begin_session_report = lambda servers: None
        client._guard_unresolved_mcp_refs = lambda servers: None
        client._send_request = AsyncMock(return_value="req-1")
        client._wait_for_response = AsyncMock(return_value={"sessionId": "retry-sid"})
        # What the transport recorded from the advisory: the retry names the
        # substitute itself, because the backend does not serve the bare pin.
        client._last_substitution_model = "claude-opus-4-8[1m]"

        await client._reissue_naming_model({"mcpServers": []}, "claude-opus-4-8[1m]")
        assert client._model == "claude-opus-4-8[1m]"  # the retry replaced the live model
        assert client.picked_model == _PIN  # the pick stays the bare pin


class TestTheSharedRuntimeRecordsItsPick:
    @pytest.mark.asyncio
    async def test_a_shared_runtime_run_saves_the_pick_it_applied(self, registry: Any) -> None:
        applied: list[str] = []
        handle = MagicMock()
        handle.session_id = "sess-shared"
        handle.memory_mode = "persistent"
        handle.available_models = [{"modelId": "served-a"}, {"modelId": "served-b"}]
        handle.refresh_available_models = AsyncMock(
            return_value=[{"modelId": "served-a"}, {"modelId": "served-b"}]
        )
        handle.model_pin_refused = ""

        async def _set_model(model_id: str, inherit: bool = False) -> None:
            # The real handle records what it applied (session_handle_model_selection).
            applied.append(model_id)
            handle._model = model_id

        handle.set_model = AsyncMock(side_effect=_set_model)

        manager = SubagentManager(sessions=MagicMock(), ctx_builder=None)
        info = SubagentInfo(id="child", task="t", agent="kirocrew", parent_session_key="parent")
        info.model = "served-b"
        info.requested_model = "served-b"
        runtime = MagicMock(pid=UNALLOCATABLE_PID)
        runtime.acp_backend = ACP_BACKEND_KIRO
        cfg = KiroCrewConfig(agent=AgentConfig())
        with patch("kiro_crew.config.loader.KiroCrewConfig.load", classmethod(lambda c: cfg)):
            provider = await manager._bind_shared_handle(info, "subagent:child", runtime, handle)
        assert applied == ["served-b"]  # the pin was applied to the shared handle

        with patch("kiro_crew.subagent.sel"):
            await turn_session.persist_spawn_records(
                manager._run_events, info, "subagent:child", "", provider
            )
        assert info.picked_model == "served-b"


class TestTheClaimSwitchIsThePick:
    """The model switch a warm-pool claim makes is the claiming run's own pick."""

    @pytest.mark.asyncio
    async def test_a_claim_switch_records_the_id_it_sent(self, registry: Any) -> None:
        client = _claude_client(_SUBSTITUTE)  # the pool default the runtime served before
        client._push_model_config_option = AsyncMock(return_value="claude-opus-4-8[1m]")

        def _no_seed() -> None:
            raise OSError("no seed in the test")

        client._write_settings_seed = _no_seed
        await client.set_model("claude-opus-4-8[1m]")

        provider = MagicMock()
        provider.served_model = "claude-opus-4-8[1m]"
        provider.client = client
        info = await _persist_spawn(provider, "claim01", _prov_manager())
        assert info.picked_model == "claude-opus-4-8[1m]"


class TestARespawnPersistsItsOwnPick:
    """The pick is assigned like ``resolved_model`` on every persist: a respawn whose
    own session picked another id records that one, not the first attempt's."""

    @pytest.mark.asyncio
    async def test_a_respawn_records_the_pick_its_own_session_ran(self, registry: Any) -> None:
        provider = MagicMock()
        provider.picked_model = "claude-sonnet-5-5[1m]"
        provider.served_model = "claude-sonnet-5-5[1m]"
        provider.client = _claude_client("claude-sonnet-5-5[1m]")
        info = await _persist_spawn(
            provider, "respawn01", _prov_manager(), picked="claude-opus-4-8[1m]"
        )
        assert info.picked_model == "claude-sonnet-5-5[1m]"
        assert read_state(info.id)["picked_model"] == "claude-sonnet-5-5[1m]"

    @pytest.mark.asyncio
    async def test_a_respawn_whose_pin_was_refused_drops_the_earlier_pick(
        self, registry: Any
    ) -> None:
        provider = MagicMock()
        provider.picked_model = ""
        provider.model_pin_refused = _PIN
        provider.served_model = "claude-sonnet-5-5[1m]"
        provider.client = _claude_client("claude-sonnet-5-5[1m]")
        info = await _persist_spawn(
            provider, "respawn02", _prov_manager(), picked="claude-opus-4-8[1m]"
        )
        assert info.picked_model == ""
        assert read_state(info.id)["picked_model"] == ""


class TestTheFramesCarryThePick:
    """Every frame that already carries ``backend`` carries ``picked_model`` too."""

    @pytest.mark.asyncio
    async def test_the_spawn_frame_carries_it(self, registry: Any) -> None:
        manager = _prov_manager()
        events: list[tuple[str, dict]] = []
        _orig = manager._fire_event

        async def _spy(etype: str, info: Any, extra: dict | None = None) -> None:
            events.append((etype, dict(extra or {})))
            await _orig(etype, info, extra)

        manager._fire_event = _spy
        info = SubagentInfo(execution_context=execution_for_store(""), id="frame01", task="t")
        info.model = "claude-opus-5-5[1m]"
        info.requested_model = "claude-opus-5-5[1m]"
        info.picked_model = "claude-opus-5-5[1m]"
        create_agent_folder("frame01", task="t", parent_session="dashboard:default")
        manager._agents[info.id] = info
        client = MagicMock()
        client.served_model = "claude-opus-5-5[1m]"
        client.client._model = "claude-opus-5-5[1m]"
        with patch("kiro_crew.subagent.sel"):
            await turn_session.persist_spawn_records(
                manager._run_events, info, "subagent:frame01", "", client
            )
        (spawn,) = [extra for kind, extra in events if kind == "subagent_spawn"]
        assert spawn["picked_model"] == "claude-opus-5-5[1m]"

    @pytest.mark.asyncio
    async def test_the_done_frame_carries_it(self) -> None:
        def stream_factory(msg: str, *a: object, **kw: object):
            async def _gen():
                yield _text("the answer")
                yield _complete("end_turn")

            return _gen()

        sessions = _mock_sessions(stream_factory)
        sessions._provider.served_model = ""
        sessions._provider.context_used_tokens = lambda: 0
        sessions._provider.context_window_tokens = lambda: 0
        mgr = _manager(sessions)
        events = _spy_events(mgr)
        with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
            info = mgr.spawn("review", model="claude-opus-5-5[1m]")
            assert info is not None
            # The pick persist recorded at spawn, read back before the turn ends.
            info.picked_model = "claude-opus-5-5[1m]"
            await _await_run(mgr, info)
        await _wait_writers_landed(mgr, info)
        assert _done_event(events)["picked_model"] == "claude-opus-5-5[1m]"

    @pytest.mark.asyncio
    async def test_a_hops_done_frame_carries_the_cleared_pick(self, monkeypatch) -> None:
        monkeypatch.setattr(acp_failover_chain, "_failover_block", lambda: dict(_CHAIN))
        monkeypatch.setattr(
            acp_failover_chain, "_available_backends", lambda: list(_CHAIN["chain"])
        )
        mgr = _manager(_mock_sessions(lambda _msg: None))
        done: list[dict] = []

        async def on_event(etype: str, _info: Any, extra: dict) -> None:
            if etype == "subagent_done":
                done.append(dict(extra or {}))

        mgr._on_event = on_event
        info, _attempts = await _run_refused_first(
            mgr, refusal=_refusal("usage_limit"), before={"picked_model": "gpt-5.1-codex"}
        )
        assert info.picked_model == ""
        assert done and done[0]["picked_model"] == ""

    @pytest.mark.asyncio
    async def test_a_hop_clears_the_harness_in_memory_too(self, registry: Any, monkeypatch) -> None:
        """The hop clears ``harness_backend`` on ``info`` beside the pick, so a
        snapshot taken during the slot wait does not name the refused harness."""
        monkeypatch.setattr(acp_failover_chain, "_available_backends", lambda: ["codex", "claude"])
        monkeypatch.setattr(
            acp_failover_chain,
            "_failover_block",
            lambda: {"enabled": True, "chain": ["codex", "claude"]},
        )
        # The guard gate is the hop's own concern, not this test's: every member starts.
        monkeypatch.setattr(
            "kiro_crew.subagent_backend_guards.failover_members",
            lambda _info, members: list(members),
        )
        mgr = _prov_manager()
        info = SubagentInfo(
            execution_context=execution_for_store(""), id="hopmem", task="t", backend="codex"
        )
        info.picked_model = "gpt-5.1-codex"
        info.harness_backend = "codex"
        info.resolved_model = "gpt-5.1-codex"
        info._failover_verdict = "usage_limit"
        create_agent_folder("hopmem", task="t", parent_session="dashboard:default")
        # What the first attempt's provenance write left on disk.
        update_state("hopmem", harness_backend="codex")
        mgr._agents[info.id] = info

        await acp_failover_chain.take_runtime_hop(info, mgr)

        assert info.backend == "claude"  # the hop happened
        assert info.harness_backend == ""
        assert build_subagent_snapshot(info)["backend"] == ""

    @pytest.mark.asyncio
    async def test_a_hops_state_write_clears_the_pick_and_the_harness(
        self, registry: Any, monkeypatch
    ) -> None:
        """The hop clears the pick in memory; ``state.json`` must say the same, so a
        crash before the respawn's provenance write never leaves the refused
        backend's pick beside the new one."""
        monkeypatch.setattr(acp_failover_chain, "_available_backends", lambda: ["codex", "claude"])
        monkeypatch.setattr(
            acp_failover_chain,
            "_failover_block",
            lambda: {"enabled": True, "chain": ["codex", "claude"]},
        )
        # The guard gate is the hop's own concern, not this test's: every member starts.
        monkeypatch.setattr(
            "kiro_crew.subagent_backend_guards.failover_members",
            lambda _info, members: list(members),
        )
        mgr = _prov_manager()
        info = SubagentInfo(
            execution_context=execution_for_store(""), id="hopstate", task="t", backend="codex"
        )
        info.picked_model = "gpt-5.1-codex"
        info.harness_backend = "codex"
        info.resolved_model = "gpt-5.1-codex"
        info._failover_verdict = "usage_limit"
        create_agent_folder("hopstate", task="t", parent_session="dashboard:default")
        # What the first attempt's provenance write left on disk.
        update_state(
            "hopstate",
            picked_model="gpt-5.1-codex",
            harness_backend="codex",
            resolved_model="gpt-5.1-codex",
        )
        mgr._agents[info.id] = info

        await acp_failover_chain.take_runtime_hop(info, mgr)

        assert info.backend == "claude"  # the hop happened
        state = read_state("hopstate")
        assert state["picked_model"] == ""
        assert state["harness_backend"] == ""

    def test_the_reconnect_snapshot_carries_it(self) -> None:
        info = SubagentInfo(id="a1", task="t")
        info.picked_model = "claude-opus-5-5[1m]"
        info.harness_backend = ACP_BACKEND_CLAUDE
        assert build_subagent_snapshot(info)["picked_model"] == "claude-opus-5-5[1m]"
        # A failover hop cleared the record before the reconnect: the snapshot
        # carries the cleared value, never the refused backend's pick.
        info.picked_model = ""
        assert build_subagent_snapshot(info)["picked_model"] == ""


class TestTheFramesRedactThePick:
    """``picked_model`` rides beside ``requested_model``, so it is redacted the
    same way: a refused pin is the caller's raw text and can be credential-shaped."""

    @pytest.mark.asyncio
    async def test_the_spawn_frame_redacts_the_pick(self, registry: Any) -> None:
        manager = _prov_manager()
        events: list[tuple[str, dict]] = []
        _orig = manager._fire_event

        async def _spy(etype: str, info: Any, extra: dict | None = None) -> None:
            events.append((etype, dict(extra or {})))
            await _orig(etype, info, extra)

        manager._fire_event = _spy
        info = SubagentInfo(execution_context=execution_for_store(""), id="redact01", task="t")
        info.model = _LEAKY_PIN
        info.requested_model = _LEAKY_PIN
        info.picked_model = _LEAKY_PIN
        create_agent_folder("redact01", task="t", parent_session="dashboard:default")
        manager._agents[info.id] = info
        client = MagicMock()
        client.served_model = "claude-opus-5-5[1m]"
        client.client._model = "claude-opus-5-5[1m]"
        with patch("kiro_crew.subagent.sel"):
            await turn_session.persist_spawn_records(
                manager._run_events, info, "subagent:redact01", "", client
            )
        (spawn,) = [extra for kind, extra in events if kind == "subagent_spawn"]
        assert spawn["requested_model"] != _LEAKY_PIN  # the pin IS leaky: the neighbour redacts
        assert spawn["picked_model"] == spawn["requested_model"]

    @pytest.mark.asyncio
    async def test_the_done_frame_redacts_the_pick(self) -> None:
        def stream_factory(msg: str, *a: object, **kw: object):
            async def _gen():
                yield _text("the answer")
                yield _complete("end_turn")

            return _gen()

        sessions = _mock_sessions(stream_factory)
        sessions._provider.served_model = ""
        sessions._provider.context_used_tokens = lambda: 0
        sessions._provider.context_window_tokens = lambda: 0
        mgr = _manager(sessions)
        events = _spy_events(mgr)
        with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
            # The run's effective pin IS the caller's raw pin; the pick records it too.
            info = mgr.spawn("review", model=_LEAKY_PIN)
            assert info is not None
            info.picked_model = _LEAKY_PIN
            await _await_run(mgr, info)
        await _wait_writers_landed(mgr, info)
        done = _done_event(events)
        assert done["requested_model"] != _LEAKY_PIN
        assert done["picked_model"] == done["requested_model"]

    def test_the_reconnect_snapshot_redacts_the_pick(self) -> None:
        info = SubagentInfo(id="a1", task="t")
        info.requested_model = _LEAKY_PIN
        info.picked_model = _LEAKY_PIN
        info.harness_backend = ACP_BACKEND_CLAUDE
        snapshot = build_subagent_snapshot(info)
        assert snapshot["requested_model"] != _LEAKY_PIN
        assert snapshot["picked_model"] == snapshot["requested_model"]
