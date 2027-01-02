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


def _live(session_id: str, backend: str = ACP_BACKEND_KAS):
    """A chat's live session provider on *backend*, as ``session_binding`` reads one."""
    runtime = SimpleNamespace(acp_backend=backend)
    return SimpleNamespace(client=SimpleNamespace(runtime=runtime, session_id=session_id))


def test_a_chat_has_the_workflow_tools_only_on_the_session_started_with_them(monkeypatch):
    # Given: chat-1 recorded as loaded on Kiro Agent session s1 with workflows on
    monkeypatch.setattr(chat, "_ENABLED_CHATS", {})
    chat.note_workflow_chat("dashboard:chat-1", "s1")

    # When / Then: only that live session has them, under either spelling of the chat
    assert chat.has_kas_workflows("chat-1", _live("s1"))
    assert chat.has_kas_workflows("dashboard:chat-1", _live("s1"))
    assert not chat.has_kas_workflows("chat-1", _live("s2"))
    assert not chat.has_kas_workflows("chat-1", _live("s1", backend="kiro"))
    assert not chat.has_kas_workflows("chat-1", None)
    assert not chat.has_kas_workflows("", _live("s1"))


@pytest.mark.asyncio
async def test_asking_with_the_switch_off_keeps_the_running_session_on_record(monkeypatch):
    # Given: chat-1 recorded on s1 with workflows on, then the switch off
    monkeypatch.setattr(chat, "_ENABLED_CHATS", {})
    chat.note_workflow_chat("chat-1", "s1")
    monkeypatch.setattr(chat, "chat_workflows_enabled", lambda: False)

    # When: the chat's next session start asks
    assert await chat.wants_workflows("dashboard:chat-1") is False

    # Then: s1 still has the tools until KAS accepts a session without them;
    # a worker or channel session never asks
    assert chat.has_kas_workflows("chat-1", _live("s1"))
    assert await chat.wants_workflows("worker:abc") is False


@pytest.mark.asyncio
async def test_asking_whether_a_chat_wants_workflows_records_nothing(monkeypatch):
    # Given: the switch on, and no chat recorded
    monkeypatch.setattr(chat, "_ENABLED_CHATS", {})
    monkeypatch.setattr(chat, "chat_workflows_enabled", lambda: True)

    # When: a chat's session start asks
    wants = await chat.wants_workflows("dashboard:chat-1")

    # Then: it wants them, and only the start's own record names the chat
    assert wants is True
    assert not chat.has_kas_workflows("chat-1", _live("s1"))
    assert await chat.wants_workflows("worker:abc") is False


@pytest.mark.parametrize("accepted", [("s-left", "s-live"), ("s-live", "s-left")])
def test_a_start_the_chat_did_not_keep_leaves_the_live_session_on_record(monkeypatch, accepted):
    # Given: a chat whose project was picked while its first session was still starting, so
    # KAS accepts two starts for it with workflows on, in either order
    monkeypatch.setattr(chat, "_ENABLED_CHATS", {})
    monkeypatch.setattr(chat, "_SWITCHABLE_CHATS", {})
    monkeypatch.setattr(chat, "_UNSETTLED_CHATS", {})
    for session_id in accepted:
        chat.note_accepted_start("dashboard:chat-1", session_id, chat.WorkflowStart(True, True))

    # Then: the session the chat runs on has the tools and takes the switch
    assert chat.has_kas_workflows("chat-1", _live("s-live"))
    assert chat.takes_workflow_switch("chat-1", _live("s-live"))

    # When: a set on the live session gets no answer, then the other one is recorded again
    chat.note_unsettled_switch("chat-1", "s-live")
    chat.note_accepted_start("chat-1", "s-left", chat.WorkflowStart(False, False))

    # Then: the live one is still owed the switch, and no other chat reads its record
    assert chat.switch_unsettled("chat-1", _live("s-live"))
    assert chat.takes_workflow_switch("chat-1", _live("s-live"))
    assert not chat.takes_workflow_switch("chat-1", _live("s-left"))
    assert not chat.takes_workflow_switch("chat-2", _live("s-live"))


def test_the_record_of_chats_with_workflows_is_bounded(monkeypatch):
    monkeypatch.setattr(chat, "_ENABLED_CHATS", {})
    monkeypatch.setattr(chat, "_MAX_ENABLED_CHATS", 2)
    for n in range(3):
        chat.note_workflow_chat(f"chat-{n}", f"s{n}")
    assert list(chat._ENABLED_CHATS.values()) == ["chat-1", "chat-2"]
    assert all(len(digest) == 64 for digest in chat._ENABLED_CHATS), "ids kept by digest"


def test_a_chat_switched_off_keeps_its_session_switchable_but_without_the_tools(monkeypatch):
    # Given: chat-1 recorded on Kiro Agent session s1 with workflows on
    monkeypatch.setattr(chat, "_ENABLED_CHATS", {})
    monkeypatch.setattr(chat, "_SWITCHABLE_CHATS", {})
    chat.note_workflow_chat("dashboard:chat-1", "s1")
    assert chat.takes_workflow_switch("chat-1", _live("s1"))

    # When: KAS accepted workflows off for s1
    chat.note_switchable_chat("chat-1", "s1")

    # Then: s1 has no workflow tools for its next turn, and the switch still reaches it
    # and no other session; turning it on again gives the tools back
    assert not chat.has_kas_workflows("chat-1", _live("s1"))
    assert chat.takes_workflow_switch("dashboard:chat-1", _live("s1"))
    assert not chat.takes_workflow_switch("chat-1", _live("s2"))
    assert not chat.takes_workflow_switch("chat-1", _live("s1", backend="kiro"))
    chat.note_workflow_chat("chat-1", "s1")
    assert chat.has_kas_workflows("chat-1", _live("s1"))


def test_forgetting_a_chat_takes_it_out_of_both_records(monkeypatch):
    # Given: chat-1 on s1 with workflows on, and chat-2 on s2 switchable
    monkeypatch.setattr(chat, "_ENABLED_CHATS", {})
    monkeypatch.setattr(chat, "_SWITCHABLE_CHATS", {})
    chat.note_workflow_chat("chat-1", "s1")
    chat.note_switchable_chat("chat-2", "s2")

    # When: both are forgotten
    chat.forget_workflow_chat("chat-1", "s1")
    chat.forget_workflow_chat("dashboard:chat-2", "s2")

    # Then: neither has the tools nor takes the switch
    assert not chat.has_kas_workflows("chat-1", _live("s1"))
    assert not chat.takes_workflow_switch("chat-1", _live("s1"))
    assert not chat.takes_workflow_switch("chat-2", _live("s2"))


def test_the_record_of_switchable_chats_is_bounded(monkeypatch):
    monkeypatch.setattr(chat, "_SWITCHABLE_CHATS", {})
    monkeypatch.setattr(chat, "_MAX_ENABLED_CHATS", 2)
    for n in range(3):
        chat.note_switchable_chat(f"chat-{n}", f"s{n}")
    assert list(chat._SWITCHABLE_CHATS.values()) == ["chat-1", "chat-2"]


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
