"""Disabling or uninstalling an app stops the loops in a person's chats on its agents.

A person's chat has no ``_app`` stamp but can run an app's agent (``<app>--<agent>.json``,
which ``deregister_app`` removes); its loops stop with the app's own, audited alike.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS, ACP_BACKEND_KIRO
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.apps import app_loops, manager, teardown
from kiro_crew.autonudge import NudgeLoop
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.paths import kiro_agents_dir
from kiro_crew.dashboard import chat_handlers
from kiro_crew.dashboard.chat_utils_slots import effective_session_key

APP = "loop-probe"
LONGER = f"{APP}-two"  # starts with APP's name: none of its files is APP's
OTHER = "other-app"
BARE = "bare-app"  # installed, and ships no agent
#: Slot key -> (agent, agent_kind, _app). ``None`` leaves the slot unstamped.
SLOTS: dict[str, tuple[str, str, str | None]] = {
    "chat-bare": ("scout", "template", None),
    "chat-stem": (f"{APP}--scout", "template", None),
    "chat-dashed": ("night--shift", "", None),
    "chat-dashed-template": ("night--shift", "template", None),
    "chat-dashed-stem": (f"{APP}--night--shift", "template", None),
    "chat-mine": ("mine", "template", None),
    "chat-longer": ("ranger", "template", None),
    "chat-longer-stem": (f"{LONGER}--ranger", "template", None),
    "chat-other": ("helper", "", None),
    "chat-bot": ("scout", "member", None),
    "chat-none": ("", "", None),
    "app-own": ("", "", APP),
    "app-other-on-ours": ("scout", "template", OTHER),
    "app-bare": ("", "", BARE),
}
ON_APP = {"chat-bare", "chat-stem", "chat-dashed", "chat-dashed-template", "chat-dashed-stem"}
ON_LONGER = {"chat-longer", "chat-longer-stem"}


def _spec(stem: str, declared: str) -> None:
    folder = kiro_agents_dir()
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{stem}.json").write_text(json.dumps({"name": declared}), encoding="utf-8")


def _plant_specs() -> None:
    """The files the app bridge writes (``<app>--<declared name>``) and a person's own."""
    _spec(f"{APP}--scout", "scout")
    _spec(f"{APP}--night--shift", "night--shift")
    _spec(f"{LONGER}--ranger", "ranger")
    _spec(f"{OTHER}--helper", "helper")
    _spec("mine", "mine")


def _slot(key: str) -> SimpleNamespace:
    agent, kind, app = SLOTS[key]
    slot = SimpleNamespace(key=key, agent=agent, agent_kind=kind, running=False, mode="chat")
    if app is not None:
        slot._app = app
    return slot


def _loops() -> dict[str, NudgeLoop]:
    return {key: NudgeLoop(id=f"loop-{key}", slot_key=key, message="go") for key in SLOTS}


def _service(loops: dict[str, NudgeLoop]) -> MagicMock:
    service = MagicMock()
    service.list_all = lambda: list(loops.values())

    async def _update(loop_id: str, **changes: Any) -> Any:
        for loop in loops.values():
            if loop.id == loop_id:
                loop.active = changes["active"]
                loop.stopped_reason = changes["stopped_reason"]
                return loop
        return None

    service.update = AsyncMock(side_effect=_update)
    return service


def _stopped(loops: dict[str, NudgeLoop]) -> set[str]:
    return {key for key, loop in loops.items() if not loop.active}


def _audited(sel_mock: MagicMock) -> list[dict[str, Any]]:
    return [c.kwargs for c in sel_mock.return_value.log_tool_invocation.call_args_list]


def _audit_row(key: str, app: str = APP) -> dict[str, Any]:
    return {
        "session_key": key,
        "source": f"app:{app}",
        "tool_name": "autonudge_stop",
        "outcome": "success",
        "metadata": {"loop_id": f"loop-{key}", "stopped_reason": "app_disabled"},
    }


@pytest.fixture
def host(monkeypatch: Any) -> SimpleNamespace:
    """The specs on disk, one loop per slot, and the services the teardown reaches."""
    _plant_specs()
    loops = _loops()
    service = _service(loops)
    sel_mock = MagicMock()
    monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: service)
    monkeypatch.setattr("kiro_crew.slack.handler.get_dashboard_state", lambda: None)
    monkeypatch.setattr("kiro_crew.sel.sel", sel_mock)
    monkeypatch.setattr(teardown, "revoke_worker_auto_approve", lambda app: None)
    # No Bot shares a name with these agents; one test below adds one.
    monkeypatch.setattr(KiroCrewConfig, "load", lambda: SimpleNamespace(agents={}))
    slots = {key: _slot(key) for key in SLOTS}
    state = SimpleNamespace(slots=slots, get_slot=slots.get)
    return SimpleNamespace(loops=loops, service=service, sel=sel_mock, state=state)


@pytest.mark.asyncio
async def test_disabling_the_app_stops_the_loops_in_chats_on_its_agents(
    host: SimpleNamespace,
) -> None:
    await teardown.notify_app_disabled(APP, state=host.state)
    assert _stopped(host.loops) == ON_APP | {"app-own"}
    assert {host.loops[key].stopped_reason for key in ON_APP | {"app-own"}} == {"app_disabled"}
    assert sorted(_audited(host.sel), key=lambda row: row["session_key"]) == [
        _audit_row(key) for key in sorted(ON_APP | {"app-own"})
    ]


@pytest.mark.asyncio
async def test_an_app_whose_name_starts_with_another_stops_only_its_own_chats(
    host: SimpleNamespace,
) -> None:
    await teardown.notify_app_disabled(LONGER, state=host.state)
    assert _stopped(host.loops) == ON_LONGER
    assert {row["source"] for row in _audited(host.sel)} == {f"app:{LONGER}"}


@pytest.mark.asyncio
async def test_uninstalling_the_app_stops_the_loops_in_chats_on_its_agents(
    host: SimpleNamespace, monkeypatch: Any
) -> None:
    monkeypatch.setattr(teardown, "on_app_disable", AsyncMock(return_value={}))
    monkeypatch.setattr(teardown, "loaded_hook_manifest", lambda name: None)
    await teardown.stop_app_hooks_for_uninstall(APP, state=host.state)
    assert _stopped(host.loops) == ON_APP | {"app-own"}


@pytest.mark.asyncio
async def test_a_stopped_loop_is_left_as_it_stopped(host: SimpleNamespace) -> None:
    done = host.loops["chat-bare"]
    done.active, done.stopped_reason = False, "manual"
    await app_loops.stop_app_loops(APP, service=host.service, state=host.state)
    assert done.stopped_reason == "manual"
    assert "chat-bare" not in {row["session_key"] for row in _audited(host.sel)}
    assert _stopped(host.loops) == ON_APP | {"app-own"}


@pytest.mark.asyncio
async def test_a_template_chat_runs_the_apps_agent_where_a_bot_shares_its_name(
    host: SimpleNamespace, monkeypatch: Any
) -> None:
    # "night--shift" is also a Bot: with no kind a chat runs the Bot, as a template the app's.
    bots = {"night--shift": object()}
    monkeypatch.setattr(KiroCrewConfig, "load", lambda: SimpleNamespace(agents=bots))
    await app_loops.stop_app_loops(APP, service=host.service, state=host.state)
    assert _stopped(host.loops) == (ON_APP - {"chat-dashed"}) | {"app-own"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("pin", "stops"), [("", False), (f"{APP}--scout.json", True), ("my-scout.json", False)]
)
async def test_a_name_two_specs_declare_is_the_apps_only_when_pinned_to_its_file(
    pin: str, stops: bool, host: SimpleNamespace, monkeypatch: Any
) -> None:
    # The person's own spec declares the name too; with no pin, which one runs is undefined.
    _spec("my-scout", "scout")
    config = SimpleNamespace(
        agents={}, agent=SimpleNamespace(spec_pins={"scout": pin} if pin else {})
    )
    monkeypatch.setattr(KiroCrewConfig, "load", lambda: config)
    await app_loops.stop_app_loops(APP, service=host.service, state=host.state)
    kept = set() if stops else {"chat-bare"}
    assert _stopped(host.loops) == (ON_APP - kept) | {"app-own"}


@pytest.mark.parametrize(
    ("found", "owner"),
    [
        (f"{APP}--notes.json", APP),
        (f"{APP}--notes.md", ""),
        ("Loop_Probe--notes.json", ""),
        ("notes.json", ""),
        (f"../elsewhere/{APP}--notes.json", ""),
    ],
)
def test_only_an_apps_own_json_file_in_the_agents_folder_is_its(
    found: str, owner: str, monkeypatch: Any
) -> None:
    # deregister_app removes only <app>--*.json in the user agents folder.
    monkeypatch.setattr(KiroCrewConfig, "load", lambda: SimpleNamespace(agents={}))
    monkeypatch.setattr(
        "kiro_crew.agent.session_agent_spec_path", lambda name: kiro_agents_dir() / found
    )
    assert app_loops._slot_agent_app(SimpleNamespace(agent="notes", agent_kind="template")) == owner


@pytest.mark.asyncio
@pytest.mark.parametrize("live", [False, True])
@pytest.mark.parametrize("backend", [ACP_BACKEND_KIRO, ACP_BACKEND_KAS])
@pytest.mark.parametrize("palette", [False, True])
async def test_a_project_spec_of_the_name_keeps_the_loop_where_the_backend_runs_it(
    palette: bool, backend: str, live: bool, host: SimpleNamespace, tmp_path: Any, monkeypatch: Any
) -> None:
    # kiro-cli runs the project's spec; KAS, or a palette command's session, the app's file.
    agents = tmp_path / "proj" / ".kiro" / "agents"
    agents.mkdir(parents=True)
    (agents / "scout.json").write_text(json.dumps({"name": "scout"}), encoding="utf-8")
    # *backend* runs: a live session's, else a new one's; a dead session's does not count.
    other = ACP_BACKEND_KAS if backend == ACP_BACKEND_KIRO else ACP_BACKEND_KIRO
    caps, cold = capabilities_for(backend if live else other), other if live else backend
    provider = SimpleNamespace(capabilities=caps, is_process_alive=lambda: live)
    chat = host.state.slots["chat-bare"]
    sessions = SimpleNamespace(get_provider={effective_session_key(chat): provider}.get)
    gateway = SimpleNamespace(sessions=sessions)
    monkeypatch.setattr("kiro_crew.slack.handler.get_dashboard_state", lambda: gateway)
    monkeypatch.setattr(chat_handlers, "configured_backend_for_session", lambda key, cfg: cold)
    chat.project, chat.app_agent_owner = str(tmp_path / "proj"), f"{APP}/scout" if palette else ""
    await app_loops.stop_app_loops(APP, service=host.service, state=host.state)
    kept = {"chat-bare"} if backend == ACP_BACKEND_KIRO and not palette else set()
    assert _stopped(host.loops) == (ON_APP - kept) | {"app-own"}


@pytest.mark.asyncio
async def test_a_slot_stamped_with_an_app_stays_that_apps(host: SimpleNamespace) -> None:
    # OTHER's own slot runs APP's agent: the stamp decides whose slot it is.
    await teardown.notify_app_disabled(OTHER, state=host.state)
    assert _stopped(host.loops) == {"app-other-on-ours", "chat-other"}


@pytest.mark.asyncio
async def test_an_app_with_no_agents_stops_only_its_own_slots(host: SimpleNamespace) -> None:
    await app_loops.stop_app_loops(BARE, service=host.service, state=host.state)
    assert _stopped(host.loops) == {"app-bare"}


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [False, True])
async def test_the_fire_backstop_stops_a_chat_on_a_disabled_apps_agent(
    enabled: bool, host: SimpleNamespace, monkeypatch: Any
) -> None:
    apps = (APP, LONGER, OTHER, BARE)
    records = {name: SimpleNamespace(enabled=enabled or name != APP) for name in apps}
    monkeypatch.setattr(manager, "_read_installed", lambda name, **_: records.get(name))
    expected = set() if enabled else ON_APP | {"app-own"}
    judged, refused = set(), set()
    for key, loop in host.loops.items():
        slot = host.state.get_slot(key)
        if app_loops.app_disabled_for_slot(slot):
            judged.add(key)
        if await app_loops.stop_loop_if_app_disabled(host.service, loop, slot):
            refused.add(key)
    assert judged == expected
    assert refused == expected
    assert _stopped(host.loops) == expected
    assert sorted(_audited(host.sel), key=lambda row: row["session_key"]) == [
        _audit_row(key) for key in sorted(expected)
    ]


@pytest.mark.asyncio
async def test_a_torn_record_refuses_the_fire_and_keeps_the_chats_loop(
    host: SimpleNamespace,
) -> None:
    record = manager.app_dir(APP) / manager.INSTALLED_META_FILENAME
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text('{"enabled": true,', encoding="utf-8")
    loop, slot = host.loops["chat-bare"], host.state.get_slot("chat-bare")
    assert await app_loops.stop_loop_if_app_disabled(host.service, loop, slot) is True
    assert loop.active is True
    assert _audited(host.sel) == []
