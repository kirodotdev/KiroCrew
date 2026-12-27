"""Tabs on one conversation share one agent binding.

The agent, the namespace it was picked in, the conductor stamp, the workspace and the
memory store are one unit (``transcript_binding.AGENT_UNIT``), held in the
``TranscriptBinding`` that alias slots (live slots on one transcript) share, so a switch
through one tab moves every tab, and no tab's save writes an older unit back to the
conversation's saved line.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_agent_selection_helpers import TEMPLATE, _finished, _template_chat
from chat_test_helpers import _make_app, _make_app_with_agent_routes, drain_background_tasks
from dashboard_owner_helpers import as_owner
from test_alias_slot_shared_project import CHANNEL_KEY, KEY, _state

from kiro_crew.dashboard.chat_api.slot_guards import _CommitToken
from kiro_crew.dashboard.chat_persistence import _save_slot_to_history
from kiro_crew.execution_context import read_session_execution
from kiro_crew.member_memory_auth import read_private_session_store

# The binding helpers are imported inside the tests that need them, so a test that
# finds one missing fails on its own instead of the whole file failing to collect.
UNIT = ("agent", "agent_kind", "crew_mode_agent", "workspace", "memory_store")
CLOSED = "dashboard:closed-chat"


@pytest.fixture(autouse=True)
def _fresh_surface_registry():
    """The dashboard-surface registry a tab's publication writes is process-wide."""
    from kiro_crew.session_surface import set_dashboard_surfaced

    set_dashboard_surfaced(())
    yield
    set_dashboard_surfaced(())


def _unit(slot) -> tuple:
    return tuple(getattr(slot, name) for name in UNIT)


def _give(slot, agent, kind="template", stamp="", workspace="default", store="") -> None:
    """Write the whole unit through *slot*, the way the agent switch commits it."""
    slot.agent, slot.agent_kind, slot.crew_mode_agent = agent, kind, stamp
    slot.workspace, slot.memory_store = workspace, store


def _surface(state, line):
    from kiro_crew.dashboard import channel_slots

    return channel_slots.surface_channel_session(
        state, {"key": CHANNEL_KEY, "modified": 0.0}, line, [], session_key=CHANNEL_KEY
    )


# -- the shared cells ----------------------------------------------------------------


def test_a_unit_field_written_through_one_alias_reads_back_on_every_alias(tmp_path, monkeypatch):
    """Each of the five fields written through one alias reads back on every alias."""
    state = _state(tmp_path, monkeypatch)
    a = state.get_or_create_slot("a", linked_session_key=KEY)
    b = state.get_or_create_slot("b", linked_session_key=KEY)
    lone = state.get_or_create_slot("lone")

    _give(a, "research", "member", "", "ws-a", "store-a")

    assert _unit(b) == _unit(a) == ("research", "member", "", "ws-a", "store-a")
    assert _unit(lone) == ("", "", "", "default", "")
    lone.workspace = "ws-lone"
    assert (lone.workspace, a.workspace) == ("ws-lone", "ws-a")


def test_a_new_slot_holds_its_constructor_agent_and_workspace():
    """A lone slot holds the agent and workspace its constructor was given."""
    from kiro_crew.dashboard.state import _ChatSlot

    slot = _ChatSlot("k", agent="research", workspace="ws")

    assert _unit(slot) == ("research", "", "", "ws", "")


# -- the join ------------------------------------------------------------------------


def test_a_joiner_takes_a_live_peers_whole_unit(tmp_path, monkeypatch):
    """A joiner takes the whole unit of a live peer that holds an agent."""
    state = _state(tmp_path, monkeypatch)
    peer = state.get_or_create_slot("peer", linked_session_key=KEY)
    _give(peer, "research", "member", "", "ws-peer", "store-peer")

    joiner = state.get_or_create_slot(
        "joiner", agent="other", workspace="ws-other", linked_session_key=KEY
    )

    assert joiner._binding is peer._binding
    assert _unit(joiner) == _unit(peer) == ("research", "member", "", "ws-peer", "store-peer")


def test_an_agent_less_peer_takes_an_agent_holding_joiners_whole_unit(tmp_path, monkeypatch):
    """A live peer that holds no agent takes the whole unit of a joiner that holds one."""
    state = _state(tmp_path, monkeypatch)
    peer = state.get_or_create_slot("workflow-r1", linked_session_key=KEY)
    peer.workspace = "ws-peer"

    state.get_or_create_slot(
        "joiner", agent="research", workspace="ws-joiner", linked_session_key=KEY
    )

    assert _unit(peer) == ("research", "", "", "ws-joiner", "")


def test_two_agent_less_tabs_keep_the_peers_unit(tmp_path, monkeypatch):
    """Two tabs that hold no agent keep the live peer's workspace and store."""
    state = _state(tmp_path, monkeypatch)
    peer = state.get_or_create_slot("workflow-r1", linked_session_key=KEY)
    peer.workspace, peer.memory_store = "ws-peer", "store-peer"

    joiner = state.get_or_create_slot("workflow-r2", linked_session_key=KEY)

    assert _unit(joiner) == _unit(peer) == ("", "", "", "ws-peer", "store-peer")


def test_a_slot_leaving_a_group_keeps_a_private_copy_of_the_unit(tmp_path, monkeypatch):
    """A slot that leaves its group keeps a private copy of the unit it shared."""
    from kiro_crew.dashboard.transcript_binding import bind_transcript

    state = _state(tmp_path, monkeypatch)
    a = state.get_or_create_slot("a", linked_session_key=KEY)
    b = state.get_or_create_slot("b", linked_session_key=KEY)
    _give(b, "research", "member", "conductor", "ws-b", "store-b")

    a.linked_session_key = "dashboard:elsewhere"
    bind_transcript(state, a)

    assert a._binding is not b._binding
    assert _unit(a) == ("research", "member", "conductor", "ws-b", "store-b")
    a.workspace = "ws-a"
    assert b.workspace == "ws-b"


def test_a_member_dm_restored_beside_its_result_tab_keeps_its_saved_settings(tmp_path, monkeypatch):
    """A member DM restored beside its result tab gives both its saved unit.

    The DM joins its result tab at construction with only its member pinned, then reads
    its own saved settings; that read is never skipped, so the group ends on them.
    """
    from kiro_crew.dashboard.slot_persistence import metadata_codec as codec
    from kiro_crew.members import DM_SLOT_MODE

    state = _state(tmp_path, monkeypatch)
    dm_key = "member-scout-1"
    result = state.get_or_create_slot(
        "workflow-r1", agent="scout-template", linked_session_key=f"dashboard:{dm_key}"
    )
    result.agent_kind = "template"
    line = {"workspace": "ws-scout", "memory_store": "store-scout", "agent_kind": "member"}
    purpose = codec.Restore(name=dm_key, member=("scout", DM_SLOT_MODE))

    dm = state.get_or_create_slot(dm_key, **codec.slot_args(line, purpose))
    codec.apply(state, dm, line, purpose)

    assert dm._binding is result._binding
    assert _unit(dm) == _unit(result) == ("scout", "member", "", "ws-scout", "store-scout")


# -- seeds from the saved line -------------------------------------------------------


def test_a_restore_read_onto_a_joined_tab_keeps_the_live_unit(tmp_path, monkeypatch):
    """A restore onto a tab that joined a live unit leaves that unit in place."""
    from kiro_crew.dashboard.slot_persistence import metadata_codec as codec

    state = _state(tmp_path, monkeypatch)
    live = state.get_or_create_slot("w", linked_session_key=CHANNEL_KEY)
    _give(live, "research", "member", "", "ws-new", "store-new")
    restored = state.get_or_create_slot("r", linked_session_key=CHANNEL_KEY)
    line = {
        "linked_session_key": CHANNEL_KEY,
        "agent": "older",
        "agent_kind": "template",
        "crew_mode_agent": "conductor-old",
        "workspace": "ws-old",
        "memory_store": "store-old",
    }

    codec.apply(state, restored, line, codec.Restore(name="r", agent="older"))

    assert _unit(restored) == _unit(live) == ("research", "member", "", "ws-new", "store-new")


@pytest.mark.asyncio
async def test_a_second_result_tab_keeps_the_first_tabs_switched_unit(tmp_path, monkeypatch):
    """A second result tab for one closed chat keeps the first tab's switched unit.

    Two runs finish for one closed chat, so the second result tab is minted beside
    the first, which holds a switch no save has written to the chat's line yet.
    """
    from kiro_crew.dashboard.workflow_inject import inject_bound_workflow_result
    from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef

    state = await asyncio.to_thread(_state, tmp_path, monkeypatch)
    await asyncio.to_thread(
        state.conversation_log.update_metadata,
        CLOSED,
        {"workspace": "ws-old", "crew_mode_agent": "conductor-old"},
    )
    record = ExecutionContext(
        None, MemoryStoreRef("default"), "template", "research", selection_name="research"
    ).to_record()

    def _snapshot(run_id):
        return {
            "session_key": CLOSED,
            "run_id": run_id,
            "status": "finished",
            "result": f"RESULT-{run_id}",
            "execution_context": record,
        }

    assert await inject_bound_workflow_result(state, "r1", _snapshot("r1"))
    first = state.get_slot("workflow-r1")
    assert (first.workspace, first.crew_mode_agent) == ("ws-old", "conductor-old")
    assert first.memory_store == ""
    # A switch through the first tab that no save has written to the line yet.
    first.workspace, first.crew_mode_agent, first.memory_store = "ws-new", "", "store-new"

    assert await inject_bound_workflow_result(state, "r2", _snapshot("r2"))
    second = state.get_slot("workflow-r2")

    assert second is not first and second._binding is first._binding
    assert (second.workspace, second.crew_mode_agent) == ("ws-new", "")
    assert second.memory_store == first.memory_store == "store-new"


def test_surfacing_beside_a_switched_tab_keeps_the_peers_unit(tmp_path, monkeypatch):
    """A channel tab surfaced beside a switched tab keeps that tab's workspace and store."""
    state = _state(tmp_path, monkeypatch)
    live = state.get_or_create_slot("w", linked_session_key=CHANNEL_KEY)
    _give(live, "research", "template", "", "ws-new", "store-new")

    slot = _surface(
        state,
        {
            "agent": "older",
            "agent_kind": "member",
            "crew_mode_agent": "conductor-old",
            "workspace": "ws-old",
            "memory_store": "store-old",
        },
    )

    assert slot is not None and slot._binding is live._binding
    assert _unit(slot) == _unit(live) == ("research", "template", "", "ws-new", "store-new")


def test_surfacing_beside_an_agent_less_tab_gives_it_the_lines_unit(tmp_path, monkeypatch):
    """Surfacing beside a tab that holds no agent gives it the line's whole unit.

    The decision is taken before the surfaced tab joins, so the line's agent it was built
    with does not count as a live peer's.
    """
    state = _state(tmp_path, monkeypatch)
    fallback = state.get_or_create_slot("workflow-r1", linked_session_key=CHANNEL_KEY)

    slot = _surface(state, {**_SURFACED_LINE, "agent_kind": "", "crew_mode_agent": ""})

    assert slot is not None and slot._binding is fallback._binding
    assert _unit(fallback) == ("research", "", "", "ws-disk", "s-disk")


_SURFACED_LINE = {
    "agent": "research",
    "agent_kind": "template",
    "crew_mode_agent": "conductor-disk",
    "workspace": "ws-disk",
    "memory_store": "s-disk",
}


def test_a_lone_surfaced_tab_seeds_its_unit_from_the_line(tmp_path, monkeypatch):
    """With no live tab, a surfaced tab takes the line's whole agent unit."""
    state = _state(tmp_path, monkeypatch)

    slot = _surface(state, _SURFACED_LINE)

    assert slot is not None
    assert _unit(slot) == ("research", "template", "conductor-disk", "ws-disk", "s-disk")


def test_a_surfaced_tabs_save_writes_the_lines_namespace_and_stamp_back(tmp_path, monkeypatch):
    """The surfaced tab's first full save keeps the namespace and stamp on the line."""
    earlier = _state(tmp_path, monkeypatch)
    writer = earlier.get_or_create_slot("w", linked_session_key=CHANNEL_KEY)
    _give(writer, "research", "template", "conductor-disk", "ws-disk", "s-disk")
    writer.messages.append({"role": "user", "content": "hi", "ts": 1.0})
    _save_slot_to_history(earlier, writer, force=True)
    state = _state(tmp_path, monkeypatch)
    slot = _surface(state, earlier.conversation_log._read_metadata(CHANNEL_KEY))
    assert slot is not None
    slot.messages.append({"role": "user", "content": "again", "ts": 2.0})

    _save_slot_to_history(state, slot, force=True)

    line = state.conversation_log._read_metadata(CHANNEL_KEY)
    assert (line.get("agent_kind"), line.get("crew_mode_agent")) == ("template", "conductor-disk")


def test_a_surfaced_tab_ignores_an_unknown_namespace(tmp_path, monkeypatch):
    """Only the two known namespaces are read back, as a History reopen reads them."""
    state = _state(tmp_path, monkeypatch)

    slot = _surface(state, {**_SURFACED_LINE, "agent_kind": "other", "crew_mode_agent": 3})

    assert slot is not None
    assert (slot.agent_kind, slot.crew_mode_agent) == ("", "")


# -- the agent a channel's session key names -----------------------------------------

NAMED_KEY = "whatsapp:shop-helper:direct:447700900000@s.whatsapp.net"


@pytest.mark.parametrize("resolved", ["at once", "by a later pass"])
def test_a_channel_tab_joining_an_agent_less_tab_gives_both_the_keys_agent(
    tmp_path, monkeypatch, resolved
):
    """A line with no agent leaves both tabs the agent of the key they share.

    The result tab alone only shows a run's result, so on its own it stays agent-less.
    """
    from kiro_crew.dashboard import channel_slots
    from kiro_crew.dashboard.transcript_binding import bind_transcript
    from kiro_crew.history import transcript_stem

    state = _state(tmp_path, monkeypatch)
    result = state.get_or_create_slot("workflow-r1", linked_session_key=NAMED_KEY)
    bind_transcript(state, result)
    assert result.agent == ""

    stem = transcript_stem(NAMED_KEY)
    for session_key in [NAMED_KEY] if resolved == "at once" else ["", NAMED_KEY]:
        channel_slots.surface_channel_session(
            state, {"key": stem, "modified": 0.0}, {}, [], session_key=session_key
        )

    tab = state._slots[channel_slots.channel_slot_name(stem)]
    assert tab._binding is result._binding
    assert (tab.agent, result.agent) == ("shop-helper", "shop-helper")


@pytest.mark.parametrize("line_agent,agent", [("research", "research"), ("", "shop-helper")])
def test_a_channel_tab_restored_beside_an_agent_less_tab_reads_its_line_first(
    tmp_path, monkeypatch, line_agent, agent
):
    """The key's agent waits for the saved line, whose whole unit would not apply over it."""
    from kiro_crew.dashboard import channel_slots
    from kiro_crew.dashboard.slot_persistence import metadata_codec as codec
    from kiro_crew.history import transcript_stem

    state = _state(tmp_path, monkeypatch)
    state.sessions.channel_key_for_stem = lambda _stem: NAMED_KEY
    result = state.get_or_create_slot("workflow-r1", linked_session_key=NAMED_KEY)
    line = {**_SURFACED_LINE, "agent": line_agent, "channel_origin": True}
    purpose = codec.Restore(name=channel_slots.channel_slot_name(transcript_stem(NAMED_KEY)))

    tab = state.get_or_create_slot(purpose.name, **codec.slot_args(line, purpose))
    codec.apply(state, tab, line, purpose)

    assert tab._binding is result._binding
    assert _unit(tab) == (agent, "template", "conductor-disk", "ws-disk", "s-disk")


@pytest.mark.asyncio
@pytest.mark.parametrize("line_agent,agent", [("research", "research"), ("", "shop-helper")])
async def test_a_channel_tab_reopened_from_history_takes_its_line_then_the_key(
    tmp_path, monkeypatch, line_agent, agent
):
    from kiro_crew.dashboard import channel_slots
    from kiro_crew.dashboard.chat_api.resume import resume_slot_from_history
    from kiro_crew.history import transcript_stem

    state = _state(tmp_path, monkeypatch)
    state.sessions.channel_key_for_stem = lambda _stem: NAMED_KEY
    state.conversation_log.append(NAMED_KEY, "user", "When do you open?")
    line = {"agent": line_agent, "channel_origin": True, "linked_session_key": NAMED_KEY}
    await asyncio.to_thread(state.conversation_log.update_metadata, NAMED_KEY, line)
    name = channel_slots.channel_slot_name(transcript_stem(NAMED_KEY))

    outcome = await resume_slot_from_history(state, name=name, history_key=NAMED_KEY)

    assert outcome.refusal is None and outcome.slot.linked_session_key == NAMED_KEY
    assert outcome.slot.agent == agent


# -- cron ----------------------------------------------------------------------------


def test_a_cron_tab_minted_beside_a_result_tab_keeps_the_jobs_identity(tmp_path, monkeypatch):
    """A cron tab minted beside a result tab holds the job's agent, store and workspace."""
    from kiro_crew.cron import CronJob
    from kiro_crew.dashboard.cron_inject import _bind_cron_slot

    state = _state(tmp_path, monkeypatch)
    peer = state.get_or_create_slot("workflow-r1", linked_session_key="cron:job1")
    _give(peer, "helper", "template", "conductor-x", "ws-peer", "store-peer")
    job = CronJob(
        id="job1", name="nightly", message="m", agent_id="researcher", memory_store="store-job"
    )

    slot = _bind_cron_slot(state, job, [], workspace="research")

    assert slot is not None and slot._binding is peer._binding
    assert _unit(peer) == ("researcher", "", "", "research", "store-job")


# -- a tab minted onto a live conversation -------------------------------------------


@pytest.mark.asyncio
async def test_a_create_that_lands_on_a_live_conversation_keeps_its_agent(tmp_path, monkeypatch):
    """A create that lands on a live conversation pins and records the conversation's agent."""
    state, _chat, _private = await _finished(
        _template_chat(tmp_path, monkeypatch, first_turn=False), "the template chat setup"
    )
    result = state.get_or_create_slot("workflow-r1", agent=TEMPLATE, linked_session_key=CLOSED)
    result.agent_kind = "template"

    async with TestClient(TestServer(as_owner(_make_app_with_agent_routes(state)))) as client:
        response = await _finished(
            client.post(
                "/api/chat/slots",
                json={"name": "closed-chat", "agent": TEMPLATE, "agent_kind": "member"},
            ),
            "the create's response",
        )
        assert response.status == 200, await response.text()

    tab = state._slots["closed-chat"]
    assert tab._binding is result._binding
    assert (result.agent, result.agent_kind) == (TEMPLATE, "template")
    assert read_private_session_store(CLOSED) is None
    execution = read_session_execution(CLOSED)
    assert execution is not None and execution.selection_kind == "template"


@pytest.mark.asyncio
async def test_a_create_keeps_a_namespace_switch_that_finished_before_its_lock(
    tmp_path, monkeypatch
):
    """A create onto a live conversation keeps a switch that finished before its session lock.

    The switch through the result tab moves the same-name agent to its member namespace
    after the create read the conversation's template one. Every switch holds the session
    switch lock, so the create reads the agent again once it holds that lock, and pins and
    records the member choice instead of publishing the template one over it.
    """
    from kiro_crew.dashboard import chat_handlers

    state, _chat, private_store = await _finished(
        _template_chat(tmp_path, monkeypatch, first_turn=False), "the template chat setup"
    )
    result = state.get_or_create_slot("workflow-r1", agent=TEMPLATE, linked_session_key=CLOSED)
    result.agent_kind = "template"
    lock = chat_handlers._slot_switch_session_lock
    switched = []

    def switch_before_lock(session_key):
        if not switched:
            switched.append(session_key)
            # The switch through the result tab commits its binding and releases the lock.
            result.agent, result.agent_kind = _CommitToken(TEMPLATE), _CommitToken("member")
        return lock(session_key)

    monkeypatch.setattr(chat_handlers, "_slot_switch_session_lock", switch_before_lock)

    async with TestClient(TestServer(as_owner(_make_app_with_agent_routes(state)))) as client:
        response = await _finished(
            client.post(
                "/api/chat/slots",
                json={"name": "closed-chat", "agent": TEMPLATE, "agent_kind": "template"},
            ),
            "the create's response",
        )
        assert response.status == 200, await response.text()

    tab = state._slots["closed-chat"]
    assert switched == [CLOSED]
    assert tab._binding is result._binding
    assert (tab.agent_kind, result.agent_kind) == ("member", "member")
    assert read_private_session_store(CLOSED) == private_store
    execution = read_session_execution(CLOSED)
    assert execution is not None and execution.selection_kind == "member"


@pytest.mark.asyncio
async def test_a_first_send_that_lands_on_a_live_conversation_keeps_its_agent(
    tmp_path, monkeypatch
):
    """A first send that mints a tab onto a live conversation keeps the conversation's agent.

    Its first-send pin and recorded choice follow the conversation's template namespace,
    not the same-name private member a name-only pick would find.
    """
    state, _chat, _private = await _finished(
        _template_chat(tmp_path, monkeypatch, first_turn=False), "the template chat setup"
    )
    result = state.get_or_create_slot("workflow-r1", agent=TEMPLATE, linked_session_key=CLOSED)
    result.agent_kind = "template"

    async with TestClient(TestServer(_make_app(state))) as client:
        response = await _finished(
            client.post(
                "/api/chat?ws=1",
                json={"slot": "closed-chat", "message": "hello", "agent": "kirocrew-other"},
            ),
            "the send's receipt",
        )
        assert response.status in (200, 202), await response.text()
        tab = state._slots["closed-chat"]
        task = tab.task
        if isinstance(task, asyncio.Task):
            await _finished(asyncio.wait({task}), "the send's turn")
        await _finished(drain_background_tasks(state), "the background tasks draining")

    assert tab._binding is result._binding
    assert (tab.agent, result.agent, result.agent_kind) == (TEMPLATE, TEMPLATE, "template")
    assert read_private_session_store(CLOSED) is None


@pytest.mark.asyncio
async def test_a_namespace_switch_during_a_first_send_rebinds_it(tmp_path, monkeypatch):
    """A same-name namespace switch through a peer tab during a first send's awaits wins.

    The switch keeps the agent's name and changes only its namespace, so the send's rebound
    check sees it by that field alone: the send withdraws its template record and answers
    ``session_rebound``.
    """
    from kiro_crew.dashboard import chat_handlers

    state, _chat, _private = await _finished(
        _template_chat(tmp_path, monkeypatch, first_turn=False), "the template chat setup"
    )
    result = state.get_or_create_slot("workflow-r1", agent=TEMPLATE, linked_session_key=CLOSED)
    result.agent_kind = "template"
    assert read_session_execution(CLOSED) is None
    record = chat_handlers._record_explicit_agent_selection
    switched = []

    async def switch_after_record(*args, **kwargs):
        change = await record(*args, **kwargs)
        if not switched:
            switched.append(True)
            # The switch through the result tab commits its binding before it records.
            result.agent, result.agent_kind = _CommitToken(TEMPLATE), _CommitToken("member")
        return change

    monkeypatch.setattr(chat_handlers, "_record_explicit_agent_selection", switch_after_record)

    async with TestClient(TestServer(_make_app(state))) as client:
        response = await _finished(
            client.post("/api/chat?ws=1", json={"slot": "closed-chat", "message": "hello"}),
            "the send's receipt",
        )
        assert response.status == 409, await response.text()
        assert (await response.json())["code"] == "session_rebound"

    assert switched == [True]
    assert (state._slots["closed-chat"].agent_kind, result.agent_kind) == ("member", "member")
    assert read_session_execution(CLOSED) is None


# -- writers through one tab ---------------------------------------------------------


@pytest.mark.asyncio
async def test_a_switch_in_one_result_tab_moves_the_other(tmp_path, monkeypatch):
    """A switch through one result tab moves the other result tab on the same chat."""
    state, _chat, private_store = await _finished(
        _template_chat(tmp_path, monkeypatch, first_turn=False), "the template chat setup"
    )
    a = state.get_or_create_slot("workflow-a", agent=TEMPLATE, linked_session_key=CLOSED)
    a.agent_kind = "template"
    b = state.get_or_create_slot("workflow-b", agent=TEMPLATE, linked_session_key=CLOSED)
    state.sessions.reset = AsyncMock(return_value=True)

    async with TestClient(TestServer(as_owner(_make_app_with_agent_routes(state)))) as client:
        response = await _finished(
            client.post(
                "/api/chat/slots/workflow-a/agent",
                json={"agent": TEMPLATE, "agent_kind": "member"},
            ),
            "the switch's response",
        )
        assert response.status == 200, await response.text()

    assert (b.agent, b.agent_kind) == (TEMPLATE, "member")
    assert _unit(b) == _unit(a)
    execution = read_session_execution(CLOSED)
    assert execution is not None and execution.store.store_id == private_store


def test_a_switch_token_check_sees_a_peers_newer_write(tmp_path, monkeypatch):
    """A peer's write replaces the switch's commit token on the tab that switched.

    The switch commits ``_CommitToken`` values and rolls back only a field still
    holding its token (``slot.agent is committed_agent``).
    """
    state = _state(tmp_path, monkeypatch)
    a = state.get_or_create_slot("workflow-a", linked_session_key=KEY)
    b = state.get_or_create_slot("workflow-b", linked_session_key=KEY)
    _give(a, "research")
    token = _CommitToken("other")

    a.agent = token
    assert b.agent is token
    b.agent = "peer-pick"  # lands while the switch through ``a`` awaits

    assert a.agent is not token
    assert a.agent == b.agent == "peer-pick"


def test_the_stale_tabs_save_keeps_the_switched_unit_on_the_line(tmp_path, monkeypatch):
    """The other tab's full save after a switch keeps the switched unit on the line."""
    from kiro_crew.dashboard.slot_persistence import metadata_codec as codec

    state = _state(tmp_path, monkeypatch)
    a = state.get_or_create_slot("workflow-a", linked_session_key=KEY)
    b = state.get_or_create_slot("workflow-b", linked_session_key=KEY)
    _give(b, "older", "template", "", "ws-old", "store-old")
    _give(a, "research", "member", "", "ws-new", "store-new")  # the switch through ``a``
    _save_slot_to_history(state, a, force=True)
    b.messages.append({"role": "user", "content": "hi", "ts": 1.0})

    _save_slot_to_history(state, b, force=True)

    line = state.conversation_log._read_metadata(KEY)
    saved = tuple(line.get(name) for name in ("agent", "agent_kind", "workspace", "memory_store"))
    assert saved == ("research", "member", "ws-new", "store-new")
    reopened = _state(tmp_path, monkeypatch)
    restored = reopened.get_or_create_slot("r")
    codec.apply(reopened, restored, line, codec.Restore(name="r"))
    assert _unit(restored) == ("research", "member", "", "ws-new", "store-new")


# -- guards --------------------------------------------------------------------------


def test_the_conductor_lock_judges_a_switch_through_either_tab_alike(tmp_path, monkeypatch):
    """The conductor lock judges a switch through either tab of a locked conversation alike."""
    from kiro_crew import crew_mode
    from kiro_crew.dashboard.chat_api.agent_switch import _crew_mode_lock_refusal

    state = _state(tmp_path, monkeypatch)
    a = state.get_or_create_slot("a", linked_session_key=KEY)
    b = state.get_or_create_slot("b", linked_session_key=KEY)
    conductor = sorted(crew_mode.CONDUCTOR_TEMPLATES)[0]
    _give(a, conductor, "template", conductor)
    for tab in (a, b):
        tab.messages.append({"role": "user", "content": "hi", "ts": 1.0})
    caller = SimpleNamespace(remote="", app="")

    refusals = [_crew_mode_lock_refusal(tab, TEMPLATE, "template", caller) for tab in (a, b)]

    assert [refusal is not None and refusal.status for refusal in refusals] == [409, 409]


def test_the_channel_pin_still_reads_the_acting_tabs_own_link(tmp_path, monkeypatch):
    """The channel pin reads the acting tab's own thread link, so an unlinked alias passes."""
    from kiro_crew.dashboard.chat_api.agent_switch import _channel_pin_refusal

    state = _state(tmp_path, monkeypatch)
    linked = state.get_or_create_slot("w", linked_session_key=CHANNEL_KEY)
    alias = state.get_or_create_slot("r", linked_session_key=CHANNEL_KEY)
    linked._slack_linked, linked._slack_channel = True, "C123"
    alias._slack_linked, alias._slack_channel = False, ""
    monkeypatch.setattr(
        "kiro_crew.slack.handler.channel_agent_mismatch", lambda *_args: "channel-agent"
    )

    refused = _channel_pin_refusal(linked, "other", "template")

    assert refused is not None and refused.status == 409
    assert _channel_pin_refusal(alias, "other", "template") is None


def test_the_shallow_copy_guard_covers_the_agent_unit():
    """The shallow-copy guard's field set covers the whole agent unit.

    ``test_the_shallow_copy_paths_never_write_a_binding_field`` is the check that reads
    the source; this pins its field set to the unit.
    """
    from test_alias_slot_shared_project import SHALLOW_COPY_GUARDED

    from kiro_crew.dashboard.transcript_binding import AGENT_UNIT

    assert set(AGENT_UNIT) == set(UNIT)
    assert set(AGENT_UNIT) <= SHALLOW_COPY_GUARDED
