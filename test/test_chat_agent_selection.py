"""Discovery cannot change the namespace selected by an existing conversation.

Failed and rebound switches are in ``test_chat_agent_selection_switch_rollback.py``, member
memory binding in ``test_chat_agent_selection_member_binding.py``, shared state in
``chat_agent_selection_helpers.py``.
"""

from __future__ import annotations

import asyncio
import threading
from dataclasses import replace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_agent_selection_helpers import (
    TEMPLATE,
    _finished,
    _signalled,
    _template_chat,
    _turn_state,
)
from chat_test_helpers import _make_app_with_agent_routes, drain_background_tasks
from dashboard_owner_helpers import as_owner
from test_members_dm_thread import _make_members_app

from kiro_crew.agent_discovery import AgentInfo
from kiro_crew.config import live
from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig, resolve_agent_bindings
from kiro_crew.dashboard import chat_handlers, chat_runner
from kiro_crew.dashboard.chat_persistence import _apply_recent_session, _rehydrate_slot_from_history
from kiro_crew.dashboard.handlers import agents
from kiro_crew.execution_context import read_session_execution
from kiro_crew.member_memory_auth import read_private_session_store
from kiro_crew.memory_stores import UnknownMemoryStore, provision_member_memory
from kiro_crew.providers.base import EVENT_AGENT_SWITCHED, EVENT_COMPLETE, LLMEvent
from kiro_crew.session_agent_selection import (
    record_agent_selection,
    resolve_session_agent_bindings,
    session_agent_selection_kind,
)
from kiro_crew.testing.wait import await_until, default_timeout


def test_global_session_binding_matches_equivalent_alias(monkeypatch):
    from kiro_crew import execution_context, session_agent_selection

    cfg = KiroCrewConfig()
    cfg.agents = {
        "original": KiroCrewAgentConfig(kiro_agent="kirocrew"),
        "equivalent": KiroCrewAgentConfig(kiro_agent="kirocrew"),
    }
    cfg.default_agent = "original"
    captured = execution_context.ExecutionContext(
        None,
        execution_context.MemoryStoreRef("default"),
        "member",
        "kirocrew",
        selection_name="original",
    )
    monkeypatch.setattr(
        session_agent_selection,
        "read_session_execution",
        lambda _, *, repair_project=None: captured,
    )
    stored = resolve_session_agent_bindings(
        resolve_agent_bindings, cfg, "dashboard:global-alias", "original"
    )
    requested = resolve_agent_bindings(cfg, "equivalent")
    assert requested.requested_resolved
    assert stored.same_dispatch_binding(requested)
    assert stored.memory_store_name == "default"
    assert stored.execution_context is captured
    assert not stored.same_dispatch_binding(replace(requested, memory_store_name="other-store"))


@pytest.fixture
def pruned_marker(monkeypatch):
    monkeypatch.setattr(
        "kiro_crew.crewmate_prune_migration.removed_crewmate_names",
        lambda: frozenset({"synced-agent"}),
    )


def _pruned_crewmate_record(execution_context, *, store="default", member_id=None):
    return execution_context.ExecutionContext(
        member_id,
        execution_context.MemoryStoreRef(store, member_id),
        "member",
        "synced-agent",
        selection_name="synced-agent",
    )


def test_resume_after_crewmate_prune_resolves_installed_agent(monkeypatch, pruned_marker):
    """A chat bound to a sync-generated crewmate stays resumable after the prune.

    The startup prune deletes the crewmate's ``config.agents`` row but leaves the
    agent installed. The chat's record still says ``member``, and a member
    selection never takes the installed-agent lookup, so without the fallback
    every resumed turn is refused with "Crew Member ... is unavailable".
    """
    from kiro_crew import execution_context, session_agent_selection

    cfg = KiroCrewConfig()
    cfg.agents = {"kirocrew": KiroCrewAgentConfig(kiro_agent="kirocrew")}
    cfg.default_agent = "kirocrew"
    record = _pruned_crewmate_record(execution_context)
    monkeypatch.setattr(
        session_agent_selection, "read_session_execution", lambda _, *, repair_project=None: record
    )
    monkeypatch.setattr(
        "kiro_crew.config.loader._materialized_kiro_agent",
        lambda name, project_dir=None: name if name == "synced-agent" else "",
    )

    bindings = resolve_session_agent_bindings(
        resolve_agent_bindings, cfg, "dashboard:pruned", "synced-agent"
    )

    assert bindings.requested_resolved
    assert bindings.kiro_agent == "synced-agent"
    assert bindings.memory_store_name == "default"
    assert bindings.selection_kind == "template"
    assert bindings.execution_context == replace(record, selection_kind="template")


@pytest.mark.parametrize(
    "store, member_id",
    [("private-store", None), ("member-store", "member-1")],
)
def test_resume_after_crewmate_prune_keeps_refusing_owned_members(
    monkeypatch, pruned_marker, store, member_id
):
    """Only the identity-less, Global-store shape the prune removes falls back."""
    from kiro_crew import execution_context, session_agent_selection

    cfg = KiroCrewConfig()
    cfg.agents = {"kirocrew": KiroCrewAgentConfig(kiro_agent="kirocrew")}
    cfg.default_agent = "kirocrew"
    record = _pruned_crewmate_record(execution_context, store=store, member_id=member_id)
    monkeypatch.setattr(
        session_agent_selection, "read_session_execution", lambda _, *, repair_project=None: record
    )
    monkeypatch.setattr(
        "kiro_crew.config.loader._materialized_kiro_agent",
        lambda name, project_dir=None: name if name == "synced-agent" else "",
    )

    bindings = resolve_session_agent_bindings(
        resolve_agent_bindings, cfg, "dashboard:owned", "synced-agent"
    )

    assert not bindings.requested_resolved


def test_resume_after_crewmate_prune_refuses_uninstalled_agent(monkeypatch, pruned_marker):
    """The fallback reaches only an agent that is still installed."""
    from kiro_crew import execution_context, session_agent_selection

    cfg = KiroCrewConfig()
    cfg.agents = {"kirocrew": KiroCrewAgentConfig(kiro_agent="kirocrew")}
    cfg.default_agent = "kirocrew"
    record = _pruned_crewmate_record(execution_context)
    monkeypatch.setattr(
        session_agent_selection, "read_session_execution", lambda _, *, repair_project=None: record
    )
    monkeypatch.setattr(
        "kiro_crew.config.loader._materialized_kiro_agent", lambda name, project_dir=None: ""
    )

    bindings = resolve_session_agent_bindings(
        resolve_agent_bindings, cfg, "dashboard:gone", "synced-agent"
    )

    assert not bindings.requested_resolved


def _record_store(monkeypatch, record):
    """Route the session record through one in-memory cell, read and write alike."""
    from kiro_crew import session_agent_selection

    cell = {"record": record}
    monkeypatch.setattr(
        session_agent_selection,
        "read_session_execution",
        lambda _, *, repair_project=None: cell["record"],
    )

    def _bind(_key, execution, **_kwargs):
        cell["record"] = execution

    monkeypatch.setattr(session_agent_selection, "bind_session_execution", _bind)
    return cell


def test_provider_agent_switch_on_an_ordinary_chat_resolves_next_turn(monkeypatch):
    """`/agent <name>` on an ordinary chat must still resolve on the turn after.

    The chat records kind ``member``, but kiro-cli's switch names a TEMPLATE under
    ``~/.kiro/agents``. Keeping kind ``member`` would resolve it where it does not exist.
    """
    from kiro_crew import execution_context, session_agent_selection

    cfg = KiroCrewConfig()
    cfg.agents = {"default": KiroCrewAgentConfig(kiro_agent="kirocrew")}
    cfg.default_agent = "default"
    cell = _record_store(
        monkeypatch,
        execution_context.ExecutionContext(
            None,
            execution_context.MemoryStoreRef("default"),
            "member",
            "kirocrew",
            selection_name="default",
        ),
    )
    monkeypatch.setattr(
        "kiro_crew.config.loader._materialized_kiro_agent",
        lambda name, project_dir=None: name if name in ("kirocrew", "fable") else "",
    )

    session_agent_selection.record_provider_agent_switch(
        cfg, "dashboard:switch", "default", "fable", None
    )

    assert cell["record"].selection_kind == "template"
    assert cell["record"].selection_name == "fable"
    assert cell["record"].store.store_id == "default"
    bindings = resolve_session_agent_bindings(
        resolve_agent_bindings, cfg, "dashboard:switch", "fable"
    )
    assert bindings.requested_resolved
    assert bindings.kiro_agent == "fable"
    assert bindings.memory_store_name == "default"


@pytest.mark.parametrize("builtin", ["kiro_default", "kiro_guide", "kiro_planner"])
def test_provider_agent_switch_to_a_kiro_cli_builtin_resolves_next_turn(monkeypatch, builtin):
    """`/agent kiro_planner` (or `/plan`) must survive being recorded.

    kiro-cli's built-in agents live in its binary, so no agents directory holds a
    spec for them and the materialized-agent scan never lists them. The switch was
    refused while being recorded: kiro-cli had already moved the session, the turn
    errored, and the chat restarted on the agent it had before.
    """
    from kiro_crew import execution_context, session_agent_selection
    from kiro_crew.config import loader

    cfg = KiroCrewConfig()
    cfg.agents = {"default": KiroCrewAgentConfig(kiro_agent="kirocrew")}
    cfg.default_agent = "default"
    cell = _record_store(
        monkeypatch,
        execution_context.ExecutionContext(
            None,
            execution_context.MemoryStoreRef("default"),
            "member",
            "kirocrew",
            selection_name="default",
        ),
    )
    # A warm snapshot that lists nothing: no spec file declares a built-in.
    monkeypatch.setattr(loader, "_MATERIALIZED_AGENTS", frozenset({"kirocrew"}))
    monkeypatch.setattr(loader, "_MATERIALIZED_AGENTS_READY", True)

    session_agent_selection.record_provider_agent_switch(
        cfg, "dashboard:builtin", "default", builtin, None
    )

    assert cell["record"].selection_kind == "template"
    assert cell["record"].template_id == builtin
    assert cell["record"].store.store_id == "default"
    bindings = resolve_session_agent_bindings(
        resolve_agent_bindings, cfg, "dashboard:builtin", builtin
    )
    assert bindings.requested_resolved
    assert bindings.kiro_agent == builtin
    assert bindings.memory_store_name == "default"


@pytest.mark.parametrize("name", ["kiro_nonexistent", "kiro_help"])
def test_unknown_agent_without_a_spec_is_still_unresolved(monkeypatch, name):
    """The built-in carve-out names kiro-cli's ACP agents only, not any spec-less name.

    ``kiro_help`` is a TUI-only built-in: ``kiro-cli acp --agent kiro_help`` starts
    ``kiro_default``, so resolving it would record an agent that never runs.
    """
    from kiro_crew.config import loader

    cfg = KiroCrewConfig()
    cfg.agents = {"default": KiroCrewAgentConfig(kiro_agent="kirocrew")}
    cfg.default_agent = "default"
    monkeypatch.setattr(loader, "_MATERIALIZED_AGENTS", frozenset({"kirocrew"}))
    monkeypatch.setattr(loader, "_MATERIALIZED_AGENTS_READY", True)

    bindings = resolve_agent_bindings(cfg, name, selection_kind="template")

    assert not bindings.requested_resolved


def test_provider_agent_switch_keeps_a_members_own_selection(monkeypatch):
    """A session owned by a member keeps its member selection through a switch.

    Only the template changes; the member, its name and its kind are the owner's.
    """
    from kiro_crew import execution_context, session_agent_selection

    cfg = KiroCrewConfig()
    cfg.agents = {"radar": KiroCrewAgentConfig(kiro_agent="kirocrew")}
    cfg.default_agent = "radar"
    cell = _record_store(
        monkeypatch,
        execution_context.ExecutionContext(
            "member-1",
            execution_context.MemoryStoreRef("radar-store", "member-1"),
            "member",
            "kirocrew",
            selection_name="radar",
        ),
    )
    monkeypatch.setattr(
        "kiro_crew.config.loader._materialized_kiro_agent",
        lambda name, project_dir=None: name if name == "fable" else "",
    )

    session_agent_selection.record_provider_agent_switch(
        cfg, "dashboard:member", "radar", "fable", None
    )

    assert cell["record"].member_id == "member-1"
    assert cell["record"].selection_kind == "member"
    assert cell["record"].selection_name == "radar"
    assert cell["record"].template_id == "fable"


@pytest.mark.asyncio
async def test_slot_create_cannot_overwrite_later_same_name_member(tmp_path, monkeypatch):
    """A delayed template create cannot replace an explicit member selection."""
    cfg = KiroCrewConfig.load()
    assert TEMPLATE not in cfg.agents
    cfg.save()
    monkeypatch.setattr(
        "kiro_crew.config.loader._materialized_kiro_agent",
        lambda name, project_dir=None: TEMPLATE if name == TEMPLATE else "",
    )
    monkeypatch.setattr(
        agents,
        "list_agents",
        lambda: [
            AgentInfo(
                name=TEMPLATE,
                filename=f"{TEMPLATE}.json",
                description="",
                model="auto",
                source="builtin",
            )
        ],
    )
    state = _turn_state(tmp_path, monkeypatch)
    state.sessions.reset = AsyncMock(return_value=True)
    monkeypatch.setattr("kiro_crew.llm_helpers._slot_switch_session_locks", {})
    key = "dashboard:create-owner-race"
    writer_started, release_writer, writer_finished = (threading.Event() for _ in range(3))
    later_lock_attempted = asyncio.Event()
    publications = {}
    get_or_create = state.get_or_create_slot

    class ObservedSlotLock(asyncio.Lock):
        async def acquire(self):
            if writer_started.is_set():
                later_lock_attempted.set()
            return await super().acquire()

    def create_with_observed_lock(*args, **kwargs):
        slot = get_or_create(*args, **kwargs)
        slot._lock = ObservedSlotLock()
        return slot

    def gated_publication(session_key, agent_name, bindings, **kwargs):
        assert session_key == key
        assert kwargs.get("replace") is True
        kind = bindings.selection_kind
        try:
            if kind == "template":
                writer_started.set()
                assert release_writer.wait(
                    default_timeout()
                ), "Template create writer was not released"
            change = record_agent_selection(session_key, agent_name, bindings, **kwargs)
            assert change is not None
            publications[kind] = change[1]
            return change
        finally:
            if kind == "template":
                writer_finished.set()

    monkeypatch.setattr(state, "get_or_create_slot", create_with_observed_lock)
    monkeypatch.setattr(chat_handlers, "record_agent_selection", gated_publication)
    app = _make_app_with_agent_routes(state)
    app.router.add_post("/api/agents/sync", agents.api_kirocrew_agents_sync)
    async with TestClient(TestServer(as_owner(app))) as client:
        create_task = asyncio.create_task(
            client.post("/api/chat/slots", json={"name": "create-owner-race", "agent": TEMPLATE})
        )
        later_task = None
        try:
            await _signalled(writer_started, "the gated writer starting")
            slot = state._slots["create-owner-race"]
            creation_agent, creation_project = slot.agent, slot.project
            create_holds_lock = slot._lock.locked()
            response = await _finished(
                client.post("/api/agents/sync", json={}), "the request's response"
            )
            assert response.status == 200, await response.text()
            assert TEMPLATE in (await response.json())["synced"]

            def opt_in():
                cfg = KiroCrewConfig.load()
                assert cfg.agents[TEMPLATE].memory_store == "default"
                store = provision_member_memory(cfg, TEMPLATE)
                cfg.save()
                return store

            private_store = await asyncio.to_thread(opt_in)

            later_task = asyncio.create_task(
                client.post(f"/api/chat/slots/{slot.key}/agent", json={"agent": TEMPLATE})
            )
            await await_until(later_lock_attempted, what="the later request's lock attempt")
            if not create_holds_lock:
                # Prove the actual overwrite on the unlocked handler. A fixed
                # create may serialize B; do not require B to finish then.
                later_response = await await_until(later_task, what="the later request")
                assert later_response.status == 200, await later_response.text()
                assert slot.agent == creation_agent
                assert slot.agent is not creation_agent
                assert slot.project == creation_project
                assert (
                    await asyncio.to_thread(session_agent_selection_kind, key, TEMPLATE) == "member"
                )
            release_writer.set()
            responses = await await_until(
                asyncio.gather(create_task, later_task), what="the tasks settling"
            )
            assert [response.status for response in responses] == [200, 200]
            await _signalled(writer_finished, "the gated writer finishing")
            assert slot.agent == creation_agent == TEMPLATE
            assert slot.project == creation_project
            assert slot.memory_store == private_store

            def final_selection():
                return read_session_execution(key).to_record()

            selected = await _finished(
                asyncio.to_thread(final_selection), "final_selection off the loop"
            )
            assert selected == publications["member"], {
                "selected": selected,
                "publications": publications,
                "create_status": responses[0].status,
                "later_status": responses[1].status,
            }
        finally:
            release_writer.set()
            tasks = [task for task in (create_task, later_task) if task is not None]
            try:
                for task in tasks:
                    if not task.done():
                        task.cancel()
                await await_until(
                    asyncio.gather(*tasks, return_exceptions=True), what="the tasks settling"
                )
            finally:
                if writer_started.is_set():
                    await _signalled(writer_finished, "the gated writer finishing")
                await _finished(drain_background_tasks(state), "the background tasks draining")


@pytest.mark.asyncio
async def test_slot_create_can_replace_existing_protected_history_selection(tmp_path, monkeypatch):
    state, slot, _ = await _finished(
        _template_chat(tmp_path, monkeypatch), "the template chat setup"
    )
    key = "dashboard:template-chat"
    later_agent = "kirocrew-worker"
    monkeypatch.setattr(
        "kiro_crew.config.loader._materialized_kiro_agent",
        lambda name, project_dir=None: name if name in (TEMPLATE, later_agent) else "",
    )
    assert await asyncio.to_thread(session_agent_selection_kind, key, TEMPLATE) == "template"
    state._slots.pop(slot.key)
    async with TestClient(TestServer(as_owner(_make_app_with_agent_routes(state)))) as client:
        response = await _finished(
            client.post("/api/chat/slots", json={"name": slot.key, "agent": later_agent}),
            "the request's response",
        )
        assert response.status == 200, await response.text()
    assert state._slots[slot.key].agent == later_agent
    assert await asyncio.to_thread(session_agent_selection_kind, key, later_agent) == "template"
    assert await asyncio.to_thread(read_private_session_store, key) is None
    await _finished(drain_background_tasks(state), "the background tasks draining")


@pytest.mark.asyncio
@pytest.mark.parametrize("restore", ["live", "open", "recent", "resume"])
async def test_discovery_keeps_existing_template_conversation(tmp_path, monkeypatch, restore):
    state, slot, private_store = await _template_chat(tmp_path, monkeypatch)
    if restore != "live":
        state = _turn_state(tmp_path, monkeypatch)
        if restore == "open":
            slot = _rehydrate_slot_from_history(state, "template-chat")
        elif restore == "recent":
            key = "dashboard:template-chat"
            _apply_recent_session(
                state,
                key,
                "template-chat",
                {},
                state.conversation_log.get_metadata(key),
                state.conversation_log._read_messages(key),
                conv_log=state.conversation_log,
                kiro_model_map={},
                restore_cfg=KiroCrewConfig.load(),
            )
            slot = state._slots["template-chat"]
        else:
            async with TestClient(
                TestServer(as_owner(_make_app_with_agent_routes(state)))
            ) as client:
                response = await client.post(
                    "/api/chat/slots/template-chat/resume",
                    json={"key": "dashboard:template-chat"},
                )
                assert response.status == 200, await response.text()
            slot = state._slots["template-chat"]
        assert slot is not None
    state.sessions.get_or_create.reset_mock()
    state.sessions.record_failure.reset_mock()
    state.context_builder.build_message.reset_mock()
    # Completion callbacks enter the same runner with the already selected slot.
    await _finished(
        chat_runner._run_chat(
            state,
            slot,
            "[Subagent completion event] The worker finished.",
            _directive_user_origin=False,
        ),
        "the chat turn",
    )
    await _finished(drain_background_tasks(state), "the background tasks draining")
    assert state.sessions.get_or_create.await_count == 1
    state.sessions.record_failure.assert_not_awaited()
    assert (
        state.context_builder.build_message.call_args.kwargs["execution_context"].store.store_id
        == "default"
    )
    assert state.sessions.get_or_create.call_args.kwargs["agent"] == TEMPLATE
    assert read_private_session_store("dashboard:template-chat") is None

    async with TestClient(TestServer(_make_members_app(state))) as client:
        response = await client.post(f"/api/members/{TEMPLATE}/thread")
        assert response.status == 200, await response.text()
        member_slot = state._slots[(await response.json())["slot_key"]]
    assert member_slot.key != slot.key
    assert member_slot.memory_store == private_store
    assert read_private_session_store(f"dashboard:{member_slot.key}") == private_store


@pytest.mark.asyncio
async def test_live_provider_switch_preserves_selection_after_restore(tmp_path, monkeypatch):
    state, slot, _ = await _finished(
        _template_chat(tmp_path, monkeypatch), "the template chat setup"
    )
    key = "dashboard:template-chat"
    later_agent = "kirocrew-worker"
    monkeypatch.setattr(
        "kiro_crew.config.loader._materialized_kiro_agent",
        lambda name, project_dir=None: name if name in (TEMPLATE, later_agent) else "",
    )
    provider = state.sessions.get_or_create.return_value[0]
    state.sessions.reset = AsyncMock(return_value=True)

    async def switch(*args, **kwargs):
        yield LLMEvent(kind=EVENT_AGENT_SWITCHED, text=later_agent)
        yield LLMEvent(kind=EVENT_COMPLETE)

    provider.stream = switch
    await _finished(chat_runner._run_chat(state, slot, "switch the template"), "the chat turn")
    await _finished(drain_background_tasks(state), "the background tasks draining")
    assert slot.agent == later_agent
    assert await asyncio.to_thread(session_agent_selection_kind, key, later_agent) == "template"

    state = _turn_state(tmp_path, monkeypatch)
    slot = _rehydrate_slot_from_history(state, "template-chat")
    assert slot is not None
    assert slot.agent == later_agent
    await _finished(chat_runner._run_chat(state, slot, "continue"), "the chat turn")
    await _finished(drain_background_tasks(state), "the background tasks draining")
    assert state.sessions.get_or_create.call_args.kwargs["agent"] == later_agent
    state.sessions.record_failure.assert_not_awaited()
    assert await asyncio.to_thread(read_private_session_store, key) is None


@pytest.mark.asyncio
async def test_project_pick_during_a_provider_switch_is_staged_not_fatal(tmp_path, monkeypatch):
    """A project picked while the reply switches agents applies from the next turn.

    The pick lands as the switch begins (after the session is
    registered, so the project route is free to write). The turn must finish
    the switch instead of aborting with "retry the turn", record it under the
    project the turn runs in, and leave the pick for the next turn.
    """
    state, slot, _ = await asyncio.wait_for(_template_chat(tmp_path, monkeypatch), 30)
    key = "dashboard:template-chat"
    later_agent = "kirocrew-worker"
    start = tmp_path / "start-project"
    picked = tmp_path / "picked-mid-turn"
    start.mkdir()
    picked.mkdir()
    slot.project = str(start)
    monkeypatch.setattr(
        "kiro_crew.config.loader._materialized_kiro_agent",
        lambda name, project_dir=None: name if name in (TEMPLATE, later_agent) else "",
    )
    provider = state.sessions.get_or_create.return_value[0]
    state.sessions.reset = AsyncMock(return_value=True)
    publish = chat_runner.record_provider_agent_switch
    refuse = chat_runner.refuse_stale_switch
    recorded_projects: list = []

    async def pick_during_switch(client, agent):
        # The chip pick lands at the switch branch's first await, before the
        # binding re-checks and the record call.
        await refuse(client, agent)
        slot.project = str(picked)

    def recording(config, session_key, prior, new_agent, project_dir):
        recorded_projects.append(project_dir)
        return publish(config, session_key, prior, new_agent, project_dir)

    monkeypatch.setattr(chat_runner, "refuse_stale_switch", pick_during_switch)
    monkeypatch.setattr(chat_runner, "record_provider_agent_switch", recording)

    async def switch(*args, **kwargs):
        yield LLMEvent(kind=EVENT_AGENT_SWITCHED, text=later_agent)
        yield LLMEvent(kind=EVENT_COMPLETE)

    provider.stream = switch
    await asyncio.wait_for(chat_runner._run_chat(state, slot, "switch the template"), 30)
    await asyncio.wait_for(drain_background_tasks(state), 30)

    # The switch completed and was recorded under the turn's own project.
    assert recorded_projects == [str(start)]
    assert slot.agent == later_agent
    assert await asyncio.to_thread(session_agent_selection_kind, key, later_agent) == "template"
    errors = [m for m in slot.messages if "retry the turn" in str(m.get("content", ""))]
    assert errors == []
    state.sessions.record_failure.assert_not_awaited()
    # The pick stands, and the next turn allocates in the new project.
    assert slot.project == str(picked)
    await asyncio.wait_for(chat_runner._run_chat(state, slot, "continue"), 30)
    await asyncio.wait_for(drain_background_tasks(state), 30)
    assert state.sessions.get_or_create.call_args.kwargs["cwd"] == str(picked)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("interruption", "cancel_count"),
    [
        ("cancel", 1),
        ("cancel", 2),
        ("rebound", 0),
        ("closed", 0),
        ("rollback", 1),
        ("rollback", 2),
    ],
)
async def test_interrupted_provider_switch_restores_selection(
    tmp_path, monkeypatch, interruption, cancel_count
):
    """A provider publication cannot outlive its turn or strand old history."""
    state, slot, _ = await _finished(
        _template_chat(tmp_path, monkeypatch), "the template chat setup"
    )
    key = "dashboard:template-chat"
    later_agent = "kirocrew-worker"
    monkeypatch.setattr(
        "kiro_crew.config.loader._materialized_kiro_agent",
        lambda name, project_dir=None: name if name in (TEMPLATE, later_agent) else "",
    )
    before = read_session_execution(key).to_record()
    provider = state.sessions.get_or_create.return_value[0]
    state.sessions.reset = AsyncMock(return_value=True)
    writer_started, release_writer, writer_finished = (threading.Event() for _ in range(3))
    rollback_started, release_rollback, rollback_finished = (threading.Event() for _ in range(3))
    retired_after_writer = []
    publish = chat_runner.record_provider_agent_switch
    restore = chat_runner.restore_agent_selection

    def gated_publication(*args):
        try:
            change = publish(*args)
            writer_started.set()
            assert release_writer.wait(default_timeout()), "Provider publication was not released"
            return change
        finally:
            writer_finished.set()

    monkeypatch.setattr(chat_runner, "record_provider_agent_switch", gated_publication)

    def observed_restore(*args):
        try:
            rollback_started.set()
            if interruption == "rollback":
                assert release_rollback.wait(
                    default_timeout()
                ), "Provider rollback was not released"
            return restore(*args)
        finally:
            rollback_finished.set()

    monkeypatch.setattr(chat_runner, "restore_agent_selection", observed_restore)

    async def switch(*args, **kwargs):
        yield LLMEvent(kind=EVENT_AGENT_SWITCHED, text=later_agent)
        yield LLMEvent(kind=EVENT_COMPLETE)

    provider.stream = switch

    async def turn():
        try:
            await chat_runner._run_chat(state, slot, "switch the template")
        finally:
            retired_after_writer.append((writer_finished.is_set(), rollback_finished.is_set()))

    task = asyncio.create_task(turn())
    try:
        await _signalled(writer_started, "the gated writer starting")
        assert not writer_finished.is_set()
        if interruption in ("rebound", "rollback"):
            slot.linked_session_key = "dashboard:other-session"
        elif interruption == "closed":
            assert state._slots.pop(slot.key) is slot
        if interruption == "rollback":
            release_writer.set()
            await _signalled(rollback_started, "the rollback starting")
            assert not rollback_finished.is_set()
        for _ in range(cancel_count):
            task.cancel()
            checkpoint = asyncio.Event()
            asyncio.get_running_loop().call_soon(checkpoint.set)
            await await_until(checkpoint, what="the loop turn")
        release_writer.set()
        release_rollback.set()
        await await_until(asyncio.gather(task, return_exceptions=True), what="the tasks settling")
        await _signalled(writer_finished, "the gated writer finishing")
        assert read_session_execution(key).to_record() == before
        assert retired_after_writer == [(True, True)]
        assert slot.agent == TEMPLATE
        metadata = await asyncio.to_thread(state.conversation_log.get_metadata, key)
        assert metadata["agent"] == TEMPLATE

        # Real restored history must still allocate under the original template.
        restored = _turn_state(tmp_path, monkeypatch)
        reopened = _rehydrate_slot_from_history(restored, slot.key)
        assert reopened is not None
        await _finished(chat_runner._run_chat(restored, reopened, "continue"), "the chat turn")
        await _finished(drain_background_tasks(restored), "the background tasks draining")
        restored.sessions.record_failure.assert_not_awaited()
        assert restored.sessions.get_or_create.call_args.kwargs["agent"] == TEMPLATE
    finally:
        release_writer.set()
        release_rollback.set()
        try:
            if not task.done():
                task.cancel()
            await await_until(
                asyncio.gather(task, return_exceptions=True), what="the tasks settling"
            )
        finally:
            if writer_started.is_set():
                await _signalled(writer_finished, "the gated writer finishing")
            if rollback_started.is_set():
                await _signalled(rollback_finished, "the rollback finishing")
            await _finished(drain_background_tasks(state), "the background tasks draining")


@pytest.mark.asyncio
@pytest.mark.parametrize("restore", ["open", "recent", "resume"])
async def test_restored_agent_conflict_cannot_replace_protected_selection(
    tmp_path, monkeypatch, restore
):
    state, _, _ = await _finished(_template_chat(tmp_path, monkeypatch), "the template chat setup")
    key = "dashboard:template-chat"
    later_agent = "kirocrew-worker"
    monkeypatch.setattr(
        "kiro_crew.config.loader._materialized_kiro_agent",
        lambda name, project_dir=None: name if name in (TEMPLATE, later_agent) else "",
    )
    protected = read_session_execution(key).to_record()
    # A crash between the history write and owner-selection publication leaves
    # these two records disagreeing. History must not become replacement authority.
    await asyncio.to_thread(state.conversation_log.update_metadata, key, {"agent": later_agent})
    state = _turn_state(tmp_path, monkeypatch)
    if restore == "open":
        slot = _rehydrate_slot_from_history(state, "template-chat")
    elif restore == "recent":
        _apply_recent_session(
            state,
            key,
            "template-chat",
            {},
            state.conversation_log.get_metadata(key),
            state.conversation_log._read_messages(key),
            conv_log=state.conversation_log,
            kiro_model_map={},
            restore_cfg=KiroCrewConfig.load(),
        )
        slot = state._slots["template-chat"]
    else:
        async with TestClient(TestServer(as_owner(_make_app_with_agent_routes(state)))) as client:
            response = await _finished(
                client.post("/api/chat/slots/template-chat/resume", json={"key": key}),
                "the request's response",
            )
            assert response.status == 200, await response.text()
        slot = state._slots["template-chat"]
    assert slot is not None
    assert slot.agent == TEMPLATE
    await _finished(
        chat_runner._run_chat(
            state,
            slot,
            "[Subagent completion event] The worker finished.",
            _directive_user_origin=False,
        ),
        "the chat turn",
    )
    await _finished(drain_background_tasks(state), "the background tasks draining")
    state.sessions.record_failure.assert_not_awaited()
    state.sessions.get_or_create.assert_awaited_once()
    assert state.sessions.get_or_create.call_args.kwargs["agent"] == TEMPLATE
    assert (
        state.context_builder.build_message.call_args.kwargs["execution_context"].store.store_id
        == "default"
    )
    assert read_private_session_store(key) is None
    assert read_session_execution(key).to_record() == protected
    assert not any(row["role"] == "error" for row in slot.messages)


@pytest.mark.asyncio
@pytest.mark.parametrize("damage", [{}, {"member_id": "missing"}])
async def test_malformed_canonical_selection_refuses_before_provider_start(
    tmp_path, monkeypatch, damage
):
    state, slot, _ = await _template_chat(tmp_path, monkeypatch)
    key = "dashboard:template-chat"
    from kiro_crew.history import ConversationLog

    await asyncio.to_thread(ConversationLog().update_metadata, key, {"execution_context": damage})
    state.sessions.get_or_create.reset_mock()
    state.context_builder.build_message.reset_mock()
    await _finished(chat_runner._run_chat(state, slot, "continue"), "the chat turn")
    await _finished(drain_background_tasks(state), "the background tasks draining")
    state.sessions.get_or_create.assert_not_awaited()
    state.context_builder.build_message.assert_not_called()
    assert any(row["role"] == "error" for row in slot.messages)


@pytest.mark.asyncio
async def test_owner_reselection_cannot_promote_existing_template_context_to_member(
    tmp_path, monkeypatch
):
    state, slot, _ = await _template_chat(tmp_path, monkeypatch)
    key = "dashboard:template-chat"
    state.sessions.reset = AsyncMock(return_value=True)
    previous = read_session_execution(key)
    async with TestClient(TestServer(as_owner(_make_app_with_agent_routes(state)))) as client:
        response = await client.post(
            "/api/chat/slots/template-chat/agent", json={"agent": TEMPLATE}
        )
        # A refusal by policy, not a store fault: the conversation already has
        # template context, so choosing member memory needs a new conversation.
        assert response.status == 409, await response.text()
        assert (await response.json())["code"] == "member_memory_requires_new_conversation"
    assert read_session_execution(key) == previous
    assert session_agent_selection_kind(key, TEMPLATE) == "template"
    assert read_private_session_store(key) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("allocation", ["turn", "eager"])
async def test_discovery_before_first_allocation_preserves_owner_template_pick(
    tmp_path, monkeypatch, allocation
):
    state, slot, _ = await _template_chat(tmp_path, monkeypatch, first_turn=False)
    if allocation == "eager":
        monkeypatch.setattr(chat_runner, "_EAGER_SPAWN_DEBOUNCE_SECS", 0)
        monkeypatch.setattr(chat_runner, "_prewarm_allowance", lambda: 1)
        monkeypatch.setattr(chat_runner, "_prewarm_start_allowance", lambda: 1)
        monkeypatch.setattr(chat_runner, "_armed_prefetches", {})
        await _finished(chat_runner._eager_spawn(state, slot), "the eager spawn")
        assert state.sessions.get_or_create.call_args.kwargs["speculative"] is True
    else:
        await _finished(chat_runner._run_chat(state, slot, "Complete the task."), "the chat turn")
        assert (
            state.context_builder.build_message.call_args.kwargs["execution_context"].store.store_id
            == "default"
        )
    await _finished(drain_background_tasks(state), "the background tasks draining")
    state.sessions.get_or_create.assert_awaited_once()
    assert state.sessions.get_or_create.call_args.kwargs["agent"] == TEMPLATE
    assert read_private_session_store("dashboard:template-chat") is None


@pytest.mark.asyncio
async def test_picking_the_same_agent_again_after_a_restart_vouches_nothing(tmp_path, monkeypatch):
    """A restart drops the process-held vouch, and picking the agent again must not
    restore it: every value on that path resolves through the session's own record."""
    from collections import OrderedDict

    from kiro_crew import execution_context

    await _template_chat(tmp_path, monkeypatch)
    key = "dashboard:template-chat"
    cfg = KiroCrewConfig.load()
    selected = resolve_agent_bindings(cfg, TEMPLATE)
    await asyncio.to_thread(
        record_agent_selection, key, TEMPLATE, selected, replace=True, vouch=True
    )
    restarted: OrderedDict = OrderedDict()
    monkeypatch.setattr(execution_context, "_VOUCHED_EXECUTIONS", restarted)

    again = resolve_session_agent_bindings(resolve_agent_bindings, cfg, key, TEMPLATE)
    change = await asyncio.to_thread(record_agent_selection, key, TEMPLATE, again, vouch=True)

    assert change is None, "an unchanged pick must publish nothing"
    assert dict(restarted) == {}, "re-picking the agent re-vouched a record the session wrote"


@pytest.mark.asyncio
async def test_late_template_resolution_cannot_replace_owner_member_pick(tmp_path, monkeypatch):
    await _template_chat(tmp_path, monkeypatch)
    key = "dashboard:template-chat"
    cfg = KiroCrewConfig.load()
    prior = resolve_session_agent_bindings(resolve_agent_bindings, cfg, key, TEMPLATE)
    selected = resolve_agent_bindings(cfg, TEMPLATE)
    await asyncio.to_thread(record_agent_selection, key, TEMPLATE, selected, replace=True)
    with pytest.raises(UnknownMemoryStore, match="changed during preparation"):
        await asyncio.to_thread(record_agent_selection, key, TEMPLATE, prior)
    assert session_agent_selection_kind(key, TEMPLATE) == "member"


@pytest.mark.asyncio
@pytest.mark.parametrize("owner_pick", ["before_write", "after_write"])
async def test_prewarm_publication_retains_newer_owner_agent_pick(
    tmp_path, monkeypatch, owner_pick
):
    state, slot, _ = await _template_chat(tmp_path, monkeypatch, first_turn=False)
    later_agent = "kirocrew-worker"
    key = "dashboard:template-chat"
    monkeypatch.setattr(
        "kiro_crew.config.loader._materialized_kiro_agent",
        lambda name, project_dir=None: name if name in (TEMPLATE, later_agent) else "",
    )
    state.sessions.reset = AsyncMock(return_value=True)
    monkeypatch.setattr(chat_runner, "_EAGER_SPAWN_DEBOUNCE_SECS", 0)
    monkeypatch.setattr(chat_runner, "_prewarm_allowance", lambda: 1)
    monkeypatch.setattr(chat_runner, "_prewarm_start_allowance", lambda: 1)
    monkeypatch.setattr(chat_runner, "_armed_prefetches", {})
    to_thread = asyncio.to_thread
    interleaved = False

    async def choose_later_agent():
        async with TestClient(TestServer(as_owner(_make_app_with_agent_routes(state)))) as client:
            response = await client.post(
                "/api/chat/slots/template-chat/agent", json={"agent": later_agent}
            )
            assert response.status == 200, await response.text()
        assert await to_thread(session_agent_selection_kind, key, later_agent) == "template"

    async def owner_pick_during_publication(func, *args, **kwargs):
        nonlocal interleaved
        if func is record_agent_selection and not kwargs.get("replace") and not interleaved:
            interleaved = True
            if owner_pick == "before_write":
                await choose_later_agent()
            change = await to_thread(func, *args, **kwargs)
            if owner_pick == "after_write":
                await choose_later_agent()
            return change
        return await to_thread(func, *args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", owner_pick_during_publication)
    await _finished(chat_runner._eager_spawn(state, slot), "the eager spawn")
    await _finished(drain_background_tasks(state), "the background tasks draining")
    assert interleaved
    assert slot.agent == later_agent
    state.sessions.get_or_create.assert_not_awaited()
    assert await to_thread(session_agent_selection_kind, key, later_agent) == "template"


@pytest.mark.asyncio
async def test_cancelled_prewarm_cannot_overwrite_owner_pick(tmp_path, monkeypatch):
    state, slot, _ = await _template_chat(tmp_path, monkeypatch, first_turn=False)
    later_agent = "kirocrew-worker"
    key = "dashboard:template-chat"
    monkeypatch.setattr(
        "kiro_crew.config.loader._materialized_kiro_agent",
        lambda name, project_dir=None: name if name in (TEMPLATE, later_agent) else "",
    )
    cfg = KiroCrewConfig.load()
    cfg.session.eager_spawn = True
    cfg.save()
    state.sessions.reset = AsyncMock(return_value=True)
    monkeypatch.setattr(chat_runner, "_EAGER_SPAWN_DEBOUNCE_SECS", 0)
    monkeypatch.setattr(chat_runner, "_prewarm_allowance", lambda: 1)
    monkeypatch.setattr(chat_runner, "_prewarm_start_allowance", lambda: 1)
    monkeypatch.setattr(chat_runner, "_armed_prefetches", {})
    started, release, finished = (threading.Event() for _ in range(3))

    def delayed_write(*args, **kwargs):
        started.set()
        try:
            assert release.wait(default_timeout()), "Test did not release the automatic publication"
            return record_agent_selection(*args, **kwargs)
        finally:
            finished.set()

    monkeypatch.setattr(chat_runner, "record_agent_selection", delayed_write)
    task = asyncio.create_task(chat_runner._eager_spawn(state, slot))
    slot._eager_spawn_task = task
    try:
        await _signalled(started, "the gated writer starting")
        # Exercise the real replacement scheduler; only its successor's
        # provider work is outside this cancelled-publication assertion.
        monkeypatch.setattr(chat_runner, "_eager_spawn", AsyncMock())
        monkeypatch.setattr(chat_handlers, "schedule_eager_spawn", chat_runner.schedule_eager_spawn)
        # The real scheduler reads the flag from the config watcher's snapshot,
        # which the suite leaves unbuilt; adopt one carrying the default.
        _snapshot_cfg = KiroCrewConfig()
        _snapshot_cfg.session.eager_spawn = True
        live.watch().prime(_snapshot_cfg)
        async with TestClient(TestServer(as_owner(_make_app_with_agent_routes(state)))) as client:
            response = await client.post(
                "/api/chat/slots/template-chat/agent", json={"agent": later_agent}
            )
            assert response.status == 200, await response.text()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await await_until(task, what="the handler task")
        await _signalled(finished, "the gated writer finishing")
        await await_until(slot._eager_spawn_task, what="the replacement pre-warm")
        state.sessions.get_or_create.assert_not_awaited()
        assert await asyncio.to_thread(session_agent_selection_kind, key, later_agent) == "template"
    finally:
        release.set()
        if not task.done():
            task.cancel()
        await await_until(asyncio.gather(task, return_exceptions=True), what="the tasks settling")
        await _finished(drain_background_tasks(state), "the background tasks draining")


@pytest.mark.asyncio
@pytest.mark.parametrize("changed", [False, True])
async def test_live_agent_change_requires_observed_selection_revision(
    tmp_path, monkeypatch, changed
):
    await _template_chat(tmp_path, monkeypatch, first_turn=False)
    key = "dashboard:template-chat"
    later_agent = "kirocrew-worker"
    monkeypatch.setattr(
        "kiro_crew.config.loader._materialized_kiro_agent",
        lambda name, project_dir=None: name if name in (TEMPLATE, later_agent) else "",
    )
    cfg = KiroCrewConfig.load()
    # A live event carries the previous selection's revision into publication;
    # resolving a different name from history cannot provide this observation.
    prior = resolve_session_agent_bindings(resolve_agent_bindings, cfg, key, TEMPLATE)
    binding = resolve_agent_bindings(cfg, later_agent, selection_kind="template")
    binding.selection_revision = prior.selection_revision
    if changed:
        # Even an identical owner pick supersedes the earlier observation.
        owner_binding = resolve_session_agent_bindings(resolve_agent_bindings, cfg, key, TEMPLATE)
        await asyncio.to_thread(record_agent_selection, key, TEMPLATE, owner_binding, replace=True)
        with pytest.raises(UnknownMemoryStore, match="changed during preparation"):
            await asyncio.to_thread(record_agent_selection, key, later_agent, binding)
        assert session_agent_selection_kind(key, TEMPLATE) == "template"
    else:
        await asyncio.to_thread(record_agent_selection, key, later_agent, binding)
        assert session_agent_selection_kind(key, later_agent) == "template"


@pytest.mark.asyncio
async def test_recorded_member_cannot_become_template_after_member_removal(tmp_path, monkeypatch):
    await _template_chat(tmp_path, monkeypatch)
    cfg = KiroCrewConfig.load()
    key = "dashboard:member-chat"
    binding = resolve_agent_bindings(cfg, TEMPLATE)
    await asyncio.to_thread(record_agent_selection, key, TEMPLATE, binding)
    del cfg.agents[TEMPLATE]
    # The template still exists in the real discovery catalog stub. Only the
    # member namespace disappeared, so the old selection is unresolved.
    resolved = await asyncio.to_thread(
        resolve_session_agent_bindings, resolve_agent_bindings, cfg, key, TEMPLATE
    )
    assert resolved.requested_resolved is False


@pytest.mark.asyncio
async def test_default_model_ignores_new_same_name_member_pin(tmp_path, monkeypatch):
    _, slot, _ = await _template_chat(tmp_path, monkeypatch)
    cfg = KiroCrewConfig.load()
    cfg.agents[TEMPLATE].model = "member-model-pin"
    monkeypatch.setattr(cfg, "_resolve_named_agent_model", lambda *a: "template-model-pin")
    sessions = MagicMock()
    sessions._cfg = cfg
    # A template selection allocates with no crew claim, so the inherited default
    # is the template's pin, never the same-named member's.
    inherited = await chat_runner._inherited_default_model(
        sessions, slot, slot.key, agent=TEMPLATE, crew_agent=""
    )
    assert inherited == "template-model-pin"
