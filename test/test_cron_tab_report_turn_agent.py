"""A sub-agent's report into a cron job's dashboard tab is judged as the agent its run recorded.

A child spawned from a scheduled turn records the agent that turn is judged as
(``SubagentInfo.parent_agent``, ``cron_turn_agents``). When the job shows in chat,
the child's completion reaches the job's tab as a queued entry, and the turn
drained from it is a dashboard turn on the ``cron:`` key. That turn notes the
recorded agent while it streams, so its spawns are judged by the task profile
bound to it, as the hidden job's report turn and the scheduled turn are. A
person's turn on the same tab notes none, and neither does a report card a person
edited, or the report turn once other words reach it.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from chat_test_helpers import _make_state
from idle_tab_drain_helpers import open_idle_tab

from kiro_crew.cron_turn_agents import running_cron_agent
from kiro_crew.dashboard.chat_runner import _run_chat
from kiro_crew.dashboard.chat_utils import SUBAGENT_COMPLETION_KIND, SYNTHETIC_RECOVERY_KIND
from kiro_crew.slack.turn_requester import forget_turn_requester
from kiro_crew.subagent import SubagentInfo, _spawning_agents

_KEY = "cron:j1"
# The process-local key the tab route stamps on a queued completion
# (``slot_queue_repository.REPORT_AGENT_KEY``), spelled out so the test reads the
# same with the fix reverted.
_REPORT_AGENT_KEY = "_report_agent"


def _tab_turn(
    tmp_path: Path,
    seen: list,
    *,
    words_arrive: bool = False,
    builds: bool = False,
    reads=lambda _state, _slot: _spawning_agents((), _KEY),
):
    """A real ``_run_chat`` on a tab linked to the job's session; its stream records the spawn gate's agents.

    With *words_arrive*, other words reach the turn mid-stream (a steer, an answer:
    each calls ``forget_turn_requester``) and the stream records the agents again.
    With *builds*, the turn builds its prompt through a real context builder (only
    its final ``build_message`` is stubbed), so queued context goes in front of it.
    *reads* is what the stream records, in place of those agents.
    """
    from kiro_crew.context import ContextBuilder
    from kiro_crew.memory import MemoryStore
    from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent
    from kiro_crew.skills import SkillsLoader

    if builds:
        builder = ContextBuilder(
            memory=MemoryStore(workspace=tmp_path / "workspace"),
            skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
        )
        state = _make_state(tmp_path, context_builder=builder)
        built: list[str] = []
        state.context_builder.build_message = MagicMock(
            side_effect=lambda message, *a, **k: (built.append(message) or message, None)
        )
        state.context_builder.ensure_store = AsyncMock(return_value=object())
        state.sessions.consume_replay_suppression = MagicMock(return_value=False)
        state.sessions.consume_needs_reinjection = MagicMock(return_value=False)
        state.built = built
    else:
        state = _make_state(tmp_path)
    state.sessions.get_or_create = AsyncMock(return_value=(MagicMock(), False, False))
    state.sessions.release = MagicMock()
    state.sessions.reset = AsyncMock()
    state.sessions.set_approval_policy = MagicMock()
    state.sessions.check_context_usage = MagicMock()
    state.sessions.get_slack_link = MagicMock(return_value=(None, None))
    state.sessions.record_failure = AsyncMock()
    state.broadcast_ws = MagicMock()
    state.push_slots_update = MagicMock()
    state.is_yolo_active = MagicMock(return_value=False)
    state._background_tasks = set()
    slot = state.get_or_create_slot("cron-j1")
    slot.linked_session_key = _KEY
    client = state.sessions.get_or_create.return_value[0]
    client.shutdown = AsyncMock()

    async def _stream(msg):
        # What the spawn gate reads for a spawn this turn makes (``_spawning_agents``).
        seen.append(reads(state, slot))
        if words_arrive:
            forget_turn_requester(slot)
            seen.append(reads(state, slot))
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="noted")
        yield LLMEvent(kind=EVENT_COMPLETE)

    client.stream = _stream
    client.stream_command = _stream
    client.context_usage_pct = MagicMock(return_value=1.0)
    return state, slot


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kinds", "judged_as"),
    [
        ((SUBAGENT_COMPLETION_KIND,), ("daily",)),
        ((SYNTHETIC_RECOVERY_KIND,), ("daily",)),
        # A person's message on the job's tab never reports as an agent.
        (("",), ()),
        # Nor does a turn drained from more than one entry.
        ((SUBAGENT_COMPLETION_KIND, SUBAGENT_COMPLETION_KIND), ()),
    ],
)
async def test_a_report_turn_in_the_jobs_tab_spawns_as_the_agent_its_run_recorded(
    tmp_path, kinds, judged_as
):
    seen: list = []
    state, slot = _tab_turn(tmp_path, seen)
    entries = tuple(
        {"id": f"q{n}", "content": "report", "kind": kind, _REPORT_AGENT_KEY: "daily"}
        for n, kind in enumerate(kinds)
    )

    await _run_chat(state, slot, "report", _queued_entries=entries)

    assert seen == [judged_as]
    # The note ends with the turn: a later turn on the tab is not judged as it.
    assert running_cron_agent(_KEY) == ""


def _what_the_job_lends(state, slot) -> tuple[bool, ...]:
    """Whether the turn's ordinary calls, its browser scripts and what it starts follow
    the job."""
    from kiro_crew.dashboard.chat_runner import _slot_is_trusted
    from kiro_crew.dashboard.deny_override import spawned_child_follows_chat_mode
    from kiro_crew.dashboard.grant_answers import on_trust

    return (_slot_is_trusted(slot), on_trust(slot), spawned_child_follows_chat_mode(state, _KEY))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("entry", "job_mode", "lent"),
    [
        ({"kind": SUBAGENT_COMPLETION_KIND, _REPORT_AGENT_KEY: ""}, "auto", (True,) * 3),
        ({"kind": SUBAGENT_COMPLETION_KIND, _REPORT_AGENT_KEY: ""}, "", (False, False, True)),
        # A sub-agent a person's turn in the tab started, and a person's own message.
        ({"kind": SUBAGENT_COMPLETION_KIND}, "auto", (False,) * 3),
        ({"kind": ""}, "auto", (False,) * 3),
    ],
    ids=["the_jobs", "a_job_on_normal", "a_persons_sub_agent", "a_persons_message"],
)
async def test_the_turn_that_hands_a_job_its_result_in_its_tab_has_the_jobs_trust(
    tmp_path, entry, job_mode, lent
):
    """The tab is on Normal, which is for the turns a person starts there."""
    from kiro_crew.cron_service import run_mode

    run_mode.begin(_KEY, mode := lambda: job_mode)
    run_mode.end(_KEY, mode)
    seen: list = []
    state, slot = _tab_turn(tmp_path, seen, reads=_what_the_job_lends)
    await _run_chat(
        state, slot, "report", _queued_entries=({"id": "q1", "content": "report", **entry},)
    )
    assert seen == [lent]
    assert _what_the_job_lends(state, slot) == (False,) * 3


@pytest.mark.parametrize(
    ("run", "agent"),
    [
        ({"parent_agent": "daily"}, "daily"),
        ({"_deny_follows_chat_mode": True}, ""),
        ({}, None),
        ({"parent_session_key": "dashboard:chat-1", "_deny_follows_chat_mode": True}, None),
    ],
    ids=["named", "a_job_with_no_agent_name", "a_slack_replys", "a_chats"],
)
def test_a_report_is_the_jobs_when_a_turn_of_its_own_started_the_sub_agent(run, agent):
    from kiro_crew.cron_turn_agents import report_agent_of

    info = SubagentInfo(id="c1", task="t", parent_session_key=_KEY)
    for name, value in run.items():
        setattr(info, name, value)
    assert report_agent_of(info) == agent


@pytest.mark.asyncio
async def test_a_report_turn_spawns_as_a_persons_turn_once_other_words_reach_it(tmp_path):
    seen: list = []
    state, slot = _tab_turn(tmp_path, seen, words_arrive=True)
    entry = {"id": "q1", "content": "report", "kind": SUBAGENT_COMPLETION_KIND}
    entry[_REPORT_AGENT_KEY] = "daily"

    await _run_chat(state, slot, "report", _queued_entries=(entry,))

    assert seen == [("daily",), ()]
    assert running_cron_agent(_KEY) == ""


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("in_front", "judged_as"), [("", ("daily",)), ("note", ()), ("replay", ())]
)
async def test_a_report_turn_with_another_senders_words_in_its_prompt_spawns_as_a_persons_turn(
    tmp_path, in_front, judged_as
):
    seen: list = []
    state, slot = _tab_turn(tmp_path, seen, builds=True)
    if in_front == "note":
        # Queued context goes in front of the turn's prompt: a teammate's note, a merge card.
        slot._pending_context = [{"content": "a teammate's note", "source": "panel"}]
    # A cold start's replay of the chat, which can hold a person's stopped request.
    replay = AsyncMock(return_value="a person's stopped request" if in_front == "replay" else "")
    entry = {"id": "q1", "content": "report", "kind": SUBAGENT_COMPLETION_KIND}
    entry[_REPORT_AGENT_KEY] = "daily"

    with patch("kiro_crew.dashboard.chat_runner._session_replay_history", replay):
        await _run_chat(state, slot, "report", _queued_entries=(entry,))

    assert seen == [judged_as]
    assert replay.await_count == 1
    assert ("a teammate's note" in state.built[0]) is (in_front == "note")


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["set_project", "chat_tag", "chat_rename", "monitor_start"])
async def test_a_refused_request_leaves_the_next_result_turn_the_jobs_trust(tmp_path, kind):
    """The first result turn asks for something the applier refuses; the next one reads that
    and still runs on the job's Trust, so its ordinary calls draw no card."""
    from kiro_crew.cron_service import run_mode
    from kiro_crew.dashboard.session_directive_apply import apply_session_directive

    run_mode.begin(_KEY, mode := lambda: "auto")
    run_mode.end(_KEY, mode)
    seen: list = []
    state, slot = _tab_turn(tmp_path, seen, builds=True, reads=_what_the_job_lends)
    entry = {"id": "q1", "content": "report", "kind": SUBAGENT_COMPLETION_KIND}
    entry[_REPORT_AGENT_KEY] = ""

    with patch(
        "kiro_crew.dashboard.chat_runner._session_replay_history", AsyncMock(return_value="")
    ):
        await _run_chat(state, slot, "report", _queued_entries=(entry,))
        said = await apply_session_directive(state, slot, _KEY, kind, {})
        assert said
        await _run_chat(state, slot, "report two", _queued_entries=({**entry, "id": "q2"},))

    assert f"Your {kind} request in an earlier turn did not go through" in state.built[1]
    assert seen == [(True,) * 3] * 2


@pytest.mark.parametrize("words", ["my own words", "report"])
def test_a_report_card_a_person_edits_no_longer_reports_as_the_runs_agent(tmp_path, words):
    slot = _make_state(tmp_path).get_or_create_slot("cron-j1")
    queue_id = slot.queue_append("report", kind=SUBAGENT_COMPLETION_KIND)
    slot._queue[0][_REPORT_AGENT_KEY] = "daily"

    # Even an edit that keeps the words makes the card the editor's to send.
    assert slot.queue_edit_by_id(queue_id, words, directive_user_origin=True) is True

    assert _REPORT_AGENT_KEY not in slot._queue[0]


def _gateway_with_tab(slot):
    from kiro_crew.slack.gateway import GatewayOrchestrator

    gateway = GatewayOrchestrator.__new__(GatewayOrchestrator)
    gateway.sessions = MagicMock()
    gateway.subagent_mgr = None
    gateway.dashboard_state = MagicMock()
    gateway.dashboard_state.get_slot = MagicMock(return_value=slot)
    gateway._inline_parked = {}
    return gateway


@pytest.mark.asyncio
@pytest.mark.parametrize("recorded", ["daily", ""])
async def test_a_cron_childs_completion_is_queued_in_the_tab_with_the_agent_it_recorded(recorded):
    from kiro_crew.slack.gateway import GatewayOrchestrator

    slot = open_idle_tab(MagicMock())
    slot.key = "cron-j1"
    # An idle tab: a bare mock's ``running`` is truthy, which reads as a turn in flight.
    slot.running = False
    slot.task = None
    slot._subagent_deliveries_inflight = 0
    slot._pending_synthesis = False
    slot._synthesis_completion_turns = 0
    gateway = _gateway_with_tab(slot)
    info = SubagentInfo(id="c1", task="child work", parent_session_key=_KEY)
    info.done = True
    info.parent_agent = recorded
    queued: list[dict] = []

    async def _drain(state, tab, **_kw):
        queued.extend(dict(e) for e in tab._queue)
        return False

    with (
        patch("kiro_crew.slack.gateway._start_next_queued_turn", _drain),
        patch("kiro_crew.slack.gateway.idle_slot_admits_drain", return_value=True),
    ):
        await GatewayOrchestrator._route_subagent_to_tab(
            gateway,
            info,
            announce="child done",
            body="child done",
            title="c1",
            sub_meta={},
            carried=(),
            _flush_only=False,
            _injection_slot=slot,
            _injection_slot_name="cron-j1",
            parent_key=_KEY,
        )

    assert [e["kind"] for e in queued] == [SUBAGENT_COMPLETION_KIND]
    assert queued[0].get(_REPORT_AGENT_KEY, "") == recorded
