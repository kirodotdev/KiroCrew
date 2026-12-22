"""Durable floor restoration at session allocation, including changed transcript links."""

from __future__ import annotations

import asyncio
import json
import weakref

import pytest
from chat_test_helpers import _make_state
from sandbox_floor_helpers import delete_chat, session_manager, share_store, started_tier

from kiro_crew import chat_sandbox_floor
from kiro_crew.dashboard.chat_utils import effective_session_key
from kiro_crew.dashboard.slot_persistence import metadata_codec as codec
from kiro_crew.testing.wait import await_until


def test_a_scratch_cwd_is_judged_by_its_chats_floor(tmp_path, monkeypatch):
    from kiro_crew import agent_scratch, platform_compat, sandbox_tiers
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.session_allocation_parts.scratch_cwd import _stored_cwd_is_hidden_scratch

    cfg = KiroCrewConfig()
    cfg.agent.sandbox = "off"
    cfg.agent.harness_sandbox = {}
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: cfg))
    monkeypatch.setattr(sandbox_tiers, "_clamp_sandbox_mode", lambda mode: mode)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    root = tmp_path / "scratch"
    cwd = root / "earlier"
    cwd.mkdir(parents=True)
    monkeypatch.setattr(agent_scratch, "scratch_root", lambda: root)
    key = "dashboard:floor-cwd"
    chat_sandbox_floor.note_floor(key, "strict")

    assert _stored_cwd_is_hidden_scratch(str(cwd), None, key, None)
    assert not _stored_cwd_is_hidden_scratch(str(cwd), root, key, None)
    assert not _stored_cwd_is_hidden_scratch(str(cwd), None, "dashboard:other", None)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    assert not _stored_cwd_is_hidden_scratch(str(cwd), None, key, None)


@pytest.mark.asyncio
async def test_a_runtime_scratch_cwd_uses_its_launch_identity(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from kiro_crew.acp.launch import LaunchRequest
    from kiro_crew.acp.launch_child_stop import _leave_a_refused_scratch_cwd
    from kiro_crew.platform.interfaces import SpawnIdentity
    from kiro_crew.session_allocation_parts import scratch_cwd

    seen = []

    def hidden(cwd, shared, session_key, backend):
        seen.append(session_key)
        return False

    monkeypatch.setattr(scratch_cwd, "_stored_cwd_is_hidden_scratch", hidden)
    key = "dashboard:floor-cwd"
    request = LaunchRequest(
        argv=[],
        backend="kas",
        sandbox_mode="strict",
        extra_env={},
        scratch_label="runtime",
        env_before_scrub=AsyncMock(),
        identity=SpawnIdentity(session_key=key),
    )

    async def hop(fn):
        return fn()

    await _leave_a_refused_scratch_cwd(
        SimpleNamespace(_work_dir=tmp_path), request, tmp_path, hop, None
    )
    assert seen == [key]


@pytest.mark.asyncio
@pytest.mark.usefixtures("healthy_host_memory", "close_subagent_managers")
@pytest.mark.parametrize("shared", [False, True])
async def test_a_floor_raised_during_context_stops_the_first_prompt(monkeypatch, shared):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock, patch

    from subagent_stop_reason_helpers import _manager, _mock_sessions, _single_turn

    from kiro_crew.subagent_manager import turn_session

    stream, sent = _single_turn("end_turn", chunks=("done",))
    sessions = _mock_sessions(stream)
    client = MagicMock(sandbox_mode="auto", session_id="child-session")
    client.stream = MagicMock(side_effect=stream)
    client.shutdown = AsyncMock()
    client.context_usage_pct = lambda: 0.0
    client._runtime = SimpleNamespace(sandbox_mode="auto") if shared else None
    sessions._provider = client
    sessions.session_keys.return_value = set()
    manager = _manager(sessions)
    chat = "dashboard:floor-context"

    async def acquire(self, info, *args, **kwargs):
        info._session_sharing = shared
        info._shared_provider = client if shared else None
        return client, True, False, False, shared

    async def context(*args, **kwargs):
        chat_sandbox_floor.note_floor(chat, "strict")
        return ""

    monkeypatch.setattr(turn_session, "acquire_session", acquire)
    monkeypatch.setattr(turn_session, "prepare_child_context", context)
    with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
        info = manager.spawn("do work", parent_session_key=chat)
        assert info is not None
        await await_until(manager._tasks[info.id], what="floor-aware run finishing")
    assert sent == []
    assert info.outcome == "failed"
    assert "sandbox level was raised while the sub-agent was starting; start it again" in info.error
    assert manager._running_count == 0
    if shared:
        client.shutdown.assert_awaited_once()
    else:
        sessions.release.assert_called_with(f"subagent:{info.id}", cleanup=False)


async def _strict_record(state, key):
    await asyncio.to_thread(chat_sandbox_floor.save_floor, key, "strict")


@pytest.mark.asyncio
@pytest.mark.parametrize("link", ["cron:changed", ""])
async def test_restart_after_a_link_edit_keeps_the_slots_floor(tmp_path, monkeypatch, link):
    from kiro_crew.apps.chat_slot_sdk import ChatSlotSDK

    monkeypatch.setattr("kiro_crew.sandbox.configured_sandbox_mode", lambda: "auto")
    state = _make_state(tmp_path)
    share_store(monkeypatch, state)
    original = "cron:a1b2c3d4"
    state.get_or_create_slot(name="floor-linked", app="floor", linked_session_key=original)
    await ChatSlotSDK("floor").open(state, "floor-linked", sandbox="strict")
    path = state.conversation_log._path(original)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "_type": "metadata",
                "app": "floor",
                "linked_session_key": link,
                "sandbox_floor": "standard",
            }
        )
        + "\n"
    )
    monkeypatch.setattr(chat_sandbox_floor, "_FLOORS", {})
    monkeypatch.setattr(chat_sandbox_floor, "_STATES", weakref.WeakValueDictionary())
    state._slots.clear()
    state.conversation_log._meta_cache.clear()
    meta = await asyncio.to_thread(state.conversation_log.get_metadata, original)
    chosen = codec.Restore(name="floor-linked")
    slot = state.get_or_create_slot("floor-linked", **codec.slot_args(meta, chosen))
    codec.apply(state, slot, meta, chosen)
    key = effective_session_key(slot)
    assert key == "dashboard:floor-linked"  # the codec refuses a foreign transcript link
    assert await started_tier(key) == "strict"
    assert chat_sandbox_floor.read_floor(key) == "strict"
    state._slots.clear()
    monkeypatch.setattr(chat_sandbox_floor, "_FLOORS", {})
    assert await started_tier(key) == "strict"


@pytest.mark.asyncio
@pytest.mark.parametrize("bound", [False, True])
async def test_channel_adoption_restores_the_transcripts_floor(tmp_path, monkeypatch, bound):
    from kiro_crew.dashboard.channel_slots import surface_channel_session

    state = _make_state(tmp_path)
    share_store(monkeypatch, state)
    key = "slack:1785370133.085471"
    await _strict_record(state, key)
    await asyncio.to_thread(state.conversation_log.append, key, "user", "saved conversation")
    meta = await asyncio.to_thread(state.conversation_log.get_metadata, key)
    slot = surface_channel_session(state, {"key": key}, meta, [], session_key=key if bound else "")
    target = key if bound else "dashboard:slack_1785370133.085471"
    assert slot is not None
    assert effective_session_key(slot) == target
    assert await started_tier(target) == "strict"
    assert chat_sandbox_floor.read_floor(target) == "strict"


@pytest.mark.asyncio
async def test_a_new_channel_shaped_name_does_not_adopt_an_unrelated_floor(tmp_path, monkeypatch):
    state = _make_state(tmp_path)
    share_store(monkeypatch, state)
    await _strict_record(state, "slack:1785370133.085471")
    slot = state.get_or_create_slot(name="slack_1785370133.085471")
    assert not slot.channel_origin
    assert await started_tier(effective_session_key(slot)) == "auto"


@pytest.mark.asyncio
async def test_a_link_to_a_live_looser_session_recycles_it(tmp_path, monkeypatch):
    from kiro_crew.dashboard.transcript_binding import bind_transcript

    state = _make_state(tmp_path)
    share_store(monkeypatch, state)
    manager = session_manager()
    key = "cron:already-live"
    provider, _, _ = await manager.get_or_create(key)
    manager.release(key)
    assert provider.sandbox_mode == "auto"
    await _strict_record(state, "dashboard:linked")
    slot = state.get_or_create_slot(name="linked")
    slot.linked_session_key = key
    bind_transcript(state, slot)
    try:
        replacement, _, _ = await manager.get_or_create(key)
        manager.release(key)
        assert replacement is not provider
        assert replacement.sandbox_mode == "strict"
    finally:
        await manager.close_all()


@pytest.mark.asyncio
async def test_the_saved_floor_is_read_off_loop_before_the_warm_pool(tmp_path, monkeypatch):
    import threading

    state = _make_state(tmp_path)
    share_store(monkeypatch, state)
    await _strict_record(state, "dashboard:pooled")
    manager = session_manager()
    decisions, reads = [], []
    read = chat_sandbox_floor.read_floor

    def counted(key):
        reads.append(threading.current_thread() is threading.main_thread())
        return read(key)

    monkeypatch.setattr(chat_sandbox_floor, "read_floor", counted)
    monkeypatch.setattr(manager._pool, "_pool_size", 1)
    monkeypatch.setattr(manager, "_record_pool_decision", lambda why, key: decisions.append(why))
    monkeypatch.setattr(manager, "_schedule_replenish", lambda: None)
    try:
        provider, _, _ = await manager.get_or_create("dashboard:pooled")
        manager.release("dashboard:pooled")
        assert decisions == ["bypass_sandbox_floor"]
        assert provider.sandbox_mode == "strict"
        assert reads and not any(reads)
    finally:
        await manager.close_all()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "key", ["slack:1785370133.085471", "slack_1785370133.085471", "1785370133.085471"]
)
async def test_a_closed_channel_delete_removes_the_canonical_record(tmp_path, monkeypatch, key):
    state = _make_state(tmp_path)
    share_store(monkeypatch, state)
    await _strict_record(state, "slack:1785370133.085471")
    await asyncio.to_thread(state.conversation_log.append, key, "user", "saved conversation")
    state.sessions.session_keys.return_value = set()
    assert await delete_chat(state, key)
    assert chat_sandbox_floor.read_floor(key) == ""


@pytest.mark.asyncio
async def test_a_linked_chat_delete_retires_both_keys(tmp_path, monkeypatch):
    state = _make_state(tmp_path)
    state.sessions.session_keys.return_value = set()
    share_store(monkeypatch, state)
    own, linked = "dashboard:cron_linked", "cron:linked"
    slot = state.get_or_create_slot(name="cron_linked", linked_session_key=linked)
    await _strict_record(state, own)
    assert await started_tier(linked) == "strict"
    await asyncio.to_thread(
        state.conversation_log.update_metadata, linked, {"linked_session_key": linked}
    )
    assert await delete_chat(state, linked)
    assert slot not in state._slots.values()
    assert chat_sandbox_floor.read_floor(own) == chat_sandbox_floor.read_floor(linked) == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("parent_live", [False, True])
@pytest.mark.parametrize("floor", ["", "strict"])
async def test_a_companion_process_starts_at_its_parent_chats_floor(
    tmp_path, monkeypatch, parent_live, floor
):
    from types import SimpleNamespace
    from unittest.mock import patch

    from kiro_crew.mcp_gateway.session_confinement import PER_CHAT_ENV

    state = _make_state(tmp_path)
    share_store(monkeypatch, state)
    key = "dashboard:hosting"
    manager = session_manager()
    parent_env = {"LOCAL_OPTION": "kept"}
    if parent_live:
        provider, _, _ = await manager.get_or_create(key)
        manager.release(key)
        provider.client = SimpleNamespace(
            _sandbox_mode="auto",
            _extra_env=parent_env,
            _mcp_gateway_overlay=tmp_path / "overlay",
        )
    if floor:
        await _strict_record(state, key)

    class Runtime:
        def __init__(self, agent=None, **kwargs):
            self.sandbox_mode = kwargs.get("sandbox_mode", "auto")
            self.extra_env = kwargs.get("extra_env", {})

        async def spawn(self, **kwargs):
            return None

        def is_alive(self):
            return True

    with patch("kiro_crew.session._load_bg_runtime_types", return_value=(Runtime, OSError)):
        runtime = await manager.get_subagent_runtime(key)
        assert await manager.get_subagent_runtime(key) is runtime
    assert runtime.sandbox_mode == (floor or "auto")
    expected_env = dict(parent_env) if parent_live else {}
    if parent_live and floor:
        expected_env[PER_CHAT_ENV] = "1"
    assert runtime.extra_env == expected_env
    assert parent_env == {"LOCAL_OPTION": "kept"}
    manager._subagent_runtimes.clear()
    await manager.close_all()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tier,floor,retiring,configured",
    [
        ("auto", "strict", False, "auto"),
        ("strict", "standard", False, "auto"),
        ("strict", "", True, "auto"),
        ("auto", "cc", False, "strict"),
    ],
)
async def test_a_kas_companion_keeps_process_settings(
    tmp_path, monkeypatch, tier, floor, retiring, configured
):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from kiro_crew.acp.kas_approve_for_me import CLASSIFIER_MODE_ENV, CLASSIFIER_MODE_ON
    from kiro_crew.acp.runtime import AcpRuntime
    from kiro_crew.acp.session_provider import AcpSessionProvider
    from kiro_crew.agent_discovery import expand_skill_uri
    from kiro_crew.mcp_gateway.session_confinement import PER_CHAT_ENV

    key = "dashboard:kas-companion"
    manager = session_manager()
    parent_env = {"AWS_PROFILE": "sample-project", "LOCAL_OPTION": "kept"}
    if tier == "strict":
        parent_env[PER_CHAT_ENV] = "1"
    expected_env = {**parent_env, PER_CHAT_ENV: "1"}
    parent_env[CLASSIFIER_MODE_ENV] = CLASSIFIER_MODE_ON
    snapshot = dict(parent_env)
    parent = AcpRuntime.__new__(AcpRuntime)
    parent._sandbox_mode = tier
    parent._acp_backend = "kas"
    parent._extra_env = parent_env
    parent._mcp_gateway_overlay = str(tmp_path / "overlay")
    parent._mcp_gateway_socket = str(tmp_path / "gateway.sock")
    parent._work_dir = tmp_path / "project"
    parent._governance_scope = (key, "sample-app")
    parent._crew_agent = "sample-crew"
    parent._member_context = True

    class Runtime:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.sandbox_mode = kwargs["sandbox_mode"]
            self.spawn = AsyncMock()
            self.kill = AsyncMock()

        def is_alive(self):
            return True

    monkeypatch.setattr("kiro_crew.session._load_bg_runtime_types", lambda: (Runtime, OSError))
    try:
        provider, _, _ = await manager.get_or_create(key)
        manager.release(key)
        provider.client = AcpSessionProvider(SimpleNamespace(), parent, session_key=key)
        manager._sessions[key].retire_on_identity_change = retiring
        manager._cfg.agent.sandbox = configured
        if floor:
            await asyncio.to_thread(chat_sandbox_floor.save_floor, key, floor)
        companion = await manager.get_subagent_runtime(key)
        assert companion.kwargs["extra_env"] == expected_env
        assert companion.kwargs["mcp_gateway_overlay"] == parent._mcp_gateway_overlay
        assert companion.kwargs["mcp_gateway_socket"] == parent._mcp_gateway_socket
        assert companion.kwargs["acp_backend"] == "kas"
        assert companion.kwargs["work_dir"] == parent._work_dir
        assert companion.kwargs["governance_scope"] == (key, "sample-app")
        assert companion.kwargs["crew_agent"] == "sample-crew"
        assert companion.kwargs["member_context"] is True
        assert expand_skill_uri(
            "skill://skills/*/SKILL.md",
            tmp_path / "agent.json",
            project_dir=companion.kwargs["work_dir"],
        ) == str(parent._work_dir / "skills" / "*" / "SKILL.md")
        provider.disown_work_dir.assert_called_once_with()
        assert companion.sandbox_mode == "strict"
        assert parent._extra_env == snapshot
        assert await manager.get_subagent_runtime(key) is companion
    finally:
        manager._subagent_runtimes.clear()
        await manager.close_all()


@pytest.mark.asyncio
@pytest.mark.parametrize("late", [False, True])
@pytest.mark.parametrize(
    "tier,floor,retiring,companion",
    [
        ("auto", "strict", False, True),
        ("strict", "strict", False, False),
        ("auto", "standard", False, False),
        ("auto", "", False, False),
        ("auto", "", True, True),
    ],
)
async def test_shared_start_rechecks_the_parent_floor(
    monkeypatch, late, tier, floor, retiring, companion
):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from kiro_crew import subagent_backend_guards as guards
    from kiro_crew.subagent import SubagentInfo
    from kiro_crew.subagent_manager.turn_session import _start_session

    parent_key, child_key = "dashboard:shared-parent", "subagent:a1b2c3d4"
    manager = _sub_agents(monkeypatch)
    sessions = manager._sessions
    sessions._pool_cwd = ""
    sessions._cfg.agent.sandbox = "strict"  # a config-only raise does not change placement
    sessions.is_retiring.return_value = False
    own = SimpleNamespace(sandbox_mode=tier, acp_backend="", create_session=AsyncMock())
    other = SimpleNamespace(sandbox_mode="strict", acp_backend="", create_session=AsyncMock())
    sessions.get_subagent_runtime = AsyncMock(return_value=other)
    monkeypatch.setattr(manager, "_get_parent_runtime", lambda key: own)

    async def publish_floor(*args, **kwargs):
        await asyncio.to_thread(chat_sandbox_floor.save_floor, parent_key, floor)
        sessions.is_retiring.return_value = retiring

    providers: list[SimpleNamespace] = []

    async def bind(info, key, runtime, handle):
        if providers:
            providers[0].shutdown.assert_awaited_once()
        provider = SimpleNamespace(_runtime=runtime, shutdown=AsyncMock())
        providers.append(provider)
        return provider

    bound = AsyncMock(side_effect=bind)
    monkeypatch.setattr(manager, "_bind_shared_handle", bound)
    monkeypatch.setattr(guards, "check_start", AsyncMock())
    monkeypatch.setattr(guards, "planned_host_backend", lambda *args: "")
    monkeypatch.setattr(
        "kiro_crew.agent_sdk.kas_default_model.serve_kiro_cli_default_model", AsyncMock()
    )
    if late:
        own.create_session.side_effect = publish_floor
    else:
        await publish_floor()
    info = SubagentInfo(id="a1b2c3d4", task="t", parent_session_key=parent_key)
    client, *_ = await _start_session(
        manager._run_events,
        info,
        child_key,
        "",
        parent_policy="",
        extra_kwargs={},
        use_session_sharing=True,
    )
    assert client._runtime is (other if companion else own)
    assert sessions.get_subagent_runtime.await_count == int(companion)
    assert own.create_session.await_count == int(late or not companion)
    if late and companion:
        assert bound.await_count == 2
    else:
        providers[0].shutdown.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("changed", ["hook", "retiring"])
async def test_floor_replacement_rechecks_shared_start(monkeypatch, changed):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from kiro_crew import subagent_backend_guards as guards
    from kiro_crew.subagent import SubagentInfo
    from kiro_crew.subagent_manager import turn_session

    parent, child = "dashboard:replacement-parent", "subagent:a1b2c3d4"
    manager = _sub_agents(monkeypatch)
    sessions = manager._sessions
    sessions._pool_cwd = ""
    sessions.is_retiring.return_value = False
    own = SimpleNamespace(sandbox_mode="auto", acp_backend="", create_session=AsyncMock())
    raised = SimpleNamespace(sandbox_mode="strict", acp_backend="", create_session=AsyncMock())
    companion = SimpleNamespace(sandbox_mode="strict", acp_backend="", create_session=AsyncMock())
    sessions.get_subagent_runtime = AsyncMock(return_value=companion)
    monkeypatch.setattr(manager, "_get_parent_runtime", lambda key: own)
    monkeypatch.setattr(guards, "check_start", AsyncMock())
    monkeypatch.setattr(guards, "planned_host_backend", lambda *args: "")
    monkeypatch.setattr(
        "kiro_crew.agent_sdk.kas_default_model.serve_kiro_cli_default_model", AsyncMock()
    )
    providers, ready = [], []

    async def create(**kwargs):
        sessions.is_retiring.return_value = changed == "retiring"

    raised.create_session.side_effect = create

    async def bind(info, key, runtime, handle):
        provider = SimpleNamespace(_runtime=runtime, shutdown=AsyncMock())
        providers.append(provider)
        return provider

    async def mcp(client, *args, **kwargs):
        nonlocal own
        ready.append(client)
        if client is providers[0]:
            await asyncio.to_thread(chat_sandbox_floor.save_floor, parent, "strict")
            own = raised

    monkeypatch.setattr(manager, "_bind_shared_handle", bind)
    monkeypatch.setattr(turn_session, "wait_for_declared_mcp", mcp)
    monkeypatch.setattr(
        "kiro_crew.agent_sdk.spec_hooks.hook_projection_stale",
        AsyncMock(
            side_effect=lambda provider, agent: changed == "hook"
            and len(providers) > 1
            and provider is providers[1]
        ),
    )
    info = SubagentInfo(id="a1b2c3d4", task="t", parent_session_key=parent)
    client, *_ = await turn_session._start_session(
        manager._run_events,
        info,
        child,
        "",
        parent_policy="",
        extra_kwargs={},
        use_session_sharing=True,
    )
    providers[0].shutdown.assert_awaited_once()
    providers[1].shutdown.assert_awaited_once()
    assert len(providers) == 3
    assert client is providers[2]
    assert client._runtime.sandbox_mode == chat_sandbox_floor.floor_for(child) == "strict"
    assert ready == [providers[0], client]
    client.shutdown.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize("waiting_at", ["create", "mcp"])
async def test_companion_start_rechecks_a_floor_raised_while_waiting(
    monkeypatch, waiting_at, nested
):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from kiro_crew import subagent_backend_guards as guards
    from kiro_crew.subagent import SubagentInfo
    from kiro_crew.subagent_manager import turn_session

    root, child = "dashboard:companion-parent", "subagent:a1b2c3d4"
    parent = "subagent:b1b2c3d4" if nested else root
    await asyncio.to_thread(chat_sandbox_floor.save_floor, root, "cc")
    entered, release = asyncio.Event(), asyncio.Event()
    providers, runtimes, prompted, ready = [], [], [], []
    manager, sessions = _sub_agents(monkeypatch), session_manager()
    monkeypatch.setattr(manager, "_sessions", sessions)
    monkeypatch.setattr(
        manager, "_get_parent_runtime", lambda key: SimpleNamespace(sandbox_mode="auto")
    )
    monkeypatch.setattr(guards, "check_start", AsyncMock())
    monkeypatch.setattr(guards, "planned_host_backend", lambda *args: "")
    monkeypatch.setattr(
        "kiro_crew.agent_sdk.kas_default_model.serve_kiro_cli_default_model", AsyncMock()
    )

    async def pause(tier, at):
        if tier == "cc" and waiting_at == at:
            entered.set()
            await await_until(release)

    class Runtime:
        def __init__(self, agent=None, **kwargs):
            self.sandbox_mode = kwargs["sandbox_mode"]
            self.acp_backend = ""
            self.kill = AsyncMock()
            runtimes.append(self)

        async def spawn(self, **kwargs):
            pass

        def is_alive(self):
            return True

        async def create_session(self, **kwargs):
            await pause(self.sandbox_mode, "create")

    async def bind(info, key, runtime, handle):
        provider = SimpleNamespace(
            _runtime=runtime,
            shutdown=AsyncMock(),
            send=AsyncMock(side_effect=lambda task: prompted.append(runtime.sandbox_mode)),
        )
        providers.append(provider)
        return provider

    async def mcp(client, *args, **kwargs):
        await pause(client._runtime.sandbox_mode, "mcp")
        ready.append(client._runtime.sandbox_mode)

    monkeypatch.setattr("kiro_crew.session._load_bg_runtime_types", lambda: (Runtime, OSError))
    monkeypatch.setattr(manager, "_bind_shared_handle", bind)
    monkeypatch.setattr(turn_session, "wait_for_declared_mcp", mcp)
    info = SubagentInfo(id="a1b2c3d4", task="t", parent_session_key=parent)
    info.root_session_key = root
    task = asyncio.create_task(
        turn_session._start_session(
            manager._run_events,
            info,
            child,
            "",
            parent_policy="",
            extra_kwargs={},
            use_session_sharing=True,
        )
    )
    try:
        await await_until(entered)
        await asyncio.to_thread(chat_sandbox_floor.save_floor, root, "strict")
    finally:
        release.set()
        client, *_ = await await_until(task)
        sessions._subagent_runtimes.clear()
        await sessions.close_all()
    await client.send(info.task)
    assert prompted == ["strict"]
    assert ready[-1] == "strict"
    assert [runtime.sandbox_mode for runtime in runtimes] == ["cc", "strict"]
    providers[0].shutdown.assert_awaited_once()
    runtimes[0].kill.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("fallback", [False, True])
@pytest.mark.parametrize("waiting_at", ["claim", "mcp"])
@pytest.mark.parametrize("resumed", [False, True])
async def test_dedicated_start_reinherits_a_floor_raised_while_waiting(
    monkeypatch, fallback, waiting_at, resumed
):
    from unittest.mock import AsyncMock, Mock

    from kiro_crew import subagent_backend_guards as guards
    from kiro_crew.subagent import SubagentInfo
    from kiro_crew.subagent_manager import turn_session

    parent, child = "dashboard:dedicated-parent", "subagent:a1b2c3d4"
    await asyncio.to_thread(chat_sandbox_floor.save_floor, parent, "cc")
    entered, release = asyncio.Event(), asyncio.Event()
    manager = _sub_agents(monkeypatch)
    sessions, providers, rows, attempts = _mapped_start_manager(monkeypatch)
    sessions.mark_continuable(child)
    if resumed:
        sessions._session_map.set(child, "saved-conversation", provider="kas", kas_memory="off")
    clear_sid = Mock(wraps=sessions._session_map.clear_sid)
    monkeypatch.setattr(sessions._session_map, "clear_sid", clear_sid)
    monkeypatch.setattr(manager, "_sessions", sessions)
    monkeypatch.setattr(manager, "_ensure_dedicated_start_priced", AsyncMock())
    monkeypatch.setattr(
        manager, "_create_shared_session", AsyncMock(side_effect=RuntimeError("gone"))
    )
    monkeypatch.setattr(guards, "check_start", AsyncMock())
    monkeypatch.setattr(guards, "planned_host_backend", lambda *args: "")
    monkeypatch.setattr(guards, "planned_dedicated_backend", AsyncMock(return_value=""))
    original = sessions.get_or_create
    claimed, ready = [], []

    async def pause(tier, at):
        if tier == "cc" and waiting_at == at:
            entered.set()
            await await_until(release)

    async def claim(*args, **kwargs):
        result = await original(*args, **kwargs)
        claimed.append(result[0])
        await pause(result[0].sandbox_mode, "claim")
        return result

    async def mcp(client, *args, **kwargs):
        await pause(client.sandbox_mode, "mcp")
        ready.append(client.sandbox_mode)

    monkeypatch.setattr(sessions, "get_or_create", claim)
    monkeypatch.setattr(turn_session, "wait_for_declared_mcp", mcp)
    info = SubagentInfo(id="a1b2c3d4", task="t", parent_session_key=parent)
    task = asyncio.create_task(
        turn_session._start_session(
            manager._run_events,
            info,
            child,
            "",
            parent_policy="",
            extra_kwargs={},
            use_session_sharing=fallback,
        )
    )
    try:
        await await_until(entered)
        await asyncio.to_thread(chat_sandbox_floor.save_floor, parent, "strict")
    finally:
        release.set()
        client, is_new, did_resume, *_ = await await_until(task)
        sessions.release(child)
        await sessions.close_all()
    if resumed:
        clear_sid.assert_not_called()
    else:
        clear_sid.assert_called_once_with(child)
    assert attempts == (["saved-conversation", "saved-conversation"] if resumed else [])
    assert is_new is True and did_resume is resumed
    assert client.sandbox_mode == chat_sandbox_floor.floor_for(child) == "strict"
    assert ready[-1] == "strict"
    assert claimed[0] is not client
    assert all(provider is client for provider in claimed[1:])
    shutdown = claimed[0].shutdown
    assert isinstance(shutdown, AsyncMock)
    shutdown.assert_awaited_once()


def test_live_inheritance_survives_parent_teardown():
    root, parent, child = "dashboard:root", "subagent:parent", "subagent:child"
    chat_sandbox_floor.inherit_floor(parent, root)
    chat_sandbox_floor.inherit_floor(child, parent)
    chat_sandbox_floor.note_floor(root, "cc")
    assert chat_sandbox_floor.floor_for(child) == "cc"

    chat_sandbox_floor.forget_floor(parent, live_keys=[parent])
    assert chat_sandbox_floor.floor_for(parent) == "cc"
    chat_sandbox_floor.forget_floor(parent, live_keys=[])
    assert chat_sandbox_floor.floor_for(parent) == ""
    assert chat_sandbox_floor.floor_for(child) == "cc"
    chat_sandbox_floor.note_floor(root, "strict")
    assert chat_sandbox_floor.session_tier("auto", child) == "strict"

    chat_sandbox_floor.forget_floor(child, live_keys=[])
    assert chat_sandbox_floor.floor_for(child) == ""
    assert chat_sandbox_floor._PARENTS == {}
    assert chat_sandbox_floor._FLOORS == {"dashboard_root": "strict"}


@pytest.mark.asyncio
async def test_a_sub_agent_of_a_closed_chat_inherits_its_saved_floor(tmp_path, monkeypatch):
    from kiro_crew.subagent import SubagentInfo

    state = _make_state(tmp_path)
    share_store(monkeypatch, state)
    await _strict_record(state, "dashboard:closedparent")
    manager = _sub_agents(monkeypatch)
    info = SubagentInfo(id="d1b2c3d4", task="t", parent_session_key="dashboard:closedparent")

    assert await _run_child(manager, info) == ["strict"]


def _sub_agents(monkeypatch):
    """A manager whose runs start and end with no real process, and the tiers they start at."""
    from unittest.mock import AsyncMock, MagicMock

    from kiro_crew.subagent import SubagentManager

    sessions = MagicMock()
    manager = SubagentManager(sessions=sessions, ctx_builder=MagicMock(), max_concurrent=4)
    sessions.session_keys.return_value = set()
    for name in ("_fire_event", "_on_done", "_teardown_run_session"):
        monkeypatch.setattr(manager, name, AsyncMock())
    for name in ("_write_tombstone", "_record_cost"):
        monkeypatch.setattr(manager, name, MagicMock())
    return manager


async def _run_child(manager, info, *, during=None, shared=None):
    """Exercise inheritance and teardown at the shared-start seam, without launching a child."""
    from kiro_crew.subagent_manager.turn_session import _start_session

    tiers = []

    class Started(Exception):
        pass

    async def start_shared(run, key, agent):
        if shared is not None:
            tiers.append(await shared(run))
        else:
            tiers.append(chat_sandbox_floor.session_tier("auto", key))
        raise Started

    async def inner(run, key):
        from kiro_crew import subagent_backend_guards as guards

        manager._create_shared_session = start_shared
        with pytest.MonkeyPatch.context() as patch:

            async def allowed(*args, **kwargs):
                return None

            async def no_price(*args, **kwargs):
                raise Started

            patch.setattr(guards, "check_start", allowed)
            patch.setattr(guards, "planned_host_backend", lambda *a: "")
            patch.setattr(manager, "_ensure_dedicated_start_priced", no_price)
            with pytest.raises(Started):
                await _start_session(
                    manager._run_events,
                    run,
                    key,
                    "",
                    parent_policy="",
                    extra_kwargs={},
                    use_session_sharing=True,
                )
        if during is not None:
            during()
        run.result = "done"

    manager._run_inner = inner
    manager._agents[info.id] = info
    manager._running_count += 1
    await asyncio.wait_for(manager._run(info), 30)
    return tiers


@pytest.mark.asyncio
async def test_a_finished_sub_agent_leaves_no_floor_and_a_continuation_inherits_again(monkeypatch):
    from kiro_crew.subagent import SubagentInfo

    chat = "dashboard:floorparent"
    await asyncio.to_thread(chat_sandbox_floor.save_floor, chat, "strict")
    manager = _sub_agents(monkeypatch)
    first = SubagentInfo(id="a1b2c3d4", task="t", parent_session_key=chat)
    assert await _run_child(manager, first) == ["strict"]
    assert chat_sandbox_floor.floor_for("subagent:a1b2c3d4") == ""

    again = SubagentInfo(
        id="b1b2c3d4", task="t", parent_session_key=chat, conversation_key="subagent:a1b2c3d4"
    )
    assert await _run_child(manager, again) == ["strict"]
    assert chat_sandbox_floor.floor_for("subagent:a1b2c3d4") == ""

    nested = SubagentInfo(id="c1b2c3d4", task="t", parent_session_key="subagent:a1b2c3d4")
    nested.root_session_key = chat
    assert await _run_child(manager, nested) == ["strict"]
    assert chat_sandbox_floor.floor_for(chat) == "strict"


@pytest.mark.asyncio
@pytest.mark.parametrize("arm", ["inherited-key", "companion"])
async def test_a_nested_run_of_a_finished_sub_agent_leaves_no_floor_behind(
    tmp_path, monkeypatch, arm
):
    from unittest.mock import patch

    from kiro_crew.subagent import SubagentInfo

    share_store(monkeypatch, _make_state(tmp_path))
    chat, parent = "dashboard:floorroot", "subagent:a1b2c3d4"
    await asyncio.to_thread(chat_sandbox_floor.save_floor, chat, "strict")
    manager, hosts = _sub_agents(monkeypatch), session_manager()
    await _run_child(manager, SubagentInfo(id="a1b2c3d4", task="t", parent_session_key=chat))

    class Runtime:
        def __init__(self, agent=None, **kwargs):
            self.sandbox_mode = kwargs.get("sandbox_mode", "auto")

        async def spawn(self, **kwargs):
            return None

        def is_alive(self):
            return True

    async def companion(run):
        return (await hosts.get_subagent_runtime(run.parent_session_key)).sandbox_mode

    def two(name):
        run = SubagentInfo(id=name, task="t", parent_session_key=parent)
        run.root_session_key = chat
        return run

    held = []

    def sibling_still_runs():
        manager._agents["e1b2c3d4"] = two("e1b2c3d4")
        held.append(chat_sandbox_floor.floor_for(parent))

    shared = companion if arm == "companion" else None
    with patch("kiro_crew.session._load_bg_runtime_types", return_value=(Runtime, OSError)):
        tiers = await _run_child(manager, two("c1b2c3d4"), during=sibling_still_runs, shared=shared)
        assert tiers == held == ["strict"]
        assert chat_sandbox_floor.floor_for(parent) == "strict"  # the sibling may start on it
        assert await _run_child(manager, two("e1b2c3d4"), shared=shared) == ["strict"]

    assert chat_sandbox_floor._FLOORS == {"dashboard_floorroot": "strict"}
    hosts._subagent_runtimes.clear()
    await hosts.close_all()


@pytest.mark.asyncio
@pytest.mark.parametrize("holder", ["continuation", "runtime"])
async def test_a_teardown_keeps_the_floor_of_a_conversation_still_in_use(monkeypatch, holder):
    from kiro_crew.subagent import SubagentInfo

    chat = "dashboard:floorparent"
    await asyncio.to_thread(chat_sandbox_floor.save_floor, chat, "strict")
    manager = _sub_agents(monkeypatch)

    def hold():
        if holder == "runtime":
            manager._sessions.session_keys.return_value = {"subagent:a1b2c3d4"}
            return
        manager._agents["b1b2c3d4"] = SubagentInfo(
            id="b1b2c3d4", task="t", conversation_key="subagent:a1b2c3d4"
        )

    first = SubagentInfo(id="a1b2c3d4", task="t", parent_session_key=chat)
    await _run_child(manager, first, during=hold)
    assert chat_sandbox_floor.floor_for("subagent:a1b2c3d4") == "strict"


@pytest.mark.asyncio
async def test_link_after_restore_before_factory_keeps_warmed_floor(tmp_path, monkeypatch):
    import threading

    from kiro_crew import execution_context
    from kiro_crew.dashboard import chat_persistence
    from kiro_crew.dashboard.transcript_binding import bind_transcript

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    state = _make_state(tmp_path / "sessions")
    share_store(monkeypatch, state)
    own, target = "dashboard:cold-link", "cron:late-link"
    await _strict_record(state, own)
    monkeypatch.setattr(chat_sandbox_floor, "_FLOORS", {})
    await chat_persistence.restore_open_slots_async(state)
    slot = state.get_or_create_slot(name="cold-link")
    entered, release = asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()
    read = execution_context.read_session_execution

    def parked(key):
        result = read(key)
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(10), "identity read never released"
        return result

    monkeypatch.setattr(execution_context, "read_session_execution", parked)
    manager = session_manager()
    task = asyncio.create_task(manager.get_or_create(target))
    try:
        await await_until(entered)
        slot.linked_session_key = target
        bind_transcript(state, slot)
    finally:
        release.set()
        provider, _, _ = await await_until(task)
        manager.release(target)
        await manager.close_all()
    assert provider.sandbox_mode == "strict"


@pytest.mark.asyncio
async def test_a_linked_floor_never_reads_as_none_while_it_is_saved(tmp_path, monkeypatch):
    """A start that reads the floor during the record's slow write still sees it."""
    from kiro_crew import atomic_write
    from kiro_crew.dashboard.transcript_binding import bind_transcript

    state = _make_state(tmp_path)
    share_store(monkeypatch, state)
    own, target = "dashboard:linked", "cron:busy-target"
    await _strict_record(state, own)
    slot = state.get_or_create_slot(name="linked")
    slot.linked_session_key = target
    bind_transcript(state, slot)
    seen = []
    write = atomic_write.atomic_write

    def observed(*args, **kwargs):
        seen.append(chat_sandbox_floor.session_tier("auto", target))
        return write(*args, **kwargs)

    monkeypatch.setattr(atomic_write, "atomic_write", observed)
    await chat_sandbox_floor.restore_saved_floor(target)
    assert seen == ["strict"]
    assert chat_sandbox_floor.read_floor(target) == "strict"


def _handoff_manager(monkeypatch, *, shared=False):
    """Real allocation/retirement, with inert processes and observable leases."""
    from dataclasses import replace
    from unittest.mock import AsyncMock

    from kiro_crew import session as session_module
    from kiro_crew import session_allocation
    from kiro_crew.metrics import sessions as metrics
    from kiro_crew.testing.ids import UNALLOCATABLE_PID

    manager = session_manager()
    providers, rows, killed = [], [], []
    factory = manager._provider_factory

    def make(key, **kwargs):
        provider = factory(key, **kwargs)
        provider._shared_runtime = shared
        provider._runtime_lease = None
        provider.work_scratch_dir = None
        provider.test_pid = UNALLOCATABLE_PID + len(providers)

        async def acquire():
            provider._runtime_lease = f"lease-{provider.test_pid}"

        async def release():
            provider._runtime_lease = None

        async def shutdown():
            await release()
            provider.is_alive.return_value = provider.is_process_alive.return_value = False

        provider.acquire_runtime_lease = AsyncMock(side_effect=acquire)
        provider.release_runtime_lease = AsyncMock(side_effect=release)
        provider.shutdown = AsyncMock(side_effect=shutdown)
        providers.append(provider)
        return provider

    service = manager._allocation_boundary()
    session_factory = service._deps.session_factory

    def make_row(**kwargs):
        row = session_factory(**kwargs)
        rows.append(row)
        return row

    service._deps = replace(service._deps, session_factory=make_row)
    monkeypatch.setattr(manager, "_provider_factory", make)
    monkeypatch.setattr(manager, "_schedule_replenish", lambda: None)
    monkeypatch.setattr(session_module, "_sync_kill_provider", killed.append)
    monkeypatch.setattr(session_allocation, "spawn_pid", lambda p: p.test_pid)
    monkeypatch.setattr(metrics, "_crumbs_enabled", lambda: True)
    return manager, providers, rows, killed


def _mapped_start_manager(monkeypatch):
    """Allocate native ids and accept loads, including an unused session's id."""
    from dataclasses import replace
    from types import SimpleNamespace
    from unittest.mock import Mock

    from kiro_crew.acp.types import ACP_BACKEND_KAS

    manager, providers, rows, _ = _handoff_manager(monkeypatch)
    allocation = manager._allocation_boundary()
    allocation._deps = replace(
        allocation._deps, is_acp_provider=lambda p: True, provider_label=lambda p: "kas"
    )
    original = manager._provider_factory
    attempts = []

    def factory(*args, **kwargs):
        provider = original(*args, **kwargs)
        provider.is_kas_backend = False
        provider._history_replay_needed = False
        provider.client = SimpleNamespace(
            _session_id=f"fresh-{len(providers)}", resumed=False, backend=ACP_BACKEND_KAS
        )

        def resume(sid):
            attempts.append(sid)
            provider.client.resumed = True
            provider.client._session_id = sid

        provider.client.set_resume_session_id = Mock(side_effect=resume)
        return provider

    monkeypatch.setattr(manager, "_provider_factory", factory)
    return manager, providers, rows, attempts


@pytest.mark.asyncio
@pytest.mark.parametrize("used", [False, True])
async def test_a_floor_recycle_keeps_only_a_used_sessions_resume_id(monkeypatch, used):
    from unittest.mock import AsyncMock, Mock

    from kiro_crew.session import FirstTurnState

    manager, providers, rows, attempts = _mapped_start_manager(monkeypatch)
    key = "dashboard:prewarmed-floor"
    clear_sid = Mock(wraps=manager._session_map.clear_sid)
    monkeypatch.setattr(manager._session_map, "clear_sid", clear_sid)
    try:
        first, _, _ = await manager.get_or_create(key, speculative=True)
        assert rows[0].first_turn is FirstTurnState.FRESH
        manager.release(key)
        if used:
            claimed, is_new, resumed = await manager.get_or_create(key)
            assert claimed is first and is_new and not resumed
            first.send = AsyncMock()
            await first.send("first turn")
            manager.release(key)
            assert rows[0].first_turn is FirstTurnState.NOTHING_ARMED
        chat_sandbox_floor.note_floor(key, "strict")
        second, is_new, resumed = await manager.get_or_create(key)
        if used:
            clear_sid.assert_not_called()
        else:
            clear_sid.assert_called_once_with(key)
        assert attempts == (["fresh-1"] if used else [])
        assert second is providers[1] and second.sandbox_mode == "strict"
        assert is_new is True and resumed is used
        assert manager._session_map.get(key) == ("fresh-1" if used else "fresh-2")
        first.shutdown.assert_awaited_once()
        manager.release(key)
    finally:
        await manager.close_all()


@pytest.mark.asyncio
@pytest.mark.parametrize("shared", [False, True])
@pytest.mark.parametrize("at", ["pool", "start", "record"])
async def test_new_provider_handoff_rechecks_the_current_floor(monkeypatch, at, shared):
    from unittest.mock import AsyncMock

    from kiro_crew import session_allocation
    from kiro_crew.metrics import sessions as metrics
    from kiro_crew.session_allocation_parts import get_or_create as allocation
    from kiro_crew.session_lifecycle_parts.parked_queue import _park_queue, take_parked_queue

    key = "dashboard:handoff"
    manager, providers, rows, killed = _handoff_manager(monkeypatch, shared=shared)
    decisions = []
    monkeypatch.setattr(manager, "_record_pool_decision", lambda why, key: decisions.append(why))
    entry = ("queued-turn", "follow up", {})
    _park_queue(manager, key, (entry,))
    original = manager._provider_factory

    async def raise_floor():
        await asyncio.to_thread(chat_sandbox_floor.save_floor, key, "strict")

    def factory(*args, **kwargs):
        provider = original(*args, **kwargs)
        if at == "start" and len(providers) == 1:
            provider.start.side_effect = raise_floor
        return provider

    monkeypatch.setattr(manager, "_provider_factory", factory)
    if at == "pool":
        monkeypatch.setattr(allocation.background_tasks, "jobs_need_cold_start", lambda *a: False)
        pooled = original(key)

        async def claim(*args):
            await raise_floor()
            return pooled

        monkeypatch.setattr(manager._pool, "_pool_size", 1)
        monkeypatch.setattr(manager, "_drain_and_claim", AsyncMock(side_effect=claim))
    elif at == "record":
        record = session_allocation.record_session_started

        async def recorded(*args):
            await record(*args)
            await raise_floor()

        monkeypatch.setattr(session_allocation, "record_session_started", recorded)
    try:
        provider, _, _ = await manager.get_or_create(key)
        if at == "pool":
            assert manager._drain_and_claim.await_count == 1, decisions
        assert provider.sandbox_mode == "strict"
        assert providers == [rows[0].provider, provider]
        assert manager.get_provider(key) is provider
        assert manager.session_keys() == {key}
        providers[0].shutdown.assert_awaited_once()
        assert killed == ([] if shared else [providers[0]])
        assert providers[0]._runtime_lease is None
        assert rows[0].semaphore._value == 1
        assert rows[0].turn_owner is None
        assert not manager._allocation_boundary()._starting_pids
        assert list(rows[-1].queue) == [entry]
        assert take_parked_queue(key) == ()
        assert len(list(metrics._crumb_dir().glob("*.json"))) == 1
        manager.release(key)
        assert rows[-1].semaphore._value == 1
    finally:
        await manager.close_all()
    assert all(p._runtime_lease is None for p in providers)
    assert not list(metrics._crumb_dir().glob("*.json"))


@pytest.mark.asyncio
async def test_new_provider_handoff_bounds_repeated_floor_raises(monkeypatch):
    from kiro_crew import session as session_module
    from kiro_crew.metrics import sessions as metrics
    from kiro_crew.session_lifecycle_parts.parked_queue import _park_queue, take_parked_queue

    monkeypatch.setattr(session_module, "_WON_RACE_MAX_RETRIES", 1)
    manager, providers, rows, killed = _handoff_manager(monkeypatch)
    key = "dashboard:bounded-handoff"
    entry = ("queued-turn", "follow up", {})
    _park_queue(manager, key, (entry,))
    original = manager._provider_factory
    floors = iter(("cc", "strict"))

    def factory(*args, **kwargs):
        provider = original(*args, **kwargs)

        async def raise_floor():
            await asyncio.to_thread(chat_sandbox_floor.save_floor, key, next(floors))

        provider.start.side_effect = raise_floor
        return provider

    monkeypatch.setattr(manager, "_provider_factory", factory)
    try:
        with pytest.raises(RuntimeError, match="sandbox floor.*1.*retries"):
            await manager.get_or_create(key)
        assert len(providers) == len(rows) == 2
        assert killed == providers
        assert not manager.session_keys()
        assert not manager._allocation_boundary()._starting_pids
        assert not manager._allocation_boundary()._allocation_reservations
        assert not manager._lifecycle_boundary().state.orphaned_holders
        assert take_parked_queue(key) == (entry,)
        for provider, row in zip(providers, rows):
            provider.shutdown.assert_awaited_once()
            assert provider._runtime_lease is None
            assert row.semaphore._value == 1
            assert row.turn_owner is None
        assert not list(metrics._crumb_dir().glob("*.json"))
    finally:
        await manager.close_all()


@pytest.mark.asyncio
async def test_new_provider_handoff_ignores_an_unrelated_floor(monkeypatch):
    manager, providers, rows, killed = _handoff_manager(monkeypatch)
    original = manager._provider_factory

    def factory(*args, **kwargs):
        provider = original(*args, **kwargs)

        async def raise_other_floor():
            await asyncio.to_thread(chat_sandbox_floor.save_floor, "dashboard:other", "strict")

        provider.start.side_effect = raise_other_floor
        return provider

    monkeypatch.setattr(manager, "_provider_factory", factory)
    try:
        provider, _, _ = await manager.get_or_create("dashboard:unchanged")
        assert provider.sandbox_mode == "auto"
        assert providers == [provider]
        assert not killed
        provider.shutdown.assert_not_awaited()
        manager.release("dashboard:unchanged")
        assert rows[0].semaphore._value == 1
    finally:
        await manager.close_all()
    provider.shutdown.assert_awaited_once()
    assert provider._runtime_lease is None


@pytest.mark.asyncio
@pytest.mark.parametrize("deferred", [False, True])
async def test_new_provider_handoff_drops_only_its_unused_resume_id(
    tmp_path, monkeypatch, deferred
):
    from dataclasses import replace
    from types import SimpleNamespace
    from unittest.mock import Mock

    from kiro_crew.acp.types import ACP_BACKEND_KAS, ACP_BACKEND_KIRO, PROVIDER_LABEL_DEFAULT
    from kiro_crew.session import FirstTurnState

    manager, providers, rows, killed = _handoff_manager(monkeypatch)
    service = manager._allocation_boundary()
    label = PROVIDER_LABEL_DEFAULT if deferred else "kas"
    service._deps = replace(
        service._deps, is_acp_provider=lambda p: True, provider_label=lambda p: label
    )
    key, previous = "dashboard:unused-handoff", "saved-conversation"
    if deferred:
        (tmp_path / f"{previous}.json").write_text("{}", encoding="utf-8")
        (tmp_path / f"{previous}.jsonl").write_text(
            '{"role":"user","content":"prior history"}\n', encoding="utf-8"
        )
        monkeypatch.setattr("kiro_crew.session_map._kiro_sessions_dir", lambda: tmp_path)
        manager._session_map.set(key, previous, provider=label, cwd="/ws", kas_memory="off")
    original = manager._provider_factory
    attempts = []

    def factory(*args, **kwargs):
        provider = original(*args, **kwargs)
        first = len(providers) == 1
        provider.is_kas_backend = False
        provider._history_replay_needed = deferred and first
        provider.defer_replay_sid_promotion = deferred
        provider.client = SimpleNamespace(
            _session_id=f"fresh-{len(providers)}",
            resumed=False,
            backend=ACP_BACKEND_KIRO if deferred else ACP_BACKEND_KAS,
        )

        def resume(sid):
            attempts.append(sid)
            if not first:
                provider.client.resumed = True
                provider.client._session_id = sid

        provider.client.set_resume_session_id = Mock(side_effect=resume)

        async def start():
            if first:
                await asyncio.to_thread(chat_sandbox_floor.save_floor, key, "strict")

        provider.start.side_effect = start
        return provider

    monkeypatch.setattr(manager, "_provider_factory", factory)
    try:
        provider, is_new, resumed = await manager.get_or_create(key)
        assert attempts == ([previous, previous] if deferred else [])
        assert is_new and resumed is deferred
        assert len(providers) == 2 and provider.sandbox_mode == "strict"
        assert rows[0].first_turn is FirstTurnState.FRESH
        providers[0].shutdown.assert_awaited_once()
        assert manager._session_map.get(key) == (previous if deferred else "fresh-2")
        assert manager.allocation_predecessor(key) == (previous if deferred else "fresh-1")
        assert not manager.consume_replay_suppression(key)
        manager.release(key)
    finally:
        await manager.close_all()


@pytest.mark.asyncio
async def test_new_provider_handoff_keeps_the_resumed_conversation(monkeypatch):
    from dataclasses import replace
    from types import SimpleNamespace
    from unittest.mock import Mock

    from kiro_crew.acp.types import ACP_BACKEND_CLAUDE

    manager, providers, rows, killed = _handoff_manager(monkeypatch)
    service = manager._allocation_boundary()
    label = service._deps.constants.provider_label_claude
    service._deps = replace(
        service._deps, is_acp_provider=lambda p: True, provider_label=lambda p: label
    )
    key, sid = "dashboard:resume-handoff", "saved-conversation"
    manager._session_map.set(key, sid, provider=label, cwd="/ws", kas_memory="off")
    original = manager._provider_factory

    def factory(*args, **kwargs):
        provider = original(*args, **kwargs)
        provider.session_id = sid
        provider.is_kas_backend = False
        provider.client = SimpleNamespace(
            _session_id=sid,
            resumed=True,
            backend=ACP_BACKEND_CLAUDE,
            set_resume_session_id=Mock(),
        )

        async def raise_floor():
            await asyncio.to_thread(chat_sandbox_floor.save_floor, key, "strict")

        provider.start.side_effect = raise_floor
        return provider

    monkeypatch.setattr(manager, "_provider_factory", factory)
    try:
        provider, _, resumed = await manager.get_or_create(key)
        assert resumed is True
        assert provider.sandbox_mode == "strict"
        assert len(providers) == 2
        for candidate in providers:
            candidate.client.set_resume_session_id.assert_called_once_with(sid)
        assert manager._session_map.get(key) == sid
        providers[0].shutdown.assert_awaited_once()
        manager.release(key)
    finally:
        await manager.close_all()


@pytest.mark.asyncio
@pytest.mark.parametrize("at", ["create", "model"])
async def test_task_provider_handoff_rechecks_the_current_floor(monkeypatch, at):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from kiro_crew import session as session_module
    from kiro_crew import session_allocation

    manager, providers, rows, killed = _handoff_manager(monkeypatch, shared=True)
    key = "dashboard:task-handoff"
    handle = SimpleNamespace(kas_memory_mode="off")

    async def raise_floor():
        await asyncio.to_thread(chat_sandbox_floor.save_floor, key, "strict")

    async def create(**kwargs):
        if at == "create":
            await raise_floor()
        return handle

    runtime = SimpleNamespace(
        sandbox_mode="auto", acp_backend="", create_session=AsyncMock(side_effect=create)
    )

    def wrap(handle, runtime, **kwargs):
        provider = manager._provider_factory(key)
        provider.sandbox_mode = runtime.sandbox_mode
        return provider

    async def model(*args):
        if at == "model":
            await raise_floor()

    monkeypatch.setattr(manager, "_bg_backend_supports_runtime", lambda: True)
    monkeypatch.setattr(session_module, "_load_acp_session_provider_type", lambda: wrap)
    monkeypatch.setattr(
        session_allocation, "serve_kiro_cli_default_model", AsyncMock(side_effect=model)
    )
    try:
        provider, _, _ = await manager.open_task_session("dashboard:host", key, runtime=runtime)
        assert provider.sandbox_mode == "strict"
        assert len(providers) == 2
        providers[0].shutdown.assert_awaited_once()
        assert not killed
        assert providers[0]._runtime_lease is None
        assert rows[0].semaphore._value == 1
        assert manager.session_keys() == {key}
        manager.release(key)
        assert rows[-1].semaphore._value == 1
    finally:
        await manager.close_all()


@pytest.mark.asyncio
@pytest.mark.parametrize("floor", ["", "strict"])
async def test_try_acquire_refuses_only_a_chat_floor_raise(monkeypatch, floor):
    manager, providers, rows, killed = _handoff_manager(monkeypatch)
    key = "dashboard:compact-floor"
    try:
        provider, _, _ = await manager.get_or_create(key)
        manager.release(key)
        assert manager.is_retiring(key) is False
        manager._cfg.agent.sandbox = "strict"
        if floor:
            await asyncio.to_thread(chat_sandbox_floor.save_floor, key, floor)
        assert manager.is_retiring(key) is bool(floor)
        assert manager.is_retiring("dashboard:other") is False
        acquired = await manager.try_acquire(key)
        assert acquired is (not bool(floor))
        assert manager.get_provider(key) is provider
        assert rows[0].semaphore.locked() is acquired
        assert not killed
        provider.shutdown.assert_not_awaited()
        if acquired:
            manager.release(key)
        replacement, _, _ = await manager.get_or_create(key)
        assert manager.is_retiring(key) is False
        assert replacement is not provider
        assert replacement.sandbox_mode == "strict"
        manager.release(key)
    finally:
        await manager.close_all()


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["save", "restore", "failed-publish"])
async def test_a_disk_refresh_preserves_a_floor_noted_during_io(tmp_path, monkeypatch, operation):
    import threading

    from kiro_crew import atomic_write
    from kiro_crew.dashboard.transcript_binding import bind_transcript

    state = _make_state(tmp_path)
    share_store(monkeypatch, state)
    own, target = "dashboard:late-source", "cron:refresh-target"
    await asyncio.to_thread(chat_sandbox_floor.save_floor, own, "strict")
    await asyncio.to_thread(chat_sandbox_floor.save_floor, target, "standard")
    slot = state.get_or_create_slot(name="late-source")
    entered, release = asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()
    cache = chat_sandbox_floor._cache_floor
    observed = []

    def parked(key, floor):
        worker_target = key == chat_sandbox_floor._key(target) and not (
            threading.current_thread() is threading.main_thread()
        )
        if worker_target:
            loop.call_soon_threadsafe(entered.set)
            assert release.wait(30), "cache publication never released"
        cache(key, floor)
        if worker_target:
            observed.append(chat_sandbox_floor.floor_for(target))

    publish = atomic_write.publish_replacement

    def fail(staged, path, **kwargs):
        if path == chat_sandbox_floor.floor_path(target):
            raise OSError("floor publish failed")
        return publish(staged, path, **kwargs)

    monkeypatch.setattr(chat_sandbox_floor, "_cache_floor", parked)
    if operation == "failed-publish":
        monkeypatch.setattr(atomic_write, "publish_replacement", fail)
    task = asyncio.create_task(
        chat_sandbox_floor.restore_saved_floor(target)
        if operation == "restore"
        else asyncio.to_thread(chat_sandbox_floor.save_floor, target, "cc")
    )
    try:
        await await_until(entered)
        slot.linked_session_key = target
        bind_transcript(state, slot)
        assert chat_sandbox_floor.floor_for(target) == "strict"
    finally:
        release.set()
        if operation == "failed-publish":
            with pytest.raises(OSError, match="floor publish failed"):
                await await_until(task)
        else:
            result = await await_until(task)
    assert observed and set(observed) == {"strict"}
    assert chat_sandbox_floor.floor_for(target) == "strict"
    if operation == "save":
        assert result == chat_sandbox_floor.floor_for(target)


@pytest.mark.asyncio
async def test_cancelled_final_recycle_settles_the_claimants_permit(monkeypatch):
    from kiro_crew.session_allocation_parts.handoff import retire_below_floor
    from kiro_crew.testing.wait import until_parked

    manager, providers, rows, killed = _handoff_manager(monkeypatch)
    service = manager._allocation_boundary()
    key = "dashboard:cancelled-handoff"
    claimed, recycle, checkpoint = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def claim():
        await manager.get_or_create(key)
        chat_sandbox_floor.note_floor(key, "strict")
        claimed.set()
        await await_until(recycle)
        await retire_below_floor(service, key, rows[0], 0, resumed=False)

    task = asyncio.create_task(claim())
    try:
        await await_until(claimed)
        assert rows[0].turn_owner is task
        async with service._lock:
            recycle.set()
            await until_parked(service._lock)
            task.cancel()
            asyncio.get_running_loop().call_soon(checkpoint.set)
            await await_until(checkpoint)
        with pytest.raises(asyncio.CancelledError):
            await await_until(task)
        assert key not in manager.session_keys()
        assert rows[0].semaphore._value == 1
        assert rows[0].turn_owner is None
        assert not manager._lifecycle_boundary().state.orphaned_holders
        providers[0].shutdown.assert_awaited_once()
        assert killed == [providers[0]]
        assert providers[0]._runtime_lease is None
    finally:
        recycle.set()
        if not task.done():
            task.cancel()
            await await_until(asyncio.gather(task, return_exceptions=True))
        await manager.close_all()
