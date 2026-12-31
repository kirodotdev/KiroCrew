"""A new chat has one creation time, before and after its first save.

The owner's create records the chat's agent (and pins a private member's memory)
before the chat is first saved, and that write creates the transcript's metadata
line. The line took a creation time of its own, a little after the chat's, and the
first save kept the line's, so ``GET /v1/crew/chats`` could move a new chat by a
second. A member's own thread pins its memory before its chat exists, the same
first write the other way round.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_agent_selection_helpers import TEMPLATE, _turn_state
from chat_test_helpers import _make_app_with_agent_routes, _make_state
from dashboard_owner_helpers import as_owner
from members_dm_thread_helpers import CREW, _make_members_app

from kiro_crew import execution_context as execution
from kiro_crew import history
from kiro_crew.agent_discovery import AgentInfo
from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig
from kiro_crew.dashboard import crew_api_chat_rows as rows_mod
from kiro_crew.dashboard import slot_list_pass
from kiro_crew.dashboard.chat_persistence import save_slot_off_loop
from kiro_crew.dashboard.handlers import agents
from kiro_crew.history import ConversationLog
from kiro_crew.memory_stores import persist_member_config, provision_member_memory

# A time the history layer could mint, far from the chat's own.
LATER = "2030-01-01T00:00:00+00:00"
# A pre-upgrade chat's first message, long before it is reopened.
FIRST_MESSAGE = "2025-03-04T10:00:00+00:00"


def _template(monkeypatch) -> str:
    KiroCrewConfig.load().save()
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
    return TEMPLATE


def _private_member(monkeypatch) -> str:
    cfg = KiroCrewConfig.load()
    cfg.agents["reviewer"] = KiroCrewAgentConfig(kiro_agent="kirocrew")
    provision_member_memory(cfg, "reviewer")
    persist_member_config(cfg, "reviewer", create=True)
    return "reviewer"


async def _listed_created_at(state, name: str) -> int | None:
    rows = [row for row in await slot_list_pass.shared_slot_list(state) if row["key"] == name]
    (row,) = rows_mod.build(
        rows,
        state._slots,
        id_key_bytes=b"k" * 32,
        instance="inst-1",
        titles=True,
        models=frozenset(),
        is_owner=lambda _principal: True,
        shared=False,
    )
    return row["created_at"]


@pytest.mark.asyncio
@pytest.mark.parametrize("pick", [_template, _private_member], ids=["template", "private member"])
async def test_a_new_chat_lists_the_same_creation_time_before_and_after_its_first_save(
    tmp_path, monkeypatch, pick
) -> None:
    agent = await asyncio.to_thread(pick, monkeypatch)
    state = _turn_state(tmp_path, monkeypatch)
    # The agent selection writes through the default log, as in the gateway.
    state.conversation_log = ConversationLog()
    monkeypatch.setattr(history, "metadata_now_iso", lambda: LATER)
    app = _make_app_with_agent_routes(state)
    async with TestClient(TestServer(as_owner(app))) as client:
        response = await client.post("/api/chat/slots", json={"name": "new-chat", "agent": agent})
        assert response.status == 200, await response.text()
    slot = state._slots["new-chat"]
    before = await _listed_created_at(state, "new-chat")
    assert before == rows_mod.unix_seconds(slot.created_at)

    slot.append("user", "Plan the week.")
    assert await save_slot_off_loop(state, slot, best_effort=False)

    assert slot._disk_meta_created_at == slot.created_at
    assert await _listed_created_at(state, "new-chat") == before


@pytest.mark.asyncio
async def test_a_new_private_member_thread_keeps_its_creation_time_after_its_first_save(
    tmp_path, monkeypatch
) -> None:
    def configure() -> None:
        cfg = KiroCrewConfig.load()
        cfg.agents[CREW] = KiroCrewAgentConfig(kiro_agent=CREW)
        provision_member_memory(cfg, CREW)
        cfg.save()

    await asyncio.to_thread(configure)
    state = _make_state(tmp_path)
    # The memory pin writes through the default log, as in the gateway.
    state.conversation_log = ConversationLog()
    monkeypatch.setattr(history, "metadata_now_iso", lambda: LATER)
    async with TestClient(TestServer(_make_members_app(state))) as client:
        opened = await client.post(f"/api/members/{CREW}/thread")
        assert opened.status == 200, await opened.text()
        slot = state._slots[(await opened.json())["slot_key"]]
    created = slot.created_at

    slot.append("user", "Plan the week.")
    assert await save_slot_off_loop(state, slot, best_effort=False)

    assert slot._disk_meta_created_at == created
    assert slot.created_at == created


def test_a_first_bind_keeps_the_creation_time_of_a_line_written_after_its_read(
    monkeypatch,
) -> None:
    """A title write that creates the line between the bind's read and its write wins."""
    member = _private_member(monkeypatch)
    persistent = execution.resolve_member_execution(KiroCrewConfig.load(), member)
    key = "dashboard:titled-before-bind"
    monkeypatch.setattr(history, "metadata_now_iso", lambda: LATER)
    real = ConversationLog.update_metadata_if

    def titled_first(self, session_key, fields, guard, **kwargs):
        if session_key == key and execution.EXECUTION_CONTEXT_KEY in fields:
            ConversationLog().update_metadata(session_key, {"title": "Plan the week."})
        return real(self, session_key, fields, guard, **kwargs)

    monkeypatch.setattr(ConversationLog, "update_metadata_if", titled_first)
    execution.bind_session_execution(key, persistent, created_at="2026-01-01T09:00:00+00:00")

    metadata = ConversationLog().get_metadata(key)
    assert metadata["title"] == "Plan the week."
    assert execution.EXECUTION_CONTEXT_KEY in metadata
    assert metadata["created_at"] == LATER


def test_a_first_bind_leaves_a_legacy_line_without_a_creation_time_as_it_was(
    monkeypatch,
) -> None:
    """A chat reopened by name keeps its first-message time, not the reopen's."""
    member = _private_member(monkeypatch)
    persistent = execution.resolve_member_execution(KiroCrewConfig.load(), member)
    key = "dashboard:legacy-reopened"
    log = ConversationLog()
    log.init()
    log._path(key).write_text(
        json.dumps({"_type": "metadata", "last_consolidated": 0, "title": "Old chat"})
        + "\n"
        + json.dumps({"role": "user", "content": "Plan the week.", "ts": FIRST_MESSAGE})
        + "\n",
        encoding="utf-8",
    )

    execution.bind_session_execution(key, persistent, created_at="2026-01-01T09:00:00+00:00")

    metadata = ConversationLog().get_metadata(key)
    assert execution.EXECUTION_CONTEXT_KEY in metadata
    assert "created_at" not in metadata
    assert [row["content"] for row in ConversationLog().read_messages(key)] == ["Plan the week."]
