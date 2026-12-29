"""A late yes to "create this file", when a file was made there while the card waited.

The card said that the file is new. Before this, the agent was told to make the same call,
and the write took the place of what the person had put there.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from chat_test_helpers import _make_state
from test_deferred_approvals import _click, _click_later, _own_turn, _yes, prompts  # noqa: F401
from turn_harness import Do, run_turn

from kiro_crew import deny_notice, platform_compat
from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_PERMISSION_REQUEST,
    EVENT_TEXT_CHUNK,
    STOP_REASON_END_TURN,
    AcpEvent,
)
from kiro_crew.dashboard import chat_runner, deferred_approvals
from kiro_crew.dashboard.approval_opener import OpenerMarks
from kiro_crew.dashboard.chat_turn import approval_defer
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.late_approvals import ApprovalDeferred, LateApprovals
from kiro_crew.testing.synthetic_credentials import github_classic
from kiro_crew.testing.wait import async_wait_until, await_until

_DONE = AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN)
_TOLD = "Read this first."


@pytest.fixture(name="real_look", autouse=True)
def _looks_at_once(_floor_monkeypatch: pytest.MonkeyPatch) -> Any:
    """The look for new files ends as it starts: no answer here races its thread."""
    real = deferred_approvals.look_for_new_files
    _floor_monkeypatch.setattr(
        deferred_approvals,
        "look_for_new_files",
        lambda event, client: deferred_approvals.files_it_creates(event, client),
    )
    return real


def _write(path: str, request_id: str = "req-1", raw: Any = None) -> AcpEvent:
    return AcpEvent(
        kind=EVENT_PERMISSION_REQUEST,
        request_id=request_id,
        title="Write File",
        tool_kind="edit",
        tool_name="fs_write",
        tool_input=path,
        raw_tool_params=raw or {"path": path, "text": "the agent's"},
        raw_params_trusted=True,
        child_calls_marked=True,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("made", [True, False], ids=["made meanwhile", "still absent"])
async def test_a_chats_late_yes_says_that_the_file_is_there_now(
    tmp_path: Path, prompts: list, made: bool  # noqa: F811
) -> None:
    file = tmp_path / "notes.txt"
    person_writes = Do(lambda _ctx: file.write_text("the person's") and None if made else None)
    record = await run_turn(
        _own_turn(
            events=[
                _write(str(file)),
                _click_later(20, person_writes),
                _click_later(25, _click()),
                _DONE,
            ],
            # The person, once asked, may still want it: their yes is not taken back.
            then=_own_turn(
                events=[
                    # As at the end of the turn that told: the reply is the next one.
                    Do(lambda ctx: deferred_approvals.note_heard(ctx.slot, prompts[0][1])),
                    _write(str(file), "req-2"),
                    _DONE,
                ],
                user_row=False,
            ),
        )
    )
    [(_kind, text)] = prompts
    assert (_TOLD in text and str(file) in text.split(_TOLD)[1]) is made
    assert record.then is not None
    assert [call.args[0] for call in record.then.calls("approve_tool")] == ["req-2"]


def _held(slot: _ChatSlot, **state: Any) -> Any:
    yes = dataclasses.replace(_yes(), unheard="news", **state)
    deferred_approvals.keep_late_answer(slot, "k", yes)
    return yes


def test_the_yes_is_used_only_by_an_agent_that_heard_of_the_file() -> None:
    slot = _ChatSlot("chat-1")
    yes = _held(slot, passing=True)
    assert deferred_approvals.is_waiting(slot, "k"), "put off, with no new card"
    yes.passing = False
    # Behind what already waits: another turn, or all of it while the crew is paused.
    slot.queue_append("do it again")
    slot.queue_append("news")
    deferred_approvals.note_heard(slot, "do it again")
    assert deferred_approvals.is_waiting(slot, "k")
    slot._queue.clear()
    deferred_approvals.note_heard(slot, "what else the prompt opens with\n\nnews")
    assert not deferred_approvals.is_waiting(slot, "k")
    assert deferred_approvals.take_late_answer(slot, "k") is yes


@pytest.mark.asyncio
@pytest.mark.parametrize("unread", [False, True], ids=["cancelled in the queue", "turn failed"])
async def test_the_agent_that_never_heard_is_told_once_and_gets_no_card(
    tmp_path: Path, prompts: list, unread: bool  # noqa: F811
) -> None:
    file = tmp_path / "notes.txt"
    calls = _own_turn(
        events=[_write(str(file), "req-2"), _write(str(file), "req-3"), _DONE], message="go on"
    )
    if unread:
        # The turn that opens with the news ends before the model reads it.
        def rename(ctx: Any) -> None:
            for kept in ctx.slot._late_answers.values():
                kept.unheard = "news"

        calls = _own_turn(
            events=[_DONE],
            message="news",
            setup=rename,
            allocation_error=RuntimeError("no session"),
            then=calls,
        )
    record = await run_turn(
        _own_turn(
            events=[
                _write(str(file)),
                _click_later(20, Do(lambda _ctx: file.write_text("the person's") and None)),
                _click_later(25, _click()),
                _DONE,
            ],
            # ``prompts`` takes what the chat is handed, as a person who cancels it does.
            then=calls,
        )
    )
    last = record.then if not unread else record.then and record.then.then
    assert last is not None
    # The one row is the yes that was used; no card waits for an answer.
    assert [json.loads(card["cls"])["resolved"] for card in last.approval_cards] == ["approved"]
    assert [call.args[0] for call in last.calls("reject_tool")] == ["req-2"]
    assert [call.args[0] for call in last.calls("approve_tool")] == ["req-3"]
    [notice] = [call.args[0] for call in last.calls("steer")]
    assert _TOLD in notice and str(file) in notice
    assert "card is still open" not in notice


@pytest.mark.parametrize("queued", [True, False])
def test_a_yes_past_its_hour_holds_nothing_back(queued: bool) -> None:
    slot = _ChatSlot("chat-1")
    _held(slot, passing=not queued, expires_at=platform_compat.deadline_now() - 1)
    if queued:
        slot.queue_append("news")
    assert not deferred_approvals.is_waiting(slot, "k"), "no card is open, so one is drawn"
    assert deferred_approvals.take_late_answer(slot, "k") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("read", [True, False])
async def test_a_turn_that_only_asks_lets_the_next_one_use_the_yes(read: bool) -> None:
    held: list[Any] = []
    await run_turn(
        _own_turn(
            events=[AcpEvent(kind=EVENT_TEXT_CHUNK, text="Shall I go on?"), _DONE],
            message="news",
            setup=lambda ctx: held.append(_held(ctx.slot)),
            allocation_error=None if read else RuntimeError("no session"),
        )
    )
    assert (held[0].unheard == "") is read


@pytest.mark.asyncio
async def test_the_yes_stays_held_as_it_is_passed_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The card's own turn still runs and would take a steer, which it may end without reading.
    steer = AsyncMock(return_value=True)
    monkeypatch.setattr(approval_defer, "steer_notice_into_refused_turn", steer)
    monkeypatch.setattr(approval_defer, "opener_of", lambda _slot, _turn: "")
    state = _make_state(tmp_path)
    slot = _ChatSlot("chat-1")
    state._slots[slot.key] = slot
    running: asyncio.Future[None] = asyncio.get_running_loop().create_future()
    queued = asyncio.ensure_future(asyncio.Event().wait())
    slot.task = running  # type: ignore[assignment]
    yes = _held(slot, passing=True)
    entry = MagicMock(key="k", asked_by=OpenerMarks(), saves_nothing=False)
    passing = asyncio.ensure_future(
        chat_runner._pass_on_answer(MagicMock(_over=False), state, slot, entry, yes, "news")
    )
    await asyncio.sleep(0)  # it waits for the running turn now
    slot.task = queued  # as ``_start_next_queued_turn``, inside the turn that ends
    running.set_result(None)
    await passing
    steer.assert_not_awaited()
    assert [item["content"] for item in slot._queue] == ["news"]
    assert deferred_approvals.is_waiting(slot, "k"), "the queued turn was not told"
    queued.cancel()


async def _late_yes(
    file: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[LateApprovals, AsyncMock, asyncio.Future[bool]]:
    """A sub-agent's card for *file*, whose turn went on; its answer is still to come."""
    monkeypatch.setattr(deferred_approvals, "APPROVAL_FOREGROUND_SECS", 0)
    answer: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
    asked = asyncio.Event()

    async def ask() -> bool:
        asked.set()
        return await answer

    late = LateApprovals(waiting=lambda _on: None, authority=lambda: "")
    client = AsyncMock()
    with pytest.raises(ApprovalDeferred):
        await late.ask(_write(str(file)), client, "card", ask, bool)
    await await_until(asked)
    return late, client, answer


@pytest.mark.asyncio
async def test_a_sub_agents_late_yes_says_it_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = tmp_path / "notes.txt"
    late, client, answer = await _late_yes(file, monkeypatch)
    # The prompt that runs would take a steer, which it may end without reading.
    steer = AsyncMock(return_value=True)
    monkeypatch.setattr(deny_notice, "steer_notice_into_refused_turn", steer)
    file.write_text("the person's")
    answer.set_result(True)
    await async_wait_until(late._to_tell)
    with pytest.raises(ApprovalDeferred):  # not used before it is told
        await late.ask(_write(str(file)), client, "card", AsyncMock(), bool)
    told = await late.next_prompt() or ""
    assert str(file) in told.split(_TOLD)[1]
    steer.assert_not_awaited()
    assert await late.next_prompt() is None, "told once"
    # The person's yes is still there for the same call.
    assert await late.ask(_write(str(file)), client, "card", AsyncMock(), bool) is True


@pytest.mark.asyncio
@pytest.mark.parametrize("ends", ["late", "with an error"])
async def test_the_look_for_the_file_holds_no_card_and_no_turn_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, real_look: Any, ends: str
) -> None:
    file = tmp_path / "notes.txt"
    may_look = threading.Event()

    def look(event: Any, client: Any) -> list[str]:
        assert may_look.wait(30)
        if ends == "late":
            return [str(file)]
        raise OSError("the share is gone")

    monkeypatch.setattr(deferred_approvals, "look_for_new_files", real_look)
    monkeypatch.setattr(deferred_approvals, "files_it_creates", look)
    try:
        # The card is drawn and the turn goes on, while the look still runs.
        late, client, answer = await _late_yes(file, monkeypatch)
        if ends == "late":
            answer.set_result(True)
            told = await late.next_prompt() or ""
            assert told and _TOLD not in told, "a yes waits for no look"
    finally:
        may_look.set()
    if ends != "late":
        file.write_text("the person's")
        answer.set_result(True)
        told = await late.next_prompt() or ""
        assert told and _TOLD not in told
        assert await late.ask(_write(str(file)), client, "card", AsyncMock(), bool) is True


@pytest.mark.asyncio
async def test_the_look_is_there_for_an_answer_that_comes_after_it(
    tmp_path: Path, real_look: Any
) -> None:
    creates = real_look(_write(str(tmp_path / "new.txt")), None)
    assert creates == [], "the caller goes on at once"
    await async_wait_until(lambda: bool(creates))
    assert creates == [str(tmp_path / "new.txt")]


@pytest.mark.parametrize(
    ("raw", "names"),
    [
        ({"path": "new.txt", "text": "x"}, ["new.txt"]),
        ({"file_path": "new.txt", "content": "x"}, ["new.txt"]),
        ({"command": "create", "path": "new.txt", "file_text": "x"}, ["new.txt"]),
        ({"patchText": "*** Begin Patch\n*** Add File: new.txt\n+x\n*** End Patch"}, ["new.txt"]),
        ({"path": "old.txt", "text": "x"}, []),
        ({"path": "new.txt", "oldStr": "a", "newStr": "b"}, []),
        ({"path": "new.txt"}, []),
        ({"command": "date >> new.txt"}, []),
    ],
)
def test_the_files_a_call_creates(tmp_path: Path, raw: dict[str, Any], names: list[str]) -> None:
    (tmp_path / "old.txt").write_text("there")
    client = SimpleNamespace(cwd=str(tmp_path))
    found = deferred_approvals.files_it_creates(_write("", raw=raw), client)
    assert found == [str(tmp_path / name) for name in names]


@pytest.mark.skipif(platform_compat.IS_WINDOWS, reason="a link needs a privilege there")
def test_a_link_that_leads_elsewhere_by_now_is_followed_again(tmp_path: Path) -> None:
    for folder in ("a", "b"):
        (tmp_path / folder).mkdir()
    (tmp_path / "b" / "new.txt").write_text("the person's")
    link = tmp_path / "link"
    link.symlink_to(tmp_path / "a")
    creates = deferred_approvals.files_it_creates(_write(str(link / "new.txt")), None)
    link.unlink()
    link.symlink_to(tmp_path / "b")
    assert deferred_approvals.files_made_since(creates) == [str(link / "new.txt")]


def test_a_long_patch_keeps_a_bounded_number_of_paths(tmp_path: Path) -> None:
    files = "".join(f"*** Add File: new{n}.txt\n+x\n" for n in range(500))
    event = _write("", raw={"patchText": f"*** Begin Patch\n{files}*** End Patch"})
    creates = deferred_approvals.files_it_creates(event, SimpleNamespace(cwd=str(tmp_path)))
    assert len(creates) == deferred_approvals._CREATES_MAX + 1
    # The rest was not looked at, and no file is said to be there.
    unseen = deferred_approvals.files_made_since(creates)
    assert unseen == [deferred_approvals._MORE_FILES]
    text = deferred_approvals.answer_text("Patch", True, made=unseen)
    assert _TOLD in text and "a file was made at" not in text
    (tmp_path / "new3.txt").write_text("the person's")
    made = deferred_approvals.files_made_since(creates)
    assert made == [creates[3], deferred_approvals._MORE_FILES]


def test_a_credential_in_a_path_is_not_told() -> None:
    token = github_classic()
    text = deferred_approvals.answer_text("Write File", True, made=[f"/w/{token}.txt"])
    assert _TOLD in text and token not in text


def test_a_path_the_file_gate_refuses_is_not_looked_at(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(chat_runner, "validate_file_path", lambda _path: None)
    assert deferred_approvals.files_it_creates(_write(str(tmp_path / "new.txt")), None) == []


def test_what_an_mcp_tool_writes_is_not_known(tmp_path: Path) -> None:
    event = _write(str(tmp_path / "new.txt"))
    event.mcp_server_name = "files"
    assert deferred_approvals.files_it_creates(event, None) == []
