"""``ctx.chat_slots.open(agent=, workspace=)``: a new slot's agent, judged as the route judges it.

An app that opens its own chat slot may name the agent and workspace the slot runs on
(App Kit seam level 23), as ``POST /api/chat/slots`` lets an app name the agent of a
slot it creates. What these tests pin is the refusal the route applies to an app, an
agent that would run the session as a Bot's own, and that it is decided by the same
resolution the route runs before anything is created; plus that an agent resolution
that cannot run refuses rather than stamping an unchecked agent.

The gateway's resolution is replaced by a recorder at ``chat_handlers``, the module the
SDK reads it from; no real config or agent file is read.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.apps.chat_slot_sdk import AGENT_UNCHECKED_DENIED, ChatSlotRefused, ChatSlotSDK
from kiro_crew.dashboard import chat_handlers

APP = "slot-probe"
KEY = f"{APP}-job-1"
#: Names a hang only; every awaited call here finishes on its own signal.
_BOUND = 30.0


class _Slot:
    def __init__(self, key: str, app: str, fields: dict[str, Any]) -> None:
        self.key = key
        self._app = app
        self.project = ""
        self.agent = fields.get("agent", "")
        self.workspace = fields.get("workspace", "default")
        self.model = fields.get("model", "")


class _State:
    def __init__(self) -> None:
        self._slots: dict[str, _Slot] = {}
        self.conversation_log = None
        self.created: list[dict[str, Any]] = []

    def get_slot(self, key: str) -> _Slot | None:
        return self._slots.get(key)

    def get_or_create_slot(self, *, name: str, app: str = "", **fields: Any) -> _Slot:
        self.created.append({"name": name, "app": app, **fields})
        return self._slots.setdefault(name, _Slot(name, app, fields))


def _run(coro: Any) -> Any:
    return asyncio.run(asyncio.wait_for(coro, _BOUND))


@pytest.fixture
def resolution(monkeypatch):
    """The route's resolution, recorded; answers a non-Bot agent bound to ``team``."""
    seen: dict[str, Any] = {"calls": [], "denials": []}
    cfg = SimpleNamespace(workspaces={})
    bindings = SimpleNamespace(requested_resolved=True, workspace_dir="/ws/team", bot=False)

    async def _resolve(config, agent, *, project_dir=None, agent_kind=""):
        seen["calls"].append((config, agent, project_dir, agent_kind))
        return bindings

    monkeypatch.setattr(chat_handlers, "_resolved_birth_bindings", _resolve)
    monkeypatch.setattr(chat_handlers, "KiroCrewConfig", SimpleNamespace(load=lambda: cfg))
    monkeypatch.setattr(chat_handlers, "selects_bot_identity", lambda b: bool(b.bot))
    monkeypatch.setattr(
        chat_handlers, "_workspace_name_for_dir", lambda c, d: "team" if d == "/ws/team" else ""
    )
    monkeypatch.setattr(
        chat_handlers,
        "audit_app_slot_denial",
        lambda app, op, name, reason: seen["denials"].append((app, op, name, reason)),
    )
    seen["cfg"] = cfg
    seen["bindings"] = bindings
    return seen


def test_open_stamps_the_agent_and_the_workspace_it_is_bound_to(resolution):
    state = _State()
    slot, created = _run(ChatSlotSDK(APP).open(state, KEY, agent="reviewer"))
    assert created
    assert (slot.agent, slot.workspace) == ("reviewer", "team")
    assert resolution["calls"] == [(resolution["cfg"], "reviewer", None, "")]
    assert resolution["denials"] == []


def test_a_named_workspace_is_stamped_as_named(resolution):
    state = _State()
    slot, _ = _run(ChatSlotSDK(APP).open(state, KEY, agent="reviewer", workspace="other"))
    assert (slot.agent, slot.workspace) == ("reviewer", "other")


def test_a_workspace_alone_is_stamped_without_resolving_an_agent(resolution):
    state = _State()
    slot, _ = _run(ChatSlotSDK(APP).open(state, KEY, workspace="other"))
    assert (slot.agent, slot.workspace) == ("", "other")
    assert resolution["calls"] == []


def test_no_agent_leaves_the_slots_defaults_and_resolves_nothing(resolution):
    state = _State()
    _run(ChatSlotSDK(APP).open(state, KEY, agent=""))
    assert state.created == [{"name": KEY, "app": APP}]
    assert resolution["calls"] == []


def test_an_agent_that_runs_as_a_bot_is_refused_audited_and_creates_nothing(resolution):
    resolution["bindings"].bot = True
    state = _State()
    with pytest.raises(ChatSlotRefused, match="Bot"):
        _run(ChatSlotSDK(APP).open(state, KEY, agent="bots-own"))
    assert state.created == []
    assert resolution["denials"] == [
        (APP, "chat_slot_create", KEY, chat_handlers.BOT_IDENTITY_DENIED)
    ]


def test_an_agent_that_cannot_be_resolved_is_refused_and_creates_nothing(monkeypatch, resolution):
    async def _broken(*_args, **_kwargs):
        raise OSError("config unreadable")

    monkeypatch.setattr(chat_handlers, "_resolved_birth_bindings", _broken)
    state = _State()
    with pytest.raises(ChatSlotRefused, match="could not be checked"):
        _run(ChatSlotSDK(APP).open(state, KEY, agent="reviewer"))
    assert state.created == []
    assert resolution["denials"] == [(APP, "chat_slot_create", KEY, AGENT_UNCHECKED_DENIED)]


def test_an_unresolved_agent_is_stamped_as_named_like_the_route_stores_it(resolution):
    resolution["bindings"].requested_resolved = False
    state = _State()
    slot, _ = _run(ChatSlotSDK(APP).open(state, KEY, agent="not-yet"))
    assert slot.agent == "not-yet"


def test_the_agent_resolves_in_the_judged_projects_scope(monkeypatch, resolution):
    async def _judge(raw, *, caller):
        return "/work/repo", None

    monkeypatch.setattr(chat_handlers, "_resolved_birth_project", _judge)
    state = _State()
    slot, _ = _run(ChatSlotSDK(APP).open(state, KEY, project="repo", agent="reviewer"))
    assert resolution["calls"] == [(resolution["cfg"], "reviewer", "/work/repo", "")]
    assert slot.project == "/work/repo"


def test_an_existing_slot_keeps_its_agent_and_is_not_resolved(resolution):
    state = _State()
    state._slots[KEY] = _Slot(KEY, APP, {"agent": "first", "workspace": "w1"})
    slot, created = _run(ChatSlotSDK(APP).open(state, KEY, agent="second", workspace="w2"))
    assert not created
    assert (slot.agent, slot.workspace) == ("first", "w1")
    assert resolution["calls"] == []


@pytest.mark.parametrize("field", ["agent", "workspace"])
def test_a_field_that_is_not_text_is_refused_before_anything(field, resolution):
    state = _State()
    with pytest.raises(ValueError, match=field):
        _run(ChatSlotSDK(APP).open(state, KEY, **{field: 7}))
    assert state.created == []


def test_the_route_and_the_seam_share_one_resolution_that_rescans_once(monkeypatch):
    calls: list[tuple[str, Any]] = []
    answers = iter([False, True])

    def _resolve(cfg, agent, *, project_dir, validate_memory_files, selection_kind):
        calls.append((agent, project_dir))
        return SimpleNamespace(requested_resolved=next(answers))

    async def _rescan() -> bool:
        return True

    monkeypatch.setattr(chat_handlers, "resolve_agent_bindings", _resolve)
    monkeypatch.setattr("kiro_crew.config.loader_snapshots.rescan_before_refusal", _rescan)
    bindings = _run(chat_handlers._resolved_birth_bindings(object(), "tpl", project_dir="/p"))
    assert bindings.requested_resolved is True
    assert calls == [("tpl", "/p"), ("tpl", "/p")]


def test_a_member_pick_is_never_rescanned(monkeypatch):
    calls: list[str] = []

    def _resolve(cfg, agent, *, project_dir, validate_memory_files, selection_kind):
        calls.append(selection_kind)
        return SimpleNamespace(requested_resolved=False)

    async def _rescan() -> bool:  # pragma: no cover - asserted not to run
        raise AssertionError("a member pick is not rescanned")

    monkeypatch.setattr(chat_handlers, "resolve_agent_bindings", _resolve)
    monkeypatch.setattr("kiro_crew.config.loader_snapshots.rescan_before_refusal", _rescan)
    _run(
        chat_handlers._resolved_birth_bindings(object(), "m", project_dir=None, agent_kind="member")
    )
    assert calls == ["member"]
