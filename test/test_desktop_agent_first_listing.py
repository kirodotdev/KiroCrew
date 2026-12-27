"""A desktop agent chat's FIRST tool list holds its session tools, with no agent named.

The panel's chat names no agent, and its MCP servers list their tools while the session
is still starting, before the gateway can say which agent it runs. A client reads that
list once, so a list without the tools there leaves the chat without them for good.

Every case starts a session through the real ``SessionManager`` with a provider that asks
the policy route from inside ``start()``, as a server does: by the relayed listing a
packaged install uses, and by the plain policy read any other install makes. No case sets
an agent on the slot by hand except the one that is about changing it.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest
from chat_test_helpers import _make_state
from session_helpers import (  # noqa: F401 -- the fixture is requested by name
    _mock_provider_factory,
    cfg_fixture,
)

from kiro_crew import mcp_listing_gateway
from kiro_crew.computer_use.desktop_agent import identity
from kiro_crew.dashboard.handlers import computer_use_desktop_agent as cuda
from kiro_crew.dashboard.handlers import sessions as sessions_mod
from kiro_crew.mcp_listing_relay import LISTING_KEY, LISTING_PARAM
from kiro_crew.mcp_tools.catalog.desktop_sessions import TOOL_NAMES
from kiro_crew.session import SessionManager
from kiro_crew.start_priority import StartPriority

DEFAULT_AGENT = "kirocrew"  # what a turn resolves for a slot that names none


@pytest.fixture(autouse=True)
def _route(_floor_monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    _floor_monkeypatch.setattr(cuda, "preview_on", lambda: True)
    _floor_monkeypatch.setattr(sessions_mod, "kiro_agents_dir", lambda: tmp_path)
    _floor_monkeypatch.setattr(
        sessions_mod, "_sel", lambda: SimpleNamespace(log_api_access=lambda **_k: None)
    )
    _floor_monkeypatch.setattr(
        "kiro_crew.execution_context.read_session_execution", lambda _key, **_k: None
    )
    # A packaged, unmodified install: the case in which the gateway builds the list.
    _floor_monkeypatch.setattr(mcp_listing_gateway, "_left_to_the_server", lambda *_a, **_k: "")


class _Asks(dict):  # type: ignore[type-arg]
    def __init__(self, state: Any, key: str, listing: str) -> None:
        super().__init__(internal_auth=True, peer_verified=True)
        self.headers = {"X-Session-Key": key}
        self.query = {LISTING_PARAM: listing} if listing else {}
        self.app = {"state": state}


async def _ask_policy(state: Any, key: str, listing: str) -> tuple[int, dict[str, Any]]:
    response = await sessions_mod.api_session_tool_policy(_Asks(state, key, listing))
    return response.status, json.loads(response.body.decode("utf-8"))


class _World:
    """A dashboard state over a real session manager whose starts ask as a server asks."""

    def __init__(self, cfg: Any, tmp_path: Any) -> None:
        self.answers: list[dict[str, Any]] = []
        self.state = _make_state(tmp_path)
        base = _mock_provider_factory()

        def factory(session_key: Any = None, agent: Any = None, channel_id: Any = None, **kw: Any):
            provider = base(session_key, agent, channel_id, **kw)

            async def _start() -> None:
                assert self.manager.get_agent(session_key) == "", "asked before registration"
                self.answers.append(
                    {
                        "plain": await _ask_policy(self.state, session_key, ""),
                        "listing": await _ask_policy(self.state, session_key, "mcp-core"),
                    }
                )

            provider.start = _start
            return provider

        self.manager = SessionManager(cfg, provider_factory=factory)
        self.state.sessions = self.manager

    def ask_route_slot(self) -> Any:
        """The slot the panel's ask route makes (``_new_desktop_slot``)."""
        return cuda._new_desktop_slot(SimpleNamespace(app={"state": self.state}, headers={}))

    async def start(self, slot: Any, agent: str = DEFAULT_AGENT) -> dict[str, Any]:
        key = f"dashboard:{slot.key}"
        await self.manager.get_or_create(key, agent=agent)
        self.manager.release(key)
        return self.answers[-1]


def _assert_lists_the_tools(answer: dict[str, Any]) -> None:
    status, policy = answer["plain"]
    assert status == 200 and policy["desktop_tools"] is True
    status, body = answer["listing"]
    assert status == 200 and body["desktop_tools"] is True
    listing = body[LISTING_KEY]
    assert "local" not in listing, listing
    names = [t["name"] for t in listing["tools"]]
    assert [n for n in names if n in TOOL_NAMES] == list(TOOL_NAMES)
    assert {"list_sessions", "search_chat_history", "get_chat_session"} <= set(names)


@pytest.mark.asyncio
async def test_a_chat_the_panel_just_made_lists_the_tools_at_once(cfg, tmp_path) -> None:
    world = _World(cfg, tmp_path)
    slot = world.ask_route_slot()
    assert slot.agent == "", "the panel's chat names no agent"
    try:
        _assert_lists_the_tools(await world.start(slot))
        # And once registered, the same answer.
        assert (await _ask_policy(world.state, f"dashboard:{slot.key}", ""))[1] == (
            {"desktop_tools": True}
        )
    finally:
        await world.manager.close_all()


@pytest.mark.parametrize("reset", [False, True])
@pytest.mark.usefixtures("ample_host_free_memory")
@pytest.mark.asyncio
async def test_a_session_a_summon_started_ahead_lists_the_tools(
    cfg, tmp_path, monkeypatch, reset: bool
) -> None:
    """The summon starts the chat's own session once; the ask's turn then finds it live.

    A reset chat too: its entry names the dropped session and has none to resume.
    """
    from kiro_crew.config import live

    world = _World(cfg, tmp_path)
    live.watch().prime(cfg)
    monkeypatch.setattr("kiro_crew.dashboard.chat_runner.KiroCrewConfig.load", lambda: cfg)
    monkeypatch.setattr(cuda, "_computer_use_on", lambda: True)
    monkeypatch.setattr(
        "kiro_crew.dashboard.request_priority.owner_start_priority",
        lambda _request: StartPriority.FOREGROUND,
    )
    agent = cuda.DesktopAgent(world.state, is_macos=lambda: True, hold=SimpleNamespace())
    slot = world.ask_route_slot()
    if reset:
        world.manager._session_map.set(f"dashboard:{slot.key}", "dropped-sid")
        assert world.manager._session_map.clear_sid(f"dashboard:{slot.key}")
    try:
        for _ in range(3):
            await cuda._start_ahead(agent, SimpleNamespace(), agent.summons)
        await slot._eager_spawn_task
        await cuda._start_ahead(agent, SimpleNamespace(), agent.summons)
        assert world.manager.has_session(f"dashboard:{slot.key}")
        assert len(world.answers) == 1, "one start"
        _assert_lists_the_tools(world.answers[0])
        assert (slot.messages, slot._pending_context) == ([], [])
    finally:
        await world.manager.close_all()


@pytest.mark.usefixtures("ample_host_free_memory")
@pytest.mark.asyncio
async def test_a_summon_starts_the_chat_again_after_an_unused_start_expired(
    cfg, tmp_path, monkeypatch
) -> None:
    """The idle sweep ends a session no turn used; the next summon starts a fresh one."""
    from kiro_crew.acp.provider_labels import PROVIDER_LABEL_KAS
    from kiro_crew.config import live

    world = _World(cfg, tmp_path)
    live.watch().prime(cfg)
    monkeypatch.setattr("kiro_crew.dashboard.chat_runner.KiroCrewConfig.load", lambda: cfg)
    monkeypatch.setattr(cuda, "_computer_use_on", lambda: True)
    monkeypatch.setattr(
        "kiro_crew.dashboard.request_priority.owner_start_priority",
        lambda _request: StartPriority.FOREGROUND,
    )
    agent = cuda.DesktopAgent(world.state, is_macos=lambda: True, hold=SimpleNamespace())
    slot = world.ask_route_slot()
    key = f"dashboard:{slot.key}"
    try:
        await cuda._start_ahead(agent, SimpleNamespace(), agent.summons)
        await slot._eager_spawn_task
        session = world.manager._sessions[key]
        # What a real KAS session leaves in the map and shows at its teardown.
        world.manager._session_map.set(key, "unused-sid", provider=PROVIDER_LABEL_KAS)
        handle = SimpleNamespace(session_id="unused-sid", holds_engine_state=False)
        session.provider.is_kas_backend = True
        session.provider._client = SimpleNamespace(_owns_runtime=True, _handle=handle)
        session.last_used -= 7200
        await world.manager._expire_idle(3600)
        assert not world.manager.has_session(key)
        await cuda._start_ahead(agent, SimpleNamespace(), agent.summons)
        await slot._eager_spawn_task
        assert world.manager.has_session(key)
    finally:
        await world.manager.close_all()


@pytest.mark.asyncio
async def test_a_summon_reads_no_session_file_on_the_loop(cfg, tmp_path, monkeypatch) -> None:
    """Resume or fresh is told from memory; the start itself looks at the saved files."""
    from kiro_crew import session_map

    world = _World(cfg, tmp_path)
    resumes: list[bool] = []
    looked: list[str] = []
    monkeypatch.setattr(cuda, "_computer_use_on", lambda: True)
    monkeypatch.setattr(
        "kiro_crew.dashboard.request_priority.owner_start_priority", lambda _request: None
    )
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_runner.schedule_eager_spawn",
        lambda _state, _slot, **kw: resumes.append(kw["allow_resume"]),
    )
    monkeypatch.setattr(
        session_map, "_kiro_sessions_dir", lambda: looked.append("files") or tmp_path
    )
    agent = cuda.DesktopAgent(world.state, is_macos=lambda: True, hold=SimpleNamespace())
    slot = world.ask_route_slot()
    # No label: a kiro-cli session, whose transcript files say whether it can be resumed.
    world.manager._session_map.set(f"dashboard:{slot.key}", "saved-sid")
    looked.clear()
    try:
        await cuda._start_ahead(agent, SimpleNamespace(), agent.summons)
        assert (resumes, looked) == ([True], [])
    finally:
        await world.manager.close_all()


@pytest.mark.asyncio
@pytest.mark.parametrize("store", ["mate-store", ""])
async def test_a_desktop_chat_that_runs_as_a_crew_member_lists_no_session_tool(
    cfg, tmp_path, store
) -> None:
    from kiro_crew.dashboard.handlers import _shared_member_scope as scopes

    world = _World(cfg, tmp_path)
    slot = world.ask_route_slot()
    try:
        await world.start(slot)
        key = f"dashboard:{slot.key}"
        asks = _Asks(world.state, key, "")
        asks[scopes._MEMBER_SCOPE_KEY] = scopes.MemberScope(key, True, store)
        response = await sessions_mod.api_session_tool_policy(asks)
        policy = json.loads(response.body.decode("utf-8"))
        assert response.status == 200 and ("desktop_tools" in policy) is not bool(store)
    finally:
        await world.manager.close_all()


@pytest.mark.asyncio
async def test_the_chat_after_new_and_a_restored_one_list_the_tools(cfg, tmp_path) -> None:
    from kiro_crew.dashboard.state import SlotOrigin

    world = _World(cfg, tmp_path)
    first, second = world.ask_route_slot(), world.ask_route_slot()
    # As a restart rebuilds it: by its key and its recorded origin, agent absent.
    restored = world.state.get_or_create_slot("restored-desk", origin=SlotOrigin.DESKTOP_AGENT)
    try:
        for slot in (first, second, restored):
            assert slot.agent == ""
            _assert_lists_the_tools(await world.start(slot))
    finally:
        await world.manager.close_all()


@pytest.mark.asyncio
async def test_a_chat_whose_agent_changed_lists_the_tools_on_its_next_start(cfg, tmp_path) -> None:
    (tmp_path / "scout.json").write_text(
        json.dumps({"name": "scout", "managedToolPolicy": {"exclude": ["shell"]}}),
        encoding="utf-8",
    )
    world = _World(cfg, tmp_path)
    slot = world.ask_route_slot()
    try:
        await world.start(slot)
        await world.manager.remove(f"dashboard:{slot.key}")
        slot.agent = "scout"
        answer = await world.start(slot, "scout")
        _assert_lists_the_tools(answer)
        assert answer["plain"][1]["exclude"] == ["shell"], "its new agent's own policy"
    finally:
        await world.manager.close_all()


@pytest.mark.asyncio
async def test_the_starting_agents_own_policy_holds_in_the_window(cfg, tmp_path) -> None:
    (tmp_path / "kirocrew.json").write_text(
        json.dumps({"name": "kirocrew", "managedToolPolicy": {"exclude": ["list_sessions"]}}),
        encoding="utf-8",
    )
    world = _World(cfg, tmp_path)
    try:
        answer = await world.start(world.ask_route_slot())
    finally:
        await world.manager.close_all()
    assert answer["plain"][1] == {"exclude": ["list_sessions"], "desktop_tools": True}
    names = [t["name"] for t in answer["listing"][1][LISTING_KEY]["tools"]]
    assert "list_sessions" not in names and set(TOOL_NAMES) <= set(names)


@pytest.mark.asyncio
@pytest.mark.parametrize("desktop_with_the_preview_off", [False, True])
async def test_a_plain_chat_is_answered_in_that_window_as_before(
    cfg, tmp_path, monkeypatch, desktop_with_the_preview_off
) -> None:
    world = _World(cfg, tmp_path)
    slot = world.state.get_or_create_slot("plain")
    if desktop_with_the_preview_off:
        slot = world.ask_route_slot()
        monkeypatch.setattr(cuda, "preview_on", lambda: False)
    try:
        answer = await world.start(slot)
    finally:
        await world.manager.close_all()
    assert answer["plain"] == (404, {"error": "agent not resolved"})
    status, body = answer["listing"]
    assert status == 200 and "desktop_tools" not in body
    assert not {t["name"] for t in body[LISTING_KEY]["tools"]} & set(TOOL_NAMES)


@pytest.mark.asyncio
async def test_a_desktop_chat_takes_no_process_from_the_warm_pool(
    cfg, tmp_path, monkeypatch
) -> None:
    # A pooled process listed its tools for no session, before this chat existed.
    world = _World(cfg, tmp_path)
    slot = world.ask_route_slot()
    plain = world.state.get_or_create_slot("plain")
    monkeypatch.setattr(
        identity,
        "_lookups",
        identity.Lookups(
            slot_origin=cuda.slot_origin_lookup(world.state),
            parent_of=cuda.parent_lookup(world.state),
        ),
    )
    decided: dict[str, str] = {}
    monkeypatch.setattr(world.manager, "_pool_size", 1)
    monkeypatch.setattr(
        world.manager,
        "_record_pool_decision",
        lambda decision, key: decided.__setitem__(key, decision),
    )
    try:
        for one in (slot, plain):
            await world.start(one)
    finally:
        await world.manager.close_all()
    assert decided[f"dashboard:{slot.key}"] == "bypass_desktop_agent"
    assert decided[f"dashboard:{plain.key}"] != "bypass_desktop_agent"
