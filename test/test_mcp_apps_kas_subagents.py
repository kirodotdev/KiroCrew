"""An MCP App from a KAS engine sub-agent's tool call, drawn in its parent chat.

The session handle copies the ``_meta.kiro.mcpApp`` of a child's finished call
onto its activity event (``acp.kas_child_finished``). The dashboard turn then
gives the app a tool row of its own, labelled with the sub-agent's name
(``chat_turn.tool_results._render_subagent_app``): from a KAS record whose view
the engine reads in the parent's session, or from gatewayd's marker when the
call went through a gateway stub; a stubbed call with no marker stays the
gateway's and gets no row. A call with no app, or whose view cannot be read,
gets no row, and a call renders once.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from chat_test_helpers import _make_state

from kiro_crew import mcp_apps_kas
from kiro_crew.acp.types import ACP_BACKEND_KAS, EVENT_SUBAGENT_ACTIVITY, AcpEvent
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.dashboard.chat_runner import _tcid_identity_key
from kiro_crew.dashboard.state import SlotOrigin
from kiro_crew.mcp_gateway.apps import write_spool

sys.path.insert(0, str(Path(__file__).parent))
from test_kas_native_child_post_hook import _activity, _handle, _update  # noqa: E402
from test_mcp_apps_kas import _Report, _Runtime  # noqa: E402

_APP = {
    "serverName": "probe",
    "toolName": "draw",
    "resourceUri": "ui://probe/app.html",
    "result": {"content": [{"type": "text", "text": "drew"}]},
}
_SUB = "sa-1"
_CALL = "child-tc"


# ── the session handle ──────────────────────────────────────────────────────


def _child_frames(handle: Any, meta: dict[str, Any]) -> AcpEvent:
    _update(
        handle,
        {
            "sessionUpdate": "tool_call",
            "toolCallId": _CALL,
            "title": "@probe/draw",
            "kind": "other",
            "status": "in_progress",
            "rawInput": {"label": "x"},
            "_meta": {"kiro": {"agentSubtaskId": _SUB}},
        },
    )
    return _activity(
        _update(
            handle,
            {
                "sessionUpdate": "tool_call_update",
                "toolCallId": _CALL,
                "status": "completed",
                "rawInput": {"label": "x"},
                "rawOutput": "drew",
                "_meta": {"kiro": {"agentSubtaskId": _SUB, **meta}},
            },
        )
    )


def test_a_childs_finished_call_carries_the_app_the_engine_names() -> None:
    event = _child_frames(_handle(), {"mcpApp": _APP})
    assert event.kind == EVENT_SUBAGENT_ACTIVITY and event.sub_session_id == _SUB
    assert event.mcp_app == _APP and event.mcp_app_input == {"label": "x"}
    # A call that names no app carries none.
    assert _child_frames(_handle(), {}).mcp_app is None


# ── the spool record of a sub-agent's call ──────────────────────────────────


@pytest.fixture
def spool_tmp(tmp_path, monkeypatch):
    d = tmp_path / "mcp-apps"
    monkeypatch.setenv("KIROCREW_MCP_APPS_SPOOL", str(d))
    monkeypatch.delenv("KIROCREW_MCP_APPS", raising=False)
    monkeypatch.setattr("kiro_crew.mcp_gateway.backend_mcp_apps._mcp_apps_enabled", lambda: True)
    return d


def _client(rt: _Runtime) -> Any:
    from kiro_crew.acp import kas_mcp_apps

    return SimpleNamespace(
        kas_projected_agent="kirocrew",
        capabilities=capabilities_for(ACP_BACKEND_KAS),
        kas_mcp_app_channel=lambda: kas_mcp_apps.app_channel(rt, "sess-1"),
    )


@pytest.mark.asyncio
async def test_a_sub_agents_record_names_the_parent_session_and_the_childs_call(spool_tmp) -> None:
    rt = _Runtime()
    sid = await mcp_apps_kas.spool_kas_app(
        _client(rt),
        mcp_app=_APP,
        tool_input=None,
        text="drew",
        tool_call_id=_CALL,
        producing_session_key="dashboard:7",
        agent="kirocrew",
    )
    assert sid is not None
    record = json.loads((spool_tmp / f"{sid}.json").read_text(encoding="utf-8"))
    # The view's calls go to the parent's engine session under the child's call id.
    assert (record["kas_session_id"], record["app_tool_call_id"]) == ("sess-1", _CALL)


# ── the parent chat's row ───────────────────────────────────────────────────


@pytest.fixture
def chat(tmp_path, monkeypatch, spool_tmp):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    # The render frame goes to the owner's sockets only.
    state.broadcast_ws_owners = MagicMock()
    state.push_slots_update = MagicMock()
    slot = state.get_or_create_slot("7", origin=SlotOrigin.USER)
    slot.append("user", "delegate it")
    rt = _Runtime()
    key = _tcid_identity_key(_CALL)
    turn = SimpleNamespace(
        client=_client(rt),
        slot=slot,
        state=state,
        _native_tracker={_SUB: {"engine": True, "agent": "helper", "done": False}},
        _tcid_first_source={key: "d"},
        _tcid_collapsed=set(),
        _native_result_seen=set(),
    )
    return turn


def _finished(**over: Any) -> SimpleNamespace:
    fields: dict[str, Any] = {
        "kind": EVENT_SUBAGENT_ACTIVITY,
        "sub_session_id": _SUB,
        "tool_call_id": _CALL,
        "title": "@probe/draw",
        "tool_final": True,
        "tool_status": "completed",
        "tool_output": "drew",
        "mcp_app": _APP,
        "mcp_app_input": {"label": "x"},
        "mcp_server_name": "probe",
        "tool_name": "draw",
        **over,
    }
    return SimpleNamespace(**fields)


def _renders(turn: Any) -> list[dict[str, Any]]:
    return [
        c.args[1]
        for c in turn.state.broadcast_ws_owners.call_args_list
        if c.args[0] == "mcp_app_render"
    ]


def _app_rows(turn: Any) -> list[dict[str, Any]]:
    return [m for m in turn.slot.messages if (m.get("meta") or {}).get("sub_agent")]


@pytest.mark.asyncio
async def test_a_sub_agents_app_gets_a_labelled_row_of_its_own_once(chat) -> None:
    from kiro_crew.dashboard.chat_runner import _render_subagent_app

    await _render_subagent_app(chat, _finished())
    # A repeated final frame of the same call draws nothing more.
    await _render_subagent_app(chat, _finished())
    [row] = _app_rows(chat)
    assert row["role"] == "tool" and row["content"].endswith("helper · @probe/draw")
    meta = row["meta"]
    assert (meta["tool_call_id"], meta["sub_agent"], meta["output"]) == (_CALL, "helper", "drew")
    assert meta["mcp_app"] is True and meta["mcp_app_lead"] is True
    [payload] = _renders(chat)
    assert (payload["tool_call_id"], payload["sub_agent"]) == (_CALL, "helper")
    assert payload["html"] == "<p>d</p>"


@pytest.mark.asyncio
async def test_a_stubbed_call_renders_from_the_gateways_marker(chat, spool_tmp) -> None:
    from kiro_crew.dashboard.chat_runner import _render_subagent_app

    sid = write_spool(
        {"server": "probe", "tool": "draw", "session_key": "dashboard:7", "html": "<p>g</p>"}
    )
    # The engine names no app for a stub's call here; the marker alone is enough.
    await _render_subagent_app(
        chat, _finished(mcp_app=None, tool_output=f"[kirocrew-mcp-app:{sid}] drew")
    )
    [row] = _app_rows(chat)
    # The marker is stripped from the text the row keeps.
    assert row["meta"]["output"].strip() == "drew" and row["meta"]["mcp_app"] is True
    [payload] = _renders(chat)
    assert payload["html"] == "<p>g</p>" and payload["sub_agent"] == "helper"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "over",
    [
        {"mcp_app": None},  # no app and no marker
        {"tool_final": False, "tool_status": "in_progress"},  # not finished
        {"sub_session_id": "unknown"},  # no engine card
    ],
    ids=["no-app", "running", "no-card"],
)
async def test_no_row_for_a_call_with_no_app_to_draw(chat, over: dict[str, Any]) -> None:
    from kiro_crew.dashboard.chat_runner import _render_subagent_app

    await _render_subagent_app(chat, _finished(**over))
    assert _app_rows(chat) == [] and _renders(chat) == []


@pytest.mark.asyncio
async def test_no_row_for_a_stubbed_call_the_gateway_did_not_render(chat) -> None:
    from kiro_crew.dashboard.chat_runner import _render_subagent_app

    # The helper reaches the parent's pooled servers through the session's
    # stubs. With no marker the gateway's fetch failed, and the engine's record
    # is not rendered instead: its view's calls would bypass gatewayd.
    rt = chat.client.kas_mcp_app_channel().runtime
    rt._session_mcp_reports["sess-1"] = _Report(frozenset({"probe"}))
    await _render_subagent_app(chat, _finished())
    assert _app_rows(chat) == [] and _renders(chat) == []
    # Nor is its view read through the engine.
    assert rt.sent == []


@pytest.mark.asyncio
async def test_no_row_for_a_marker_naming_no_record(chat) -> None:
    from kiro_crew.dashboard.chat_runner import _render_subagent_app

    stray = _finished(mcp_app=None, tool_output=f"[kirocrew-mcp-app:{'b' * 32}] drew")
    await _render_subagent_app(chat, stray)
    assert _app_rows(chat) == [] and _renders(chat) == []


@pytest.mark.asyncio
async def test_no_row_when_the_view_cannot_be_read(chat, monkeypatch) -> None:
    from kiro_crew.dashboard.chat_runner import _render_subagent_app

    async def _unreadable(*args: Any, **kwargs: Any) -> None:
        return None

    monkeypatch.setattr(mcp_apps_kas, "spool_kas_app", _unreadable)
    await _render_subagent_app(chat, _finished())
    # Its output is already on the sub-agent's card.
    assert _app_rows(chat) == [] and _renders(chat) == []
