"""KAS background jobs in a Bot's chats: who gets them, and the wake turn that asks nobody.

A Bot's ``member-<slug>`` thread gets jobs as a plain chat does
(``kas_background_jobs.is_bot_thread``). Other people write there, and only a typed
message names who may answer a turn's cards, so a turn a job's end starts there takes
the chat's Trust and YOLO as any other turn does and declines each card no grant
answered (``dashboard.background_tasks.wake_asks_nobody``). The same holds in its worker's
chat, so a worker gets jobs only where its Bot and its own chat are in Trust. Design record:
``docs/request-for-change/rfc-crew-background-jobs.md`` (Revision 2).
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from dashboard_approval_helpers import (
    _complete_event,
    _context_builder,
    _make_slot,
    _make_state,
    _patch_stats,
    _permission_event,
)

from kiro_crew.acp import kas_background_jobs as jobs
from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.context_assembly import sections
from kiro_crew.dashboard import background_tasks as dash_bt
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard.chat import _run_chat
from kiro_crew.dashboard.chat_utils import HOST_DECLINE_CAUSE_META_KEY
from kiro_crew.hooks import ToolHookResult
from kiro_crew.providers.base import EVENT_TEXT_CHUNK, LLMEvent
from kiro_crew.testing.wait import async_wait_until, await_until

_CAPS = {"_meta": {"kiro": {"extensionMethods": list(bt.JOB_CLIENT_METHODS)}}}
_THREAD = "dashboard:member-alice"
_PRIVATE_THREAD = "dashboard_member-alice.memory-alice-g2"
_APP_TURN = "dashboard:member-alice.memory-alice-g2.app-planner"
#: ``deny_notice.DENY_CAUSE_BOT_WAKE_NO_ASKER``, spelled out so this file reads on main.
_CAUSE = "bot_wake_no_asker"
#: ``mate_worker.MATE_CONDUCTOR_AGENT``: a Bot's own thread runs on it.
_BOT_AGENT = "kirocrew-mate-conductor"


@pytest.fixture
def _jobs_on(monkeypatch):
    """Agent-started turns on, as the default config has them."""
    monkeypatch.setattr(jobs, "started_turns_on", lambda cfg=None: True)


# ── which Bot sessions get jobs ──


@pytest.mark.parametrize("key", [_THREAD, _PRIVATE_THREAD])
def test_a_bots_own_thread_gets_jobs(_jobs_on, key):
    assert jobs.session_gets_jobs(key, _BOT_AGENT, _CAPS) is True
    # The job list and the cold start read the same answer.
    assert bt.chat_gets_jobs(key, _BOT_AGENT) is True
    assert bt.jobs_need_cold_start(key, _BOT_AGENT) is True


@pytest.mark.parametrize(
    "key,agent",
    [
        # An app's turn for a Bot is never a slot, so nothing would read its wake.
        (_APP_TURN, _BOT_AGENT),
        # A Bot still on another agent, whose spec may start sub-agents.
        (_THREAD, "alice"),
        (_THREAD, "kirocrew"),
        # A worker's agent on the Bot's own thread key.
        (_THREAD, "kirocrew-mate-worker"),
        (_THREAD, "kirocrew-worker"),
        # Only the owner-minted dashboard namespace.
        ("slack:member-alice", _BOT_AGENT),
        ("cron:member-alice", _BOT_AGENT),
        # A Bot thread with no agent is unknown.
        (_THREAD, ""),
    ],
)
def test_no_other_bot_session_gets_jobs(_jobs_on, key, agent):
    assert jobs.is_bot_thread(key, agent) is False
    assert jobs.session_gets_jobs(key, agent, _CAPS) is False


def _bot_of_worker(monkeypatch, mode, preview=False):
    """The Bot of ``dashboard:chat-9`` is in *mode*, or no Bot names it for ``""``. The chat
    itself is in Trust (``test_bot_worker_jobs.py`` has the other modes)."""
    import kiro_crew.cron_service.owner_grant as owner_grant
    import kiro_crew.shared_crew.preview as shared

    monkeypatch.setattr(owner_grant, "creator_grant", lambda key: ("m-1" if mode else "", mode))
    monkeypatch.setattr(shared, "preview_enabled", lambda: preview)
    monkeypatch.setattr(bt, "worker_chat_left_trust", lambda key, agent: False)


@pytest.mark.parametrize(
    ("mode", "preview", "gets"),
    [
        ("trust", False, True),
        ("trust_reads", False, False),
        ("normal", False, False),
        ("", False, False),  # no Bot's record names this chat
        ("trust", True, False),
    ],
)
def test_a_bots_worker_gets_jobs_only_where_trust_answers_its_wake(
    _jobs_on, monkeypatch, mode, preview, gets
):
    _bot_of_worker(monkeypatch, mode, preview)
    key, agent = "dashboard:chat-9", "kirocrew-mate-worker"
    assert jobs.session_gets_jobs(key, agent, _CAPS) is gets
    assert bt.chat_gets_jobs(key, agent) is gets
    assert bt.jobs_need_cold_start(key, agent) is gets
    # Only a Bot's worker reads its Bot's mode.
    assert bt.chat_gets_jobs(key, "kirocrew-worker") is True
    assert bt.chat_gets_jobs(_THREAD, _BOT_AGENT) is True


@pytest.mark.parametrize(
    ("bot_mode", "gets"), [("", True), ("trust", True), ("trust_reads", False), ("normal", False)]
)
def test_a_workers_jobs_follow_the_mode_in_its_bots_record(_jobs_on, monkeypatch, bot_mode, gets):
    """From the session's execution record and the config, an unset mode read as Trust."""
    import kiro_crew.approval_mode_policy as policy
    import kiro_crew.execution_context as execution_context
    import kiro_crew.shared_crew.preview as shared
    from kiro_crew.config.loader import KiroCrewConfig

    record = SimpleNamespace(
        selection_kind="template", template_id="kirocrew-mate-worker", member_id="m-1"
    )
    config = SimpleNamespace(agents={"ada": SimpleNamespace(approval_mode=bot_mode)})
    monkeypatch.setattr(execution_context, "read_session_execution", lambda key: record)
    monkeypatch.setattr(
        execution_context, "member_config_for_id", lambda cfg, mid: ("ada", cfg.agents["ada"])
    )
    monkeypatch.setattr(KiroCrewConfig, "load", lambda *a, **kw: config)
    monkeypatch.setattr(policy, "clamp_session_mode", lambda mode: mode)
    monkeypatch.setattr(shared, "preview_enabled", lambda: False)
    monkeypatch.setattr(bt, "worker_chat_left_trust", lambda key, agent: False)
    assert bt.chat_gets_jobs("dashboard:chat-9", "kirocrew-mate-worker") is gets


def test_with_agent_started_turns_off_a_bots_thread_starts_as_on_main(monkeypatch):
    monkeypatch.setattr(jobs, "started_turns_on", lambda cfg=None: False)
    assert jobs.session_gets_jobs(_THREAD, _BOT_AGENT, _CAPS) is False
    assert bt.jobs_need_cold_start(_THREAD, _BOT_AGENT) is False
    # The start states the setting off in main's bytes.
    assert json.dumps(jobs.jobs_settings(False), sort_keys=True) == (
        '{"universalBackgroundTool": {"enabled": false}}'
    )
    # And its operating contract keeps main's words.
    bt.record_session_jobs(_THREAD, False)
    from kiro_crew.acp.provider_labels import PROVIDER_LABEL_KAS

    assert bt.contract_jobs_on(PROVIDER_LABEL_KAS, _THREAD) is False
    prompt = f"{sections.RUNTIME_PROCESS_RULE}\n{sections.WAIT_UNTIL_PID_SENTENCE}"
    assert sections.background_jobs_section(prompt) != prompt  # what jobs-on would change


# ── the wake rule ──


def _bot_slot(**extra):
    return SimpleNamespace(key="member-alice", linked_session_key="", mode="member", **extra)


def test_a_wake_in_a_bots_chat_follows_the_chats_mode_for_a_deny_rule(monkeypatch):
    import kiro_crew.shared_crew.preview as shared
    from kiro_crew.dashboard import deny_override

    monkeypatch.setattr(shared, "preview_enabled", lambda: False)
    plain = SimpleNamespace(key="chat-1", linked_session_key="", mode="")
    for slot in (plain, _bot_slot()):
        deny_override.note_turn_opener(slot, "agent", False, background=True)
        assert deny_override.turn_follows_chat_mode(slot) is True
        assert dash_bt.wake_withholds_grants(slot) is False


def test_only_a_wake_turn_in_a_bots_chat_asks_nobody():
    wake, typed = SimpleNamespace(_kas_wake=True), SimpleNamespace(_kas_wake=False)
    assert dash_bt.wake_asks_nobody(wake, _bot_slot()) is True
    assert dash_bt.wake_asks_nobody(typed, _bot_slot()) is False
    plain = SimpleNamespace(key="chat-1", linked_session_key="", mode="")
    assert dash_bt.wake_asks_nobody(wake, plain) is False
    # An app's turn for a Bot, or a slot whose key cannot be read, asks nobody either.
    app_turn = SimpleNamespace(key="member-a.memory-a-g2.app-x", linked_session_key="", mode="")
    assert dash_bt.wake_asks_nobody(wake, app_turn) is True
    assert dash_bt.wake_asks_nobody(wake, SimpleNamespace()) is True


def test_a_card_in_a_bots_workers_job_turn_asks_nobody_as_in_its_bots_thread():
    from kiro_crew import members

    members.note_crewmate_worker_session("dashboard:chat-9", "m-1")
    worker = SimpleNamespace(key="chat-9", linked_session_key="", mode="")
    assert dash_bt.wake_asks_nobody(SimpleNamespace(_kas_wake=True), worker) is True
    assert dash_bt.wake_asks_nobody(SimpleNamespace(_kas_wake=False), worker) is False


# ── one real turn on a Bot's thread ──


def _text(text: str) -> LLMEvent:
    return LLMEvent(kind=EVENT_TEXT_CHUNK, text=text)


def _async_events(events, on_event=None):
    async def _gen(*_a, **_kw):
        for event in events:
            if on_event is not None:
                on_event()
            yield event

    return _gen()


def _bot_thread(tmp_path, hook: ToolHookResult, *, agent_turn: bool = True):
    """A linked Bot thread on a KAS session that started with jobs on.

    *agent_turn* makes the session hold one turn its agent started.
    """
    state, client = _make_state(tmp_path, context_builder=_context_builder(hook))
    # No agent: the turn resolves the default binding, so no Bot record is needed.
    # What decides here is the thread's key (``background_tasks.is_bot_slot``).
    slot = _make_slot("member-alice")
    slot._slack_linked = True
    slot._slack_channel = "C123"
    slot._slack_thread_ts = "111.222"
    state.slack_client = AsyncMock()
    state.slack_client.post_message = AsyncMock(return_value="333.444")
    state.sessions.get_slack_link = MagicMock(return_value=("111.222", "C123"))
    state.sessions.get_slack_paused = MagicMock(return_value=False)
    client.context_usage_pct = MagicMock(return_value=0.0)
    client.last_prompt_stats = None
    if agent_turn:
        client._client = client
        client.agent_turn_pending = MagicMock(return_value=True)
    return state, client, slot


def _kas_jobs_session(monkeypatch):
    monkeypatch.setattr(bt, "provider_session", lambda _client: ("sid-bot", bt.BACKEND_KAS))
    monkeypatch.setattr(bt, "provider_jobs_on", lambda _client: True)


async def _answer_when_asked(slot, outcome: str, seen: list[str], request_id: str = "req-1"):
    """Answer the card with *outcome* the moment it waits, as a person's click would.

    Records each answer in *seen*. Polls until cancelled; the test cancels it and
    awaits it once the turn has ended.
    """

    def _waiting() -> bool:
        # A bool, not the future: a predicate's awaitable is awaited.
        fut = slot._approval_futures.get(request_id)
        return fut is not None and not fut.done()

    while True:
        await async_wait_until(_waiting, describe=lambda: f"card {request_id} waits")
        slot._approval_futures[request_id].set_result(outcome)
        seen.append(outcome)


async def _stop(task: asyncio.Task) -> None:
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


async def _run(state, slot, *, agent_started: bool) -> None:
    kwargs = (
        {
            "_agent_started": True,
            "_turn_actor": chat_runner.AGENT_STARTED_ACTOR,
            "_synthetic_payload": True,
        }
        if agent_started
        else {}
    )
    await _run_chat(state, slot, "" if agent_started else "run the build", **kwargs)
    if slot.task:
        await slot.task


@pytest.mark.asyncio
async def test_a_card_in_a_bots_wake_turn_is_declined_and_both_chats_are_told(
    tmp_path, monkeypatch, _jobs_on
):
    state, client, slot = _bot_thread(tmp_path, ToolHookResult.allow())
    _kas_jobs_session(monkeypatch)
    # Whether this turn follows the chat's mode (``deny_override.turn_follows_chat_mode``).
    mode_opener: list[bool] = []
    client.stream_unsolicited = MagicMock(
        side_effect=lambda *a, **kw: _async_events(
            [_text("The build finished."), _permission_event(title="git push"), _complete_event()],
            on_event=lambda: mode_opener.append(slot._turn_mode_opener),
        )
    )
    linked_card = AsyncMock(return_value="999.000")
    monkeypatch.setattr(chat_runner, "post_linked_approval", linked_card)
    # The owner is right there: an owner's click must not answer a member's work.
    clicked: list[str] = []
    answerer = asyncio.get_running_loop().create_task(_answer_when_asked(slot, "approved", clicked))
    order: list[str] = []
    client.reject_tool.side_effect = lambda *a, **kw: order.append("reject")
    posted_slack = state.slack_client.post_message

    async def _post(*args, **kwargs):
        if args[1:2] == (dash_bt.WAKE_DECLINE_NOTICE,):
            order.append("notice")
        return await posted_slack(*args, **kwargs)

    state.slack_client.post_message = _post
    # Every slots update the turn pushes: does any card still wait for an answer then?
    waiting_on_push: list[bool] = []
    state.push_slots_update = MagicMock(
        side_effect=lambda *a, **kw: waiting_on_push.append(
            any(not f.done() for f in slot._approval_futures.values())
        )
    )

    assert bt.chat_gets_jobs(_THREAD, _BOT_AGENT) is True
    with _patch_stats(), patch("kiro_crew.dashboard.chat_runner.sel") as mock_sel:
        await _run(state, slot, agent_started=True)
    await _stop(answerer)

    # Nothing was ever pending for a person to answer, and nothing was approved.
    assert clicked == []
    # The turn follows the chat's mode, and Normal answers no card of it.
    assert mode_opener and all(mode_opener)
    # No slots update ever showed the chat as needing an approval.
    assert waiting_on_push and not any(waiting_on_push)
    client.approve_tool.assert_not_called()
    client.reject_tool.assert_called()
    assert client.reject_tool.call_args.args[0] == "req-1"
    linked_card.assert_not_called()
    [card] = [m for m in slot.messages if m.get("role") == "permission"]
    assert json.loads(card["cls"])["resolved"] == "rejected"
    [row] = [m for m in slot.messages if m.get("role") == "error"]
    assert row["content"] == dash_bt.WAKE_DECLINE_NOTICE
    assert row["meta"][HOST_DECLINE_CAUSE_META_KEY] == _CAUSE
    posted = [c.args for c in posted_slack.await_args_list]
    assert ("C123", dash_bt.WAKE_DECLINE_NOTICE, "111.222") in posted
    # The thread is told only once the rejection is on the wire.
    assert order == ["reject", "notice"]
    decisions = [
        c.kwargs
        for c in mock_sel.return_value.log_tool_invocation.call_args_list
        if c.kwargs.get("request_id") == "req-1"
    ]
    assert [(d["outcome"], d["metadata"]["reason"]) for d in decisions] == [("rejected", _CAUSE)]


@pytest.mark.asyncio
async def test_an_mcp_elicitation_in_a_bots_wake_turn_is_declined_unasked(tmp_path, monkeypatch):
    state, _client, slot = _bot_thread(tmp_path, ToolHookResult.allow())
    audited: list[dict] = []
    fake_sel = MagicMock()
    fake_sel.log_tool_invocation.side_effect = lambda **kw: audited.append(kw)
    monkeypatch.setattr(chat_runner, "sel", lambda: fake_sel)
    answer = AsyncMock()
    turn = SimpleNamespace(
        _kas_wake=True,
        client=SimpleNamespace(answer_elicitation=answer),
        session_key=_THREAD,
        slot=slot,
        state=state,
        _seen_tool_identity={},
    )
    event = SimpleNamespace(
        request_id="rid-1",
        tool_call_id="tool-1",
        title="",
        elicitation={"mode": "form", "message": "Deploy now?", "fields": []},
    )

    # No card waits: on a turn that asked someone, this would wait for an answer.
    await await_until(
        asyncio.ensure_future(chat_runner._on_elicitation_request(turn, event)),
        what="the elicitation's answer",
    )

    answer.assert_awaited_once_with("rid-1", "decline", None, person=False)
    assert "rid-1" not in slot._approval_futures
    assert not any(m.get("role") == "elicitation" for m in slot.messages)
    assert [m["content"] for m in slot.messages if m.get("role") == "error"] == [
        dash_bt.WAKE_DECLINE_NOTICE
    ]
    posted = [c.args for c in state.slack_client.post_message.await_args_list]
    assert ("C123", dash_bt.WAKE_DECLINE_NOTICE, "111.222") in posted
    assert [(r["outcome"], r["metadata"]["reason"]) for r in audited] == [("decline", _CAUSE)]


@pytest.mark.asyncio
async def test_a_call_the_bot_runs_without_a_card_still_runs_in_its_wake_turn(
    tmp_path, monkeypatch, _jobs_on
):
    state, client, slot = _bot_thread(tmp_path, ToolHookResult.auto_approve())
    _kas_jobs_session(monkeypatch)
    client.stream_unsolicited = MagicMock(
        side_effect=lambda *a, **kw: _async_events(
            [_text("Reading the log."), _permission_event(title="read log"), _complete_event()]
        )
    )

    assert bt.chat_gets_jobs(_THREAD, _BOT_AGENT) is True
    with _patch_stats(), patch("kiro_crew.dashboard.chat_runner.sel"):
        await _run(state, slot, agent_started=True)

    client.approve_tool.assert_called_once()
    client.reject_tool.assert_not_called()
    assert not any(m.get("content") == dash_bt.WAKE_DECLINE_NOTICE for m in slot.messages)
    posted = [c.args for c in state.slack_client.post_message.await_args_list]
    assert all(args[1] != dash_bt.WAKE_DECLINE_NOTICE for args in posted)


@pytest.mark.asyncio
async def test_a_typed_turn_in_a_bots_thread_with_jobs_still_asks_its_card(
    tmp_path, monkeypatch, _jobs_on
):
    # A job starts only from a call that passed the thread's own approval: with jobs
    # on, a typed turn's card still asks and waits, and its refusal runs nothing.
    state, client, slot = _bot_thread(tmp_path, ToolHookResult.allow(), agent_turn=False)
    _kas_jobs_session(monkeypatch)
    client.stream = MagicMock(
        side_effect=lambda *a, **kw: _async_events(
            [
                _permission_event(title="make build"),
                _text("The build was not run."),
                _complete_event(),
            ]
        )
    )

    async def _member_refuses(*_args, future, **_kwargs):
        # The thread's person answers the card it was sent: a refusal.
        future.set_result("rejected")
        return "999.000"

    linked_card = AsyncMock(side_effect=_member_refuses)
    monkeypatch.setattr(chat_runner, "post_linked_approval", linked_card)

    assert jobs.session_gets_jobs(_THREAD, _BOT_AGENT, _CAPS) is True
    with _patch_stats(), patch("kiro_crew.dashboard.chat_runner.sel"):
        await asyncio.wait_for(_run(state, slot, agent_started=False), timeout=60)

    # The card went to the thread and waited for its answer, which refused the call.
    linked_card.assert_awaited_once()
    client.approve_tool.assert_not_called()
    client.reject_tool.assert_called()
    assert not any(m.get("content") == dash_bt.WAKE_DECLINE_NOTICE for m in slot.messages)


@pytest.mark.asyncio
async def test_a_wake_kiro_crew_starts_for_an_interrupted_job_asks_nobody(
    tmp_path, monkeypatch, _jobs_on
):
    """``interrupted_job_turns``' turn is a job's wake no KAS stream marks: its own
    dispatch says so, so its card is declined and the chat is not marked as written in
    by someone else."""
    state, client, slot = _bot_thread(tmp_path, ToolHookResult.allow(), agent_turn=False)
    _kas_jobs_session(monkeypatch)
    client.stream = MagicMock(
        side_effect=lambda *a, **kw: _async_events(
            [_permission_event(title="make build"), _text("Checked."), _complete_event()]
        )
    )
    linked_card = AsyncMock(return_value="999.000")
    monkeypatch.setattr(chat_runner, "post_linked_approval", linked_card)
    foreign_before = slot._wake_foreign_wrote
    with _patch_stats(), patch("kiro_crew.dashboard.chat_runner.sel"):
        await asyncio.wait_for(
            _run_chat(
                state,
                slot,
                "[Background jobs interrupted]",
                _synthetic_payload=True,
                _text_injected=True,
                _turn_actor="gateway",
                _sound_automation=True,
                _job_wake=True,
            ),
            timeout=60,
        )
        if slot.task:
            await slot.task
    linked_card.assert_not_called()
    client.approve_tool.assert_not_called()
    client.reject_tool.assert_called()
    assert any(m.get("content") == dash_bt.WAKE_DECLINE_NOTICE for m in slot.messages)
    assert slot._wake_foreign_wrote == foreign_before


def test_a_job_wake_with_no_session_yet_asks_nobody_from_the_slot_alone():
    """``interrupted_job_turns``' turn opens before its engine: no wake session id is
    read, yet a card the slot alone decides on (an agent's question) asks nobody."""
    assert dash_bt.slot_asks_nobody(_bot_slot(_turn_job_wake=True, _turn_kas_wake_sid="")) is True
    assert dash_bt.slot_asks_nobody(_bot_slot(_turn_job_wake=False, _turn_kas_wake_sid="")) is False
    plain = SimpleNamespace(key="chat-1", linked_session_key="", mode="", _turn_job_wake=True)
    assert dash_bt.slot_asks_nobody(plain) is False  # a person answers there


def _queue_wake(session_id: str) -> None:
    """KAS ended a job on *session_id* and started its wake turn, which no turn took yet."""
    bt.STORE.upsert(session_id, bt.BACKEND_KAS, "job-1", status=bt.STATUS_COMPLETED)
    bt.STORE.note_wake_notification(session_id, "job-1")
    assert bt.STORE.note_wake_start(session_id) is True


def test_a_typed_turn_marks_the_wakes_already_taken(monkeypatch):
    sid = "sid-mark"
    monkeypatch.setattr(bt, "provider_session", lambda _client: (sid, bt.BACKEND_KAS))
    monkeypatch.setattr(bt, "provider_jobs_on", lambda _client: True)
    try:
        _queue_wake(sid)
        bt.STORE.take_wake(sid)  # an earlier wake turn read it
        turn = SimpleNamespace(_kas_wake=False, _kas_wake_mark=None)
        dash_bt.note_typed_turn(turn, _bot_slot(), object())
        assert dash_bt.wake_asks_nobody(turn, _bot_slot()) is False
        # A wake KAS starts before this prompt reaches it is this turn's to read.
        _queue_wake(sid)
        assert dash_bt.wake_asks_nobody(turn, _bot_slot()) is True
        # A plain chat's typed turn is never marked.
        plain_turn = SimpleNamespace(_kas_wake=False, _kas_wake_mark=None)
        plain = SimpleNamespace(key="chat-1", linked_session_key="", mode="")
        dash_bt.note_typed_turn(plain_turn, plain, object())
        assert plain_turn._kas_wake_mark is None
    finally:
        bt.STORE.forget(sid)


def _session_frame(kind: str, **kiro) -> SimpleNamespace:
    """A KAS ``session/update`` frame: a turn boundary, or an agent message chunk."""
    if kind in ("turn_start", "turn_end"):
        update = {"sessionUpdate": "session_info_update", "_meta": {"kiro": {"kind": kind, **kiro}}}
    else:
        update = {"sessionUpdate": kind, "_meta": {"kiro": kiro}}
    return SimpleNamespace(method="session/update", id=None, params={"update": update})


@pytest.mark.parametrize("pending", [False, True])
def test_a_wake_that_ended_before_a_typed_turn_is_not_its_to_read(monkeypatch, pending):
    # Agent-started turns are off (or nothing marked the wake for a hand-off): the
    # wake ran and ended between turns, so the pre-turn drain discards all of its
    # frames. The typed turn reads none of it and asks as usual; handed a pending
    # agent turn, or with the wake still open, it still asks nobody.
    sid = "sid-ended"
    monkeypatch.setattr(bt, "provider_session", lambda _client: (sid, bt.BACKEND_KAS))
    monkeypatch.setattr(bt, "provider_jobs_on", lambda _client: True)
    client = SimpleNamespace(agent_turn_pending=lambda: pending)
    reason = {"agentInitiated": True, "agentInitiatedReason": "job-end-wake"}
    try:
        _queue_wake(sid)
        jobs.observe_frame(sid, _session_frame("agent_message_chunk", **reason))
        jobs.observe_frame(sid, _session_frame("turn_end", stopReason="end_turn"))
        turn = SimpleNamespace(_kas_wake=False, _kas_wake_mark=None)
        slot = _bot_slot()
        dash_bt.note_typed_turn(turn, slot, client)
        assert dash_bt.wake_asks_nobody(turn, slot) is pending
        assert dash_bt.slot_asks_nobody(slot) is pending
        # A check-in KAS starts after the mark may reach the turn's stream.
        jobs.observe_frame(sid, _session_frame("agent_message_chunk", agentInitiated=True))
        assert dash_bt.wake_asks_nobody(turn, slot) is True
        # One still open when the turn starts may too, even once it ends.
        later = SimpleNamespace(_kas_wake=False, _kas_wake_mark=None)
        dash_bt.note_typed_turn(later, slot, client)
        jobs.observe_frame(sid, _session_frame("turn_end"))
        assert dash_bt.wake_asks_nobody(later, slot) is True
    finally:
        bt.STORE.forget(sid)


def test_a_session_deny_override_covers_a_turn_that_asks_nobody(monkeypatch):
    # The owner said yes to the rule for this session, so a Bot's job turn, or a typed
    # turn that reads one, needs no card for it, as the chat's other turns do not.
    from kiro_crew.dashboard import deny_override
    from kiro_crew.security import deny_scope

    monkeypatch.setattr(deny_override, "slot_may_override", lambda _slot, _event: True)
    held = sorted(deny_scope.HELD_FOR_A_PERSON_RULE_IDS)[0]
    slot = _make_slot("member-alice")
    slot._deny_waivers = {"rule-key", held}
    no_mark, read_a_wake = None, ("", (-1, 0))
    for wake_sid, typed_mark in (("", no_mark), ("sid-bot", no_mark), ("", read_a_wake)):
        slot._turn_kas_wake_sid, slot._kas_typed_mark = wake_sid, typed_mark
        assert dash_bt.slot_asks_nobody(slot) is bool(wake_sid or typed_mark)
        assert deny_override.slot_deny_waivers(slot, object()) == frozenset({"rule-key", held})
        # Under Trust or YOLO a rule held for a person is never remembered.
        for grant in ("trust", "yolo"):
            waived = deny_override.slot_deny_waivers(slot, object(), grant=grant)
            assert waived == frozenset({"rule-key"})


def test_a_wake_notice_says_nothing_about_how_the_job_ended():
    # The same notice serves a job's end and a check-in on a job still running.
    assert "ended" not in dash_bt.WAKE_DECLINE_NOTICE
    assert "send a new message" in dash_bt.WAKE_DECLINE_NOTICE


@pytest.mark.asyncio
async def test_a_typed_turn_that_reads_a_queued_wake_asks_nobody(tmp_path, monkeypatch, _jobs_on):
    # A member's message waited for the slot while KAS started a job's wake; the typed
    # turn's stream reads that wake's call, so its card must not go to the member.
    state, client, slot = _bot_thread(tmp_path, ToolHookResult.allow(), agent_turn=False)
    _kas_jobs_session(monkeypatch)
    _queue_wake("sid-bot")
    client.stream = MagicMock(
        side_effect=lambda *a, **kw: _async_events(
            [_permission_event(title="git push"), _text("Done."), _complete_event()]
        )
    )
    linked_card = AsyncMock(return_value="999.000")
    monkeypatch.setattr(chat_runner, "post_linked_approval", linked_card)
    try:
        with _patch_stats(), patch("kiro_crew.dashboard.chat_runner.sel"):
            await asyncio.wait_for(_run(state, slot, agent_started=False), timeout=60)
    finally:
        bt.STORE.forget("sid-bot")

    linked_card.assert_not_called()
    client.approve_tool.assert_not_called()
    client.reject_tool.assert_called()
    assert [m["content"] for m in slot.messages if m.get("role") == "error"] == [
        dash_bt.WAKE_DECLINE_NOTICE
    ]


@pytest.mark.parametrize("mode", ["trust", "yolo"])
def test_a_mode_answers_an_override_and_a_confirm_ask_in_a_bots_wake(monkeypatch, mode):
    # A deny-rule override card and a confirm-only ask get in a Bot's wake the answer
    # they get on its typed turn (``grant_answers``).
    from kiro_crew.dashboard import effective_mode, grant_answers
    from kiro_crew.security import deny_scope

    yolo = mode == "yolo"
    state = SimpleNamespace(is_yolo_active=lambda: yolo, yolo_reaches=lambda *_a, **_k: yolo)
    monkeypatch.setattr(
        effective_mode, "effective_chat_mode", lambda *_a: effective_mode.EffectiveMode(mode)
    )
    typed = SimpleNamespace(_kas_wake=False, _kas_wake_mark=None)
    wake = SimpleNamespace(_kas_wake=True, _kas_wake_mark=None)
    slot = _bot_slot(_turn_mode_opener=True, _trust=not yolo)

    def answered(turn, stop):
        return grant_answers.override_answered_by(state, slot, turn, "k", object(), stop=stop)

    for turn in (typed, wake):
        assert grant_answers.grant_answering(state, slot, turn) == mode
        assert grant_answers.deny_rule_mode(state, slot, turn) == mode
        # A rule's scope stop decides: a mode above it answers, one at it shows the card.
        assert answered(turn, deny_scope.STOP_NORMAL) == mode
        assert answered(turn, deny_scope.STOP_TRUST) == (mode if yolo else "")
        assert answered(turn, deny_scope.STOP_YOLO) == ""
    # A chat a card's turn ran in: its job's wake takes neither, and its typed turn both.
    slot._wake_card_wrote = True
    assert grant_answers.grant_answering(state, slot, typed) == mode
    assert grant_answers.grant_answering(state, slot, wake) == ""
    assert grant_answers.deny_rule_mode(state, slot, wake) == deny_scope.STOP_NORMAL
    assert answered(wake, deny_scope.STOP_NORMAL) == ""


@pytest.mark.asyncio
async def test_a_deny_rule_override_in_a_bots_wake_is_a_host_decline(
    tmp_path, monkeypatch, _jobs_on
):
    # A rule refused the wake's call and offers its override card: nobody may click
    # it, so the model hears the wake decline (naming the rule), not a policy block.
    state, client, slot = _bot_thread(tmp_path, ToolHookResult.deny("blocked by rule R1"))
    _kas_jobs_session(monkeypatch)
    from kiro_crew.dashboard import deny_override

    # The rule is unlocked and the chat may override it (``override_offer_key``).
    monkeypatch.setattr(deny_override, "slot_may_override", lambda *_a: True)
    monkeypatch.setattr(deny_override, "unlocked_deny_key", lambda *_a: "rule-r1")
    client.stream_unsolicited = MagicMock(
        side_effect=lambda *a, **kw: _async_events(
            [_permission_event(title="rm -rf build"), _text("Stopped."), _complete_event()]
        )
    )
    with _patch_stats(), patch("kiro_crew.dashboard.chat_runner.sel") as mock_sel:
        await asyncio.wait_for(_run(state, slot, agent_started=True), timeout=60)

    client.approve_tool.assert_not_called()
    client.reject_tool.assert_called()
    reasons = [
        c.kwargs["metadata"].get("reason")
        for c in mock_sel.return_value.log_tool_invocation.call_args_list
        if c.kwargs.get("request_id") == "req-1" and c.kwargs.get("metadata")
    ]
    assert _CAUSE in reasons
    assert [m["content"] for m in slot.messages if m.get("role") == "error"] == [
        dash_bt.WAKE_DECLINE_NOTICE
    ]
    refused = [m["content"] for m in slot.messages if m.get("role") == "tool"]
    assert any("a rule also refused it: blocked by rule R1" in row for row in refused)


def test_a_bots_wake_lends_its_grant_to_its_sub_agents_calls(monkeypatch):
    from kiro_crew.dashboard.chat_turn import tool_approval

    tracker = {"s1": {"done": False}}
    wake = SimpleNamespace(_kas_wake=True, _kas_wake_mark=None)
    slot = _bot_slot(_trust=True)
    monkeypatch.setattr(chat_runner, "_slot_is_trusted", lambda _slot, **_k: True)

    def state(hook: bool):
        hooks = SimpleNamespace(auto_approve_subagent_tools=hook)
        return SimpleNamespace(
            context_builder=SimpleNamespace(hooks=hooks),
            is_yolo_active=lambda: True,
            yolo_reaches=lambda *_a, **_k: True,
        )

    decide = chat_runner._native_crew_should_auto_approve
    assert decide is not None and tool_approval is not None
    # Trust and YOLO approve a sub-agent's call on a typed turn and in the wake alike.
    assert decide(tracker, state(False), slot) is True
    assert decide(tracker, state(False), slot, wake) is True
    # The operator's own sub-agent switch still holds.
    assert decide(tracker, state(True), slot, wake) is True
    # Only a wake a teammate may be behind lends its sub-agents no grant.
    monkeypatch.setattr(dash_bt, "wake_withholds_grants", lambda _slot: True)
    plain = SimpleNamespace(key="chat-1", linked_session_key="", mode="", _trust=True)
    assert decide(tracker, state(False), plain, wake) is False
    assert decide(tracker, state(True), plain, wake) is True


@pytest.mark.asyncio
@pytest.mark.parametrize("yolo", [True, False], ids=["yolo", "normal"])
async def test_yolo_lifts_the_soft_confirm_in_a_bots_wake(tmp_path, monkeypatch, _jobs_on, yolo):
    # An irreversible cloud command skips its soft confirm under YOLO in a Bot's wake as
    # on any other turn; with no mode the confirm stays, so its card is declined.
    from kiro_crew import person_ask

    state, client, slot = _bot_thread(tmp_path, ToolHookResult.auto_approve())
    _kas_jobs_session(monkeypatch)
    state.is_yolo_active = lambda: yolo
    state.yolo_reaches = lambda *_a, **_k: yolo
    asked: list[bool] = []
    real = person_ask.needs_person

    async def _needs_person(event, *, soft_confirm, allowed):
        asked.append(soft_confirm)
        return await real(event, soft_confirm=soft_confirm, allowed=allowed)

    monkeypatch.setattr(person_ask, "needs_person", _needs_person)
    client.stream_unsolicited = MagicMock(
        side_effect=lambda *a, **kw: _async_events(
            [_permission_event(title="read log"), _text("Done."), _complete_event()]
        )
    )
    with _patch_stats(), patch("kiro_crew.dashboard.chat_runner.sel"):
        await asyncio.wait_for(_run(state, slot, agent_started=True), timeout=60)

    assert asked == [not yolo]


@pytest.mark.asyncio
async def test_trust_reads_approves_nothing_in_a_bots_wake(tmp_path, monkeypatch, _jobs_on):
    # Trust reads is the owner's grant too: a read-only command in a Bot's wake
    # reaches its card and is declined, and no session it starts inherits it.
    from kiro_crew.dashboard.approval_inheritance import inherit_posture
    from kiro_crew.providers.base import EVENT_PERMISSION_REQUEST

    state, client, slot = _bot_thread(tmp_path, ToolHookResult.allow())
    _kas_jobs_session(monkeypatch)
    slot._trust_reads = True
    read = LLMEvent(
        kind=EVENT_PERMISSION_REQUEST,
        title="Running: ls -la",
        tool_kind="execute",
        tool_input=json.dumps({"command": "ls -la"}),
        request_id="req-1",
        is_shell=True,
    )
    client.stream_unsolicited = MagicMock(
        side_effect=lambda *a, **kw: _async_events([read, _text("Done."), _complete_event()])
    )
    with _patch_stats(), patch("kiro_crew.dashboard.chat_runner.sel"):
        await asyncio.wait_for(_run(state, slot, agent_started=True), timeout=60)

    client.approve_tool.assert_not_called()
    client.reject_tool.assert_called()
    # Nor does the gate get it, which would prove a first-party MCP read by it.
    gate_reads = [
        c.kwargs.get("trust_reads") for c in state.context_builder.hooks.on_tool_call.call_args_list
    ]
    assert gate_reads and not any(gate_reads)
    # A session the wake starts inherits no Trust reads; one started once it ended does.
    bot = _make_slot("member-alice")
    bot._trust_reads = True
    bot._turn_kas_wake_sid = "sid-bot"
    bot._turn_admission_reserved = True  # the wake runs
    child = SimpleNamespace()
    inherit_posture(child, bot)
    assert child._trust_reads is False
    bot._turn_admission_reserved = False
    inherit_posture(child, bot)
    assert child._trust_reads is True


@pytest.mark.asyncio
async def test_trust_reads_still_reaches_a_plain_chats_job_wake(tmp_path, monkeypatch, _jobs_on):
    # Only a Bot's wake asks nobody: a plain chat's wake that takes no Trust or YOLO, a
    # card's turn having run in the chat, keeps Trust reads.
    from kiro_crew.providers.base import EVENT_PERMISSION_REQUEST

    monkeypatch.setattr(dash_bt, "is_kas_wake_slot", lambda *_a: True, raising=False)
    state, client, slot = _bot_thread(tmp_path, ToolHookResult.allow())
    plain = _make_slot("chat-1")
    plain._wake_card_wrote = True
    state._slots = {"chat-1": plain}
    plain._trust_reads = True
    _kas_jobs_session(monkeypatch)
    read = LLMEvent(
        kind=EVENT_PERMISSION_REQUEST,
        title="Running: ls -la",
        tool_kind="execute",
        tool_input=json.dumps({"command": "ls -la"}),
        request_id="req-1",
        is_shell=True,
    )
    client.stream_unsolicited = MagicMock(
        side_effect=lambda *a, **kw: _async_events([read, _text("Done."), _complete_event()])
    )
    with _patch_stats(), patch("kiro_crew.dashboard.chat_runner.sel"):
        await asyncio.wait_for(_run(state, plain, agent_started=True), timeout=60)

    client.approve_tool.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "preview,outside,mode,reason",
    [
        (True, False, "trust", "wake_shared_crew"),
        (True, False, "yolo", "wake_shared_crew"),
        (False, True, "trust", "wake_outside_turn"),
        # An outside turn's job holds the wake whatever the preview says.
        (True, True, "trust", "wake_outside_turn"),
        # No mode is on, so none was set aside and nothing is named.
        (True, False, "", ""),
    ],
)
async def test_a_plain_chats_held_wake_card_names_why_its_mode_did_not_answer(
    tmp_path, monkeypatch, _jobs_on, preview, outside, mode, reason
):
    monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda: preview)
    state, client, _slot = _bot_thread(tmp_path, ToolHookResult.allow())
    plain = _make_slot("chat-1", trust=mode == "trust")
    # Someone else wrote in the chat; *outside*: a card's or an app's turn ran in it too.
    plain._wake_foreign_wrote = True
    plain._wake_card_wrote = outside
    state.is_yolo_active = lambda: mode == "yolo"
    # As the real one: off for the wake itself, on for work the chat started earlier.
    state.yolo_reaches = lambda *_a, any_turn=False, **_k: any_turn
    state._slots = {"chat-1": plain}
    _kas_jobs_session(monkeypatch)
    client.stream_unsolicited = MagicMock(
        side_effect=lambda *a, **kw: _async_events(
            [_permission_event(title="git push"), _text("Done."), _complete_event()]
        )
    )
    with (
        _patch_stats(),
        patch.object(chat_runner, "tool_approval_timeout_secs", return_value=0.0),
        patch("kiro_crew.dashboard.chat_runner.sel") as mock_sel,
    ):
        await asyncio.wait_for(_run(state, plain, agent_started=True), timeout=60)

    # The hold itself is unchanged: the call still asks.
    client.approve_tool.assert_not_called()
    [row] = [m for m in plain.messages if m.get("role") == "permission"]
    assert json.loads(row["cls"]).get("mode_set_aside", "") == reason
    declined = [
        c.kwargs["metadata"]
        for c in mock_sel.return_value.log_tool_invocation.call_args_list
        if c.kwargs.get("outcome") == "auto_approve_declined"
    ]
    assert declined == ([{"reason": reason, "tier": "trust"}] if reason else [])


def test_the_hold_reason_reads_the_same_rule_as_the_hold(monkeypatch):
    def unreadable() -> bool:
        raise OSError("unreadable")

    monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", unreadable)
    slot = _make_slot("chat-1")
    assert dash_bt.wake_hold_reason(slot) == ""
    # An unreadable preview holds the wake, so the reason names the preview.
    slot._wake_foreign_wrote = True
    assert dash_bt.wake_withholds_grants(slot)
    assert dash_bt.wake_hold_reason(slot) == "wake_shared_crew"
    monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda: False)
    assert dash_bt.wake_hold_reason(slot) == ""
    slot._wake_card_wrote = True
    assert dash_bt.wake_hold_reason(slot) == "wake_outside_turn"


class _GatewayYolo:
    is_cli_launch = False

    @staticmethod
    def has_grant() -> bool:
        return True


def test_trust_and_yolo_reach_a_bots_job_turn_from_the_slot_alone(monkeypatch):
    # The checks that see no turn (the browser's card, a host-scoped grant, a
    # sub-agent's call) read the slot: a Bot slot in a job's turn keeps its grants,
    # and its cards still ask nobody.
    from kiro_crew.dashboard.background_tasks import running_asks_nobody
    from kiro_crew.dashboard.state_parts import dashboard_services

    def slot_of(key: str, wake_sid: str):
        slot = _make_slot(key, trust=True)
        slot._turn_kas_wake_sid = wake_sid
        slot._turn_admission_reserved = True  # its turn runs
        return slot

    bot_wake = slot_of("member-alice", "sid-bot")
    assert chat_runner._slot_is_trusted(bot_wake) is True
    monkeypatch.setattr("kiro_crew.dashboard.state.safety_override", lambda: _GatewayYolo())
    assert dashboard_services.yolo_reaches(SimpleNamespace(), bot_wake) is True
    assert dash_bt.slot_asks_nobody(bot_wake) is True
    bot_wake._turn_admission_reserved = False
    assert running_asks_nobody(bot_wake) is False
    # A Bot's typed turn, and a plain chat's job turn, keep their grants.
    assert chat_runner._slot_is_trusted(slot_of("member-alice", "")) is True
    assert chat_runner._slot_is_trusted(slot_of("chat-1", "sid-plain")) is True
    assert dash_bt.slot_asks_nobody(slot_of("chat-1", "sid-plain")) is False


@pytest.mark.asyncio
async def test_a_bots_wake_opens_no_question_card():
    # ask_question and the browser's own cards open through one door: in a Bot's
    # job turn it opens nothing, as when no client is there to answer.
    from kiro_crew.dashboard.state_parts import dashboard_services

    slot = _make_slot("member-alice")
    slot._turn_kas_wake_sid = "sid-bot"
    owner = SimpleNamespace(_slots={"member-alice": slot})
    opened = await dashboard_services.open_agent_ask(
        owner, "a" * 32, "member-alice", "dashboard:member-alice", [{"question": "Go?"}]
    )
    assert opened == 0


@pytest.mark.asyncio
async def test_a_question_from_a_wake_waiting_on_the_session_opens_no_card(monkeypatch):
    # A typed turn's open cleared its mark and a job's wake already waits on the
    # session: the engine's question reaches the gateway before the turn marks it.
    from kiro_crew.dashboard.state_parts import dashboard_services

    _kas_jobs_session(monkeypatch)
    slot = _make_slot("member-alice")
    slot._turn_kas_wake_sid = ""
    provider = SimpleNamespace(agent_turn_pending=lambda: True)
    owner = SimpleNamespace(
        _slots={"member-alice": slot},
        sessions=SimpleNamespace(get_provider=lambda _key: provider),
    )
    opened = await dashboard_services.open_agent_ask(
        owner, "b" * 32, "member-alice", "dashboard:member-alice", [{"question": "Go?"}]
    )
    assert opened == 0


class _AskRequest(dict):
    """An ``/api/agent-ask/open`` request: a mapping, as aiohttp's is, plus its parts."""

    def __init__(self, state, body):
        super().__init__(internal_auth=True)
        self.app = {"state": state}
        self.headers = {"X-Session-Key": _THREAD}
        self._body = body

    async def json(self):
        return self._body


@pytest.mark.asyncio
async def test_a_wake_question_still_waiting_when_the_wake_stops_opens_no_card(monkeypatch):
    # The owner stops the wake and types while the wake's question waits on its
    # attestation: the question is still the wake's, and the typed turn's is not.
    import kiro_crew.dashboard.handlers.ask_question as h
    from kiro_crew.dashboard.state_parts import dashboard_services

    shown = AsyncMock(return_value=1)

    class _Questions(dashboard_services.QuestionCoordinator):
        open_agent_ask = shown

    slot = _make_slot("member-alice")
    provider = SimpleNamespace(agent_turn_pending=lambda: False)
    state = SimpleNamespace(
        _slots={"member-alice": slot},
        _agent_asks={},
        sessions=SimpleNamespace(get_provider=lambda _key: provider),
        # The coordinator the state holds; ``_questions_for`` reads it from here.
        _question_coordinator=_Questions(),
    )
    state.open_agent_ask = lambda *a: dashboard_services.open_agent_ask(state, *a)
    stop_the_wake = {"now": False}

    def attested(_request, session_key):
        if stop_the_wake["now"]:
            slot._turn_kas_wake_sid = ""  # Stop, then a typed turn opens
        return session_key == _THREAD

    monkeypatch.setattr(h, "session_key_is_attested", attested)
    monkeypatch.setattr(h, "_slot_key_from_session", lambda _state, _sk: "member-alice")
    monkeypatch.setattr(h, "sel", lambda: MagicMock())
    from kiro_crew.notifications import bridge_question_note

    monkeypatch.setattr(bridge_question_note, "schedule_pending_question", MagicMock())
    state._AGENT_ASK_WINDOW_DEFAULT = 60.0
    body = {"questions": [{"question": "Go?", "options": [{"label": "Yes"}, {"label": "No"}]}]}

    typed = await h.api_agent_ask_open(_AskRequest(state, body))
    assert json.loads(typed.body)["clients"] == 1

    slot._turn_kas_wake_sid = "sid-bot"
    stop_the_wake["now"] = True
    wake = await h.api_agent_ask_open(_AskRequest(state, body))
    assert json.loads(wake.body) == {"ask_id": "", "clients": 0}
    assert shown.await_count == 1


@pytest.mark.parametrize(
    "session,jobs_on",
    [
        (("sid-bot", "claude"), True),  # another backend's own agent turn
        (("sid-bot", bt.BACKEND_KAS), False),  # a KAS session started with jobs off
        (("", bt.BACKEND_KAS), True),  # no session yet
    ],
)
def test_only_a_kas_jobs_session_has_a_waiting_wake(monkeypatch, session, jobs_on):
    # A pending agent turn is a job's wake only on a KAS session that started with
    # jobs on; any other one keeps its question cards.
    provider = SimpleNamespace(agent_turn_pending=lambda: True)
    state = SimpleNamespace(sessions=SimpleNamespace(get_provider=lambda _key: provider))
    slot = _make_slot("member-alice")
    monkeypatch.setattr(bt, "provider_session", lambda _client: session)
    monkeypatch.setattr(bt, "provider_jobs_on", lambda _client: jobs_on)
    assert dash_bt.wake_waits(state, slot) is False
    _kas_jobs_session(monkeypatch)
    assert dash_bt.wake_waits(state, slot) is True


@pytest.mark.asyncio
async def test_a_bots_wake_keeps_its_browser_grant_and_gets_no_quick_ask(monkeypatch):
    # Trust and YOLO lift the browser's card in a Bot's wake as on any other turn;
    # its quick ask, which would open a question card, still asks nobody.
    from kiro_crew.dashboard.handlers import browser_ask, browser_card_ask
    from kiro_crew.dashboard.state_parts import dashboard_services

    _kas_jobs_session(monkeypatch)
    pending = {"wake": False}
    provider = SimpleNamespace(agent_turn_pending=lambda: pending["wake"])
    slot = _make_slot("member-alice", trust=True)
    slot._turn_admission_reserved = True  # a typed turn runs
    state = SimpleNamespace(
        _slots={"member-alice": slot},
        sessions=SimpleNamespace(get_provider=lambda _key: provider),
        is_yolo_active=lambda: True,
        yolo_reaches=lambda s: dashboard_services.yolo_reaches(SimpleNamespace(), s),
    )
    assert browser_card_ask.trusts_all_tools(state, _THREAD, "js") is True
    # A job's wake waits on the session for this turn to read it: nothing marks the
    # turn yet, and its Trust and YOLO cover the call as they will in the wake.
    pending["wake"] = True
    assert browser_card_ask.trusts_all_tools(state, _THREAD, "js") is True
    assert browser_card_ask.asks_nobody(state, _THREAD) is True
    # And once the wake turn itself runs.
    pending["wake"] = False
    slot._turn_kas_wake_sid = "sid-bot"
    assert browser_card_ask.asks_nobody(state, _THREAD) is True
    for op in ("js", "cdp", "http_get"):
        assert browser_card_ask.trusts_all_tools(state, _THREAD, op) is True
    # A site grant still covers its call: a call that needs no card runs as before.
    from kiro_crew import browser_host_trust
    from kiro_crew.browser_harness import live_hub, op_classes

    monkeypatch.setattr(op_classes, "host_trust_class", lambda _op, _args: op_classes.CLASS_ACT)
    monkeypatch.setattr(browser_host_trust, "site_grant_covers", lambda _key, _slot: True)
    page = SimpleNamespace(url="https://shop.example/cart")
    monkeypatch.setattr(live_hub, "get_live_hub", lambda: SimpleNamespace(get=lambda _k: page))
    # Trust and YOLO already cover the call, so it takes no host to re-check.
    assert browser_card_ask.site_grant_host(state, _THREAD, "js", {"code": "1"}) == ""
    state.is_yolo_active = lambda: False
    slot._trust = False
    host = browser_card_ask.site_grant_host(state, _THREAD, "js", {"code": "1"})
    assert host == browser_host_trust.page_host(page.url) != ""
    state.is_yolo_active = lambda: True
    slot._trust = True
    # A request that arrived from the wake keeps it after a typed turn opens.
    request: dict = {}
    browser_card_ask.note_arrival(state, _THREAD, request)
    slot._turn_kas_wake_sid = ""
    assert browser_card_ask.trusts_all_tools(state, _THREAD, "js", request) is True
    assert browser_card_ask.asks_nobody(state, _THREAD, request) is True
    args = {"kind": "credentials", "reason": "Sign in to the shop."}
    refused = await browser_ask.run_ask(MagicMock(), "k", args, asks_nobody=True)
    assert refused == {"ok": True, "outcome": "refused", "code": "no_asker"}


def test_a_bots_wake_trust_reaches_its_sub_agents():
    from kiro_crew.dashboard.approval_posture import trust_reaches_subagents

    slot = _make_slot("member-alice", trust=True)
    assert trust_reaches_subagents(slot) is True
    slot._turn_kas_wake_sid = "sid-bot"
    slot._turn_admission_reserved = True  # the wake runs
    assert trust_reaches_subagents(slot) is True


@pytest.mark.asyncio
async def test_a_bots_wake_stores_its_trust_for_its_sub_agents(tmp_path, monkeypatch, _jobs_on):
    # The session policy a sub-agent inherits is stored at the turn's admission, so
    # the wake is marked from the turn's open, before that store.
    state, client, slot = _bot_thread(tmp_path, ToolHookResult.allow())
    slot._trust = True
    _kas_jobs_session(monkeypatch)
    client.stream_unsolicited = MagicMock(
        side_effect=lambda *a, **kw: _async_events([_text("Done."), _complete_event()])
    )
    with _patch_stats(), patch("kiro_crew.dashboard.chat_runner.sel"):
        # As the gateway runs it: the turn is the slot's task.
        slot.task = asyncio.ensure_future(_run(state, slot, agent_started=True))
        await asyncio.wait_for(asyncio.shield(slot.task), timeout=60)

    stored = [c.args[1] for c in state.sessions.set_approval_policy.call_args_list]
    assert stored and all(policy == "auto" for policy in stored)


def test_a_bots_thread_lists_its_jobs_once_its_session_started_with_them(monkeypatch):
    # The slot names its Bot, not the conductor agent the session runs: the job list
    # reads the session start's own record.
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key
    from kiro_crew.dashboard.handlers import background_tasks as routes

    slot = _make_slot("member-alice")
    slot.agent = "alice"
    monkeypatch.setattr(bt, "provider_session", lambda _p: ("sid-ui", bt.BACKEND_KAS))
    monkeypatch.setattr(bt, "provider_engine_has_jobs", lambda _p: True)
    monkeypatch.setattr(bt, "provider_jobs_on", lambda _p: True)
    key = effective_session_key(slot)
    bt.record_session_jobs(key, True)
    assert routes._availability(None, slot, object(), False)[0] is True
    # The record is bounded and may be dropped: the live session still decides.
    bt.record_session_jobs(key, False)
    assert routes._availability(None, slot, object(), False)[0] is True
    monkeypatch.setattr(bt, "provider_jobs_on", lambda _p: False)
    assert routes._availability(None, slot, object(), False)[0] is False


def test_approve_for_me_answers_nothing_in_a_bots_job_turn(monkeypatch):
    from kiro_crew.dashboard import approve_for_me

    slot = _make_slot("member-alice")
    monkeypatch.setattr(approve_for_me, "approve_for_me_permitted", lambda: True)
    monkeypatch.setattr(
        approve_for_me, "approve_for_me_keys", lambda _s: {"dashboard:member-alice"}
    )
    monkeypatch.setattr(approve_for_me, "profile_binds", lambda *_a: False)
    monkeypatch.setattr(approve_for_me, "offered_on", lambda _slot: True)
    state = SimpleNamespace(
        sessions=None, _slots={"member-alice": slot}, is_yolo_active=lambda: False
    )
    assert approve_for_me.owner_allows(state, "dashboard:member-alice") is True
    slot._turn_kas_wake_sid = "sid-bot"
    slot._turn_admission_reserved = True
    monkeypatch.setattr(approve_for_me, "turn_is_owners", lambda _slot: True)
    assert approve_for_me.owner_allows(state, "dashboard:member-alice") is False
    # The wake ended: the idle picker shows the owner's own choice again.
    slot._turn_admission_reserved = False
    assert approve_for_me.owner_allows(state, "dashboard:member-alice") is True


def test_a_typed_turn_keeps_asking_nobody_when_its_job_record_is_dropped(monkeypatch):
    sid = "sid-evict"
    monkeypatch.setattr(bt, "provider_session", lambda _client: (sid, bt.BACKEND_KAS))
    monkeypatch.setattr(bt, "provider_jobs_on", lambda _client: True)
    try:
        _queue_wake(sid)
        turn = SimpleNamespace(_kas_wake=False, _kas_wake_mark=None)
        dash_bt.note_typed_turn(turn, _bot_slot(), object())
        assert dash_bt.wake_asks_nobody(turn, _bot_slot()) is True
        # Another chat's records push this one out of the bounded store.
        bt.STORE.forget(sid)
        assert dash_bt.wake_asks_nobody(turn, _bot_slot()) is True
    finally:
        bt.STORE.forget(sid)


def test_a_typed_turn_with_no_job_record_yet_asks_as_before(monkeypatch):
    monkeypatch.setattr(bt, "provider_session", lambda _client: ("sid-none", bt.BACKEND_KAS))
    monkeypatch.setattr(bt, "provider_jobs_on", lambda _client: True)
    turn = SimpleNamespace(_kas_wake=False, _kas_wake_mark=None)
    dash_bt.note_typed_turn(turn, _bot_slot(), object())
    assert dash_bt.wake_asks_nobody(turn, _bot_slot()) is False


def test_a_typed_turn_keeps_asking_nobody_when_its_job_record_is_made_again(monkeypatch):
    sid = "sid-remade"
    monkeypatch.setattr(bt, "provider_session", lambda _client: (sid, bt.BACKEND_KAS))
    monkeypatch.setattr(bt, "provider_jobs_on", lambda _client: True)
    try:
        bt.STORE.upsert(sid, bt.BACKEND_KAS, "job-0", status=bt.STATUS_RUNNING)
        _queue_wake(sid)
        bt.STORE.take_wake(sid)  # an earlier wake turn read it: the mark counts 1
        turn = SimpleNamespace(_kas_wake=False, _kas_wake_mark=None)
        dash_bt.note_typed_turn(turn, _bot_slot(), object())
        _queue_wake(sid)  # this turn's stream reads it
        assert dash_bt.wake_asks_nobody(turn, _bot_slot()) is True
        # The store drops the record, and a job-list read makes it again from 0.
        bt.STORE.forget(sid)
        bt.STORE.upsert(sid, bt.BACKEND_KAS, "job-2", status=bt.STATUS_RUNNING)
        assert dash_bt.wake_asks_nobody(turn, _bot_slot()) is True
    finally:
        bt.STORE.forget(sid)


def test_a_typed_turns_wake_mark_lives_on_its_slot(monkeypatch):
    sid = "sid-slot-mark"
    monkeypatch.setattr(bt, "provider_session", lambda _client: (sid, bt.BACKEND_KAS))
    monkeypatch.setattr(bt, "provider_jobs_on", lambda _client: True)
    try:
        slot = _bot_slot()
        dash_bt.note_typed_turn(
            SimpleNamespace(_kas_wake=False, _kas_wake_mark=None), slot, object()
        )
        _queue_wake(sid)
        assert dash_bt.slot_asks_nobody(slot) is True
        # Nothing is kept by key: a new slot under the same key starts clean, and
        # the mark goes when its slot does.
        assert dash_bt.slot_asks_nobody(_bot_slot()) is False
        assert not hasattr(dash_bt, "_TYPED_MARKS")
    finally:
        bt.STORE.forget(sid)


def test_an_override_eligible_refusal_in_a_bots_wake_keeps_its_declined_card(monkeypatch):
    from kiro_crew.dashboard import deny_override

    monkeypatch.setattr(deny_override, "deny_override_enabled", lambda: True)
    monkeypatch.setattr(deny_override, "unlocked_deny_key", lambda *_a: "rule-r1")
    event = SimpleNamespace(is_shell=True, tool_input=json.dumps({"command": "rm -rf /opt/build"}))
    verdict = SimpleNamespace(tier="deny-rules", reason="blocked by rule R1")
    turn = SimpleNamespace(_kas_wake=False, _kas_wake_mark=None)
    wake = _bot_slot(_turn_kas_wake_sid="sid-bot", _turn_mode_opener=True)
    # Its card is offered so it is born declined with the no-asker notice ...
    assert deny_override.override_offer_key(verdict, wake, event) == "rule-r1"
    assert dash_bt.wake_asks_nobody(turn, wake) is True
    # ... a Bot's typed turn gets the same card, which its person may answer ...
    typed = _bot_slot(_turn_mode_opener=True)
    assert deny_override.override_offer_key(verdict, typed, event) == "rule-r1"
    assert dash_bt.wake_asks_nobody(turn, typed) is False
    # ... and a turn that follows no chat mode (a card's, an app's) is refused with none.
    outside = _bot_slot(_turn_kas_wake_sid="sid-bot", _turn_mode_opener=False)
    assert deny_override.override_offer_key(verdict, outside, event) is None


def test_a_typed_turn_with_no_wake_still_asks_when_its_job_record_is_dropped(monkeypatch):
    sid = "sid-evict-quiet"
    monkeypatch.setattr(bt, "provider_session", lambda _client: (sid, bt.BACKEND_KAS))
    monkeypatch.setattr(bt, "provider_jobs_on", lambda _client: True)
    try:
        _queue_wake(sid)
        bt.STORE.take_wake(sid)  # an earlier wake turn read it
        turn = SimpleNamespace(_kas_wake=False, _kas_wake_mark=None)
        dash_bt.note_typed_turn(turn, _bot_slot(), object())
        # Another chat's records push this one out: no wake started, so it asks.
        bt.STORE.forget(sid)
        assert dash_bt.wake_asks_nobody(turn, _bot_slot()) is False
        bt.STORE.upsert(sid, bt.BACKEND_KAS, "job-2", status=bt.STATUS_RUNNING)
        assert dash_bt.wake_asks_nobody(turn, _bot_slot()) is False
    finally:
        bt.STORE.forget(sid)


@pytest.mark.asyncio
async def test_two_override_cards_in_a_bots_wake_are_each_declined(tmp_path, monkeypatch, _jobs_on):
    # A declined override card starts no batch cascade: the second card of the batch
    # gets its own wake decline and notice, not a bare policy refusal.
    state, client, slot = _bot_thread(tmp_path, ToolHookResult.deny("blocked by rule R1"))
    _kas_jobs_session(monkeypatch)
    from kiro_crew.dashboard import deny_override

    monkeypatch.setattr(deny_override, "slot_may_override", lambda *_a: True)
    monkeypatch.setattr(deny_override, "unlocked_deny_key", lambda *_a: "rule-r1")
    first, second = _permission_event(title="rm -rf a"), _permission_event(title="rm -rf b")
    second.request_id = "req-2"
    client.stream_unsolicited = MagicMock(
        side_effect=lambda *a, **kw: _async_events(
            [first, second, _text("Stopped."), _complete_event()]
        )
    )
    with _patch_stats(), patch("kiro_crew.dashboard.chat_runner.sel") as mock_sel:
        await asyncio.wait_for(_run(state, slot, agent_started=True), timeout=60)

    client.approve_tool.assert_not_called()
    causes = {
        c.kwargs.get("request_id")
        for c in mock_sel.return_value.log_tool_invocation.call_args_list
        if (c.kwargs.get("metadata") or {}).get("reason") == _CAUSE
    }
    assert causes == {"req-1", "req-2"}
    notices = [m for m in slot.messages if m.get("content") == dash_bt.WAKE_DECLINE_NOTICE]
    assert len(notices) == 2


@pytest.mark.asyncio
async def test_a_plain_card_then_an_override_card_in_a_bots_wake_are_each_declined(
    tmp_path, monkeypatch, _jobs_on
):
    # The first, ordinary card starts no batch cascade either: the override card after
    # it gets its own wake decline and notice, not only the rule's refusal.
    state, client, slot = _bot_thread(tmp_path, ToolHookResult.allow())
    state.context_builder.hooks.on_tool_call.side_effect = [
        ToolHookResult.allow(),
        ToolHookResult.deny("blocked by rule R1"),
    ]
    _kas_jobs_session(monkeypatch)
    from kiro_crew.dashboard import deny_override

    monkeypatch.setattr(deny_override, "slot_may_override", lambda *_a: True)
    monkeypatch.setattr(deny_override, "unlocked_deny_key", lambda *_a: "rule-r1")
    first, second = _permission_event(title="fs_write"), _permission_event(title="rm -rf b")
    second.request_id = "req-2"
    client.stream_unsolicited = MagicMock(
        side_effect=lambda *a, **kw: _async_events(
            [first, second, _text("Stopped."), _complete_event()]
        )
    )
    with _patch_stats(), patch("kiro_crew.dashboard.chat_runner.sel") as mock_sel:
        await asyncio.wait_for(_run(state, slot, agent_started=True), timeout=60)

    client.approve_tool.assert_not_called()
    causes = {
        c.kwargs.get("request_id")
        for c in mock_sel.return_value.log_tool_invocation.call_args_list
        if (c.kwargs.get("metadata") or {}).get("reason") == _CAUSE
    }
    assert causes == {"req-1", "req-2"}


def test_a_wake_queued_on_the_session_holds_when_its_job_record_was_remade(monkeypatch):
    sid = "sid-remade-first"
    monkeypatch.setattr(bt, "provider_session", lambda _client: (sid, bt.BACKEND_KAS))
    monkeypatch.setattr(bt, "provider_jobs_on", lambda _client: True)
    try:
        _queue_wake(sid)
        # The store drops the record while the wake waits, and a job-list read makes it
        # again from 0 before the typed turn takes its mark.
        bt.STORE.forget(sid)
        bt.STORE.upsert(sid, bt.BACKEND_KAS, "job-2", status=bt.STATUS_RUNNING)
        client = SimpleNamespace(agent_turn_pending=lambda: True)
        turn = SimpleNamespace(_kas_wake=False, _kas_wake_mark=None)
        slot = _bot_slot()
        dash_bt.note_typed_turn(turn, slot, client)
        # The session still holds the wake for this turn's drain: it asks nobody.
        assert dash_bt.wake_asks_nobody(turn, slot) is True
        assert dash_bt.slot_asks_nobody(slot) is True
        # With nothing waiting on the session, the same typed turn asks as before.
        idle = SimpleNamespace(agent_turn_pending=lambda: False)
        typed = SimpleNamespace(_kas_wake=False, _kas_wake_mark=None)
        dash_bt.note_typed_turn(typed, _bot_slot(), idle)
        assert dash_bt.wake_asks_nobody(typed, _bot_slot()) is False
    finally:
        bt.STORE.forget(sid)


def test_a_wake_may_follow_a_job_end_until_it_starts():
    sid = "sid-follow"
    try:
        bt.STORE.upsert(sid, bt.BACKEND_KAS, "job-1", status=bt.STATUS_RUNNING)
        assert bt.STORE.wake_may_follow(sid) is False
        bt.STORE.upsert(sid, bt.BACKEND_KAS, "job-1", status=bt.STATUS_COMPLETED)
        assert bt.STORE.wake_may_follow(sid) is True
        bt.STORE.note_wake_notification(sid, "job-1")
        assert bt.STORE.note_wake_start(sid) is True
        assert bt.STORE.wake_may_follow(sid) is False
    finally:
        bt.STORE.forget(sid)


def test_a_wake_on_a_record_made_and_dropped_after_the_mark_still_counts(monkeypatch):
    sid = "sid-after-mark"
    monkeypatch.setattr(bt, "provider_session", lambda _client: (sid, bt.BACKEND_KAS))
    monkeypatch.setattr(bt, "provider_jobs_on", lambda _client: True)
    try:
        # An older record of the session, with wakes, was dropped before the mark.
        _queue_wake(sid)
        bt.STORE.take_wake(sid)
        bt.STORE.forget(sid)
        turn = SimpleNamespace(_kas_wake=False, _kas_wake_mark=None)
        dash_bt.note_typed_turn(turn, _bot_slot(), object())
        assert dash_bt.wake_asks_nobody(turn, _bot_slot()) is False
        # A job's wake makes the record again and this turn reads it; the store then
        # drops the record before any card is judged.
        _queue_wake(sid)
        bt.STORE.forget(sid)
        assert dash_bt.wake_asks_nobody(turn, _bot_slot()) is True
    finally:
        bt.STORE.forget(sid)


def test_a_typed_turn_that_read_a_wake_keeps_asking_nobody(monkeypatch):
    sid = "sid-latch"
    monkeypatch.setattr(bt, "provider_session", lambda _client: (sid, bt.BACKEND_KAS))
    monkeypatch.setattr(bt, "provider_jobs_on", lambda _client: True)
    try:
        turn = SimpleNamespace(_kas_wake=False, _kas_wake_mark=None)
        dash_bt.note_typed_turn(turn, _bot_slot(), object())
        _queue_wake(sid)
        assert dash_bt.wake_asks_nobody(turn, _bot_slot()) is True
        # Whatever happens to the job record after, the turn stays a wake's.
        bt.STORE._dropped_wakes.clear()
        bt.STORE.forget(sid)
        bt.STORE._dropped_wakes.clear()
        assert dash_bt.wake_asks_nobody(turn, _bot_slot()) is True
    finally:
        bt.STORE.forget(sid)


def test_a_channel_message_is_held_by_the_owners_trust_in_a_bots_job_turn():
    from kiro_crew.channel_host import deliver

    wake = _bot_slot(_turn_kas_wake_sid="sid-bot", _trust=True, _trust_scope=None)
    assert chat_runner._slot_is_trusted(wake) is True
    assert deliver._slot_trusted(wake) is True
    plain = _bot_slot(_turn_kas_wake_sid="sid-bot", _trust=False, _trust_scope=None)
    assert deliver._slot_trusted(plain) is False


@pytest.mark.asyncio
async def test_a_typed_turn_opens_with_the_last_turns_wake_mark_cleared(
    tmp_path, monkeypatch, _jobs_on
):
    # The checks a turn's start runs before its own mark (Approve for me while the
    # session is allocated) never read the last typed turn's.
    state, client, slot = _bot_thread(tmp_path, ToolHookResult.allow(), agent_turn=False)
    _kas_jobs_session(monkeypatch)
    client.stream = MagicMock(
        side_effect=lambda *a, **kw: _async_events([_text("ok"), _complete_event()])
    )
    slot._kas_typed_mark = ("sid-old", (-1, 0))
    seen: list[object] = []
    real = dash_bt.note_typed_turn

    def _spy(turn, slot_, client_):
        seen.append(slot_._kas_typed_mark)
        real(turn, slot_, client_)

    monkeypatch.setattr(dash_bt, "note_typed_turn", _spy)
    with _patch_stats(), patch("kiro_crew.dashboard.chat_runner.sel"):
        await asyncio.wait_for(_run(state, slot, agent_started=False), timeout=60)

    assert seen == [None]


@pytest.mark.parametrize("reason_first", [True, False])
def test_a_check_in_read_by_its_own_turn_leaves_the_next_typed_turn_asking(
    monkeypatch, reason_first
):
    sid = "sid-check-in"
    monkeypatch.setattr(bt, "provider_session", lambda _client: (sid, bt.BACKEND_KAS))
    monkeypatch.setattr(bt, "provider_jobs_on", lambda _client: True)
    try:
        bt.STORE.upsert(sid, bt.BACKEND_KAS, "job-1", status=bt.STATUS_RUNNING)
        bt.STORE.note_prompt_start(sid)
        # KAS starts a check-in on the running job: no end notification comes first,
        # and the chat's turn for it takes it before or after its first chunk.
        if reason_first:
            bt.STORE.note_wake_reason(sid, "check_in")
            bt.STORE.take_wake(sid)
        else:
            bt.STORE.take_wake(sid)
            bt.STORE.note_wake_reason(sid, "check_in")
        turn = SimpleNamespace(_kas_wake=False, _kas_wake_mark=None)
        dash_bt.note_typed_turn(turn, _bot_slot(), object())
        assert dash_bt.wake_asks_nobody(turn, _bot_slot()) is False
        # A check-in this typed turn reads itself is a wake of its own.
        bt.STORE.note_prompt_start(sid)
        bt.STORE.note_wake_reason(sid, "check_in")
        assert dash_bt.wake_asks_nobody(turn, _bot_slot()) is True
    finally:
        bt.STORE.forget(sid)


def test_the_promise_only_downgrade_reads_the_trust_a_bots_job_turn_takes():
    from kiro_crew.dashboard.chat_turn.tool_approval import _slot_is_trusted

    wake = _bot_slot(_turn_kas_wake_sid="sid-bot", _trust=True, _trust_scope=None)
    assert _slot_is_trusted(wake) is True


def test_a_job_end_notification_waits_for_its_wake_no_longer_than_the_grace():
    sid = "sid-grace"
    try:
        bt.STORE.upsert(sid, bt.BACKEND_KAS, "job-1", status=bt.STATUS_RUNNING)
        bt.STORE.upsert(sid, bt.BACKEND_KAS, "job-1", status=bt.STATUS_COMPLETED)
        bt.STORE.note_wake_notification(sid, "job-1")
        assert bt.STORE.wake_may_follow(sid) is True
        bt.STORE._records[sid].ended_awaiting_wake -= bt.WAKE_GRACE_SECS + 1
        assert bt.STORE.wake_may_follow(sid) is False
    finally:
        bt.STORE.forget(sid)


@pytest.mark.parametrize("held", ["paused", "resume_in_flight"])
@pytest.mark.asyncio
async def test_a_wake_while_the_bot_is_paused_is_cancelled_and_not_continued(
    tmp_path, monkeypatch, _floor_monkeypatch, _jobs_on, held
):
    from crew_pause_store import isolate_pause_store

    from kiro_crew import crew_pause

    isolate_pause_store(_floor_monkeypatch, tmp_path / "crew-pause.json")
    state, client, slot = _bot_thread(tmp_path, ToolHookResult.allow())
    _kas_jobs_session(monkeypatch)
    monkeypatch.setattr(crew_pause, "slot_is_pause_root", lambda _slot: True)
    crew_pause.pause(slot.key, [], [slot.key] if held == "resume_in_flight" else [])
    if held == "resume_in_flight":
        crew_pause.resume(slot.key)  # its hand-back has not run yet
    bt.STORE.upsert("sid-bot", bt.BACKEND_KAS, "job-1", status=bt.STATUS_COMPLETED)
    client.cancel = AsyncMock()
    client.stream_unsolicited = MagicMock(
        side_effect=lambda *a, **kw: _async_events(
            [_text("The build finished."), _permission_event(title="git push"), _complete_event()]
        )
    )
    with _patch_stats(), patch("kiro_crew.dashboard.chat_runner.sel"):
        await asyncio.wait_for(_run(state, slot, agent_started=True), timeout=60)

    # Nothing starts while the Bot is paused: the engine's own wake turn is cancelled.
    client.cancel.assert_awaited()
    client.approve_tool.assert_not_called()
    # The job's record stays, and nothing is owed: Resume does not continue the wake.
    assert [t.id for t in bt.STORE.tasks("sid-bot")] == ["job-1"]
    assert slot.key not in ((crew_pause.record(slot.key) or {}).get("owed") or [])


@pytest.mark.parametrize("kind", ["resource_wake", "heartbeat", "app_message"])
@pytest.mark.asyncio
async def test_a_later_synthetic_turn_after_a_wake_asks_as_usual(
    tmp_path, monkeypatch, _jobs_on, kind
):
    state, client, slot = _bot_thread(tmp_path, ToolHookResult.allow())
    _kas_jobs_session(monkeypatch)
    client.stream_unsolicited = MagicMock(
        side_effect=lambda *a, **kw: _async_events([_text("done"), _complete_event()])
    )
    with _patch_stats(), patch("kiro_crew.dashboard.chat_runner.sel"):
        await asyncio.wait_for(_run(state, slot, agent_started=True), timeout=60)
    # A later synthetic turn in the same thread, unrelated to the job.
    client.agent_turn_pending = MagicMock(return_value=False)
    client.stream = MagicMock(
        side_effect=lambda *a, **kw: _async_events(
            [_permission_event(title="make build"), _text("Not run."), _complete_event()]
        )
    )

    async def _member_refuses(*_args, future, **_kwargs):
        future.set_result("rejected")
        return "999.000"

    linked_card = AsyncMock(side_effect=_member_refuses)
    monkeypatch.setattr(chat_runner, "post_linked_approval", linked_card)
    with _patch_stats(), patch("kiro_crew.dashboard.chat_runner.sel"):
        await asyncio.wait_for(
            _run_chat(state, slot, f"[{kind}]", _synthetic_payload=True), timeout=60
        )
        if slot.task:
            await slot.task
    # Its card goes to the thread and waits, as on any turn that is no job's wake.
    linked_card.assert_awaited_once()
    assert not any(m.get("content") == dash_bt.WAKE_DECLINE_NOTICE for m in slot.messages[-6:])


def test_a_second_check_in_since_the_last_prompt_counts_too(monkeypatch):
    sid = "sid-second-check-in"
    monkeypatch.setattr(bt, "provider_session", lambda _client: (sid, bt.BACKEND_KAS))
    monkeypatch.setattr(bt, "provider_jobs_on", lambda _client: True)
    try:
        bt.STORE.upsert(sid, bt.BACKEND_KAS, "job-1", status=bt.STATUS_RUNNING)
        bt.STORE.note_prompt_start(sid)
        bt.STORE.note_wake_reason(sid, "check_in")
        bt.STORE.take_wake(sid)  # its own agent-started turn read the first one
        turn = SimpleNamespace(_kas_wake=False, _kas_wake_mark=None)
        dash_bt.note_typed_turn(turn, _bot_slot(), object())
        assert dash_bt.wake_asks_nobody(turn, _bot_slot()) is False
        # A second check-in's chunk this typed turn reads: it asks nobody.
        bt.STORE.note_wake_reason(sid, "check_in")
        assert dash_bt.wake_asks_nobody(turn, _bot_slot()) is True
    finally:
        bt.STORE.forget(sid)


def test_a_wake_whose_start_the_drain_threw_away_still_counts(monkeypatch):
    sid = "sid-drained-start"
    monkeypatch.setattr(bt, "provider_session", lambda _client: (sid, bt.BACKEND_KAS))
    monkeypatch.setattr(bt, "provider_jobs_on", lambda _client: True)
    try:
        bt.STORE.upsert(sid, bt.BACKEND_KAS, "job-1", status=bt.STATUS_COMPLETED)
        bt.STORE.note_wake_notification(sid, "job-1")
        turn = SimpleNamespace(_kas_wake=False, _kas_wake_mark=None)
        dash_bt.note_typed_turn(turn, _bot_slot(), object())
        # The wake's start frame reaches the drain and is thrown away; its chunks and
        # requests may still reach this turn's stream, so it keeps asking nobody.
        assert bt.STORE.note_wake_start(sid, object()) is True
        bt.STORE.note_wake_reason(sid, "job_end")
        assert dash_bt.wake_asks_nobody(turn, _bot_slot()) is True
    finally:
        bt.STORE.forget(sid)
