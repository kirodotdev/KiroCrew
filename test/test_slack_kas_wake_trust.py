"""What a native Slack thread's job-end turn takes: the thread's Trust, YOLO and hook verdicts.

The native Slack rows of the Trust and YOLO table (``test_trust_yolo_rule_table.py``):
the turn Kiro Agent starts when a background job ends runs its tools as the owner's own
message in the thread does and shows no card, while a job left from a turn someone else
opened keeps its refusals (``slack.wake_turns.follows_thread_settings``).
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
import test_slack_midturn_steer as steer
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
from kiro_crew.dashboard.state_parts.chat_slot import _ChatSlot
from kiro_crew.messaging import person_holds
from kiro_crew.messaging.driver import APPROVAL_AUTO, APPROVAL_INTERACTIVE, TurnDriver
from kiro_crew.providers.base import LLMEvent
from kiro_crew.slack import channel_yolo, handler, turn_requester, wake_turns
from kiro_crew.slack.handler_runtime import permission_ladder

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


def _moved_tab(monkeypatch: pytest.MonkeyPatch, thread: Any) -> _ChatSlot:
    """A tab made from this thread, connected to another thread since."""
    tab = _ChatSlot("chat-1")
    tab.linked_session_key = _KEY
    tab._slack_thread_ts = "1700000000.000200"
    state = SimpleNamespace(
        _slots={tab.key: tab},
        linked_session_busy=lambda key: False,
        slack_client=thread.slack,
    )
    monkeypatch.setattr(handler, "get_dashboard_state", lambda: state)
    return tab


@pytest.mark.parametrize("opens_turn", [True, False])
@pytest.mark.parametrize("sender", [_SHARED, _BOT])
@pytest.mark.asyncio
async def test_a_moved_tab_notes_who_opened_its_sessions_jobs(
    thread, monkeypatch, sender, opens_turn
):
    provider = _start(thread)
    turn_requester.note_slack_turn(_KEY, _OWNER)
    tab = _moved_tab(monkeypatch, thread)
    turn_requester.note_slack_text_for_slot(tab, sender, opens_turn=opens_turn)
    _job("running")
    turn_requester.note_slack_turn(_KEY, _OWNER)  # the other person's job still runs
    assert not wake_turns.follows_thread_settings(provider, _KEY)
    _job("completed")
    monkeypatch.setattr(bt, "WAKE_GRACE_SECS", 0.0)
    # No job is left: the owner's message through the tab makes the next ones the owner's.
    turn_requester.note_slack_text_for_slot(tab, _OWNER, opens_turn=True)
    assert wake_turns.follows_thread_settings(provider, _KEY)


@pytest.mark.asyncio
async def test_the_owners_messages_in_both_threads_stay_the_owners(thread, monkeypatch):
    provider = _start(thread, _ask())
    turn_requester.note_slack_turn(_KEY, _OWNER)
    tab = _moved_tab(monkeypatch, thread)
    for job in ("job-1", "job-2"):
        turn_requester.note_slack_text_for_slot(tab, _OWNER, opens_turn=True)
        assert wake_turns.follows_thread_settings(provider, _KEY)
        _job("running", job)
        turn_requester.note_slack_text_for_slot(tab, _OWNER, opens_turn=False)
        turn_requester.note_slack_turn(_KEY, _OWNER)
        assert wake_turns.follows_thread_settings(provider, _KEY)
    thread.modes["trust"] = True
    await thread.fire()
    assert provider.approved == ["req-1"] and provider.rejected == []
    assert _cards(thread.slack) == []


#: What ``_run_chat`` gets for a message the owner typed in the dashboard.
_OWNER_TYPED = {"_directive_user_origin": True, "_directive_owner_origin": True}


@pytest.mark.parametrize("sender", [_SHARED, _BOT])
@pytest.mark.asyncio
async def test_the_owners_dashboard_message_makes_the_next_jobs_the_owners(
    thread, monkeypatch, sender
):
    provider = _start(thread, _ask())
    turn_requester.note_slack_turn(_KEY, _OWNER)
    tab = _moved_tab(monkeypatch, thread)
    state = handler.get_dashboard_state()
    turn_requester.note_slack_text_for_slot(tab, sender, opens_turn=True)
    _job("running")
    turn_requester.note_dashboard_turn(state, tab, _OWNER_TYPED)  # that job still runs
    assert not bt.STORE.owner_opened(_SID)
    _job("completed")
    monkeypatch.setattr(bt, "WAKE_GRACE_SECS", 0.0)
    turn_requester.note_dashboard_turn(state, tab, _OWNER_TYPED)
    _job("running", "job-2")  # the owner's own
    state._slots.clear()  # the tab closes
    _job("completed", "job-2")
    thread.modes["trust"] = True
    await thread.fire()
    assert provider.approved == ["req-1"] and provider.rejected == []
    assert _cards(thread.slack) == []


@pytest.mark.parametrize(
    "kwargs",
    [
        {},  # a loop's, a cron's or another wake turn names no person
        {"_agent_started": True},
        {"_directive_user_origin": True, "_directive_owner_origin": False},
        {**_OWNER_TYPED, "_directive_channel_origin": True},
        {**_OWNER_TYPED, "_card_origin": True},
        {**_OWNER_TYPED, "_text_injected": True},
        {**_OWNER_TYPED, "_message_is_typed": False},
        {**_OWNER_TYPED, "_synthetic_recovery_turn": True},
    ],
)
@pytest.mark.asyncio
async def test_a_dashboard_turn_without_the_owners_own_words_notes_no_owner(
    thread, monkeypatch, kwargs
):
    _start(thread)
    tab = _moved_tab(monkeypatch, thread)
    turn_requester.note_dashboard_turn(handler.get_dashboard_state(), tab, kwargs)
    assert not bt.STORE.owner_opened(_SID)


@pytest.mark.parametrize("typed_in", ["slack", "dashboard"])
@pytest.mark.asyncio
async def test_the_owners_text_in_a_tab_that_withholds_its_grants_changes_nothing(
    thread, monkeypatch, typed_in
):
    provider = _start(thread)
    tab = _moved_tab(monkeypatch, thread)

    def _owner_types() -> None:
        if typed_in == "slack":
            turn_requester.note_slack_text_for_slot(tab, _OWNER, opens_turn=True)
        else:
            turn_requester.note_dashboard_turn(handler.get_dashboard_state(), tab, _OWNER_TYPED)

    tab._wake_card_wrote = True
    _owner_types()
    assert not bt.STORE.owner_opened(_SID)
    tab._wake_card_wrote = False
    _owner_types()
    assert wake_turns.follows_thread_settings(provider, _KEY)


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
