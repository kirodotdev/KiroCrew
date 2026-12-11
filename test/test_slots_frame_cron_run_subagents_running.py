"""A cron tab's row says its stateless runs' sub-agents are running.

A stateless cron run (``cron:<job>:<run>``) and an agent-sequence step
(``cron:<job>:<agent>``) parent their sub-agents under their own keys, and every
``subagent_*`` frame for them is routed to the job's one ``cron-<job>`` tab
(``subagent_event_slot``). The slot row's ``subagents_queued`` already sums those
runs onto the tab (``test_published_queue_depth``). The row's
``subagents_running_routed`` counts the same runs, or the tab's Subagents panel
lists the run's sub-agents as running while its sidebar row (lane, delegated
pill) reads the tab as idle. ``subagents_running`` keeps the exact-key answer the
server's Resume all and Continue gates ask, so the Resume all count still equals
the press's total.

Counts rows, never time.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from chat_test_helpers import _make_state
from overload_fakes import mock_ctx, mock_sessions

from kiro_crew.dashboard.chat_utils import subagent_event_slot
from kiro_crew.session_surface import set_dashboard_surfaced
from kiro_crew.subagent import SubagentInfo, SubagentManager

pytestmark = pytest.mark.usefixtures("healthy_host_memory")


@pytest.fixture(autouse=True)
def _reset_surface_registry():
    set_dashboard_surfaced(())
    yield
    set_dashboard_surfaced(())


async def _stop(mgr: SubagentManager) -> None:
    # ``cancel_all`` leaves the durable task store open; ``close`` releases it.
    try:
        await mgr.cancel_all()
    finally:
        mgr.close()


def _running_child(agent_id: str, parent: str) -> SubagentInfo:
    return SubagentInfo(id=agent_id, task="t", parent_session_key=parent)


def _cron_tab(state):
    slot = state.get_or_create_slot("cron-job7")
    slot.linked_session_key = "cron:job7"
    set_dashboard_surfaced(["cron:job7"])
    return slot


@pytest.mark.asyncio
@pytest.mark.parametrize("runs", [1, 3, 10])
async def test_a_cron_tab_row_counts_its_runs_running_sub_agents(
    tmp_path, monkeypatch, runs: int
) -> None:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    mgr = SubagentManager(sessions=mock_sessions(), ctx_builder=mock_ctx())
    try:
        parents = [f"cron:job7:{i:08x}" for i in range(runs)]
        for i, parent in enumerate(parents):
            mgr._agents[f"c{i}"] = _running_child(f"c{i}", parent)
        state = _make_state(tmp_path, subagents=mgr)
        slot = _cron_tab(state)
        other = state.get_or_create_slot("s1")
        # Every run's frames reach the job's tab: the Subagents panel lists them all.
        routed = [a for a in mgr.running if subagent_event_slot(a.parent_session_key) == slot.key]
        assert len(routed) == runs

        rows = {d["key"]: d for d in state.serialize_slots()}

        # The row reports them running, and only the job's row does.
        assert rows[slot.key]["subagents_running_routed"] is True
        assert rows[other.key]["subagents_running_routed"] is False
        # The exact-key field the Resume all count reads is main's answer.
        assert rows[slot.key]["subagents_running"] is False
    finally:
        await _stop(mgr)


@pytest.mark.asyncio
async def test_the_patch_frame_agrees_with_the_full_frame(tmp_path, monkeypatch) -> None:
    """``push_subagent_patch`` restates the counts "exactly as in serialize_slots"."""
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    mgr = SubagentManager(sessions=mock_sessions(), ctx_builder=mock_ctx())
    try:
        mgr._agents["c1"] = _running_child("c1", "cron:job7:0000beef")
        state = _make_state(tmp_path, subagents=mgr)
        slot = _cron_tab(state)
        sent: list[dict] = []
        monkeypatch.setattr(state, "_has_legacy_slots_audience", lambda: False)
        monkeypatch.setattr(state, "_has_slot_patch_clients", lambda: True)
        monkeypatch.setattr(state, "_send_slot_patch", lambda data: sent.append(data))

        state.push_subagent_patch()

        assert len(sent) == 1
        rows = {r["key"]: r for r in sent[0]["slots"]}
        assert rows[slot.key]["subagents_running_routed"] is True
        assert rows[slot.key]["subagents_running"] is False
        # Every field the patch restates reads as the full frame's row does.
        full = {d["key"]: d for d in state.serialize_slots()}
        for key, row in rows.items():
            assert row == {field: full[key][field] for field in row}, key
    finally:
        await _stop(mgr)


@pytest.mark.asyncio
async def test_the_row_goes_idle_when_the_runs_sub_agents_finish(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    mgr = SubagentManager(sessions=mock_sessions(), ctx_builder=mock_ctx())
    try:
        child = _running_child("c1", "cron:job7:0000beef")
        mgr._agents["c1"] = child
        state = _make_state(tmp_path, subagents=mgr)
        _cron_tab(state)
        assert state.serialize_slots()[0]["subagents_running_routed"] is True

        child.done = True

        assert state.serialize_slots()[0]["subagents_running_routed"] is False
    finally:
        await _stop(mgr)


@pytest.mark.asyncio
async def test_an_agent_sequence_step_counts_on_the_jobs_tab(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    mgr = SubagentManager(sessions=mock_sessions(), ctx_builder=mock_ctx())
    try:
        mgr._agents["c1"] = _running_child("c1", "cron:job7:reviewer")
        state = _make_state(tmp_path, subagents=mgr)
        slot = _cron_tab(state)
        assert state.serialize_slots()[0]["key"] == slot.key
        assert state.serialize_slots()[0]["subagents_running_routed"] is True
    finally:
        await _stop(mgr)


@pytest.mark.asyncio
async def test_a_dashboard_tab_keeps_its_own_answer(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    mgr = SubagentManager(sessions=mock_sessions(), ctx_builder=mock_ctx())
    try:
        mgr._agents["c1"] = _running_child("c1", "dashboard:s1")
        state = _make_state(tmp_path, subagents=mgr)
        state.get_or_create_slot("s1")
        state.get_or_create_slot("s2")
        rows = {d["key"]: d["subagents_running_routed"] for d in state.serialize_slots()}
        assert rows == {"s1": True, "s2": False}
    finally:
        await _stop(mgr)


@pytest.mark.asyncio
async def test_a_per_run_tab_keeps_its_runs_children(tmp_path, monkeypatch) -> None:
    """A ``new_chat_per_run`` run's frames go to its own tab, so only that row runs."""
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    mgr = SubagentManager(sessions=mock_sessions(), ctx_builder=mock_ctx())
    try:
        mgr._agents["c1"] = _running_child("c1", "cron:job7:0000beef")
        state = _make_state(tmp_path, subagents=mgr)
        job = _cron_tab(state)
        run = state.get_or_create_slot("cron-job7-0000beef")
        run.linked_session_key = "cron:job7:0000beef"
        set_dashboard_surfaced(["cron:job7", "cron:job7:0000beef"])
        assert subagent_event_slot("cron:job7:0000beef") == run.key
        rows = {d["key"]: d["subagents_running_routed"] for d in state.serialize_slots()}
        assert rows == {job.key: False, run.key: True}
    finally:
        await _stop(mgr)


def test_a_manager_with_no_running_list_reads_its_exact_key_answer(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    mgr = MagicMock()
    mgr.running_agents_for.return_value = []
    mgr.published_queued_depths.return_value = {}
    mgr.published_queued_labels.return_value = {}
    state = _make_state(tmp_path, subagents=mgr)
    _cron_tab(state)
    assert [d["subagents_running_routed"] for d in state.serialize_slots()] == [False]


def _nested_child(agent_id: str, parent_id: str, root: str) -> SubagentInfo:
    # A child a sub-agent spawned: its parent is that sub-agent, its root the chat.
    return SubagentInfo(
        id=agent_id, task="t", parent_session_key=f"subagent:{parent_id}", root_session_key=root
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("root", "tab"),
    [("dashboard:s1", "s1"), ("cron:job7:0000beef", "cron-job7")],
    ids=["dashboard-chat", "cron-run"],
)
async def test_a_nested_sub_agent_keeps_its_root_chats_row_running(
    tmp_path, monkeypatch, root: str, tab: str
) -> None:
    """The Subagents panel draws a nested child in its root chat (``root_session_key``),
    so the row counts it there once its own parent has finished, and goes idle with it."""
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    mgr = SubagentManager(sessions=mock_sessions(), ctx_builder=mock_ctx())
    try:
        parent = _running_child("p1", root)
        parent.done = True
        nested = _nested_child("n1", "p1", root)
        mgr._agents["p1"] = parent
        mgr._agents["n1"] = nested
        state = _make_state(tmp_path, subagents=mgr)
        if tab == "cron-job7":
            _cron_tab(state)
        else:
            state.get_or_create_slot(tab)
        other = state.get_or_create_slot("s2")
        assert subagent_event_slot(nested.root_session_key) == tab

        rows = {d["key"]: d["subagents_running_routed"] for d in state.serialize_slots()}
        assert rows == {tab: True, other.key: False}

        nested.done = True

        rows = {d["key"]: d["subagents_running_routed"] for d in state.serialize_slots()}
        assert rows == {tab: False, other.key: False}
    finally:
        await _stop(mgr)
