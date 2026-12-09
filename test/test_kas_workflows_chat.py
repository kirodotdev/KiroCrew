"""``kas_workflows.chat``: the switch a chat starts with, its tools, and the rewind guard."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
from kiro_crew.config import live
from kiro_crew.kas_workflows import chat
from kiro_crew.kas_workflows import router as router_mod
from kiro_crew.kas_workflows import wire
from kiro_crew.testing.wait import await_until


def _cfg(backend: str = ACP_BACKEND_KAS, on: bool = True) -> SimpleNamespace:
    return SimpleNamespace(agent=SimpleNamespace(acp_backend=backend, kas_workflows=on))


# ── The switch ──


@pytest.fixture
def _wired(monkeypatch):
    """The dashboard's turn starter, as the dashboard's startup installs it."""
    monkeypatch.setattr(router_mod, "_TURN_STARTER", object())


def test_the_switch_reads_the_live_config(monkeypatch, _wired):
    monkeypatch.setattr(live, "snapshot", lambda: _cfg(on=True))
    assert chat.chat_workflows_enabled() is True
    monkeypatch.setattr(live, "snapshot", lambda: _cfg(on=False))
    assert chat.chat_workflows_enabled() is False
    monkeypatch.setattr(live, "snapshot", lambda: _cfg(backend="claude", on=True))
    assert chat.chat_workflows_enabled() is False


def test_the_switch_falls_back_to_the_saved_config(monkeypatch, _wired):
    from kiro_crew.config import KiroCrewConfig

    monkeypatch.setattr(live, "snapshot", lambda: None)
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: _cfg(on=True)))
    assert chat.chat_workflows_enabled() is True


def test_the_switch_changes_nothing_until_the_dashboard_is_wired(monkeypatch):
    monkeypatch.setattr(live, "snapshot", lambda: _cfg(on=True))
    monkeypatch.setattr(router_mod, "_TURN_STARTER", None)
    monkeypatch.setattr(router_mod, "_ROUTER", None)
    assert chat.chat_workflows_enabled() is False, "nothing would answer a run's steps"
    # Read at call time: the starter installed later turns it on with no restart.
    router_mod.install_turn_starter(object())
    try:
        assert chat.chat_workflows_enabled() is True
    finally:
        router_mod.install_turn_starter(None)
    assert chat.chat_workflows_enabled() is False


def test_an_unreadable_config_leaves_the_switch_off(monkeypatch):
    def broken():
        raise OSError("config unreadable")

    monkeypatch.setattr(live, "snapshot", broken)
    assert chat.chat_workflows_enabled() is False


def test_only_update_workflow_is_a_plan_handoff():
    assert chat.is_plan_handoff(wire.TOOL_UPDATE_WORKFLOW)
    assert not chat.is_plan_handoff("run_workflow")
    assert not chat.is_plan_handoff("")


@pytest.mark.asyncio
async def test_a_chat_start_records_whether_its_session_has_workflows(monkeypatch):
    monkeypatch.setattr(chat, "_ENABLED_CHATS", {})
    monkeypatch.setattr(chat, "chat_workflows_enabled", lambda: True)
    assert await chat.wants_workflows("dashboard:chat-1") is True
    # Both spellings of one chat are the same chat.
    assert chat.has_kas_workflows("chat-1") and chat.has_kas_workflows("dashboard:chat-1")
    monkeypatch.setattr(chat, "chat_workflows_enabled", lambda: False)
    assert await chat.wants_workflows("chat-1") is False
    assert not chat.has_kas_workflows("chat-1")
    # A worker or channel session never asks.
    assert await chat.wants_workflows("worker:abc") is False
    assert not chat.has_kas_workflows("")


@pytest.mark.asyncio
async def test_the_record_of_chats_with_workflows_is_bounded(monkeypatch):
    monkeypatch.setattr(chat, "_ENABLED_CHATS", {})
    monkeypatch.setattr(chat, "_MAX_ENABLED_CHATS", 2)
    monkeypatch.setattr(chat, "chat_workflows_enabled", lambda: True)
    for n in range(3):
        assert await chat.wants_workflows(f"chat-{n}")
    assert list(chat._ENABLED_CHATS) == ["chat-1", "chat-2"]


@pytest.mark.asyncio
async def test_a_chat_session_started_during_the_wiring_reads_the_switch_after_it(monkeypatch):
    # Given: the switch on, and a gateway start whose turn starter install has not run yet
    monkeypatch.setattr(live, "snapshot", lambda: _cfg(on=True))
    monkeypatch.setattr(router_mod, "_TURN_STARTER", None)
    monkeypatch.setattr(router_mod, "_ROUTER", None)
    real_enabled = chat.chat_workflows_enabled
    wired_at_read: list[bool] = []

    def enabled() -> bool:
        wired_at_read.append(router_mod.turn_starter_installed())
        return real_enabled()

    monkeypatch.setattr(chat, "chat_workflows_enabled", enabled)

    async def install() -> None:
        router_mod.install_turn_starter(object())

    # When: a chat's session start asks first, and the install task is created after it
    asking = asyncio.create_task(chat.wants_workflows("dashboard:chat-1"))
    wiring = asyncio.create_task(install())
    chat.note_dashboard_wiring(wiring)
    answer = await await_until(asking, what="the session start's answer")

    # Then: it read the switch once the install had ended, and gets the surface
    assert wired_at_read == [True]
    assert answer is True


# ── What a session is sent ──


def test_the_active_agent_gets_the_workflow_tools_and_no_other_does():
    agents = [
        {"id": "crew", "tools": ["fs_read", "run_workflow"]},
        {"id": "other", "tools": ["fs_read"]},
        {"id": "star", "tools": "*"},
    ]
    out = chat.with_workflow_tools(agents, "crew")
    assert out is not None
    assert out[0]["tools"] == ["fs_read", "run_workflow"] + [
        t for t in chat.WORKFLOW_CHAT_TOOLS if t != "run_workflow"
    ]
    assert "send_message" in out[0]["tools"], "KAS's own send_message reaches the chat's steps"
    assert out[1] == agents[1] and out[2] == agents[2]
    assert agents[0]["tools"] == ["fs_read", "run_workflow"], "the batch is copied"
    assert chat.with_workflow_tools(None, "crew") is None
    assert chat.with_workflow_tools([], "crew") == []
    star = chat.with_workflow_tools([{"id": "crew", "tools": "*"}], "crew")
    assert star == [{"id": "crew", "tools": "*"}]


def test_the_setting_merges_into_whatever_meta_is_there():
    from kiro_crew.agent_sdk.tool_search import with_client_meta_settings

    params: dict = {"_meta": {"kiro": {"customAgents": [1], "settings": {"other": True}}}}
    merged = with_client_meta_settings(params, chat.workflow_settings(True))
    assert merged["_meta"]["kiro"] == {
        "customAgents": [1],
        "settings": {"other": True, "workflows": {"enabled": True}},
    }
    odd: dict = {"_meta": {"kiro": {"settings": {"workflows": "x"}}}}
    merged = with_client_meta_settings(odd, chat.workflow_settings(False))
    assert merged["_meta"]["kiro"]["settings"]["workflows"] == {"enabled": False}


def test_only_a_session_driven_with_workflows_on_is_remembered(monkeypatch):
    monkeypatch.setattr(chat, "_WORKFLOW_SESSIONS", {})
    monkeypatch.setattr(chat, "_MAX_WORKFLOW_SESSIONS", 2)
    chat.note_workflow_session("s1", on=True)
    chat.note_workflow_session("s2", on=False)
    assert chat.was_workflow_session("s1") and not chat.was_workflow_session("s2")
    chat.note_workflow_session("s1", on=False)
    assert not chat.was_workflow_session("s1")
    for sid in ("a", "b", "c"):
        chat.note_workflow_session(sid, on=True)
    assert len(chat._WORKFLOW_SESSIONS) == 2, "bounded, oldest dropped"
    assert not chat.was_workflow_session("a") and chat.was_workflow_session("c")


def test_a_huge_session_id_is_remembered_in_a_fixed_size_key(monkeypatch):
    monkeypatch.setattr(chat, "_WORKFLOW_SESSIONS", {})
    huge = "s" * 1_000_000
    chat.note_workflow_session(huge, on=True)
    assert chat.was_workflow_session(huge)
    assert all(len(key) <= 64 for key in chat._WORKFLOW_SESSIONS), "the id is not kept whole"


# ── The rewind guard ──


@pytest.mark.parametrize(
    "value, expected",
    [
        (12.5, 12.5),
        (3, 3.0),
        ("1970-01-01T00:00:10Z", 10.0),
        ("1970-01-01T00:00:10", 10.0),
        ("42", 42.0),
        ("not a time", None),
        ("", None),
        (True, None),
        (None, None),
    ],
)
def test_times_are_read_as_epoch_seconds(value, expected):
    assert chat._epoch(value) == expected


class _Router:
    def __init__(self, rows):
        self._rows = rows

    def rows(self):
        if isinstance(self._rows, Exception):
            raise self._rows
        return self._rows


def _row(wid, status, created, slot="chat-1"):
    return {
        "workflowId": wid,
        "name": wid.upper(),
        "status": status,
        "createdAt": created,
        "slotKey": slot,
    }


def test_runs_since_splits_this_chats_later_runs_by_status(monkeypatch):
    rows = [
        _row("early", wire.STATUS_RUNNING, 5.0),
        _row("live", wire.STATUS_RUNNING, 20.0),
        _row("done", "completed", 30.0),
        _row("unknown-start", wire.STATUS_RUNNING, None),
        _row("elsewhere", wire.STATUS_RUNNING, 40.0, slot="chat-2"),
    ]
    monkeypatch.setattr(router_mod, "_ROUTER", _Router(rows))
    live_runs, ended = chat.runs_since("dashboard:chat-1", 10.0)
    assert [r["workflowId"] for r in live_runs] == ["live", "unknown-start"]
    assert ended == [{"workflowId": "done", "name": "DONE"}]
    # A message time it cannot read rules nothing out.
    live_runs, _ = chat.runs_since("chat-1", "garbled")
    assert [r["workflowId"] for r in live_runs] == ["early", "live", "unknown-start"]


def test_no_router_or_no_chat_means_no_runs(monkeypatch):
    monkeypatch.setattr(router_mod, "_ROUTER", None)
    assert chat.runs_since("chat-1", 0) == ([], [])
    monkeypatch.setattr(router_mod, "_ROUTER", _Router([_row("live", wire.STATUS_RUNNING, 1.0)]))
    assert chat.runs_since("", 0) == ([], [])


def test_the_rewind_is_refused_while_a_later_run_is_live(monkeypatch):
    monkeypatch.setattr(router_mod, "_ROUTER", _Router([_row("live", wire.STATUS_RUNNING, 20.0)]))
    refusal = chat.rewind_refusal("chat-1", 10.0)
    assert refusal == {
        "error": chat.REWIND_REFUSED_MESSAGE,
        "code": chat.REWIND_REFUSED_CODE,
        "runs": [{"workflowId": "live", "name": "LIVE"}],
    }
    monkeypatch.setattr(router_mod, "_ROUTER", _Router([_row("done", "completed", 20.0)]))
    assert chat.rewind_refusal("chat-1", 10.0) is None


def test_unreadable_rows_refuse_the_rewind(monkeypatch):
    monkeypatch.setattr(router_mod, "_ROUTER", _Router(RuntimeError("rows broke")))
    with pytest.raises(chat.RunsUnreadable):
        chat.runs_since("chat-1", 0)
    assert chat.rewind_refusal("chat-1", 0) == {
        "error": chat.REWIND_UNREADABLE_MESSAGE,
        "code": chat.REWIND_REFUSED_CODE,
        "runs": [],
    }
