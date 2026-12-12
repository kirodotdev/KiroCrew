"""What tells every open agent picker to re-read the catalog, now that the end of a turn does not.

Two writers nobody announced: a spec file written on disk (a turn's shell, an editor),
which the end of each turn checks for, and a config write to the keys the catalog
reads, which the config watcher sees from every writer. Both push ``agents``. A
dashboard route that writes a spec file announces it itself, and the turn end does not
announce it again.
"""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

from aiohttp import web

import kiro_crew.platform.context as platform_context
from kiro_crew import agent_discovery, members
from kiro_crew.config import paths as paths_mod
from kiro_crew.config.live import ConfigChange
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard import agent_folders
from kiro_crew.dashboard.handlers import agents as agents_handler
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.platform.interfaces import CapabilityResult

#: How long the overlap test waits on a handshake it unblocks itself, so a miss fails at that line.
_HANDSHAKE_DEADLINE_SECS = 30.0


def test_a_spec_file_written_since_the_last_turn_end_is_announced_once(tmp_path, monkeypatch):
    user, mate, project = tmp_path / "agents", tmp_path / "mates", tmp_path / "proj"
    for folder in (user, mate, project / ".kiro" / "agents"):
        folder.mkdir(parents=True)
    monkeypatch.setattr(agent_discovery, "_kiro_agents_dir", lambda: user)
    monkeypatch.setattr(paths_mod, "mate_agents_dir", lambda: mate)
    state = DashboardState.__new__(DashboardState)
    state._slots = {"c1": SimpleNamespace(project=str(project))}
    pushed: list[tuple[str, ...]] = []
    state.push_refresh = lambda *kinds: pushed.append(kinds)  # type: ignore[method-assign]

    def turn_end() -> list[tuple[str, ...]]:
        pushed.clear()
        asyncio.run(agent_folders.announce_moved(state))
        return list(pushed)

    assert turn_end() == [("agents",)], "folders seen for the first time count as moved"
    assert turn_end() == []
    (user / "new-agent.json").write_text("{}")
    assert turn_end() == [("agents",)]
    assert turn_end() == []
    (project / ".kiro" / "agents" / "project-agent.json").write_text("{}")
    assert turn_end() == [("agents",)]
    (user / "new-agent.json").unlink()
    assert turn_end() == [("agents",)]
    assert turn_end() == []


def test_a_write_its_route_announced_is_not_announced_again(tmp_path, monkeypatch):
    user, mate = tmp_path / "agents", tmp_path / "mates"
    for folder in (user, mate):
        folder.mkdir()
    monkeypatch.setattr(agent_discovery, "_kiro_agents_dir", lambda: user)
    monkeypatch.setattr(paths_mod, "mate_agents_dir", lambda: mate)
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.source_providers.is_owner_dashboard_request",
        lambda request: True,
    )

    class _Manager:
        """A plugin sync that writes into both agents folders, as the routes that announce do."""

        def available(self) -> bool:
            return True

        async def sync_plugins(self) -> CapabilityResult:
            (user / "reviewer.json").write_text('{"name": "reviewer"}\n')
            (mate / "ada.json").write_text('{"name": "ada"}\n')
            return CapabilityResult(ok=True, message="")

    manager = _Manager()
    monkeypatch.setattr(
        platform_context, "current_context", lambda: SimpleNamespace(capability_manager=manager)
    )
    state = DashboardState.__new__(DashboardState)
    state._slots = {"c1": SimpleNamespace(project=None)}
    pushed: list[tuple[str, ...]] = []
    state.push_refresh = lambda *kinds: pushed.append(kinds)  # type: ignore[method-assign]

    def turn_end() -> list[tuple[str, ...]]:
        pushed.clear()
        asyncio.run(agent_folders.announce_moved(state))
        return list(pushed)

    assert turn_end() == [("agents",)], "the first sight counts as moved"
    pushed.clear()
    request = SimpleNamespace(app={"state": state})
    response = asyncio.run(agents_handler.api_capability_plugins_sync(request))
    assert response.status == 200
    assert pushed == [("agents",)], "the route's own announcement"
    assert turn_end() == [], "the turn end announced the route's write a second time"
    (user / "written-by-a-turn.json").write_text("{}")
    assert turn_end() == [("agents",)], "a write no route announced is still announced"


def test_a_crewmate_rewriting_its_own_notes_file_is_announced(tmp_path, monkeypatch):
    user, mate = tmp_path / "agents", tmp_path / "mates"
    for folder in (user, mate):
        folder.mkdir()
    briefing = tmp_path / "ada-briefing.md"
    monkeypatch.setattr(agent_discovery, "_kiro_agents_dir", lambda: user)
    monkeypatch.setattr(paths_mod, "mate_agents_dir", lambda: mate)
    monkeypatch.setattr(members, "member_briefing_path", lambda slug: briefing)
    state = DashboardState.__new__(DashboardState)
    state._slots = {"member-ada": SimpleNamespace(project=None)}
    pushed: list[tuple[str, ...]] = []
    state.push_refresh = lambda *kinds: pushed.append(kinds)  # type: ignore[method-assign]

    def turn_end() -> list[tuple[str, ...]]:
        pushed.clear()
        asyncio.run(agent_folders.announce_moved(state))
        return list(pushed)

    assert turn_end() == [("agents",)], "the first sight counts as moved"
    assert turn_end() == []
    briefing.write_text("Notes the crewmate wrote with its own file tool.")
    assert turn_end() == [("agents",)]
    assert turn_end() == []


def test_a_notes_write_announced_during_a_turn_end_check_is_announced_once(tmp_path, monkeypatch):
    user, mate = tmp_path / "agents", tmp_path / "mates"
    for folder in (user, mate):
        folder.mkdir()
    briefing = tmp_path / "ada-briefing.md"
    briefing.write_text("Old notes.")
    monkeypatch.setattr(agent_discovery, "_kiro_agents_dir", lambda: user)
    monkeypatch.setattr(paths_mod, "mate_agents_dir", lambda: mate)
    monkeypatch.setattr(members, "member_briefing_path", lambda slug: briefing)
    state = DashboardState.__new__(DashboardState)
    state._slots = {"member-ada": SimpleNamespace(project=None)}
    pushed: list[tuple[str, ...]] = []
    state.push_refresh = lambda *kinds: pushed.append(kinds)  # type: ignore[method-assign]
    asyncio.run(agent_folders.announce_moved(state))
    pushed.clear()

    signatures = agent_folders._signatures

    async def overlap() -> None:
        # The turn end's stat is taken, then holds in the executor until the write is announced.
        loop, stat_taken, release = asyncio.get_running_loop(), asyncio.Event(), threading.Event()

        def held_signatures(*args):
            try:
                return signatures(*args)
            finally:
                loop.call_soon_threadsafe(stat_taken.set)
                released.append(release.wait(_HANDSHAKE_DEADLINE_SECS))

        monkeypatch.setattr(agent_folders, "_signatures", held_signatures)
        turn_end = asyncio.create_task(agent_folders.announce_moved(state))
        try:
            await asyncio.wait_for(stat_taken.wait(), _HANDSHAKE_DEADLINE_SECS)
            briefing.write_text("Notes the save_notes route wrote, a different length.")
            await agent_folders.announce_briefing(state, "ada")
        finally:
            release.set()
        await asyncio.wait_for(turn_end, _HANDSHAKE_DEADLINE_SECS)

    released: list[bool] = []
    asyncio.run(overlap())
    assert released == [True], "the turn end's stat was not released"
    assert pushed == [("agents",)], "the turn end announced a write its route had announced"
    newer = agent_folders._briefing_signature("ada")
    assert state._agent_folder_signatures[("briefing", "ada")] == newer
    monkeypatch.setattr(agent_folders, "_signatures", signatures)
    asyncio.run(agent_folders.announce_moved(state))
    assert pushed == [("agents",)], "the next turn end announced the same write again"


def test_a_config_write_to_a_key_the_catalog_reads_is_announced():
    from kiro_crew.dashboard.server import _register_config_watch

    state = SimpleNamespace(
        workflow_service=None,
        channel_manager=None,
        push_slots_update=MagicMock(),
        push_refresh=MagicMock(),
        set_dynamic_cards_enabled=MagicMock(),
    )
    app = web.Application()
    _register_config_watch(app, state, None)
    subs = [s for s in app["config_watch_subscriptions"] if "agent.default_agent" in s.prefixes]
    assert subs, "no applier announces a config write the agent catalog reads"
    (sub,) = subs
    assert set(sub.prefixes) == {
        "agents",
        "agent.acp_backend",
        "agent.member_acp_backend",
        "agent.default_agent",
    }
    cfg = KiroCrewConfig()
    sub.callback()(ConfigChange(old=cfg, new=cfg, changed=frozenset({"agents.ada.kiro_agent"})))
    state.push_refresh.assert_called_once_with("agents")
