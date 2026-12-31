"""What a native Slack thread's job-end turn takes: the thread's Trust, YOLO and hook verdicts.

The native Slack rows of the Trust and YOLO table (``test_trust_yolo_rule_table.py``):
the turn Kiro Agent starts when a background job ends runs its tools as the owner's own
message in the thread does and shows no card, while a job left from a turn someone else
opened keeps its refusals (``slack.wake_turns.follows_thread_settings``).
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import test_kas_job_wake_takes_chat_mode as tab_turn
import test_slack_midturn_steer as steer
import test_slack_shared_turn_owner_data as linked
from slack_events_coverage_helpers import _isolated_home_fixture  # noqa: F401
from slack_events_coverage_helpers import _mock_sel_fixture  # noqa: F401
from slack_handler_helpers import _clean_approval_state  # noqa: F401
from test_slack_kas_wake_turns import (  # noqa: F401 - fixtures
    _KEY,
    _SID,
    _Provider,
    _thread_text,
    _typed_turn_ran_it_unbound,
    wake,
)

from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.dashboard import background_tasks as dash_bt
from kiro_crew.dashboard.chat_delivery import COMMANDS_OFF_META_KEY, EXPANSIONS_OFF_META_KEY
from kiro_crew.dashboard.state_parts.chat_slot import _ChatSlot
from kiro_crew.messaging import person_holds
from kiro_crew.messaging.driver import APPROVAL_AUTO, APPROVAL_INTERACTIVE, TurnDriver
from kiro_crew.providers.base import LLMEvent
from kiro_crew.slack import channel_yolo, handler, turn_requester, wake_turns
from kiro_crew.slack.handler_runtime import permission_ladder
from kiro_crew.slack.sender_label import SENDER_META_KEY, sender_label

_OWNER, _SHARED, _BOT = "UOWNER", "USHARED", "UBOTFRIEND"


@pytest.fixture
def thread(wake, monkeypatch):  # noqa: F811 - the fixture
    """A thread whose KAS session is bound, with a shared user and a mode to set."""
    monkeypatch.setattr(bt, "STORE", bt.BackgroundTaskStore())
    monkeypatch.setattr(handler, "is_shared_listed", lambda user: user == _SHARED)
    monkeypatch.setattr(turn_requester, "_shared_sessions", set())
    monkeypatch.setattr(turn_requester, "_write_if_due", lambda: None)
    modes = {"trust": False, "yolo": False}
    monkeypatch.setattr(handler, "is_session_trusted", lambda key: modes["trust"])
    monkeypatch.setattr(handler, "is_yolo_mode", lambda: modes["yolo"])
    monkeypatch.setattr(channel_yolo, "live", lambda channel: False)
    wake.modes = modes
    return wake


def _ask(title: str = "rm -rf build", request_id: str = "req-1") -> LLMEvent:
    return LLMEvent(kind="permission_request", title=title, request_id=request_id)


def _start(thread: Any, *asks: LLMEvent, **over: Any) -> _Provider:
    provider = _Provider([*asks, LLMEvent(kind="text_chunk", text="Next step.")])
    thread.start(provider, **over)
    return provider


def _job(status: str, job: str = "job-1") -> None:
    bt.STORE.upsert(_SID, bt.BACKEND_KAS, job, status=status)


def _cards(slack: Any) -> list[Any]:
    return [a for a in slack.actions if a[0] == "blocks" and "Approve" in str(a[1])]


@pytest.mark.parametrize("mode", ["trust", "yolo"])
@pytest.mark.asyncio
async def test_an_owners_job_end_takes_the_threads_trust_and_yolo(thread, mode):
    provider = _start(thread, _ask())
    turn_requester.note_slack_turn(_KEY, _OWNER)
    thread.modes[mode] = True
    await thread.fire()
    assert provider.approved == ["req-1"] and provider.rejected == []
    assert _cards(thread.slack) == []
    assert "Kiro Crew denied" not in _thread_text(thread.slack)


@pytest.mark.asyncio
async def test_on_normal_a_call_that_needs_a_card_is_declined_with_no_card_and_said(thread):
    text = LLMEvent(kind="text_chunk", text="The job ended. ")
    provider = _start(thread, text, _ask())
    turn_requester.note_slack_turn(_KEY, _OWNER)
    await thread.fire()
    assert provider.rejected == ["req-1"] and provider.approved == []
    assert _cards(thread.slack) == [] and not handler._pending_approvals
    # The line reaches the thread also when the answer was streamed before it.
    assert "no message in this thread started this turn" in _thread_text(thread.slack)


@pytest.mark.parametrize(
    ("verdict", "approved"), [(handler.TOOL_AUTO_APPROVE, True), (handler.TOOL_DENY, False)]
)
@pytest.mark.asyncio
async def test_the_hook_verdict_answers_as_on_a_typed_turn(thread, monkeypatch, verdict, approved):
    from kiro_crew.hooks import ToolHookResult

    async def _clean(event):
        return None

    monkeypatch.setattr(handler.name_grant, "refusal_for_event", _clean)
    hooks = MagicMock()
    hooks.on_tool_call.return_value = ToolHookResult(action=verdict, reason="a rule")
    builder = SimpleNamespace(hooks=hooks)
    provider = _start(thread, _ask("Read file"), context_builder=builder)
    turn_requester.note_slack_turn(_KEY, _OWNER)
    thread.modes["trust"] = not approved  # a denied call is refused under Trust too
    await thread.fire()
    assert bool(provider.approved) is approved and bool(provider.rejected) is not approved


@pytest.mark.parametrize("sender", [_SHARED, _BOT, ""])
@pytest.mark.asyncio
async def test_a_job_someone_else_started_takes_neither_mode(thread, sender):
    provider = _start(thread, _ask())
    turn_requester.note_slack_turn(_KEY, _OWNER)
    turn_requester.note_slack_turn(_KEY, sender)
    thread.modes.update(trust=True, yolo=True)
    await thread.fire()
    assert provider.rejected == ["req-1"] and provider.approved == []


@pytest.mark.asyncio
async def test_the_owners_message_ends_it_only_once_no_job_is_left(thread, monkeypatch):
    provider = _start(thread)
    turn_requester.note_slack_turn(_KEY, _BOT)
    _job("running")
    turn_requester.note_slack_turn(_KEY, _OWNER)  # the other person's job still runs
    assert not wake_turns.follows_thread_settings(provider, _KEY)
    _job("completed")
    turn_requester.note_slack_turn(_KEY, _OWNER)  # and now its end's turn may still come
    assert not wake_turns.follows_thread_settings(provider, _KEY)
    monkeypatch.setattr(bt, "WAKE_GRACE_SECS", 0.0)
    turn_requester.note_slack_turn(_KEY, _OWNER)
    assert wake_turns.follows_thread_settings(provider, _KEY)
    _job("running", "job-2")  # the owner's own
    turn_requester.note_slack_turn(_KEY, _OWNER)
    assert wake_turns.follows_thread_settings(provider, _KEY)


@pytest.mark.asyncio
async def test_a_tab_or_a_mark_that_withholds_the_owners_grants_refuses(thread, monkeypatch):
    provider = _start(thread)
    turn_requester.note_slack_turn(_KEY, _OWNER)
    tab = SimpleNamespace(key="chat-1", linked_session_key=_KEY, _wake_card_wrote=False)
    monkeypatch.setattr(
        handler, "get_dashboard_state", lambda: SimpleNamespace(_slots={"chat-1": tab})
    )
    monkeypatch.setattr(dash_bt, "wake_withholds_grants", lambda slot: slot._wake_card_wrote)
    assert wake_turns.follows_thread_settings(provider, _KEY)
    tab._wake_card_wrote = True  # a Dashboard card's reply ran there
    assert not wake_turns.follows_thread_settings(provider, _KEY)
    tab._wake_card_wrote = False
    turn_requester._shared_sessions.add(turn_requester.session_mark_key(_KEY))
    assert not wake_turns.follows_thread_settings(provider, _KEY)


@pytest.mark.asyncio
async def test_a_session_that_cannot_be_read_takes_neither_mode(thread, monkeypatch):
    provider = _start(thread)
    turn_requester.note_slack_turn(_KEY, _OWNER)

    def _broken(_provider):
        raise RuntimeError("made up")

    monkeypatch.setattr(bt, "provider_session", _broken)
    assert not wake_turns.follows_thread_settings(provider, _KEY)


@pytest.mark.parametrize("owner", [True, False])
@pytest.mark.asyncio
async def test_a_message_someone_else_steers_in_leaves_the_turns_jobs_nobodys(monkeypatch, owner):
    """The router names the thread by its bare ts; the job's record has the canonical key."""
    store = bt.BackgroundTaskStore()
    monkeypatch.setattr(bt, "STORE", store)
    store.bind(_SID, "slack:100.0", lambda *_a: None)
    store.note_opener("slack:100.0", owner=True)
    monkeypatch.setattr(handler, "is_owner", lambda user: owner)
    provider = steer._provider()
    await steer._route(steer._busy_orch(provider), "also check the tests")
    provider.steer.assert_awaited_once()
    assert store.owner_opened(_SID) is owner


#: Ids of the length Slack gives out: a sender is read back from a stored line.
_TAB_OWNER, _TAB_SHARED, _TAB_BOT = "UOWNER0001", "UFRIEND001", "UBOT000001"


@pytest.fixture
def tab(thread, monkeypatch) -> _ChatSlot:
    """A tab made from this thread, connected to another thread since."""
    slot = _ChatSlot("chat-1")
    slot.linked_session_key = _KEY
    slot._slack_thread_ts = "1700000000.000200"
    monkeypatch.setattr(handler, "is_owner", lambda user: user == _TAB_OWNER)
    monkeypatch.setattr(handler, "is_shared_listed", lambda user: user == _TAB_SHARED)
    monkeypatch.setattr(bt, "WAKE_GRACE_SECS", 0.0)
    return slot


def _slack_text(sender: str) -> dict[str, Any]:
    """A linked tab's queue entry for *sender*'s Slack text, as the linked route stamps it."""
    label = sender_label(sender, "", owner=sender == _TAB_OWNER)
    return {
        "content": "go on",
        "meta": {SENDER_META_KEY: label},
        "_directive_user_origin": True,
        "_directive_channel_origin": True,
    }


#: The same for a message the owner typed in the dashboard.
_TYPED = {
    "content": "go on",
    "_directive_user_origin": True,
    "_directive_owner_origin": True,
}


#: Every mark of a turn whose text no person typed.
_NOT_TYPED = (
    "_text_injected",
    "_synthetic_payload",
    "_synthetic_recovery_turn",
    "_agent_started",
    "_kas_observe",
    "_router_marker",
    "_job_wake",
    "_directive_self_wake",
    "_expansions_off",
)


def _tab_turn(tab: _ChatSlot, *texts: dict[str, Any], queued: bool = False, **over: Any) -> None:
    """The tab's turn that runs *texts* sends its prompt."""
    row = texts[0] if len(texts) == 1 and not queued else {}
    marks = {
        mark: row.get(mark, False)
        for mark in (
            "_directive_user_origin",
            "_directive_channel_origin",
            "_directive_owner_origin",
        )
    }
    flags = {
        "_message_is_typed": True,
        "_card_origin": False,
        "_commands_off": False,
        "_turn_provenance_restored": False,
        **dict.fromkeys(_NOT_TYPED, False),
    }
    tab._turn_row = {k: v for k, v in row.items() if k in ("content", "meta")} or None
    turn = SimpleNamespace(
        _queued_entries=() if row else texts, _kas_wake=False, **{**flags, **marks, **over}
    )
    dash_bt.note_typed_turn(turn, tab, SimpleNamespace(agent_turn_pending=lambda: False))


@pytest.mark.parametrize("queued", [True, False])
@pytest.mark.parametrize("sender", [_TAB_SHARED, _TAB_BOT])
@pytest.mark.asyncio
async def test_a_moved_tabs_turn_notes_who_wrote_its_text(thread, tab, sender, queued):
    provider = _start(thread)
    turn_requester.note_slack_turn(_KEY, _TAB_OWNER)
    _tab_turn(tab, _slack_text(sender), queued=queued)
    _job("running")
    turn_requester.note_slack_turn(_KEY, _TAB_OWNER)  # the other person's job still runs
    assert not wake_turns.follows_thread_settings(provider, _KEY)
    _job("completed")
    # No job is left: the owner's message through the tab makes the next ones the owner's.
    _tab_turn(tab, _slack_text(_TAB_OWNER), queued=queued)
    assert wake_turns.follows_thread_settings(provider, _KEY)


@pytest.mark.asyncio
async def test_queued_text_is_noted_when_its_turn_runs_not_when_it_arrives(thread, tab):
    """The real linked route queues the text; its entry names the sender to the drain."""
    _start(thread)
    turn_requester.note_slack_turn(_KEY, _TAB_OWNER)
    _job("running")  # the owner's own
    busy = linked._slot(running=True)
    busy.linked_session_key = _KEY
    await linked._route(busy, _TAB_SHARED)
    assert bt.STORE.owner_opened(_SID)  # the text has reached no turn yet
    _job("completed")
    turn_requester.note_slack_turn(_KEY, _TAB_OWNER)  # the owner's message runs before it
    queued = busy.queue_append.call_args.kwargs
    entry = {
        "meta": queued["meta"],
        "_directive_user_origin": queued["directive_user_origin"],
        "_directive_channel_origin": queued["directive_channel_origin"],
    }
    _tab_turn(tab, entry, queued=True)
    assert not bt.STORE.owner_opened(_SID)


@pytest.mark.parametrize(
    ("texts", "over", "owner"),
    [
        ([_slack_text(_TAB_OWNER), _slack_text(_TAB_OWNER)], {}, True),
        ([_slack_text(_TAB_OWNER), _TYPED], {}, True),
        ([_TYPED, _slack_text(_TAB_BOT)], {}, False),
        ([{**_slack_text(_TAB_OWNER), "meta": {}}], {}, False),  # no sender to read
        ([_slack_text(_TAB_OWNER)], {"_turn_provenance_restored": True}, False),
    ],
)
@pytest.mark.parametrize("before", [True, False])
@pytest.mark.asyncio
async def test_a_batch_is_the_owners_only_when_all_of_it_is(
    thread, tab, texts, over, owner, before
):
    _start(thread)
    bt.STORE.note_opener(_KEY, owner=before)
    _tab_turn(tab, *texts, queued=True, **over)
    assert bt.STORE.owner_opened(_SID) is owner


#: Channel text with no sender line: a continuation the runner wrote in a Slack turn's place.
_NO_SENDER = {**_slack_text(_TAB_OWNER), "meta": {}}


@pytest.mark.parametrize("queued", [True, False])
@pytest.mark.parametrize("text", [_NO_SENDER, _TYPED, _slack_text(_TAB_OWNER)])
@pytest.mark.parametrize("mark", _NOT_TYPED)
@pytest.mark.parametrize("before", [True, False])
@pytest.mark.asyncio
async def test_a_turn_no_person_typed_leaves_the_note(thread, tab, text, mark, before, queued):
    _start(thread)
    bt.STORE.note_opener(_KEY, owner=before)
    _tab_turn(tab, text, queued=queued, **{mark: True})
    assert bt.STORE.owner_opened(_SID) is before


@pytest.mark.parametrize(
    ("text", "over"),
    [
        ({"content": "wake"}, {}),  # a loop's or a cron's turn names no person
        ({**_TYPED, "_directive_owner_origin": False}, {}),
        (_TYPED, {"_card_origin": True}),
        (_TYPED, {"_message_is_typed": False}),
    ],
)
@pytest.mark.parametrize("before", [True, False])
@pytest.mark.asyncio
async def test_a_turn_that_is_not_the_owners_typed_text_leaves_the_note(
    thread, tab, text, over, before
):
    _start(thread)
    bt.STORE.note_opener(_KEY, owner=before)
    _tab_turn(tab, text, **over)
    assert bt.STORE.owner_opened(_SID) is before


@pytest.mark.parametrize("mark", ["_expansions_off", "_synthetic_recovery_turn"])
@pytest.mark.asyncio
async def test_another_persons_press_or_retried_message_is_noted(thread, tab, mark):
    """As in a native thread, where the press of someone else opens their turn."""
    _start(thread)
    turn_requester.note_slack_turn(_KEY, _TAB_OWNER)
    _tab_turn(tab, _slack_text(_TAB_SHARED), queued=True, **{mark: True})
    assert not bt.STORE.owner_opened(_SID)


@pytest.mark.asyncio
async def test_the_owners_steer_that_became_a_queued_message_counts(
    tmp_path, thread, tab, monkeypatch
):
    """The real hand-off: the turn ended under the steer, so the text runs as its own turn."""
    from kiro_crew.dashboard import chat_runner

    monkeypatch.setattr(handler, "is_owner", lambda user: user in (_TAB_OWNER, "U1"))
    _start(thread)
    ds, busy = steer._linked_real_slot(tmp_path)

    async def _requeued(_text: str) -> bool:
        chat_runner._requeue_unconsumed_steers(ds, busy)
        return True

    busy._acp_client.steer.side_effect = _requeued
    await steer._route_linked_real(ds, steer._slack())
    (entry,) = busy._queue
    # What a button's answer carries too; its second mark tells the two apart.
    assert entry["meta"][COMMANDS_OFF_META_KEY] is True
    off = {
        "_commands_off": True,
        "_expansions_off": entry["meta"].get(EXPANSIONS_OFF_META_KEY) is True,
    }
    _tab_turn(tab, entry, queued=True, **off)
    assert bt.STORE.owner_opened(_SID)


@pytest.mark.asyncio
async def test_a_tab_that_withholds_its_grants_does_not_make_the_jobs_the_owners(thread, tab):
    _start(thread)
    tab._wake_card_wrote = True
    _tab_turn(tab, _TYPED)
    assert not bt.STORE.owner_opened(_SID)
    tab._wake_card_wrote = False
    _tab_turn(tab, _TYPED)
    assert bt.STORE.owner_opened(_SID)


@pytest.mark.parametrize("text", [_TYPED, _slack_text(_TAB_OWNER)], ids=["dashboard", "slack"])
@pytest.mark.parametrize("other_before", [True, False])
@pytest.mark.asyncio
async def test_the_owners_messages_in_both_threads_stay_the_owners(thread, tab, text, other_before):
    provider = _start(thread, _ask())
    turn_requester.note_slack_turn(_KEY, _TAB_OWNER)
    if other_before:
        _tab_turn(tab, _slack_text(_TAB_BOT))
        _job("running")
        _job("completed")
    for job in ("job-2", "job-3"):
        _tab_turn(tab, text)
        _job("running", job)
        turn_requester.note_slack_turn(_KEY, _TAB_OWNER)
        assert wake_turns.follows_thread_settings(provider, _KEY)
    _job("completed", "job-2")
    _job("completed", "job-3")
    thread.modes["trust"] = True
    await thread.fire()  # the tab is closed: the thread reads the jobs' end
    assert provider.approved == ["req-1"] and provider.rejected == []
    assert _cards(thread.slack) == []


async def _real_turn(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch, tab: _ChatSlot, text: dict[str, Any]
) -> list[bool]:
    """Run the tab's real turn; whether the owner is the opener as each prompt goes out."""
    state, client, _slot = tab_turn._setup(
        tmp_path, monkeypatch, lambda _m: tab, yolo=False, trust=False
    )
    client.agent_turn_pending = MagicMock(return_value=False)
    at_prompt: list[bool] = []

    def _prompt(*_a: Any, **_kw: Any) -> Any:
        at_prompt.append(bt.STORE.owner_opened(_SID))
        reply = LLMEvent(kind="text_chunk", text="Started.")
        return tab_turn._gen([reply, tab_turn._complete_event()])

    client.stream = MagicMock(side_effect=_prompt)
    state.sessions.get_provider = MagicMock(return_value=client)
    marks = {k: v for k, v in text.items() if k.startswith("_directive")}
    with tab_turn._patch_stats(), patch("kiro_crew.dashboard.chat_runner.sel"):
        await asyncio.wait_for(
            tab_turn._run_chat(state, tab, text["content"], _current_message=text, **marks),
            timeout=60,
        )
        if tab.task:
            await tab.task
    return at_prompt


@pytest.mark.parametrize("card_before", [True, False])
@pytest.mark.parametrize("text", [_TYPED, _slack_text(_TAB_OWNER)], ids=["dashboard", "slack"])
@pytest.mark.asyncio
async def test_the_first_turn_on_a_new_session_notes_its_opener(
    tmp_path, thread, tab, monkeypatch, text, card_before
):
    """The real turn: its session's record is made, and a card turn's mark ends, as it starts."""
    tab._wake_card_wrote = card_before
    assert not bt.STORE.owner_opened(_SID)
    at_prompt = await _real_turn(tmp_path, monkeypatch, tab, text)
    assert at_prompt[0] is True  # before the first prompt went out


@pytest.mark.asyncio
async def test_a_stop_hooks_continuation_leaves_the_owners_note(tmp_path, thread, tab, monkeypatch):
    """It goes on with the owner's Slack turn as channel text that names no sender."""
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.hooks import HOOK_EVENT_STOP

    asked = [['{"decision": "block", "reason": "run the tests"}']]

    async def _hooks(_turn: Any, event: str, *_a: Any, **_kw: Any) -> list[str]:
        return asked.pop() if event == HOOK_EVENT_STOP and asked else []

    monkeypatch.setattr(chat_runner, "_fire", _hooks)
    at_prompt = await _real_turn(tmp_path, monkeypatch, tab, _slack_text(_TAB_OWNER))
    assert at_prompt == [True, True]
    assert bt.STORE.owner_opened(_SID)


@pytest.mark.parametrize("trusted", [True, False])
@pytest.mark.asyncio
async def test_the_installs_auto_mode_is_not_the_threads_grant(thread, trusted):
    provider = _start(thread, _ask(), approval_mode=APPROVAL_AUTO)
    turn_requester.note_slack_turn(_KEY, _OWNER)
    thread.modes["trust"] = trusted
    await thread.fire()
    assert bool(provider.approved) is trusted and bool(provider.rejected) is not trusted


@pytest.mark.parametrize("held", [[], ["a limit of this Bot"]])
@pytest.mark.parametrize("mode", [APPROVAL_INTERACTIVE, APPROVAL_AUTO])
@pytest.mark.asyncio
async def test_a_wakes_ask_a_typed_prompt_reads_never_reaches_a_card(monkeypatch, mode, held):
    """What no rung approved is declined with a host reason, held for a person or not."""

    async def _holds(driver, event):
        return held

    monkeypatch.setattr(person_holds, "holds_on", _holds)
    asked: list[Any] = []

    async def _decider(event):
        asked.append(event)
        return True

    async def _run(**rungs: Any) -> tuple[_Provider, list[Any]]:
        provider = _Provider([_ask()])
        provider.stream = lambda *_a, **_k: provider.stream_unsolicited()
        renderer = AsyncMock()
        driver = TurnDriver(
            provider,
            renderer,
            approval_mode=mode,
            decider=_decider if mode == APPROVAL_INTERACTIVE else None,
            nobody_to_ask=lambda event: True,
            **rungs,
        )
        await driver.run("hello")
        return provider, [call.args[0] for call in renderer.dispatch.await_args_list]

    provider, shown = await _run()
    assert provider.rejected == ["req-1"] and provider.approved == []
    # The spawn hook and a grant still answer an ordinary call, never a held one.
    for rung in ({"auto_approve_tool": lambda event: True}, {"auto_approve_session": lambda: True}):
        provider, more = await _run(**rung)
        assert bool(provider.approved) is not bool(held)
        shown += more
    assert asked == [] and [e for e in shown if e.kind == "prompt_choice"] == []


@pytest.mark.asyncio
async def test_the_owners_press_on_a_button_changes_nothing(thread):
    provider = _start(thread)
    turn_requester.note_slack_turn(_KEY, _BOT)
    turn_requester.note_slack_turn(_KEY, _OWNER, typed=False)
    assert not wake_turns.follows_thread_settings(provider, _KEY)
    turn_requester.note_slack_turn(_KEY, _OWNER)
    turn_requester.note_slack_turn(_KEY, _OWNER, typed=False)
    assert wake_turns.follows_thread_settings(provider, _KEY)


@pytest.mark.asyncio
async def test_a_notice_no_turn_told_of_keeps_the_mark(thread, monkeypatch):
    """A job's end the engine still holds for a turn counts, however long ago it ended."""
    provider = _start(thread)
    turn_requester.note_slack_turn(_KEY, _BOT)
    monkeypatch.setattr(bt, "WAKE_GRACE_SECS", 0.0)
    pending = bt.STORE._records[_SID].pending
    pending.add("n1", bt.PendingNotice("job-1"))
    turn_requester.note_slack_turn(_KEY, _OWNER)
    assert not wake_turns.follows_thread_settings(provider, _KEY)
    pending.note_turn_start(prompt=False)
    turn_requester.note_slack_turn(_KEY, _OWNER)
    assert wake_turns.follows_thread_settings(provider, _KEY)


@pytest.mark.parametrize("preview", [True, False])
@pytest.mark.parametrize("card", [True, False])
@pytest.mark.asyncio
async def test_a_linked_tabs_mark_outlives_the_tab(thread, monkeypatch, card, preview):
    """A closed tab leaves its jobs in the thread's session, and what they may not take."""
    from kiro_crew.dashboard import deny_override
    from kiro_crew.shared_crew import preview as shared_preview

    monkeypatch.setattr(shared_preview, "preview_enabled", lambda: preview)
    provider = _start(thread)
    turn_requester.note_slack_turn(_KEY, _OWNER)
    tab = SimpleNamespace(key="chat-1", linked_session_key=_KEY, _wake_card_wrote=card)
    deny_override.mark_wake_foreign(tab)
    # No tab is open: the session alone answers. A teammate's words count under the preview.
    assert wake_turns.follows_thread_settings(provider, _KEY) is not (card or preview)


@pytest.mark.asyncio
async def test_a_flagged_running_call_is_audited_before_the_thread_is_told(monkeypatch):
    order: list[str] = []
    monkeypatch.setattr(
        handler,
        "sel",
        lambda: SimpleNamespace(log_tool_invocation=lambda **kw: order.append(kw["outcome"])),
    )
    from kiro_crew.hooks import ToolHookResult

    async def _told(text):
        order.append("told")

    hooks = MagicMock()
    hooks.on_tool_call.return_value = ToolHookResult(action=handler.TOOL_DENY, reason="a rule")
    turn = SimpleNamespace(
        context_builder=SimpleNamespace(hooks=hooks),
        session_key=_KEY,
        _agent="kirocrew",
        answer=SimpleNamespace(tool_gap=False, on_notice=_told),
    )
    call = LLMEvent(kind="tool_call", title="cat notes.txt", tool_call_id="c1")
    await permission_ladder._screen_tool_call(turn, call)
    assert order == ["flagged_unenforceable", "told"]
