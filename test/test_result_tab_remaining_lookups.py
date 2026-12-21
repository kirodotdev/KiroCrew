"""Lookups that folded a session key now find an open Task Runner result chat or
workflow result tab.

A Task Runner result chat is the tab ``task-review-<token>`` running on
``taskrunner:<task>:chat:<token>``, and a workflow result tab minted for a closed
chat is ``workflow-<run>`` running on that chat's ``dashboard:<chat>`` key, so
the key folded (``dashboard_slot_key``) names a slot that does not exist. These
lookups must still find the tab:

1. the backend guard's notice row in the origin chat (``_line_place``);
2. the failure notice's slot name (``notify_injection_failed``);
3. the originating chat a workflow result is delivered to
   (``workflow_inject._slot_key_from_session``; a Task Runner result chat is
   found, and a ``workflow-<run>`` result tab is never an origin chat);
4. the slot a resource-subscription wake is delivered to
   (``resource_wakes.slot_key_for``);
5. the sub-agent probe and idle-compaction blocker
   (``chat_utils_completion``);
6. the tab notices a turn drains (``queue_drain.read_tab_notices``);
7. the inbound-unbind notice's title (``session_events._unbind_notice_title``);
8. the sub-agent completion's parent tab and inline settlement
   (``_parent_tab``, ``_settle_inline``);
9. the orphan notice (``_orphan_notify``);
10. the gateway notification's jump-to-source slot (``_notif_meta``);
11. the approval prompt's slot (``_interactive_approval``; when two result tabs
    show one closed chat, the tab running the parent's turn wins, including for a
    nested request resolved through its root session);
12. the host-exec grant card's tab (``host_exec_grant_card._slot_of``; the tab
    running the turn wins there too);
13. the Shared Crew work frame's slot (``work_broadcaster``);
14. the person-drives check (``soft_confirm.person_drives``; a workflow result
    tab already answers person-driven and a task-review key is not a dashboard
    chat, so its code is unchanged).

The two result tabs are found; tabs whose fold is their name answer as before.
Driven against a real ``DashboardState`` and its slots.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from chat_test_helpers import _make_state
from subagent_coverage_helpers import _info, _manager
from test_session_notices_reach_named_tab import _IDS, _RESULT_TABS

import kiro_crew.shared_crew.wiring as shared_wiring
from kiro_crew import subagent_backend_guards
from kiro_crew.apps import host_exec_grant_card
from kiro_crew.dashboard import chat_utils_completion, resource_wakes, workflow_inject
from kiro_crew.dashboard.chat_turn import queue_drain
from kiro_crew.dashboard.state_parts import session_events
from kiro_crew.security import soft_confirm
from kiro_crew.session_surface import set_dashboard_surfaced
from kiro_crew.slack import gateway as gw
from kiro_crew.testing.wait import async_wait_until

_RESULT_IDS = _IDS[:2]
_CLOSED_CHAT = "dashboard:chat-closed-42"


@pytest.fixture
def state(tmp_path):
    made = _make_state(tmp_path)
    made.broadcast_ws = lambda kind, data: None
    yield made
    set_dashboard_surfaced(())


def _open(state, name: str, key: str):
    return state.get_or_create_slot(name, linked_session_key=key)


def _two_result_tabs(state):
    """Two workflow result tabs on one closed chat, the second running its turn."""
    first = _open(state, "workflow-r1", _CLOSED_CHAT)
    second = _open(state, "workflow-r2", _CLOSED_CHAT)
    second._active_turn_session_key = _CLOSED_CHAT
    return first, second


@pytest.mark.parametrize("name,key", _RESULT_TABS, ids=_RESULT_IDS)
def test_the_guard_line_lands_in_a_result_tab(state, name, key):
    slot = _open(state, name, key)
    with patch("kiro_crew.slack.handler.get_dashboard_state", return_value=state):
        place = subagent_backend_guards._line_place(key, SimpleNamespace(), None)
    assert place is not None
    where, write = place
    assert where == subagent_backend_guards.SAID_IN_CHAT
    write("the guard line", {"kind": "backend_guards"})
    assert slot.messages[-1]["content"] == "the guard line"


@pytest.mark.asyncio
@pytest.mark.parametrize("name,key", _RESULT_TABS, ids=_RESULT_IDS)
async def test_the_failure_notice_names_the_result_tab(state, name, key):
    _open(state, name, key)
    seen: list[dict] = []

    async def _on_event(_etype: str, _info: object, extra: dict) -> None:
        seen.append(extra)

    mgr = _manager(on_event=_on_event)
    mgr.notify_injection_failed(_info(parent_session_key=key))
    await async_wait_until(lambda: seen, describe=lambda: "no failure notice was queued")
    assert seen[0]["slot"] == name


def test_a_workflow_result_routes_to_an_open_task_review_tab(state):
    name, key = _RESULT_TABS[0]
    _open(state, name, key)
    assert workflow_inject._slot_key_from_session(key) == name


def test_a_workflow_result_tab_is_not_an_origin_chat(state):
    name, key = _RESULT_TABS[1]
    _open(state, name, key)
    fold = workflow_inject._slot_key_from_session(key)
    assert fold == "chat-closed-42"
    assert state.get_slot(fold) is None


@pytest.mark.parametrize("name,key", _RESULT_TABS, ids=_RESULT_IDS)
def test_a_resource_wake_names_the_result_tab(state, name, key):
    _open(state, name, key)
    assert resource_wakes.slot_key_for(key) == name


@pytest.mark.parametrize("name,key", _RESULT_TABS, ids=_RESULT_IDS)
def test_idle_compaction_checks_the_result_tab(state, name, key):
    slot = _open(state, name, key)
    slot._turn_admission_reserved = True
    assert chat_utils_completion.idle_compaction_blocker(state, key) == "slot_turn"


@pytest.mark.asyncio
@pytest.mark.parametrize("name,key", _RESULT_TABS, ids=_RESULT_IDS)
async def test_the_subagent_probe_passes_the_result_tab(state, name, key):
    slot = _open(state, name, key)
    attached = AsyncMock(return_value=True)
    with (
        patch.object(chat_utils_completion, "subagents_attached_async", attached),
        patch.object(chat_utils_completion, "wire_session_idle_compaction_probe", lambda s: None),
    ):
        chat_utils_completion.wire_session_subagent_probe(state)
        probe = state.sessions.set_subagent_probe.call_args.args[0]
        assert await probe(key) is True
    attached.assert_awaited_once_with(state, slot, key, "rss_recycle")


@pytest.mark.parametrize("name,key", _RESULT_TABS, ids=_RESULT_IDS)
def test_a_turn_reads_notices_queued_on_its_result_tab(state, name, key):
    slot = _open(state, name, key)
    slot._pending_subagent_failures.append("agent a1 failed")
    read = queue_drain.read_tab_notices(state, key)
    assert read is not None
    notices, _settle = read
    assert notices == ["agent a1 failed"]


@pytest.mark.parametrize("name,key", _RESULT_TABS, ids=_RESULT_IDS)
def test_the_unbind_notice_title_reads_the_result_tab(state, name, key):
    slot = _open(state, name, key)
    slot.title = "Review chat"
    slot._titled = True
    assert session_events._unbind_notice_title(state, key) == "Review chat"


@pytest.mark.asyncio
@pytest.mark.parametrize("name,key", _RESULT_TABS, ids=_RESULT_IDS)
async def test_a_completion_parents_on_the_result_tab(state, name, key):
    slot = _open(state, name, key)
    orch = gw.GatewayOrchestrator.__new__(gw.GatewayOrchestrator)
    orch.dashboard_state = state
    found_name, found_slot, event_slot = await orch._parent_tab(key)
    assert (found_name, found_slot, event_slot) == (name, slot, name)


@pytest.mark.asyncio
@pytest.mark.parametrize("name,key", _RESULT_TABS, ids=_RESULT_IDS)
async def test_inline_settlement_reaches_the_result_tab(state, name, key):
    slot = _open(state, name, key)
    token = ("token", "task", 1)
    record = SimpleNamespace(
        _inline_token=token,
        _inline_relay=None,
        _inline_state="",
        parent_session_key=key,
        _collected_inline=True,
    )
    orch = gw.GatewayOrchestrator.__new__(gw.GatewayOrchestrator)
    orch.dashboard_state = state
    orch.subagent_mgr = SimpleNamespace(get=lambda aid: record if aid == "a1" else None)
    orch._inline_parked = {}
    orch._inline_tasks = set()
    orch._cron_injecting = {}
    settled: list[tuple[str, set[str]]] = []
    with patch(
        "kiro_crew.dashboard.handlers.messaging._settle_collected_on_slot",
        side_effect=lambda s, ids, subagents: settled.append((s.key, set(ids))) or [],
    ):
        orch._settle_inline(token, True, ["a1"])
    assert settled == [(slot.key, {"a1"})]


@pytest.mark.asyncio
@pytest.mark.parametrize("name,key", _RESULT_TABS, ids=_RESULT_IDS)
async def test_an_orphan_notice_lands_in_the_result_tab(state, name, key):
    slot = _open(state, name, key)
    from slack_gateway_coverage_helpers import _make_orchestrator
    from test_slack_gateway_coverage_notifications import _capture_subagent_kwargs

    orch = _make_orchestrator()
    orch.sessions = MagicMock()
    orch.ctx_builder = MagicMock()
    orch.dashboard_state = state
    notify = _capture_subagent_kwargs(orch)["on_orphan_notify"]
    assert await notify(key, "agent a1 was orphaned") is True
    assert slot._pending_subagent_failures == ["agent a1 was orphaned"]


@pytest.mark.parametrize("name,key", _RESULT_TABS, ids=_RESULT_IDS)
def test_a_notification_links_to_the_result_tab(state, name, key):
    _open(state, name, key)
    assert gw.GatewayOrchestrator._notif_meta(key) == {"slot": name}


@pytest.mark.parametrize("name,key", _RESULT_TABS, ids=_RESULT_IDS)
def test_the_host_exec_grant_card_opens_on_the_result_tab(state, name, key):
    _open(state, name, key)
    request = SimpleNamespace(headers={"X-Session-Key": key})
    assert host_exec_grant_card._slot_of(request) == name


def test_the_host_exec_grant_card_follows_the_turn_tab_when_two_result_tabs_are_open(state):
    _first, second = _two_result_tabs(state)
    request = SimpleNamespace(headers={"X-Session-Key": _CLOSED_CHAT}, app={"state": state})
    assert host_exec_grant_card._slot_of(request) == second.key


@pytest.mark.parametrize("name,key", _RESULT_TABS, ids=_RESULT_IDS)
def test_the_work_frame_names_the_result_tab(state, name, key):
    _open(state, name, key)
    sent: list[dict] = []
    state.broadcast_ws = lambda kind, frame: sent.append(frame)
    work = SimpleNamespace(session_key=key, to_public_dict=lambda: {"work_id": "w1"})
    shared_wiring.work_broadcaster(state)(work)
    assert sent[-1]["slot_key"] == name


@pytest.mark.parametrize("name,key", _RESULT_TABS, ids=_RESULT_IDS)
def test_person_drives_answers_as_before_for_result_tabs(state, name, key):
    _open(state, name, key)
    with patch("kiro_crew.slack.handler.get_dashboard_state", return_value=state):
        assert soft_confirm.person_drives(key) is key.startswith("dashboard:")


@pytest.mark.parametrize("name,key", _RESULT_TABS, ids=_RESULT_IDS)
@pytest.mark.asyncio
async def test_the_approval_prompt_opens_on_the_result_tab(state, name, key):
    _open(state, name, key)
    from slack_gateway_helpers import _make_orchestrator, _mock_dashboard_state, _mock_sessions

    orch = _make_orchestrator(slack_enabled=True, owner_id="U1")
    mock_slack = MagicMock()
    mock_slack.open_dm = AsyncMock(side_effect=RuntimeError("slack down"))
    orch.slack = mock_slack
    orch.sessions = _mock_sessions()
    ds = _mock_dashboard_state()
    ds._yolo = False
    ds._slots = {}
    ds.request_approval = AsyncMock(return_value=False)
    orch.dashboard_state = ds
    callback = orch._interactive_approval("subagent")
    event = MagicMock()
    event.request_id = "req-result-tab"
    event.title = "bash: echo hi"
    event.tool_input = ""
    event.tool_purpose = ""
    with patch("kiro_crew.slack.handler.is_yolo_mode", return_value=False):
        result = await callback(event, key)
    assert result is False
    assert ds.request_approval.await_args.kwargs["slot"] == name


async def _approval_prompt_slot(state, first, second, parent_key, *, nested=False) -> str:
    from slack_gateway_helpers import _make_orchestrator, _mock_dashboard_state, _mock_sessions

    orch = _make_orchestrator(slack_enabled=True, owner_id="U1")
    mock_slack = MagicMock()
    mock_slack.open_dm = AsyncMock(side_effect=RuntimeError("slack down"))
    orch.slack = mock_slack
    orch.sessions = _mock_sessions()
    ds = _mock_dashboard_state()
    ds._yolo = False
    ds._slots = {"workflow-r1": first, "workflow-r2": second}
    ds.get_slot = ds._slots.get
    ds.request_approval = AsyncMock(return_value=False)
    if nested:
        ds.subagents = SimpleNamespace(
            all_agents=[
                SimpleNamespace(
                    id="child1",
                    conversation_key="",
                    root_session_key=_CLOSED_CHAT,
                    parent_session_key="subagent:p",
                    done=False,
                    started=1.0,
                )
            ]
        )
    orch.dashboard_state = ds
    callback = orch._interactive_approval("subagent")
    event = MagicMock()
    event.request_id = "req-two-result-tabs"
    event.title = "bash: echo hi"
    event.tool_input = ""
    event.tool_purpose = ""
    with patch("kiro_crew.slack.handler.is_yolo_mode", return_value=False):
        result = await callback(event, parent_key)
    assert result is False
    return ds.request_approval.await_args.kwargs["slot"]


@pytest.mark.asyncio
async def test_the_approval_prompt_follows_the_turn_tab_when_two_result_tabs_are_open(state):
    first, second = _two_result_tabs(state)
    assert await _approval_prompt_slot(state, first, second, _CLOSED_CHAT) == second.key


@pytest.mark.asyncio
async def test_a_nested_approval_prompt_follows_the_root_sessions_turn_tab(state):
    first, second = _two_result_tabs(state)
    slot = await _approval_prompt_slot(state, first, second, "subagent:child1", nested=True)
    assert slot == second.key


@pytest.mark.parametrize("name,key", _RESULT_TABS, ids=_RESULT_IDS)
@pytest.mark.asyncio
async def test_the_browser_card_is_refused_in_a_result_tab(state, name, key):
    from kiro_crew.dashboard.handlers import browser_card_ask

    _open(state, name, key)
    result = await browser_card_ask.open_card(state, key, "js", {"expression": "1 + 1"})
    assert result["ok"] is False
    assert result["code"] == "needs_person"


@pytest.mark.parametrize("name,key", _RESULT_TABS, ids=_RESULT_IDS)
@pytest.mark.asyncio
async def test_a_delivered_completion_cleans_the_result_tab_workspace_copy(
    state, tmp_path, name, key
):
    _open(state, name, key)
    from kiro_crew.subagent import SubagentManager

    mgr = SubagentManager(sessions=MagicMock(), ctx_builder=MagicMock())
    mgr._fire_event = AsyncMock()
    mgr._on_done = AsyncMock()
    info = _info(parent_session_key=key)
    seen: list[tuple[str, str]] = []
    copy = tmp_path / "agent-a1.md"
    copy.write_text("the answer")

    def _fake_path(slot: str, agent_id: str):
        seen.append((slot, agent_id))
        return copy

    with patch("kiro_crew.subagent._ws_result_path", side_effect=_fake_path):
        await mgr._report_terminal(
            info,
            source="test",
            injection_timeout_reason="x",  # flake-ok: reason text, not a duration
            mark_delivered_on_success=True,
        )
    assert seen == [(name, "a1")]
    assert not copy.exists()
