"""Every level-24 chat slot refusal leaves exactly one SEL denial row, and an allowed call none.

A refusal an app meets through ``ctx.chat_slots`` must be as visible in the security
event log as the one it meets through the matching dashboard route, so each writes one
row through the host's own writer, in the host route's wording where that route has a
refusal of its own: ``slot_ownership.audit_app_slot_denial`` (the app-isolation row) for
a Bot identity on ``open``, a legacy key nobody holds, a slot that is not the app's and a
session that is not the slot's own, and the model picker's owner-only row for the
"Auto (decision model)" arm. These tests run the real writers against a recording log,
so a refusal that records nothing, or records twice, fails here.
"""

from __future__ import annotations

import asyncio
import contextlib
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.apps.chat_slot_sdk import (
    STALE_SLOT_DENIED,
    ChatSlotRefused,
    ChatSlotSDK,
)
from kiro_crew.dashboard import chat_handlers
from kiro_crew.dashboard.slot_ownership import (
    AGENT_CHECK_UNAVAILABLE,
    APP_ISOLATION_SOURCE,
    BOT_IDENTITY_DENIED,
    SESSION_CONTROL_DENIED,
)

APP = "slot-probe"
KEY = f"{APP}-crew-1"
#: Names a hang only; every awaited call here finishes on its own signal.
_BOUND = 30.0


class _Slot:
    def __init__(self, key: str = KEY, app: str | None = APP) -> None:
        self.key = key
        if app is not None:
            self._app = app
        self.linked_session_key = ""
        self.model = "work-model"
        self._model_pick_gen = 1
        self._pending_model_pick: Any = None
        self._trust = True
        self.running = False


class _Sessions:
    def set_approval_policy(self, key: str, policy: str) -> None:
        pass


class _State:
    def __init__(self, *slots: _Slot) -> None:
        self._slots = {slot.key: slot for slot in slots}
        self.sessions = _Sessions()
        self.conversation_log = None
        self.created: list[str] = []

    def get_slot(self, key: str) -> _Slot | None:
        return self._slots.get(key)

    def get_or_create_slot(self, *, name: str, app: str = "", **_fields: Any) -> _Slot:
        self.created.append(name)
        return self._slots.setdefault(name, _Slot(name, app))

    def suspend_slots_push(self) -> Any:
        return contextlib.nullcontext()

    def push_slots_update(self) -> None:
        pass


def _run(coro: Any) -> Any:
    return asyncio.run(asyncio.wait_for(coro, _BOUND))


@pytest.fixture
def log(monkeypatch):
    """Every SEL row the host's writers record, the app-isolation one and the sel facade's."""
    rows: list[dict[str, Any]] = []
    recorder = SimpleNamespace(log_api_access=lambda **row: rows.append(row))
    monkeypatch.setattr("kiro_crew.dashboard.slot_ownership.sel", lambda: recorder)
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: recorder)
    return rows


def _denials(rows: list[dict[str, Any]]) -> list[tuple[str, str, str, str]]:
    return [
        (row["caller"], row["operation"], row.get("source", ""), row.get("error", ""))
        for row in rows
        if row.get("outcome") == "denied"
    ]


def _isolation(operation: str, reason: str) -> tuple[str, str, str, str]:
    return (APP, operation, APP_ISOLATION_SOURCE, reason)


# ── open(agent=) ────────────────────────────────────────────────────────────


@pytest.fixture
def agent(monkeypatch):
    """The route's agent resolution, answering a plain agent unless told otherwise."""
    bindings = SimpleNamespace(requested_resolved=True, workspace_dir="/ws", bot=False)
    seen: dict[str, Any] = {"bindings": bindings, "error": None}

    async def _resolve(cfg, name, *, project_dir=None, agent_kind=""):
        if seen["error"] is not None:
            raise seen["error"]
        return bindings

    monkeypatch.setattr(chat_handlers, "_resolved_birth_bindings", _resolve)
    monkeypatch.setattr(chat_handlers, "KiroCrewConfig", SimpleNamespace(load=lambda: object()))
    monkeypatch.setattr(
        "kiro_crew.dashboard.slot_ownership.selects_bot_identity", lambda b: bool(b.bot)
    )
    monkeypatch.setattr(chat_handlers, "_workspace_name_for_dir", lambda cfg, d: "team")
    return seen


def test_a_bot_identity_on_open_writes_the_routes_one_denial_row(log, agent):
    agent["bindings"].bot = True
    with pytest.raises(ChatSlotRefused):
        _run(ChatSlotSDK(APP).open(_State(), KEY, agent="bots-own"))
    assert _denials(log) == [_isolation("chat_slot_create", BOT_IDENTITY_DENIED)]


def test_an_agent_that_cannot_be_checked_writes_one_denial_row(log, agent):
    agent["error"] = OSError("config unreadable")
    with pytest.raises(ChatSlotRefused):
        _run(ChatSlotSDK(APP).open(_State(), KEY, agent="reviewer"))
    assert _denials(log) == [_isolation("chat_slot_create", AGENT_CHECK_UNAVAILABLE)]


def test_an_allowed_agent_on_open_writes_no_denial_row(log, agent):
    state = _State()
    _run(ChatSlotSDK(APP).open(state, KEY, agent="reviewer"))
    assert state.created == [KEY]
    assert _denials(log) == []


# ── set_model ───────────────────────────────────────────────────────────────


@pytest.fixture
def picker(monkeypatch):
    """The model picker's id rules and the session control, answering an allowed switch."""
    monkeypatch.setattr(chat_handlers, "_is_jev_route_pick", lambda raw: raw == "auto:route")
    monkeypatch.setattr(chat_handlers, "_normalize_model", lambda model: model)
    monkeypatch.setattr(chat_handlers, "_model_rejected_reason", lambda model, **_kw: None)
    control = "kiro_crew.dashboard.session_control"
    monkeypatch.setattr(f"{control}.model_switch_deferred", lambda state, slot: "")
    monkeypatch.setattr(f"{control}.arm_model_switch_reset", lambda state, slot: None)


@pytest.mark.parametrize(
    ("owner", "reason"),
    [
        ("another", "app does not own this slot"),
        (f"{APP}-tools", "app does not own this slot"),
        (None, "app cannot access unscoped slots"),
    ],
)
def test_set_model_on_a_slot_the_app_does_not_own_writes_one_row(log, picker, owner, reason):
    slot = _Slot(app=owner)
    with pytest.raises(ChatSlotRefused):
        ChatSlotSDK(APP).set_model(_State(slot), slot, "triage")
    assert _denials(log) == [_isolation("slot_model", reason)]


def test_set_model_on_a_kept_slot_object_writes_one_row(log, picker):
    kept = _Slot()
    with pytest.raises(ChatSlotRefused):
        ChatSlotSDK(APP).set_model(_State(_Slot()), kept, "triage")
    assert _denials(log) == [_isolation("slot_model", STALE_SLOT_DENIED)]


def test_set_model_on_a_channel_threads_session_writes_the_pickers_one_row(log, picker):
    slot = _Slot()
    slot.linked_session_key = "slack:1700000000.000100"
    with pytest.raises(ChatSlotRefused):
        ChatSlotSDK(APP).set_model(_State(slot), slot, "triage")
    assert _denials(log) == [
        _isolation("chat.slot_model", "app does not own the session this slot is linked to")
    ]


def test_the_decision_model_arm_writes_the_pickers_owner_only_row(log, picker):
    slot = _Slot()
    with pytest.raises(ChatSlotRefused):
        ChatSlotSDK(APP).set_model(_State(slot), slot, "auto:route")
    assert _denials(log) == [
        (f"app:{APP}", "chat_slot_model_jev_route", "owner_only", "non-owner identity rejected")
    ]
    assert slot.model == "work-model"


def test_an_allowed_model_switch_writes_no_denial_row(log, picker):
    slot = _Slot()
    assert ChatSlotSDK(APP).set_model(_State(slot), slot, "triage") == ""
    assert _denials(log) == []


# ── revoke_trust ────────────────────────────────────────────────────────────


@pytest.mark.parametrize("owner", ["another", f"{APP}-tools", None])
def test_revoke_on_a_slot_the_app_does_not_own_writes_the_mode_pickers_one_row(log, owner):
    slot = _Slot(app=owner)
    with pytest.raises(ChatSlotRefused):
        ChatSlotSDK(APP).revoke_trust(_State(slot), slot)
    assert _denials(log) == [_isolation("chat_mode", SESSION_CONTROL_DENIED)]
    assert slot._trust is True


def test_revoke_on_a_kept_slot_object_writes_one_row(log):
    kept = _Slot()
    with pytest.raises(ChatSlotRefused):
        ChatSlotSDK(APP).revoke_trust(_State(_Slot()), kept)
    assert _denials(log) == [_isolation("chat_mode", STALE_SLOT_DENIED)]


def test_revoke_on_a_channel_threads_session_writes_the_mode_pickers_one_row(log):
    slot = _Slot()
    slot.linked_session_key = "slack:1700000000.000100"
    with pytest.raises(ChatSlotRefused):
        ChatSlotSDK(APP).revoke_trust(_State(slot), slot)
    assert _denials(log) == [_isolation("chat_mode", SESSION_CONTROL_DENIED)]
    assert slot._trust is True


def test_an_allowed_revoke_writes_no_denial_row(log):
    slot = _Slot()
    assert ChatSlotSDK(APP).revoke_trust(_State(slot), slot) is True
    assert _denials(log) == []
    assert [row["operation"] for row in log] == ["mode_change:normal"]
