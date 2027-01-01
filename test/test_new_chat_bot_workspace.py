"""A new chat that names a Bot and no workspace runs in the Bot's workspace.

Drives the real ``_run_chat`` with a mocked provider and reads the directory its session
was asked for.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from chat_test_helpers import _make_state, drain_background_tasks

from kiro_crew.config import loader
from kiro_crew.config.sections_session import KiroCrewAgentConfig, WorkspaceConfig
from kiro_crew.context import ContextBuilder
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard.crew_api_app_turn import LOCAL_GRANT_APP_PREFIX
from kiro_crew.dashboard.slot_persistence import metadata_codec
from kiro_crew.memory import MemoryStore
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent
from kiro_crew.skills import SkillsLoader

BOT, WORKSPACE = "Owl", "second"
KEY = "bot-place"


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    """The directory of ``Owl``'s workspace, on a config with ``default`` beside it."""
    folder = tmp_path / WORKSPACE
    folder.mkdir()
    (tmp_path / "first").mkdir()
    cfg = loader.KiroCrewConfig()
    cfg.workspaces = {
        "default": WorkspaceConfig(dir=str(tmp_path / "first")),
        WORKSPACE: WorkspaceConfig(dir=str(folder)),
    }
    cfg.agents = {BOT: KiroCrewAgentConfig(kiro_agent="kirocrew", workspace=WORKSPACE)}
    monkeypatch.setattr(loader.KiroCrewConfig, "load", classmethod(lambda cls: cfg))
    monkeypatch.setattr(chat_runner, "title_then_refresh", AsyncMock())
    monkeypatch.setattr(chat_runner, "generate_session_summary", AsyncMock())
    return folder


@pytest.fixture
def state(tmp_path, home):
    builder = ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "memory"),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
    )
    state = _make_state(tmp_path, context_builder=builder)
    state.context_builder.build_message = MagicMock(return_value=("task", None))
    state.context_builder.ensure_store = AsyncMock(return_value=object())
    provider = MagicMock()

    async def stream(*args, **kwargs):
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="Done.")
        yield LLMEvent(kind=EVENT_COMPLETE)

    provider.stream = stream
    sessions = state.sessions
    sessions.get_or_create = AsyncMock(return_value=(provider, True, False))
    sessions.has_session = MagicMock(return_value=False)
    sessions.mapped_sid = MagicMock(return_value="")
    sessions.consume_replay_suppression = MagicMock(return_value=False)
    sessions.consume_needs_reinjection = MagicMock(return_value=False)
    sessions.record_failure = AsyncMock()
    return state


async def _ran_in(state, slot) -> tuple[str, str | None]:
    """Run one turn on *slot*: the workspace its prompt was built for, and its directory."""
    slot.append("user", "hello")
    await asyncio.wait_for(chat_runner._run_chat(state, slot, "hello"), 30)
    await asyncio.wait_for(drain_background_tasks(state), 30)
    built = state.context_builder.build_message.call_args.kwargs
    assert built["workspace"] == slot.workspace
    return slot.workspace, state.sessions.get_or_create.call_args.kwargs["cwd"]


@pytest.mark.asyncio
async def test_a_new_chat_that_names_no_workspace_runs_in_its_bots(state, home) -> None:
    slot = state.get_or_create_slot(KEY, workspace=None)
    slot.agent = BOT
    assert await _ran_in(state, slot) == (WORKSPACE, str(home))
    # What is saved is the Bot's workspace, so the chat comes back in it.
    assert slot._workspace_from_bot is False


@pytest.mark.asyncio
async def test_a_directory_the_chat_was_given_stays(state, tmp_path) -> None:
    slot = state.get_or_create_slot(KEY, workspace=None)
    slot.agent, slot.project = BOT, str(tmp_path / "first")
    assert await _ran_in(state, slot) == (WORKSPACE, str(tmp_path / "first"))


@pytest.mark.parametrize("why", ["named", "set later", "a grant's"])
@pytest.mark.asyncio
async def test_a_chat_that_keeps_the_default_workspace(state, why) -> None:
    """Chosen or an app's: neither moves to the Bot's workspace."""
    named = {} if why == "named" else {"workspace": None}
    app = LOCAL_GRANT_APP_PREFIX + "grt_0123456789abcdef" if why == "a grant's" else ""
    slot = state.get_or_create_slot(KEY, app=app, **named)
    slot.agent = BOT
    if why == "set later":
        slot.workspace = "default"
    turn = MagicMock(slot=slot, state=state, session_key=f"dashboard:{KEY}")
    await chat_runner.take_bot_workspace(turn)
    assert (slot.workspace, slot.project) == ("default", "")


@pytest.mark.asyncio
async def test_a_chat_whose_first_turn_ran_no_bot_does_not_move_later(state) -> None:
    slot = state.get_or_create_slot(KEY, workspace=None)
    assert await _ran_in(state, slot) == ("default", None)
    slot.agent = BOT
    assert await _ran_in(state, slot) == ("default", None)


def test_a_restored_chat_never_takes_a_workspace(state) -> None:
    """``default`` is not written to a saved chat, so its absence must not read as unset."""
    args = metadata_codec.slot_args({"agent": BOT}, metadata_codec.Resume(history_key="k", app=""))
    assert "workspace" not in args
    assert state.get_or_create_slot(KEY, **args)._workspace_from_bot is False
