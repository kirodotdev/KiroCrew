"""What an agent hears of an approval card that closed after its turn had ended.

A plain rejection, and a stop of the gateway: a note for the next prompt of an ordinary
chat, a turn with the asking turn's marks for a worker of a conductor.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from chat_test_helpers import _make_state, drain_background_tasks
from test_deferred_approvals import _DONE, _ask, _click, _click_later, _own_turn
from test_shared_crew_speaker_prompts import _turn_state
from test_subagent_spawn_approval_parked import _drain, _manager, _ParkedApproval
from turn_harness import Do, TurnContext, Wait, run_turn

from kiro_crew import kept_grants, subagent_restart_resume, taskq
from kiro_crew.config import live
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard import (
    approval_news,
    chat_handlers,
    chat_runner,
    deferred_approvals,
    deny_override,
    interrupted_job_turns,
    restart_resume,
    token_secret,
)
from kiro_crew.dashboard.approval_opener import OpenerMarks
from kiro_crew.dashboard.chat_persistence_parts import restore_drivers
from kiro_crew.dashboard.chat_turn import approval_defer
from kiro_crew.dashboard.chat_turn.queue_drain import read_tab_notices
from kiro_crew.dashboard.chat_utils_injected_rows import APPROVAL_ANSWERED_PROMPT_KIND
from kiro_crew.dashboard.chat_utils_slots import effective_session_key
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.external_message_contract import with_out_of_memory
from kiro_crew.mcp_gateway import live_manager
from kiro_crew.owner_actions import notes
from kiro_crew.subagent import SubagentInfo
from kiro_crew.testing.wait import async_wait_until, finished

_OWNER = OpenerMarks(user=True, owner=True)
_CHANNEL = OpenerMarks("made-up", channel=True, source_channels=("C1", "C2"), reply_only=True)
_CARD = OpenerMarks("made-up", card=True, outside=True, actor="card")
_NOT_ALLOWED = "Not done: you did not allow the step that was waiting."
_YES_FAILED = (
    "Not done: Kiro Crew could not carry out your approval. Ask me again if you still want it."
)


@pytest.fixture
def prompts(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """The gateway prompts a chat was handed."""
    sent: list[dict[str, Any]] = []

    def record(self: Any, text: str, run: Any, state: Any, **kwargs: Any) -> None:
        sent.append({"chat": self.key, "text": text, "run": run.keywords, **kwargs})

    monkeypatch.setattr(_ChatSlot, "enqueue_or_run_prompt", record)
    return sent


@pytest.fixture
def home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A data home and signing key of its own: the record is signed with it."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr(token_secret, "_SECRET", None)
    monkeypatch.setattr(token_secret, "_EPHEMERAL_SECRET", None)
    monkeypatch.setattr(restart_resume, "running_build", lambda: "1.0")
    monkeypatch.setattr(live_manager, "wait_for_boot_apply", AsyncMock())
    return tmp_path


def _workers(monkeypatch: pytest.MonkeyPatch, *keys: str) -> None:
    monkeypatch.setattr(approval_news, "is_worker", lambda _state, slot, *_: slot.key in keys)


def _conducted(
    monkeypatch: pytest.MonkeyPatch, worker: str, conductor: str, *, on_record: bool = True
) -> None:
    """*worker* is a worker that the chat *conductor* dispatched, as the crew log has it
    when it is *on_record*."""
    from kiro_crew.dashboard.session_control_parts import crew_filing

    _workers(monkeypatch, worker)
    parents = {worker: {"slot": conductor, "key": conductor}} if on_record else {}
    monkeypatch.setattr(crew_filing, "_frame_parents", lambda _state: parents)


def _state(home: Path, *slots: Any) -> Any:
    state = _make_state(home)
    state._slots.update({slot.key: slot for slot in slots})
    return state


def _open_card(
    slot: Any, marks: OpenerMarks = _OWNER, *, saves_nothing: bool = False, key: str = "req-1"
) -> Any:
    """A card in *slot* whose turn went on without an answer and ended."""
    future = asyncio.get_running_loop().create_future()
    row = slot.append("permission", "make deploy", json.dumps({"request_id": key}))
    slot.register_approval(key, future, row)
    card = MagicMock(crew_log_session="", crew_log_turn=0)
    entry = deferred_approvals.DeferredApproval(
        key, future, "k", row, card, slot._late_answers, MagicMock(), object()
    )
    entry.asked_by, entry.named = marks, "make deploy"
    entry.turn = SimpleNamespace(_saves_nothing=saves_nothing)
    slot._deferred_approvals[key] = entry
    return entry


async def _next_start(home: Path, *slots: Any) -> Any:
    """The gateway started after the stop, once everything it owes was done."""
    state = _state(home, *slots)
    await approval_news.take_after_start(state)
    while tasks := [t for t in state._background_tasks if t.get_name() == "closed-card-turns"]:
        await asyncio.wait_for(asyncio.gather(*tasks), 30)
        await asyncio.sleep(0)
    return state


def _notices(slot: Any) -> list[str]:
    return [row["content"] for row in slot.messages if row["role"] == "notice"]


# ── a rejection ──


@pytest.mark.asyncio
async def test_a_plain_no_after_a_workers_turn_starts_the_turn_that_tells_it(
    prompts: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nobody writes to a worker, and its conductor waits for it."""
    _workers(monkeypatch, "chat-1")
    held: list[TurnContext] = []
    await run_turn(
        _own_turn(
            events=[_ask(), Do(held.append), _click_later(20, _click(approved=False)), _DONE],
            then=_own_turn(events=[Wait(30), _DONE], user_row=False),
        )
    )
    [sent] = prompts
    assert sent["gateway_prompt_kind"] == APPROVAL_ANSWERED_PROMPT_KIND
    assert "The person rejected the call" in sent["text"] and "make deploy" in sent["text"]
    assert "work_report" in sent["text"], "its conductor goes by its last report"
    assert not held[0].slot._pending_subagent_failures


@pytest.mark.asyncio
@pytest.mark.parametrize("worker", [False, True])
async def test_a_no_the_turn_itself_was_told_is_told_once(
    prompts: list, monkeypatch: pytest.MonkeyPatch, worker: bool
) -> None:
    _workers(monkeypatch, *(["chat-1"] if worker else []))
    held: list[TurnContext] = []

    def steerable(ctx: TurnContext) -> None:
        ctx.slot._acp_client = ctx.provider
        held.append(ctx)

    record = await run_turn(
        _own_turn(events=[Do(steerable), _ask(), _click(approved=False), Wait(1), _DONE])
    )
    told = [c for c in record.calls("steer") if "The person rejected the call" in str(c.args[0])]
    assert len(told) == 1
    assert ("work_report" in str(told[0].args[0])) is worker, "its conductor goes by its report"
    assert prompts == [] and not held[0].slot._pending_subagent_failures


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", [False, True], ids=["the-chats-own", "a-linked-channels"])
async def test_only_a_turn_of_the_chats_own_is_told_which_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, channel: bool
) -> None:
    """The call's input is not for a person in a linked channel to read."""
    state = _turn_state(tmp_path, monkeypatch)
    slot = state.get_or_create_slot("chat-1")
    notes = [approval_news.rejected_note("make deploy"), approval_news.closed_text("make ship")]
    slot._pending_subagent_failures += [*notes, "[other]"]
    marks = {"_directive_channel_origin": True} if channel else {"_directive_owner_origin": True}
    await finished(chat_runner._run_chat(state, slot, "hi", **marks), "the turn")
    await finished(drain_background_tasks(state), "draining the background tasks")
    text = state.context_builder.build_message.call_args.args[0]
    assert ["make deploy" in text, "make ship" in text] == [not channel] * 2
    assert "[other]" in text and "did not run" in text
    assert text.count("[Approval answered]") == 2


@pytest.mark.parametrize("tab", [True, False], ids=["tab", "no-tab"])
@pytest.mark.asyncio
async def test_a_turn_in_a_channels_own_thread_is_not_told_which_call(
    monkeypatch: pytest.MonkeyPatch, tab: bool
) -> None:
    slot = _ChatSlot("chat-1")
    note = approval_news.closed_text("make deploy")
    slot._pending_subagent_failures.append(note)
    state = SimpleNamespace(owner_action_held_notes={"slack:1": [note]})
    found = slot if tab else None
    monkeypatch.setitem(read_tab_notices.__globals__, "_displaying_slot", lambda *_: found)
    told, settle = read_tab_notices(state, "slack:1") or ([], None)
    assert told and all("did not run" in line and "make deploy" not in line for line in told)
    assert settle is not None
    settle(True)
    assert not (slot._pending_subagent_failures if tab else state.owner_action_held_notes)


@pytest.mark.parametrize(
    "marks, saves_nothing, named",
    [(OpenerMarks(), False, True), (_CHANNEL, False, False), (OpenerMarks(), True, False)],
    ids=["the-chats-own", "channel", "webhook"],
)
@pytest.mark.parametrize("ends", ["rejected", "failed", "stopped", "restart"])
@pytest.mark.asyncio
async def test_a_note_names_a_call_only_when_the_chats_own_turn_asked(
    home: Path, marks: OpenerMarks, saves_nothing: bool, named: bool, ends: str
) -> None:
    """Another opener's call is not the chat's to read, and what a turn that saves nothing
    asked for must not reach memory through the next one."""
    slot = _ChatSlot("chat-1")
    entry = _open_card(slot, marks, saves_nothing=saves_nothing)
    state = _state(home, slot)
    if ends == "rejected":
        await approval_news.tell_rejected(state, slot, entry, "")
    elif ends == "failed":
        # The person pressed Trust and Crew could not carry it out.
        text = deferred_approvals.answer_text(entry.named, False, host_cause="answer_failed")
        await approval_news.tell_rejected(state, slot, entry, text)
        assert "person rejected" not in slot._pending_subagent_failures[0]
    elif ends == "stopped":
        approval_news.tell_stopped(state, slot, entry)
    else:
        await approval_news.record_stop(state, restart=True)
        [row] = [row for row in slot.messages if row["role"] == "notice"]
        out = with_out_of_memory(None).items() <= (row.get("meta") or {}).items()
        assert out is saves_nothing
        slot = _ChatSlot("chat-1")
        await _next_start(home, slot)
    [note] = slot._pending_subagent_failures
    assert ("make deploy" in note) is named and "did not run" in note


@pytest.mark.parametrize("failed", [False, True])
@pytest.mark.parametrize("origin", ["desktop_agent", ""])
@pytest.mark.asyncio
async def test_a_plain_no_is_the_last_word_in_the_desktop_agents_panel(
    home: Path, origin: str, failed: bool
) -> None:
    """The agent's own last words there say that the card waits, and no turn says more."""
    slot = _ChatSlot("chat-1")
    slot._origin = origin
    card = _open_card(slot)
    slot.append("assistant", "It waits for your OK.")
    text = deferred_approvals.answer_text("it", False, host_cause="answer_failed") if failed else ""
    await approval_news.tell_rejected(_state(home, slot), slot, card, text)
    last = slot.messages[-1]
    said = (last["content"], (last.get("meta") or {}).get("ending"))
    no = (_YES_FAILED if failed else _NOT_ALLOWED, "not-done")
    assert said == (no if origin else ("It waits for your OK.", None))
    assert len(slot._pending_subagent_failures) == 1


@pytest.mark.parametrize(
    ("since", "said"),
    [
        (("user", "And the other one."), False),
        (("notice", "Notes", {"routine": "Notes"}), False),
        (("user", "In blue, please.", {"steer": True}), True),
    ],
    ids=["another request", "the next run of the routine", "guidance"],
)
@pytest.mark.asyncio
async def test_a_plain_no_is_no_answer_to_a_newer_request(
    home: Path, since: "tuple[Any, ...]", said: bool
) -> None:
    slot = _ChatSlot("chat-1")
    slot._origin = "desktop_agent"
    card = _open_card(slot)
    role, words, *meta = since
    slot.append(role, words, meta=meta[0] if meta else None)
    slot.append("assistant", "Done.")
    await approval_news.tell_rejected(_state(home, slot), slot, card, "")
    assert (slot.messages[-1]["content"] == _NOT_ALLOWED) is said
    assert len(slot._pending_subagent_failures) == 1


@pytest.mark.asyncio
async def test_a_plain_no_to_two_cards_of_one_request_is_told_once(home: Path) -> None:
    slot = _ChatSlot("chat-1")
    slot._origin = "desktop_agent"
    slot.append("user", "Tidy my notes and my photos.")
    cards = [_open_card(slot, key=key) for key in ("req-1", "req-2")]
    slot.append("assistant", "Both wait for your OK.")
    state = _state(home, slot)
    await asyncio.gather(*(approval_news.tell_rejected(state, slot, card, "") for card in cards))
    said = [row["content"] for row in slot.messages if row["role"] == "assistant"]
    assert said == ["Both wait for your OK.", _NOT_ALLOWED]
    assert len(slot._pending_subagent_failures) == 2, "the agent hears of each"


@pytest.mark.asyncio
async def test_a_plain_no_to_a_routine_is_told_in_the_language_of_its_name(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = KiroCrewConfig()
    cfg.dashboard.preferred_language = "auto"
    monkeypatch.setattr(live, "snapshot", lambda: cfg)
    slot = _ChatSlot("chat-1")
    slot._origin = "desktop_agent"
    slot.append("notice", "Routine: 整理备忘录", meta={"routine": "整理备忘录"})
    await approval_news.tell_rejected(_state(home, slot), slot, _open_card(slot), "")
    assert slot.messages[-1]["content"] == "没有完成：你没有允许正在等待的那一步。"
    assert not slot.reply_language, "a person who writes here next is answered in their own"


@pytest.mark.parametrize(
    ("setting", "asked", "line"),
    [
        ("fr", "Open Notes.", "Ce n’est pas fait : tu n’as pas autorisé l’étape en attente."),
        ("auto", "打开备忘录。", "没有完成：你没有允许正在等待的那一步。"),
        ("auto", "打開備忘錄，建立一個新的檔案。", "沒有完成：你沒有允許正在等待的那一步。"),
    ],
    ids=["as set", "as the chat", "in the characters of the request"],
)
@pytest.mark.asyncio
async def test_a_plain_no_is_told_in_the_reply_language(
    home: Path, monkeypatch: pytest.MonkeyPatch, setting: str, asked: str, line: str
) -> None:
    cfg = KiroCrewConfig()
    cfg.dashboard.preferred_language = setting
    monkeypatch.setattr(live, "snapshot", lambda: cfg)
    slot = _ChatSlot("chat-1")
    slot._origin = "desktop_agent"
    slot.append("user", asked)
    card = _open_card(slot)
    no = deferred_approvals.LateAnswer("reject", False, "rejected", False, False, "", 0.0)
    slot._late_answers[card.key] = no
    await approval_defer._pass_on_answer(card.turn, _state(home, slot), slot, card, no, "")
    last = slot.messages[-1]
    assert (last["content"], last["meta"]["ending"]) == (line, "not-done")


@pytest.mark.asyncio
@pytest.mark.parametrize("ends", ["rejected", "stopped", "approved"])
async def test_a_conductor_hears_that_its_workers_card_ended_without_a_yes(
    prompts: list, monkeypatch: pytest.MonkeyPatch, ends: str
) -> None:
    """It read its worker's report that a card waits, and would ask the person for it."""
    _conducted(monkeypatch, "chat-1", "chat-c")
    conductor = _ChatSlot("chat-c")
    held: list[TurnContext] = []

    def join(ctx: TurnContext) -> None:
        ctx.state._slots["chat-c"] = conductor
        held.append(ctx)
        if ends == "stopped":
            chat_handlers._unblock_pending_waits(ctx.state, ctx.slot)

    answer = [] if ends == "stopped" else [_click(approved=ends == "approved")]
    await run_turn(_own_turn(events=[_ask(), Do(join), *answer, Wait(1), _DONE]))
    told = conductor._pending_subagent_failures
    if ends == "approved":
        assert not told
        return
    [note] = told
    assert "chat-1" in note and "Do not ask the person to approve it" in note
    assert ("rejected" in note) is (ends == "rejected")
    assert "make deploy" not in note, "the call is that chat's own turns' to read"
    approval_news.tell_conductor(held[0].state, held[0].slot, approval_news.BY_REJECTION)
    approval_news.tell_conductor(held[0].state, held[0].slot, approval_news.BY_REJECTION)
    assert len(told) == (1 if ends == "rejected" else 2), "one note for one kind of news"


# ── a stop of the gateway ──


@pytest.mark.asyncio
async def test_a_record_that_fails_leaves_the_conductors_row(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _conducted(monkeypatch, "chat-1", "chat-c")
    monkeypatch.setattr(approval_news, "_save", MagicMock(side_effect=OSError("disk full")))
    worker, conductor = _ChatSlot("chat-1"), _ChatSlot("chat-c")
    _open_card(worker)
    await approval_news.record_stop(_state(home, worker, conductor), restart=True)
    assert len(_notices(conductor)) == 1


@pytest.mark.asyncio
async def test_a_stopped_chats_note_is_kept_without_its_call(home: Path) -> None:
    """The build before that note would show the call to a linked channel's turn."""
    slot = _ChatSlot("chat-1")
    state = _state(home, slot)
    approval_news.tell_stopped(state, slot, _open_card(slot))
    slot._deferred_approvals.clear()
    await approval_news.record_stop(state, restart=True)
    fresh = _ChatSlot("chat-1")
    await _next_start(home, fresh)
    [note] = fresh._pending_subagent_failures
    assert "chat was stopped" in note and "make deploy" not in note


@pytest.mark.asyncio
@pytest.mark.parametrize("on_record", [True, False])
async def test_a_stop_tells_the_conductor_that_its_workers_card_is_closed(
    home: Path, prompts: list, monkeypatch: pytest.MonkeyPatch, on_record: bool
) -> None:
    """Its last words to the person can be that a card waits."""
    _conducted(monkeypatch, "chat-1", "chat-c", on_record=on_record)
    worker, conductor = _ChatSlot("chat-1"), _ChatSlot("chat-c")
    worker._created_by = "chat-c"
    _open_card(worker)
    await interrupted_job_turns.record_stop(_state(home, worker, conductor), restart=False)
    [row] = _notices(conductor)
    assert "closed when Kiro Crew restarted" in row and "make deploy" not in row
    fresh = _ChatSlot("chat-c")
    await _next_start(home, _ChatSlot("chat-1"), fresh)
    [note] = fresh._pending_subagent_failures
    assert "chat-1" in note and "Do not ask the person to approve it" in note
    assert prompts == [], "a plain stop of the same build starts no turn"


@pytest.mark.asyncio
async def test_a_restart_closes_the_card_and_the_next_prompt_says_so(
    home: Path, prompts: list
) -> None:
    slot = _ChatSlot("chat-1")
    entry = _open_card(slot)
    await interrupted_job_turns.record_stop(_state(home, slot), restart=True)
    assert entry.future.done() and not slot._deferred_approvals
    assert json.loads(entry.row["cls"])["resolved"] == "stale"
    [row] = _notices(slot)
    assert '"make deploy" closed when Kiro Crew restarted' in row and "did not run" in row

    fresh = _ChatSlot("chat-1")
    await _next_start(home, fresh)
    [note] = fresh._pending_subagent_failures
    assert note == approval_news.closed_text("make deploy")
    assert prompts == [] and not fresh._deferred_approvals, "no turn, and the card stays closed"
    again = _ChatSlot("chat-1")
    await _next_start(home, again)
    assert not again._pending_subagent_failures, "told once"


def test_a_late_yes_that_failed_is_not_logged_as_the_persons_no() -> None:
    entry = MagicMock(retired=False, request_id="req-1")
    entry.card.slot._approval_stopped = set()
    ends = {"by_session": False, "cancelled": False}
    for failed in ("", "answer_failed"):
        approval_defer._log_card_end(entry, "rejected", **ends, failed=failed)
    told = [call.kwargs["metadata"] for call in entry.log.call_args_list]
    assert told == [
        {"reason": "late_answer"},
        {"reason": "host_declined", "cause": "answer_failed", "by": "host"},
    ]


@pytest.mark.asyncio
async def test_a_refusal_kept_over_a_restart_does_not_name_its_call(home: Path) -> None:
    """An older build may read it back, and would show its text to a linked channel."""
    slot = _ChatSlot("chat-1")
    text = deferred_approvals.answer_text("make deploy", False, host_cause="answer_failed")
    slot._pending_subagent_failures.append(text)
    await approval_news.record_stop(_state(home, slot), restart=True)
    fresh = _ChatSlot("chat-1")
    await _next_start(home, fresh)
    [note] = fresh._pending_subagent_failures
    assert "refused by Kiro Crew itself" in note and "make deploy" not in note


@pytest.mark.asyncio
@pytest.mark.parametrize("marks", [_OWNER, _CHANNEL, _CARD], ids=["owner", "channel", "card"])
@pytest.mark.parametrize("saves_nothing", [False, True])
async def test_a_worker_gets_a_turn_with_the_marks_of_the_one_that_asked(
    home: Path,
    prompts: list,
    monkeypatch: pytest.MonkeyPatch,
    marks: OpenerMarks,
    saves_nothing: bool,
) -> None:
    _workers(monkeypatch, "chat-1")
    slot = _ChatSlot("chat-1")
    _open_card(slot, marks, saves_nothing=saves_nothing)
    await interrupted_job_turns.record_stop(_state(home, slot), restart=True)
    fresh = _ChatSlot("chat-1")
    await _next_start(home, fresh)
    [sent] = prompts
    assert sent["text"] == approval_news.closed_text("make deploy")
    assert {k: v for k, v in sent["run"].items() if k in marks.run_kwargs()} == marks.run_kwargs()
    assert marks.entry_meta().items() <= sent["extra_meta"].items()
    kept_out = with_out_of_memory(None).items() <= sent["extra_meta"].items()
    assert kept_out is saves_nothing
    assert not fresh._pending_subagent_failures


@pytest.mark.asyncio
@pytest.mark.parametrize("build, turns", [("1.0", 0), ("2.0", 1)], ids=["same-build", "update"])
async def test_a_plain_stop_starts_a_workers_turn_only_after_an_update(
    home: Path, prompts: list, monkeypatch: pytest.MonkeyPatch, build: str, turns: int
) -> None:
    """The rule of the resume after a restart. Without a turn the next prompt says it."""
    _workers(monkeypatch, "chat-1")
    slot = _ChatSlot("chat-1")
    _open_card(slot)
    await interrupted_job_turns.record_stop(_state(home, slot), restart=False)
    monkeypatch.setattr(restart_resume, "running_build", lambda: build)
    fresh = _ChatSlot("chat-1")
    await _next_start(home, fresh)
    assert (len(prompts), len(fresh._pending_subagent_failures)) == (turns, 1 - turns)


@pytest.mark.asyncio
async def test_a_worker_owed_a_turn_is_restored_past_the_tab_budget(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A turn starts only in a built tab: one left in History would keep its conductor waiting."""
    _workers(monkeypatch, "chat-1")
    worker, plain = _ChatSlot("chat-1"), _ChatSlot("chat-2")
    for slot in (worker, plain):
        _open_card(slot)
    await approval_news.record_stop(_state(home, worker, plain), restart=True)
    assert "Ask again" in _notices(plain)[0] and "Ask again" not in _notices(worker)[0]
    monkeypatch.setattr(restore_drivers, "_loop_slot_keys", lambda: set())
    monkeypatch.setattr(restore_drivers, "_read_open_slot_focus", lambda: (None, []), raising=False)
    log = MagicMock()
    log.session_mtime.return_value = 0.0
    _keys, always = restore_drivers._open_slot_restore_plan(log, ["chat-1", "chat-2"])
    assert "chat-1" in always and "chat-2" not in always


@pytest.mark.asyncio
async def test_a_plain_stop_after_the_restarts_leaves_a_worker_stopped(
    home: Path, prompts: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The person stopped it before that start had taken the record."""
    _workers(monkeypatch, "chat-1")
    slot = _ChatSlot("chat-1")
    _open_card(slot)
    await approval_news.record_stop(_state(home, slot), restart=True)
    await approval_news.record_stop(_state(home), restart=False)
    fresh = _ChatSlot("chat-1")
    await _next_start(home, fresh)
    assert prompts == [] and len(fresh._pending_subagent_failures) == 1


@pytest.mark.asyncio
async def test_marks_this_build_cannot_read_leave_a_note(
    home: Path, prompts: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An update can change what a mark is called. The agent hears it all the same."""
    _workers(monkeypatch, "chat-1")
    slot = _ChatSlot("chat-1")
    _open_card(slot)
    await approval_news.record_stop(_state(home, slot), restart=True)
    monkeypatch.setattr(approval_news, "OpenerMarks", MagicMock(side_effect=TypeError))
    fresh = _ChatSlot("chat-1")
    await _next_start(home, fresh)
    assert prompts == [] and len(fresh._pending_subagent_failures) == 1


@pytest.mark.asyncio
async def test_a_worker_the_start_gives_a_turn_anyway_gets_a_note(
    home: Path, prompts: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its cut turn is resumed, or its cut job wakes it: one turn, which reads the note."""
    _workers(monkeypatch, "chat-1", "chat-2")
    running, woken = _ChatSlot("chat-1"), _ChatSlot("chat-2")
    for slot in (running, woken):
        _open_card(slot)
    running.task = asyncio.ensure_future(asyncio.Event().wait())
    state = _state(home, running, woken)
    await approval_news.record_stop(state, restart=True, woken={"chat-2"})
    running.task.cancel()
    fresh = [_ChatSlot("chat-1"), _ChatSlot("chat-2")]
    await _next_start(home, *fresh)
    assert prompts == [] and [len(s._pending_subagent_failures) for s in fresh] == [1, 1]


@pytest.mark.asyncio
async def test_what_was_not_told_by_the_next_stop_is_kept_again(home: Path, prompts: list) -> None:
    slot, other = _ChatSlot("chat-1"), _ChatSlot("chat-2")
    slot._pending_subagent_failures += [approval_news.rejected_note("make deploy"), "[other]"]
    _open_card(other)
    await approval_news.record_stop(_state(home, slot, other), restart=True)
    second = await _next_start(home, _ChatSlot("chat-1"), _ChatSlot("chat-2"))
    await approval_news.record_stop(second, restart=True)
    fresh = [_ChatSlot("chat-1"), _ChatSlot("chat-2")]
    await _next_start(home, *fresh)
    assert [s._pending_subagent_failures for s in fresh] == [
        [approval_news.rejected_note("make deploy")],
        [approval_news.closed_text("make deploy")],
    ]


@pytest.mark.asyncio
async def test_a_turn_the_next_stop_overtakes_is_still_owed(
    home: Path, prompts: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    _workers(monkeypatch, "chat-1")
    slot = _ChatSlot("chat-1")
    _open_card(slot, _CARD)
    await approval_news.record_stop(_state(home, slot), restart=True)
    reached = asyncio.Event()

    async def held(_who: str) -> None:
        reached.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(live_manager, "wait_for_boot_apply", held)
    second = _state(home, _ChatSlot("chat-1"))
    await approval_news.take_after_start(second)
    await reached.wait()
    await approval_news.record_stop(second, restart=True)
    for task in list(second._background_tasks):
        task.cancel()
    monkeypatch.setattr(live_manager, "wait_for_boot_apply", AsyncMock())
    await _next_start(home, _ChatSlot("chat-1"))
    [sent] = prompts
    assert sent["run"]["_card_origin"] is True


@pytest.mark.asyncio
async def test_an_incognito_chats_call_is_not_written_down(home: Path) -> None:
    slot = _ChatSlot("chat-1")
    slot.memory_mode = "incognito"
    entry = _open_card(slot)
    await approval_news.record_stop(_state(home, slot), restart=True)
    assert entry.future.done() and _notices(slot)
    assert not (kept_grants.kept_dir() / kept_grants.CLOSED_CARDS_RECORD).exists()


@pytest.mark.asyncio
async def test_only_a_record_the_gateway_signed_starts_a_turn(
    home: Path, prompts: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    _workers(monkeypatch, "chat-1")
    slot = _ChatSlot("chat-1")
    _open_card(slot)
    await approval_news.record_stop(_state(home, slot), restart=True)
    path = kept_grants.kept_dir() / kept_grants.CLOSED_CARDS_RECORD
    path.write_text(path.read_text().replace("make deploy", "make a mess"))
    fresh = _ChatSlot("chat-1")
    await _next_start(home, fresh)
    assert prompts == [] and not fresh._pending_subagent_failures


def test_a_resumed_sub_agent_hears_that_its_open_card_is_closed() -> None:
    told = subagent_restart_resume.RESUME_TASK
    assert "approval card that was open is closed" in told and "did not run" in told


# ── a crash ──


async def _kept(state: Any) -> None:
    """The record of the open cards, once it is on the disk."""
    approval_news.note_open_cards(state)
    while tasks := [t for t in state._background_tasks if t.get_name() == "open-cards-record"]:
        await asyncio.wait_for(asyncio.gather(*tasks), 30)
        await asyncio.sleep(0)


async def _start_after_crash(home: Path, *slots: Any) -> Any:
    state = await _next_start(home, *slots)
    while tasks := [t for t in state._background_tasks if t.get_name() == "crash-card-rows"]:
        await asyncio.wait_for(asyncio.gather(*tasks), 30)
        await asyncio.sleep(0)
    return state


@pytest.mark.asyncio
async def test_a_crash_with_an_open_card_leaves_a_row_and_a_note(
    home: Path, prompts: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A crash runs no stop: what is told was written while the card was open."""
    _conducted(monkeypatch, "chat-1", "chat-c")
    slot, plain = _ChatSlot("chat-1"), _ChatSlot("chat-2")
    state = await _next_start(home, slot, plain, _ChatSlot("chat-c"))
    _open_card(slot)
    _open_card(plain)
    await _kept(state)

    fresh = [_ChatSlot(key) for key in ("chat-1", "chat-2", "chat-c")]
    await _start_after_crash(home, *fresh)
    for chat, said in zip(fresh, ("did not run", "Ask again to run it", "in the chat")):
        [row] = _notices(chat)
        assert "closed when Kiro Crew restarted" in row and said in row
        assert len(chat._pending_subagent_failures) == 1
    assert fresh[0]._pending_subagent_failures == [approval_news.closed_text("make deploy")]
    assert "chat-1" in fresh[2]._pending_subagent_failures[0]
    assert prompts == [], "after a crash no chat goes on by itself"
    again = _ChatSlot("chat-1")
    await _start_after_crash(home, again)
    assert not again._pending_subagent_failures and not _notices(again), "told once"


@pytest.mark.asyncio
async def test_a_crash_row_stands_below_what_a_running_turn_streamed(home: Path) -> None:
    """The start restores the other chats while a turn runs in this one."""
    slot = _ChatSlot("chat-1")
    state = await _next_start(home, slot)
    _open_card(slot)
    await _kept(state)
    fresh = _ChatSlot("chat-1")
    fresh._notice_segment_cut = lambda: fresh.append("assistant", "The answer so far")
    await _start_after_crash(home, fresh)
    assert [row["role"] for row in fresh.messages] == ["assistant", "notice"]


@pytest.mark.asyncio
@pytest.mark.parametrize("ends", ["answered", "stop", "incognito"])
async def test_a_card_that_is_not_open_is_not_kept_for_a_crash(home: Path, ends: str) -> None:
    slot = _ChatSlot("chat-1")
    state = await _next_start(home, slot)
    entry = _open_card(slot)
    if ends == "incognito":
        slot.memory_mode = "incognito"
    await _kept(state)
    path = kept_grants.kept_dir() / kept_grants.OPEN_CARDS_RECORD
    assert path.exists() is (ends != "incognito")
    if ends == "answered":
        entry.future.set_result("approved")
        await _kept(state)
    elif ends == "stop":
        await approval_news.record_stop(state, restart=True)
    assert not path.exists()


@pytest.mark.asyncio
async def test_a_late_write_does_not_outlive_the_stop(home: Path) -> None:
    """The stop's record has the card: kept here too, it would be told twice."""
    slot = _ChatSlot("chat-1")
    state = await _next_start(home, slot)
    _open_card(slot)
    read = (approval_news._stops(state), approval_news._open_items(state))
    await approval_news.record_stop(state, restart=True)
    approval_news._save_open(state, *read)
    assert not (kept_grants.kept_dir() / kept_grants.OPEN_CARDS_RECORD).exists()


@pytest.mark.asyncio
async def test_a_stop_before_the_start_read_a_crash_leaves_it_to_the_next(home: Path) -> None:
    slot = _ChatSlot("chat-1")
    crashed = await _next_start(home, slot)
    _open_card(slot)
    await _kept(crashed)
    await approval_news.record_stop(_state(home, _ChatSlot("chat-1")), restart=True)
    fresh = _ChatSlot("chat-1")
    await _start_after_crash(home, fresh)
    assert len(fresh._pending_subagent_failures) == len(_notices(fresh)) == 1


@pytest.mark.asyncio
async def test_many_open_cards_read_the_open_chats_once(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each read walks every open chat, on the event loop."""
    from kiro_crew.dashboard.session_control_parts import crew_filing

    slots = [_ChatSlot(f"chat-{n}") for n in range(5)]
    for slot in slots:
        _open_card(slot)
    reads = MagicMock(return_value={})
    monkeypatch.setattr(crew_filing, "_frame_parents", reads)
    assert len(approval_news._open_items(_state(home, *slots))) == 5
    assert reads.call_count == 1


@pytest.mark.asyncio
async def test_the_last_runs_cards_are_read_before_this_ones_are_kept(home: Path) -> None:
    slot = _ChatSlot("chat-1")
    first = await _next_start(home, slot)
    _open_card(slot)
    await _kept(first)
    later = _ChatSlot("chat-2")
    state = _state(home, later, fresh := _ChatSlot("chat-1"))
    _open_card(later)
    await _kept(state)
    await approval_news.take_after_start(state)
    assert fresh._pending_subagent_failures and not later._pending_subagent_failures
    await _kept(state)
    assert (kept_grants.kept_dir() / kept_grants.OPEN_CARDS_RECORD).exists()


@pytest.mark.asyncio
async def test_a_turn_that_leaves_its_card_open_keeps_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """Kept when the turn goes on without an answer, and again once the card has ended."""
    open_then: list[int] = []
    monkeypatch.setattr(
        approval_news,
        "note_open_cards",
        lambda state: open_then.append(
            sum(len(slot._deferred_approvals) for slot in state._slots.values())
        ),
    )
    await run_turn(_own_turn(events=[_ask(), _click(approved=False), Wait(1), _DONE]))
    assert open_then == [1, 0]


# ── a chat that is a copy, or was closed ──


@pytest.mark.asyncio
async def test_a_fork_is_told_that_the_open_card_is_not_its_own(home: Path) -> None:
    first, copy = _ChatSlot("chat-1"), _ChatSlot("chat-2")
    approval_news.tell_fork(first, copy)
    assert copy._pending_subagent_failures == [], "no card is open"
    _open_card(first)
    approval_news.tell_fork(first, copy)
    [line] = copy._pending_subagent_failures
    assert "was not copied" in line and "make deploy" not in line
    # Read later, when the card can be answered already.
    assert "still open" not in line
    assert first._pending_subagent_failures == []


@pytest.mark.asyncio
@pytest.mark.parametrize("closing", [True, False], ids=["closed", "stopped"])
async def test_a_chat_opened_again_is_told_that_its_card_closed_with_it(
    prompts: list, monkeypatch: pytest.MonkeyPatch, closing: bool
) -> None:
    held: list[TurnContext] = []

    def close(ctx: TurnContext) -> None:
        held.append(ctx)
        if closing:
            ctx.slot.begin_close()
        chat_handlers._reject_pending_approvals(ctx.slot)

    await run_turn(
        _own_turn(
            events=[_ask(), _click_later(20, Do(close)), _DONE],
            then=_own_turn(events=[Wait(30), _DONE], user_row=False),
        )
    )
    [ctx] = held
    again = _ChatSlot(ctx.slot.key)
    notes.adopt(ctx.state, again, effective_session_key(ctx.slot))
    assert [approval_news._CHAT_CLOSED] * closing == again._pending_subagent_failures


@pytest.mark.asyncio
async def test_nothing_is_kept_of_a_closed_private_chat(home: Path) -> None:
    slot = _ChatSlot("chat-1")
    slot.memory_mode = "incognito"
    state = _state(home, slot)
    approval_news.tell_closed_chat(state, slot)
    assert not getattr(state, "owner_action_held_notes", None)


# ── the card that waits to start a sub-agent ──
#
# The run behind it started nothing and has no record on disk, so only the stop can tell.

_TASK = "compute 13*3"


class _Runs:
    """The runs that wait for their start approval, as the manager holds them."""

    def __init__(self, *runs: SubagentInfo) -> None:
        self._agents = {run.id: run for run in runs}
        self._tasks = {run.id: asyncio.ensure_future(asyncio.Event().wait()) for run in runs}

    def _cancel_task_intentionally(self, task: Any, info: Any, *, reason: str) -> None:
        assert info.reaped, "without a mark the manager starts the run again"
        task.cancel()


def _run(run_id: str = "a1", parent: str = "dashboard:chat-1", **fields: Any) -> SubagentInfo:
    """A run whose start card is open, asked for by the chat's own turn."""
    run = SubagentInfo(id=run_id, task=_TASK, parent_session_key=parent, **fields)
    run._awaiting_approval = run._deny_follows_chat_mode = True
    return run


def _stopping(home: Path, runs: _Runs, *slots: Any) -> Any:
    state = _state(home, *slots)
    state.subagents = runs
    return state


@pytest.mark.usefixtures("healthy_host_memory")
@pytest.mark.asyncio
async def test_a_stop_ends_the_wait_and_a_later_yes_starts_nothing(
    home: Path,
) -> None:
    """On the real manager: the parent gets the row, and no report of the run."""
    approval, reports, slot = _ParkedApproval(), [], _ChatSlot("chat-1")

    async def report(info: Any) -> None:
        reports.append(info)

    manager = _manager(approval, on_done=report)
    try:
        run = manager.spawn(_TASK, parent_session_key="dashboard:chat-1")
        task = manager._tasks[run.id]
        await async_wait_until(lambda: approval.calls or task.done(), describe=lambda: run.error)
        assert approval.calls, run.error
        store = manager._admission.taskq_store()
        assert await store.run(store.state_of, run.id) == taskq.STARTING
        await approval_news.record_stop(_stopping(home, manager, slot), restart=True)
        approval.gate.set()
        await asyncio.wait({task}, timeout=30)
        assert task.cancelled() and run._exec_started is None and reports == []
        # The next start does not take it for a run that may have run.
        assert await store.run(store.state_of, run.id) == taskq.CANCELLED
        [row] = _notices(slot)
        assert row == (
            '⚠ The approval card for "Start sub-agent: compute 13*3" closed when Kiro Crew '
            "restarted. It did not run. Ask again to run it."
        )
    finally:
        await _drain(manager, approval)


@pytest.mark.usefixtures("healthy_host_memory")
@pytest.mark.asyncio
async def test_a_start_whose_queue_row_was_not_cancelled_is_not_told(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The next start settles that row as unknown, so the chat may not say "never started"."""
    approval, slot = _ParkedApproval(), _ChatSlot("chat-1")
    manager = _manager(approval)
    try:
        for task in "ab":
            manager.spawn(task, parent_session_key="dashboard:chat-1")
        await async_wait_until(
            lambda: len(approval.calls) == 2, describe=lambda: str(manager._agents)
        )
        runs = sorted(manager._agents.values(), key=lambda run: run.task)
        store = manager._admission.taskq_store()
        cancel = store.cancel

        def locked_for_the_second(run_id: str, **fields: Any) -> Any:
            if run_id == runs[1].id:
                raise taskq.TaskStoreUnavailable("task cancel failed: database is locked")
            return cancel(run_id, **fields)

        monkeypatch.setattr(store, "cancel", locked_for_the_second)
        await approval_news.record_stop(_stopping(home, manager, slot), restart=True)
        states = [await store.run(store.state_of, run.id) for run in runs]
        assert states == [taskq.CANCELLED, taskq.STARTING]
        [row] = _notices(slot)
        assert "Start sub-agent: a" in row
    finally:
        await _drain(manager, approval)


@pytest.mark.asyncio
@pytest.mark.parametrize("restart", [True, False], ids=["restart", "stop"])
async def test_the_next_prompt_says_that_the_sub_agent_never_started(
    home: Path, prompts: list, restart: bool
) -> None:
    slot = _ChatSlot("chat-1")
    _open_card(slot)
    state = _stopping(home, _Runs(_run("a1"), _run("b2")), slot)
    await interrupted_job_turns.record_stop(state, restart=restart)
    assert len(_notices(slot)) == 3, "the tool's card and both starts"

    fresh = _ChatSlot("chat-1")
    await _next_start(home, fresh)
    _tool, *notes = fresh._pending_subagent_failures
    assert prompts == [] and len(notes) == 2
    for run_id, note in zip(("a1", "b2"), notes):
        assert f"spawn_run({_TASK})\nThe sub-agent {run_id} never started" in note


@pytest.mark.asyncio
@pytest.mark.parametrize("tools_card", [False, True], ids=["start", "start-and-tool"])
async def test_a_workers_conductor_hears_once_that_the_start_card_closed(
    home: Path, monkeypatch: pytest.MonkeyPatch, tools_card: bool
) -> None:
    _conducted(monkeypatch, "chat-1", "chat-c")
    worker, conductor = _ChatSlot("chat-1"), _ChatSlot("chat-c")
    if tools_card:
        _open_card(worker)
    await approval_news.record_stop(_stopping(home, _Runs(_run()), worker, conductor), restart=True)
    [row] = _notices(conductor)
    assert "closed when Kiro Crew restarted" in row and _TASK not in row
    [note] = conductor._pending_subagent_failures
    assert "chat-1" in note and _TASK not in note


@pytest.mark.asyncio
async def test_a_conductor_gets_a_row_for_each_of_two_workers_with_one_title(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.dashboard.session_control_parts import crew_filing

    keys = ("chat-1", "chat-2")
    _workers(monkeypatch, *keys)
    parents = {key: {"slot": "chat-c", "key": "chat-c"} for key in keys}
    monkeypatch.setattr(crew_filing, "_frame_parents", lambda _state: parents)
    workers, conductor = [_ChatSlot(key) for key in keys], _ChatSlot("chat-c")
    for worker in workers:
        worker.title = "Same title"
    runs = _Runs(*(_run(f"run-{key}", f"dashboard:{key}") for key in keys))
    await approval_news.record_stop(_stopping(home, runs, *workers, conductor), restart=True)
    rows = _notices(conductor)
    assert len(rows) == 2 and all("Same title" in row for row in rows)


@pytest.mark.asyncio
@pytest.mark.parametrize("own", [True, False], ids=["own-turn", "another-senders"])
async def test_a_worker_gets_a_turn_only_for_a_start_its_own_turn_asked_for(
    home: Path, prompts: list, monkeypatch: pytest.MonkeyPatch, own: bool
) -> None:
    """Whose turn asked is not known otherwise, so the worker reads an unnamed note."""
    _workers(monkeypatch, "chat-1")
    run = _run()
    run._deny_follows_chat_mode = own
    slot = _ChatSlot("chat-1")
    await approval_news.record_stop(_stopping(home, _Runs(run), slot), restart=True)
    assert "Ask again" not in _notices(slot)[0]
    fresh = _ChatSlot("chat-1")
    await _next_start(home, fresh)
    assert [_TASK in sent["text"] for sent in prompts] == ([True] if own else [])
    assert [_TASK in note for note in fresh._pending_subagent_failures] == ([] if own else [False])


@pytest.mark.asyncio
async def test_under_shared_crew_the_note_does_not_name_the_start(
    home: Path, prompts: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(deny_override, "_crew_is_owners_alone", lambda: False)
    _workers(monkeypatch, "chat-1")
    state = _stopping(home, _Runs(_run()), _ChatSlot("chat-1"))
    await approval_news.record_stop(state, restart=True)
    fresh = _ChatSlot("chat-1")
    await _next_start(home, fresh)
    [note] = fresh._pending_subagent_failures
    assert prompts == [] and _TASK not in note and "did not run" in note


@pytest.mark.asyncio
async def test_a_start_a_sub_agent_asked_for_is_a_row_in_the_chat_and_no_note(
    home: Path,
) -> None:
    """The chat's agent did not make that call; the sub-agent that did ends with the stop."""
    nested = _run(parent="subagent:p1", root_session_key="dashboard:chat-1", depth=2)
    slot = _ChatSlot("chat-1")
    await approval_news.record_stop(_stopping(home, _Runs(nested), slot), restart=True)
    assert len(_notices(slot)) == 1
    fresh = _ChatSlot("chat-1")
    await _next_start(home, fresh)
    assert not fresh._pending_subagent_failures


@pytest.mark.asyncio
async def test_a_conversation_no_tab_shows_reads_it_at_its_next_turn(
    home: Path,
) -> None:
    state = _stopping(home, _Runs(_run(parent="telegram:42")))
    await approval_news.record_stop(state, restart=True)
    started = await _next_start(home)
    [note] = started.owner_action_held_notes["telegram:42"]
    assert "never started" in note


@pytest.mark.asyncio
async def test_a_start_that_saves_nothing_is_not_written_down(home: Path) -> None:
    slot = _ChatSlot("chat-1")
    runs = _Runs(_run(memory_mode="incognito"), _run("b2", "telegram:42", memory_mode="incognito"))
    await approval_news.record_stop(_stopping(home, runs, slot), restart=True)
    fresh = _ChatSlot("chat-1")
    started = await _next_start(home, fresh)
    assert not getattr(started, "owner_action_held_notes", None)
    assert [_TASK in note for note in fresh._pending_subagent_failures] == [False]


@pytest.mark.asyncio
async def test_a_run_that_started_keeps_the_restarts_own_handling(home: Path) -> None:
    """It waits for a tool's approval: the next start resumes it, or says that it was lost."""
    run, slot = _run(), _ChatSlot("chat-1")
    run._exec_started = 1.0
    runs = _Runs(run)
    await approval_news.record_stop(_stopping(home, runs, slot), restart=True)
    assert not runs._tasks[run.id].cancelling() and not run.reaped and _notices(slot) == []
    runs._tasks[run.id].cancel()


# ── background jobs across a crash ──


def _run_job(state: Any, slot: Any, monkeypatch: pytest.MonkeyPatch) -> Callable[[], object]:
    """A job of *slot* that runs now, as KAS reports it; the returned call ends it."""
    from kiro_crew.agent_sdk import background_tasks as bt
    from kiro_crew.dashboard import background_tasks as dash_bt

    monkeypatch.setattr(bt, "provider_session", lambda provider: (provider, bt.BACKEND_KAS))
    monkeypatch.setattr(bt.STORE, "_global", [dash_bt._on_any_change(state)])
    state.broadcast_ws = lambda *_args: None
    sid = f"crash-sid-{slot.key}"
    dash_bt.watch(state, slot, sid)
    bt.STORE.upsert(sid, bt.BACKEND_KAS, "j", status=bt.STATUS_RUNNING, description="tests")
    return lambda: bt.STORE.end_running(sid, bt.STATUS_COMPLETED)


async def _written(state: Any) -> None:
    while tasks := [t for t in state._background_tasks if t.get_name() == "open-cards-record"]:
        await asyncio.wait_for(asyncio.gather(*tasks), 30)
        await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_a_crash_with_a_running_job_leaves_one_row_and_starts_no_turn(
    home: Path, prompts: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The start of the job alone keeps it: a crash runs no stop."""
    from kiro_crew.agent_sdk import background_tasks as bt

    _conducted(monkeypatch, "chat-1", "chat-c")
    slot = _ChatSlot("chat-1")
    state = await _next_start(home, slot, _ChatSlot("chat-2"), _ChatSlot("chat-c"))
    end = _run_job(state, slot, monkeypatch)
    await _written(state)
    bt.STORE._global.clear()  # The process died: nothing hears the job end.
    end()

    worker, other, conductor = fresh = [_ChatSlot(k) for k in ("chat-1", "chat-2", "chat-c")]
    await _start_after_crash(home, *fresh)
    [row] = _notices(worker)
    assert "how the 1 background job(s) of this chat ended" in row
    assert "does not go on by itself; send a message to go on" in row
    assert not worker._pending_subagent_failures, "KAS tells the chat's own agent"
    assert not _notices(other) and not other._pending_subagent_failures
    [row], [note] = _notices(conductor), conductor._pending_subagent_failures
    assert "had background jobs running" in row and "worker session chat-1" in note
    assert prompts == [], "after a crash no chat goes on by itself"
    # A stop before the conductor's next prompt keeps the note.
    await approval_news.record_stop(_state(home, conductor), restart=False)
    again = [_ChatSlot(k) for k in ("chat-1", "chat-c")]
    await _start_after_crash(home, *again)
    assert not _notices(again[0]) and not _notices(again[1]), "told once"
    assert again[1]._pending_subagent_failures == [note]


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["ended", "incognito", "stop", "crew-stop"])
async def test_a_job_nobody_is_to_hear_of_after_a_crash_is_not_kept(
    home: Path, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    from kiro_crew.agent_sdk import background_tasks as bt
    from kiro_crew.dashboard import background_tasks as dash_bt

    slot = _ChatSlot("chat-1")
    slot.memory_mode = "incognito" if why == "incognito" else "persistent"
    state = await _next_start(home, slot)
    end = _run_job(state, slot, monkeypatch)
    await _written(state)
    path = kept_grants.kept_dir() / kept_grants.OPEN_CARDS_RECORD
    assert path.exists() is (why != "incognito")
    if why == "ended":
        end()
    elif why == "stop":
        await approval_news.record_stop(state, restart=False)
    elif why == "crew-stop":
        [job] = bt.STORE.running("crash-sid-chat-1")
        dash_bt.crew_stopped(state, "crash-sid-chat-1", job, bt.STOP_MEMORY_WATCHDOG, "told")
    await _written(state)
    assert not path.exists()
    end()


@pytest.mark.asyncio
@pytest.mark.parametrize("to", ["chat-b", ""])
async def test_after_a_move_in_the_tree_a_crash_is_not_told_to_the_conductor_before(
    home: Path, monkeypatch: pytest.MonkeyPatch, to: str
) -> None:
    """Every move settles this future: a takeover, a handover, and a worker's own release,
    which writes no row in its chat."""
    from kiro_crew.agent_sdk import background_tasks as bt
    from kiro_crew.dashboard.session_control_parts import crew_filing, session_tree

    slots = [_ChatSlot(key) for key in ("chat-1", "chat-a", "chat-b")]
    _conducted(monkeypatch, "chat-1", "chat-a")
    state = await _next_start(home, *slots)
    end = _run_job(state, slots[0], monkeypatch)
    await _written(state)
    settled, landed = session_tree._tree_append_waiter(state, "chat-1")
    parents = {"chat-1": {"slot": to, "key": to}} if to else {}
    monkeypatch.setattr(crew_filing, "_frame_parents", lambda _state: parents)
    settled(True)
    await landed
    await asyncio.sleep(0)
    await _written(state)
    bt.STORE._global.clear()
    end()

    worker, before, now = fresh = [_ChatSlot(slot.key) for slot in slots]
    await _start_after_crash(home, *fresh)
    assert len(_notices(worker)) == 1
    assert not _notices(before) and not before._pending_subagent_failures
    told = 1 if to else 0
    assert len(_notices(now)) == told and len(now._pending_subagent_failures) == told
