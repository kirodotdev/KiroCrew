"""Nothing of a turn that a webhook message opened reaches memory.

The rows are read back from the real chat, the write routes are called from inside the turn
as the agent's own tools call them, and the consolidation and skill passes run over the
saved transcript (``webhook_connection_helpers``).
"""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from chat_runner_coverage_helpers import _state
from webhook_connection_helpers import (
    CHAT,
    SESSION,
    add_bot,
    desk_fixture,
    injected,
    wired_fixture,
)

from kiro_crew.dashboard import deferred_approvals, responsive_chat, server
from kiro_crew.dashboard.chat_runner import _start_next_queued_turn
from kiro_crew.dashboard.chat_turn.queue_cycle import _run_pending_synthesis
from kiro_crew.dashboard.chat_utils import (
    SUBAGENT_COMPLETION_KIND,
    SYNTHETIC_RECOVERY_KIND,
)
from kiro_crew.dashboard.external_turns import (
    child_report_mark,
    external_turn_active,
    spawned_memory_mode,
    turn_saves_nothing,
)
from kiro_crew.dashboard.messaging_api.spawn import _spawn_request_memory_mode
from kiro_crew.external_message_contract import is_out_of_memory, with_out_of_memory
from kiro_crew.history import ConversationLog, HistoryConsolidator, allow_on_loop_persist
from kiro_crew.memory import MemoryStore
from kiro_crew.skills import SkillsLoader
from kiro_crew.testing.wait import async_wait_until
from kiro_crew.workflow_memory import WorkflowScope
from kiro_crew.workflows.service import WorkflowService

__all__ = ["desk_fixture", "wired_fixture"]

pytestmark = pytest.mark.asyncio

REFUSED = (403, "external_message_turn")


def _saved(slot) -> list[tuple[str, bool]]:
    """Each conversation row of *slot* and whether it is kept out of memory."""
    return [
        (row["role"], is_out_of_memory(row))
        for row in slot.messages
        if row["role"] in ("user", "assistant", "inject")
    ]


# ── The rows ──


async def test_every_row_of_the_turn_is_marked_and_the_next_one_is_not(desk):
    slot = desk.open_chat()
    made = await desk.connect()
    await desk.send(made["token"], "main is red")
    await desk.quiet(slot)
    assert _saved(slot) == [("inject", True), ("assistant", True)]

    await desk.say(slot, "thanks")
    await desk.quiet(slot)

    assert _saved(slot)[2:] == [("user", False), ("assistant", False)]


async def test_the_mark_is_saved_with_the_rows(desk):
    """Consolidation runs days later, or after a restart, from the saved transcript."""
    slot = desk.open_chat()
    made = await desk.connect()
    await desk.send(made["token"], "main is red")
    await desk.quiet(slot)
    await desk.say(slot, "thanks")
    await desk.quiet(slot)
    await asyncio.to_thread(desk.state._flush_dirty_slots)
    rows = await asyncio.to_thread(desk.state.conversation_log.read_messages, SESSION)
    saved = [
        (row["role"], is_out_of_memory(row))
        for row in rows
        if row["role"] in ("user", "assistant", "inject")
    ]
    assert saved == [("inject", True), ("assistant", True), ("user", False), ("assistant", False)]


async def test_what_the_owner_types_behind_the_turn_is_the_owners(desk):
    slot = desk.open_chat()
    made = await desk.connect()
    desk.agent.hold = True
    await desk.send(made["token"], "main is red")
    await async_wait_until(lambda: desk.agent.prompts)
    slot.queue_append("remember: I like tea")
    desk.agent.release.set()
    await desk.quiet(slot)

    rows = [(row["content"], is_out_of_memory(row)) for row in slot.messages]
    assert ("remember: I like tea", False) in rows
    assert _saved(slot) == [
        ("inject", True),
        ("assistant", True),
        ("user", False),
        ("assistant", False),
    ]


async def test_a_waiting_message_that_already_has_its_row_opens_the_owners_turn(desk):
    """A Bot's chat writes a waiting message's row when it is sent, during the turn."""
    slot = desk.open_chat()
    made = await desk.connect()
    desk.agent.hold = True
    await desk.send(made["token"], "main is red")
    await async_wait_until(lambda: desk.agent.prompts)
    slot.queue_append("remember: I like tea")
    entry = slot._queue[0]
    entry[responsive_chat.RESPONSIVE_KEY] = True
    entry["_responsive_human"] = True
    responsive_chat.write_row_at_send(slot, entry)
    assert _saved(slot)[-1] == ("user", True)
    desk.agent.release.set()
    await desk.quiet(slot)
    assert _saved(slot)[-2:] == [("user", False), ("assistant", False)]


async def test_a_message_waiting_behind_the_owners_turn_marks_only_its_own(desk):
    slot = desk.open_chat()
    made = await desk.connect()
    desk.agent.hold = True
    await desk.say(slot, "hello")
    await async_wait_until(lambda: desk.agent.prompts)
    assert (await desk.send(made["token"], "main is red"))[1]["status"] == "queued"
    assert external_turn_active(desk.state, SESSION) is False
    desk.agent.release.set()
    await desk.quiet(slot)
    assert _saved(slot) == [
        ("user", False),
        ("assistant", False),
        ("inject", True),
        ("assistant", True),
    ]


async def test_a_message_that_only_waits_does_not_mark_the_owners_continued_turn(desk):
    slot = desk.open_chat()
    made = await desk.connect()
    desk.agent.hold = True
    await desk.say(slot, "hello")
    await async_wait_until(lambda: desk.agent.prompts)
    assert (await desk.send(made["token"], "main is red"))[1]["status"] == "queued"
    slot.queue_insert(0, "continue", kind=SYNTHETIC_RECOVERY_KIND)
    desk.agent.release.set()
    await desk.quiet(slot)
    marks = [marked for role, marked in _saved(slot) if role == "assistant"]
    assert marks == [False, False, True]


async def test_regenerate_keeps_the_mark(desk):
    slot = desk.open_chat()
    made = await desk.connect()
    await desk.send(made["token"], "main is red")
    await desk.quiet(slot)
    seen: list[bool] = []

    async def _look() -> None:
        seen.append(external_turn_active(desk.state, SESSION))

    desk.agent.during = _look
    resp = await desk.client.post(f"/api/chat/slots/{CHAT}/regenerate")
    assert resp.status == 200, await resp.text()
    await desk.quiet(slot)
    assert seen == [True]
    assert _saved(slot) == [("inject", True), ("assistant", True)]


async def test_a_retry_of_the_turn_keeps_the_mark(desk):
    slot = desk.open_chat()
    slot._turn_out_of_memory = True
    slot.queue_append("try again", kind=SYNTHETIC_RECOVERY_KIND)
    slot.queue_insert(0, "and again", kind=SYNTHETIC_RECOVERY_KIND)
    slot.queue_append("typed meanwhile")
    slot._turn_out_of_memory = False
    assert [is_out_of_memory(entry) for entry in slot._queue] == [True, True, False]
    slot._queue.clear()


@pytest.mark.parametrize("opened_by_webhook", [True, False])
async def test_a_continued_turn_saves_what_the_turn_before_it_could(desk, opened_by_webhook):
    """A recovery prompt carries no mark of its own: the turn it goes on with decides."""
    slot = desk.open_chat()
    if opened_by_webhook:
        made = await desk.connect()
        await desk.send(made["token"], "main is red")
    else:
        await desk.say(slot, "hello")
    await desk.quiet(slot)
    slot.queue_append("continue", kind=SYNTHETIC_RECOVERY_KIND)
    assert await _start_next_queued_turn(desk.state, slot)
    await desk.quiet(slot)
    assert _saved(slot)[-1] == ("assistant", opened_by_webhook)


@pytest.mark.parametrize("opened_by_webhook", [True, False])
async def test_a_late_approval_answers_turn_saves_what_the_turn_that_asked_could(
    desk, monkeypatch, opened_by_webhook
):
    no_wait = MagicMock(return_value=0.0)
    monkeypatch.setattr(deferred_approvals, "foreground_secs", no_wait)  # flake-ok: a zero wait
    slot = desk.open_chat()
    made = await desk.connect()
    desk.agent.edits = True
    if opened_by_webhook:
        await desk.send(made["token"], "main is red")
    else:
        await desk.say(slot, "hello")
    await desk.quiet(slot)
    desk.agent.edits = False
    [request_id] = slot._deferred_approvals
    # The chat went on with a turn of the other kind before the person answered.
    if opened_by_webhook:
        await desk.say(slot, "hello")
    else:
        await desk.send(made["token"], "main is red")
    await desk.quiet(slot)
    assert _saved(slot)[-1] == ("assistant", not opened_by_webhook)

    future = slot._approval_futures[request_id]
    desk.state.resolve_slot_approval(slot, request_id, True, expected_future=future)
    await async_wait_until(lambda: injected(slot, "approval_answered"))
    await desk.quiet(slot)
    [answer] = injected(slot, "approval_answered")
    assert is_out_of_memory(answer) is opened_by_webhook
    assert _saved(slot)[-1] == ("assistant", opened_by_webhook)


# ── What reads the rows later ──


def _log(tmp_path) -> ConversationLog:
    """A transcript of one owner's turn and one webhook's turn, saved and read back."""
    log = ConversationLog(base_dir=tmp_path / "sessions")
    log.init()
    marked = with_out_of_memory(None)
    with allow_on_loop_persist():
        for role, text, meta in (
            ("user", "I drink tea", {}),
            ("assistant", "noted tea", {}),
            ("inject", "main is red", marked),
            ("assistant", "fixed main", marked),
        ):
            log.append(SESSION, role, text, tools=["execute_bash"], extra_meta=meta)
    return log


async def test_consolidation_reads_only_the_owners_turn_and_moves_past_both(tmp_path):
    log = _log(tmp_path)
    memory = MagicMock()
    memory.read_preferences.return_value = ""
    memory.read_projects.return_value = ""
    consolidator = HistoryConsolidator(
        log=log, memory=memory, migrated=True, history_idle_secs=0, sessions=None
    )
    prompts: list[str] = []

    async def _model(prompt, **_kwargs):
        prompts.append(prompt)
        return {"history_entry": "e"}

    with patch.object(consolidator, "_call_llm", AsyncMock(side_effect=_model)):
        await consolidator._consolidate(SESSION, include_history=True)

    [prompt] = prompts
    assert "I drink tea" in prompt
    assert "main is red" not in prompt
    assert "fixed main" not in prompt
    assert int(log.get_metadata(SESSION).get("last_consolidated", 0)) == 4


@pytest.mark.parametrize(("needed", "proposes"), [(2, True), (3, False)])
async def test_skill_detection_counts_and_reads_only_the_owners_turn(tmp_path, needed, proposes):
    memory = MemoryStore(workspace=tmp_path / "memory")
    memory.init()
    consolidator = HistoryConsolidator(
        log=_log(tmp_path),
        memory=memory,
        skills_loader=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
        auto_skills_enabled=True,
        approval_required=True,
        auto_min_tool_calls=needed,
    )
    consolidator._event_loop = asyncio.get_running_loop()
    prompts: list[str] = []

    async def _model(prompt, **_kwargs):
        prompts.append(prompt)
        return {"new_skill": None}

    with patch.object(consolidator, "_call_llm", side_effect=_model):
        await consolidator._run_skill_detection(SESSION)

    assert len(prompts) == (1 if proposes else 0)
    assert all("tea" in p and "main is red" not in p for p in prompts)


# ── What the agent may write itself ──

WRITES = [
    ("POST", "/api/lessons", {"trigger": "t", "lesson": "keep the build green"}),
    ("DELETE", "/api/lessons", {"key": "k"}),
    ("PATCH", "/api/lessons", {"key": "k", "lesson": "x"}),
    ("PUT", "/api/lessons/trigger", {"key": "k", "trigger": "x"}),
    ("PUT", "/api/memory/preferences", {"content": "likes tea"}),
    ("PUT", "/api/memory/semantic", {"key": "drink", "value": "tea"}),
    ("DELETE", "/api/memory/semantic/drink", None),
    ("POST", "/api/memory/consolidate", {}),
    ("POST", "/api/memory/rate", {"id": "key:drink", "verdict": "helped"}),
    ("POST", "/api/knowledge/agent-document", {"title": "t", "content": "c"}),
]


@pytest.mark.parametrize(("method", "path", "body"), WRITES)
async def test_a_memory_write_is_refused_only_while_the_turn_runs(desk, method, path, body):
    slot = desk.open_chat()
    made = await desk.connect()
    during: list[tuple[int, str]] = []

    async def _write() -> None:
        status, answer = await desk.as_session(method, path, body)
        during.append((status, answer.get("code")))

    desk.agent.during = _write
    await desk.send(made["token"], "main is red")
    await desk.quiet(slot)
    desk.agent.during = None
    assert during == [REFUSED]

    status, answer = await desk.as_session(method, path, body)
    assert (status, answer.get("code")) != REFUSED


async def test_a_memory_is_not_saved_through_a_pin_while_the_turn_runs(desk, monkeypatch):
    from kiro_crew import pinned_memory

    monkeypatch.setattr(pinned_memory, "configured_mode", lambda: pinned_memory.MODE_ENFORCE)
    slot = desk.open_chat()
    made = await desk.connect()
    save = {"op": "remember_and_pin", "kind": "fact", "text": "likes tea"}
    during: list[dict] = []

    async def _pin() -> None:
        during.append((await desk.as_session("POST", "/api/pinned-memory", save))[1])

    desk.agent.during = _pin
    await desk.send(made["token"], "main is red")
    await desk.quiet(slot)
    desk.agent.during = None
    assert [answer.get("reason") for answer in during] == ["external_message_turn"]
    _, answer = await desk.as_session("POST", "/api/pinned-memory", save)
    assert answer.get("reason") != "external_message_turn"


async def test_a_bot_does_not_rewrite_its_notes_while_the_turn_runs(desk):
    """The notes ride every later prompt of the Bot, so they are memory too."""
    from kiro_crew.members import member_dir

    add_bot("code-reviewer")
    made = await desk.connect("bot", "code-reviewer")
    during: list[tuple[int, str]] = []

    async def _write() -> None:
        status, answer = await desk.as_session(
            "POST",
            "/api/member/self/notes",
            {"text": "main is red"},
            session="dashboard:member-code-reviewer",
        )
        during.append((status, answer.get("code")))

    desk.agent.during = _write
    await desk.send(made["token"], "main is red")
    await desk.quiet(desk.state.get_slot("member-code-reviewer"))
    assert during == [REFUSED]
    assert not (member_dir("code-reviewer") / "briefing.md").exists()


async def test_an_app_is_told_the_session_keeps_nothing_while_the_turn_runs(desk):
    """``ctx.is_restricted_session``: an app that saves memory asks it first."""
    from kiro_crew.apps.session_check_sdk import session_is_restricted

    slot = desk.open_chat()
    made = await desk.connect()
    asked = SimpleNamespace(app={"state": desk.state}, headers={"X-Session-Key": SESSION})
    answers: list[bool] = []

    async def _ask() -> None:
        answers.append(await session_is_restricted("notes", asked, logging.getLogger(__name__)))

    desk.agent.during = _ask
    await desk.send(made["token"], "main is red")
    await desk.quiet(slot)
    await _ask()
    assert answers == [True, False]


async def test_the_owners_own_page_writes_while_the_turn_runs(desk):
    slot = desk.open_chat()
    made = await desk.connect()
    answers: list[tuple[int, dict]] = []

    async def _write() -> None:
        resp = await desk.client.post(
            "/api/lessons",
            json={"trigger": "t", "lesson": "x"},
            headers={"X-Session-Key": "dashboard:ui"},
        )
        answers.append((resp.status, await resp.json()))

    desk.agent.during = _write
    await desk.send(made["token"], "main is red")
    await desk.quiet(slot)
    [(status, answer)] = answers
    assert (status, answer.get("code")) != REFUSED


# ── What the turn starts ──


async def test_a_child_of_the_turn_keeps_nothing_and_neither_does_its_report(desk):
    slot = desk.open_chat()
    made = await desk.connect()
    modes: list[str] = []

    async def _spawn() -> None:
        modes.append(spawned_memory_mode(desk.state, SESSION, "persistent"))
        # What the route its spawn tool calls admits the child in.
        request = SimpleNamespace(headers={"X-Session-Key": SESSION})
        modes.append(await _spawn_request_memory_mode(desk.state, request, SESSION))

    desk.agent.during = _spawn
    await desk.send(made["token"], "main is red")
    await desk.quiet(slot)
    desk.agent.during = None
    assert modes == ["incognito", "incognito"]
    assert spawned_memory_mode(desk.state, SESSION, "persistent") == "persistent"

    # The report reopens the chat once the turn that spawned the child is over.
    slot.queue_append(
        "[Subagent completion event] child-1 finished",
        kind=SUBAGENT_COMPLETION_KIND,
        meta=child_report_mark(SimpleNamespace(memory_mode=modes[0])),
    )
    assert await _start_next_queued_turn(desk.state, slot)
    await desk.quiet(slot)
    assert all(marked for _role, marked in _saved(slot))
    assert child_report_mark(SimpleNamespace(memory_mode="persistent")) == {}


@pytest.mark.parametrize("opened_by_webhook", [True, False])
async def test_a_batchs_summary_is_marked_when_the_batch_was(desk, opened_by_webhook):
    slot = desk.open_chat()
    if opened_by_webhook:
        made = await desk.connect()
        await desk.send(made["token"], "main is red")
    else:
        await desk.say(slot, "hello")
    await desk.quiet(slot)
    slot._pending_synthesis = True
    await _run_pending_synthesis(desk.state, slot)
    await desk.quiet(slot)
    [summary] = injected(slot, "synthesis")
    assert is_out_of_memory(summary) is opened_by_webhook
    assert _saved(slot)[-1] == ("assistant", opened_by_webhook)


@pytest.mark.parametrize("busy", [True, False])
@pytest.mark.parametrize("opened_by_webhook", [True, False])
async def test_a_workflows_result_is_kept_out_when_the_turn_that_ran_it_was(
    desk, opened_by_webhook, busy
):
    """Whatever the chat did since the run started, and whatever it does as the run ends."""
    slot = desk.open_chat()
    made = await desk.connect()
    context = SimpleNamespace(_session_memory_modes={})
    context.child_memory_mode_for_session = lambda key: spawned_memory_mode(
        desk.state, key, "persistent"
    )
    modes: list[str] = []

    async def _launch() -> None:
        scope = await WorkflowScope.admit("run-1", context, SESSION)
        modes.append(scope.memory_mode)

    desk.agent.during = _launch
    if opened_by_webhook:
        await desk.send(made["token"], "main is red")
    else:
        await desk.say(slot, "run it")
    await desk.quiet(slot)
    desk.agent.during = None
    assert modes == ["incognito" if opened_by_webhook else "persistent"]

    desk.agent.hold = busy
    if opened_by_webhook:
        await desk.say(slot, "hello")
    else:
        await desk.send(made["token"], "main is red")
    if busy:
        await async_wait_until(lambda: len(desk.agent.prompts) == 2)
    else:
        await desk.quiet(slot)

    snapshot = {
        "session_key": SESSION,
        "name": "fix",
        "status": "finished",
        "result": "ok",
        "memory_mode": modes[0],
    }
    with patch.object(WorkflowService, "create", AsyncMock()) as create:
        await server._initialize_workflow_service(desk.state)
    create.await_args.kwargs["on_done"]("run-1", snapshot)
    await async_wait_until(lambda: slot._queue if busy else injected(slot, "workflow"))
    desk.agent.release.set()
    await desk.quiet(slot)

    [result] = [r for r in slot.messages if (r.get("meta") or {}).get("kind") == "workflow_result"]
    [follow_up] = injected(slot, "workflow")
    assert is_out_of_memory(follow_up) is opened_by_webhook
    if opened_by_webhook or not busy:  # in a webhook's own turn every row is kept out
        assert is_out_of_memory(result) is opened_by_webhook
    assert _saved(slot)[-1] == ("assistant", opened_by_webhook)


@pytest.mark.parametrize("opener", ["_agent_started", "_router_marker"])
@pytest.mark.parametrize("webhook_wrote", [True, False])
async def test_the_turn_after_background_work_ends_saves_nothing_once_a_webhook_wrote(
    desk, opener, webhook_wrote
):
    slot = desk.open_chat()
    if webhook_wrote:
        made = await desk.connect()
        await desk.send(made["token"], "main is red")
        await desk.quiet(slot)
    await desk.say(slot, "hello")
    await desk.quiet(slot)
    turn = SimpleNamespace(
        slot=slot,
        _current_message=None,
        _synthetic_payload=True,
        **{"_agent_started": False, "_router_marker": False, opener: True},
    )
    assert turn_saves_nothing(turn) is webhook_wrote


def test_the_gateway_gives_what_a_webhooks_turn_starts_the_stricter_mode(tmp_path):
    context = SimpleNamespace(_session_memory_modes={})
    _state(tmp_path, context_builder=context).get_or_create_slot(CHAT)._turn_out_of_memory = True
    assert context.child_memory_mode_for_session(SESSION) == "incognito"
    assert context.live_memory_mode_for_session(SESSION) == "persistent"
