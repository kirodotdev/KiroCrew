"""What a fast desktop run costs the chat's file, and what the file keeps of it.

``test_turn_saves_only_append.py`` holds the rule for the agent's turns: they only append. A fast
run keeps what it did for the agent on the file's first line (rule 4 of
``rfc-chat-turn-state-file.md``: what the agent would do again is never left to a file that can be
lost), so it replaces the file once, after its last step. Before that it saves as an agent's turn
does: it appends, except where any turn would write the whole file, as for the chat's first save
since the gateway started. One case is a run's own: where the five-second save had the request
already, the run's mark on that row replaces the file once more, before the first act.

Real turn runner, queue hand-off and slot save on a real ``ConversationLog``; only ``loop.run`` is
a stand-in.
"""

from __future__ import annotations

import asyncio
import contextlib
from types import SimpleNamespace
from typing import Any

import pytest
from chat_test_helpers import run_as_slot_task
from test_desktop_run_turn import IN_FRONT, PERSON, armed, held, idle, runs  # noqa: F401
from test_turn_saves_only_append import _says, chat, copies, judged  # noqa: F401

from kiro_crew import gateway_shutdown_budget, shutdown_event
from kiro_crew.computer_use.desktop_agent import hold, loop
from kiro_crew.context import ContextBuilder
from kiro_crew.dashboard import (
    chat_runner,
    desktop_run,
    display_verdicts,
    restart_resume,
)
from kiro_crew.dashboard.chat_persistence import wait_for_unwinding_turns
from kiro_crew.dashboard.handlers import computer_use_desktop_agent as panel
from kiro_crew.dashboard.state import SlotOrigin, row_mid
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until


class Listing:
    """Stands where the panel's list of the apps does."""

    def begin(self, *_listed: object) -> None:
        pass


async def _saved(chat: Any) -> None:  # noqa: F811
    """The save that comes by itself while nothing runs."""
    if chat.slot._dirty:
        assert await asyncio.to_thread(chat.state.flush_slot_now, chat.slot)


async def _quick(chat: Any, n: int) -> None:  # noqa: F811
    """The person asks the panel for *n* plus 30, and a fast run does it."""
    slot, text, send_id = chat.slot, f"{n} plus 30", f"desktop-{n}"
    slot._origin = SlotOrigin.DESKTOP_AGENT
    agent: Any = panel.DesktopAgent(chat.state)
    agent.read_facts = lambda: panel.Facts(computer_use_on=True)
    agent.apps = Listing()
    slot._desktop_ask = desktop_run.Ask(
        agent,
        send_id=send_id,
        seen=(hold.get_hold().snapshot().stops, 0),
        at=asyncio.get_running_loop().time(),
        front=IN_FRONT,
    )
    row = slot.append("user", text, "msg msg-u", meta={"human": True, "sendId": send_id})
    await run_as_slot_task(
        slot, chat_runner._run_chat(chat.state, slot, text, _current_message=row, **PERSON)
    )
    await _saved(chat)


@pytest.mark.asyncio
async def test_the_file_is_replaced_once_and_not_before_the_last_step(
    chat, copies, held, armed, runs  # noqa: F811
) -> None:
    await chat.turn("one", _says("first"))
    await _quick(chat, 1)
    await _quick(chat, 2)
    copies.clear()
    at_the_steps: "list[int]" = []

    async def steps(env: Any) -> None:
        await asyncio.wait({env.marked})
        at_the_steps.append(len(copies))

    runs.act = steps
    await _quick(chat, 3)
    assert (at_the_steps, len(copies)) == ([0], 1)
    assert [row for row in chat.rows() if row[0] == "user"][-1] == ("user", "3 plus 30")
    assert chat.ends()[-3:] == ['Done in Calculator. It shows "42".'] * 3


@pytest.mark.asyncio
async def test_a_request_that_the_agent_takes_over_after_a_step_is_not_cited_as_an_older_one(
    chat, held, armed, runs  # noqa: F811
) -> None:
    """The first prompt of a chat cites what its file has, and by then that is this request."""
    chat.state.context_builder = ContextBuilder(conversation_log=chat.state.conversation_log)

    async def one_step(env: Any) -> None:
        await asyncio.wait({env.marked})
        env.step_ended(env.step_started("computer_click", {"app": "Calculator"}), error="No.")
        await _saved(chat)
        assert [role for role, _text in chat.rows()] == ["user", "tool"]

    runs.act = one_step
    runs.outcome = loop.Outcome(loop.HANDOVER, "refused", "Calculator")
    chat.answers.append(_says("from the agent"))
    await _quick(chat, 1)
    prompt = str(chat.engine.stream.call_args_list[-1].args[0])
    assert "1 plus 30" in prompt and "## Recent Session Context" not in prompt


@pytest.mark.asyncio
async def test_a_run_has_only_its_own_rows_judged_for_display(
    chat, judged, held, armed, runs  # noqa: F811
) -> None:
    """However long the chat is, the end of a run does not wait for that."""
    await chat.turn("one", _says("first"))
    for n in range(40):
        chat.slot.append("assistant", f"answer {n}", "msg msg-a")
    await _saved(chat)
    for n in (1, 2, 3):
        await asyncio.to_thread(display_verdicts.drain_for_tests)
        judged.clear()
        await _quick(chat, n)
    await asyncio.to_thread(display_verdicts.drain_for_tests)
    assert sum(judged) == 2  # what the person asked, and the answer


@pytest.mark.asyncio
async def test_what_runs_did_is_told_after_a_restart_and_only_once(
    chat, held, armed, runs  # noqa: F811
) -> None:
    chat.state.context_builder = ContextBuilder()
    await chat.turn("one", _says("first"))
    for n in (1, 2):
        await _quick(chat, n)
    kept = chat.after_a_restart()._desktop_run
    told = [entry["content"] for entry in kept]
    assert ["1 plus 30" in told[0], "2 plus 30" in told[1]] == [True, True]
    asked = [row_mid(row) for row in chat.slot.messages if row["role"] == "user"][-2:]
    assert [entry["mid"] for entry in kept] == asked and None not in asked

    chat.state._slots["chat-1"] = chat.slot
    await chat.turn("two", _says("second"))  # its prompt carries them
    await _saved(chat)
    assert chat.after_a_restart()._desktop_run == ()


@pytest.mark.asyncio
async def test_a_planned_restart_lets_a_run_end_that_is_nearly_done(
    chat, held, armed, runs, monkeypatch  # noqa: F811
) -> None:
    """Most take less than the gateway waits, and one that is cut leaves the rest undone."""
    monkeypatch.setattr(
        gateway_shutdown_budget, "DASHBOARD_TURN_UNWIND_SECS", FALLBACK_TIMEOUT_SECS
    )
    waits: "list[asyncio.Task[None]]" = []

    async def works(env: Any) -> None:
        await asyncio.wait({env.marked})
        monkeypatch.setattr(chat.state.sessions, "final_drain_started", True, raising=False)
        waits.append(asyncio.create_task(wait_for_unwinding_turns(chat.state)))
        for _ in range(20):
            await asyncio.sleep(0)  # a cut would come here

    runs.act = works
    await _quick(chat, 1)
    await asyncio.wait_for(waits[0], timeout=FALLBACK_TIMEOUT_SECS)
    [entry] = chat.after_a_restart()._desktop_run
    assert "1 plus 30" in entry["content"] and not entry["content"].endswith(desktop_run._CUT)


@pytest.mark.asyncio
async def test_a_planned_restart_keeps_what_a_run_had_done(
    chat, held, armed, runs, monkeypatch  # noqa: F811
) -> None:
    """One that takes longer has no agent session that ends as the gateway closes them, and the
    restart ends the process with it. It is over, and what it did is on disk, before the restart
    goes on. The agent that goes on must not do again what was done. A turn of the agent's in
    another chat is left to end by itself."""
    last, waits = FALLBACK_TIMEOUT_SECS, asyncio.wait

    async def hurried(tasks: Any, *, timeout: "float | None" = None, **how: Any) -> Any:
        """The wait before the cut is over at once."""
        if timeout == 3 * last:
            return await waits(tasks, timeout=0, **how)
        return await waits(tasks, timeout=timeout, **how)

    unwind = 4 * last
    monkeypatch.setattr(
        gateway_shutdown_budget,
        "DASHBOARD_TURN_UNWIND_SECS",
        unwind,  # flake-ok: a limit that no run of this test comes near
    )
    monkeypatch.setattr(asyncio, "wait", hurried)
    await chat.turn("one", _says("first"))
    cut: "list[asyncio.Task[None]]" = []
    kept: "list[Any]" = []
    closed = asyncio.Event()
    agents_turn = asyncio.create_task(closed.wait())

    async def works(env: Any) -> None:
        await asyncio.wait({env.marked})
        monkeypatch.setattr(chat.state.sessions, "final_drain_started", True, raising=False)
        monkeypatch.setitem(chat.state._slots, "chat-2", SimpleNamespace(task=agents_turn))
        cut.append(asyncio.create_task(wait_for_unwinding_turns(chat.state)))
        cut[0].add_done_callback(lambda _: kept.extend(chat.after_a_restart()._desktop_run))
        try:
            await async_wait_until(lambda: False)
        except asyncio.CancelledError:
            del chat.state._slots["chat-2"]
            closed.set()
            env.stopped(loop.Outcome(loop.STOPPED, app="Calculator", done=("Pressed 1",)))
            raise

    runs.act = works
    with contextlib.suppress(asyncio.CancelledError):
        await _quick(chat, 1)
    await asyncio.wait_for(cut[0], timeout=FALLBACK_TIMEOUT_SECS)
    assert await asyncio.wait_for(agents_turn, timeout=FALLBACK_TIMEOUT_SECS)
    await asyncio.sleep(0)
    [entry] = kept
    assert "Pressed 1" in entry["content"] and entry["content"].endswith(desktop_run._CUT)
    assert not desktop_run._AT_WORK


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "refused, told",
    [
        (loop.Outcome(loop.HANDOVER, app="Calculator", done=("Pressed 1",)), "Pressed 1"),
        (loop.Outcome(loop.UNFIT, loop.WHY_REFUSED, "Calculator"), "1 plus 30"),
    ],
    ids=["after an act", "before the first one"],
)
async def test_a_run_that_the_closing_gateway_refuses_is_kept_as_one_that_was_cut(
    chat, held, armed, runs, refused: loop.Outcome, told: str  # noqa: F811
) -> None:
    """A signal refuses its next call before anything waits for the turns. No agent can go on with
    it any more, and the one of the next start is told what was done, and that alone."""
    await chat.turn("one", _says("first"))
    asked = chat.engine.stream.call_count
    chat.answers.append(_says("from the agent"))

    async def works(env: Any) -> None:
        await asyncio.wait({env.marked})
        shutdown_event.set()

    runs.act = works
    runs.outcome = refused
    try:
        with pytest.raises(asyncio.CancelledError):
            await _quick(chat, 1)
    finally:
        shutdown_event.clear()
    [entry] = chat.after_a_restart()._desktop_run
    assert told in entry["content"] and entry["content"].endswith(desktop_run._CUT)
    assert chat.engine.stream.call_count == asked


@pytest.mark.asyncio
async def test_what_was_none_for_a_run_is_the_agents_also_while_the_gateway_closes(
    chat, held, armed, runs  # noqa: F811
) -> None:
    """Nothing was refused: the answers only said that it is a question. It gets its answer as in
    any other turn."""
    await chat.turn("one", _says("first"))
    chat.answers.append(_says("from the agent"))

    async def works(env: Any) -> None:
        await asyncio.wait({env.marked})
        shutdown_event.set()

    runs.act = works
    runs.outcome = loop.Outcome(loop.UNFIT, "asks", "Calculator")
    try:
        await _quick(chat, 1)
    finally:
        shutdown_event.clear()
    after = chat.after_a_restart()
    assert after.messages[-1]["content"] == "from the agent" and after._desktop_run == ()


@pytest.mark.asyncio
@pytest.mark.parametrize("who", ["the gateway closes", "the person stops it"])
@pytest.mark.parametrize("kind", [loop.DONE, loop.HANDOVER])
async def test_what_a_run_did_is_kept_when_it_is_ended_in_its_last_step(
    chat, held, armed, runs, monkeypatch, who: str, kind: str  # noqa: F811
) -> None:
    await chat.turn("one", _says("first"))

    async def works(env: Any) -> None:
        await asyncio.wait({env.marked})
        closes = who == "the gateway closes"
        monkeypatch.setattr(chat.state.sessions, "final_drain_started", closes, raising=False)
        # The run returns in this step, and its turn is ended in the next one.
        asyncio.get_running_loop().call_soon(chat.slot.task.cancel)

    runs.act = works
    runs.outcome = loop.Outcome(kind, app="Calculator", done=("Pressed 1",))
    with contextlib.suppress(asyncio.CancelledError):
        await _quick(chat, 1)
    [entry] = chat.slot._desktop_run
    assert "Pressed 1" in entry["content"]


@pytest.mark.asyncio
async def test_no_run_begins_once_the_gateway_closes(
    chat, held, armed, runs, monkeypatch  # noqa: F811
) -> None:
    """The page answers until the restart, and what ends the runs has been there by then."""
    await chat.turn("one", _says("first"))
    chat.answers.append(_says("from the agent"))
    monkeypatch.setattr(chat.state.sessions, "final_drain_started", True, raising=False)
    with contextlib.suppress(asyncio.CancelledError):
        await _quick(chat, 1)
    assert not runs.given and not desktop_run._AT_WORK


@pytest.mark.asyncio
async def test_a_restart_that_goes_on_with_a_chat_by_itself_is_not_told_to_leave_the_run(
    chat, held, armed, runs  # noqa: F811
) -> None:
    """A planned restart goes on with each chat that it cut. What that turn is told of the run
    must not say the opposite of its own words."""
    chat.state.context_builder = ContextBuilder()
    await chat.turn("one", _says("first"))

    async def cut(env: Any) -> None:
        await asyncio.wait({env.marked})
        await restart_resume.record_running_slots(chat.state)
        shutdown_event.set()
        env.stopped(loop.Outcome(loop.STOPPED, app="Calculator", done=("Pressed 1",)))
        raise asyncio.CancelledError

    runs.act = cut
    try:
        with contextlib.suppress(asyncio.CancelledError):
            await _quick(chat, 1)
    finally:
        shutdown_event.clear()
    await asyncio.to_thread(chat.state.flush_slot_now, chat.slot)
    chat.slot = chat.after_a_restart()
    chat.state._slots["chat-1"] = chat.slot
    chat.slot._titled = True
    asked = chat.engine.stream.call_count
    chat.answers.append(_says("went on"))

    await restart_resume.resume_after_restart(chat.state)
    await async_wait_until(
        lambda: any(row["content"] == "went on" for row in chat.slot.messages),
    )
    assert chat.engine.stream.call_count == asked + 1
    prompt = str(chat.engine.stream.call_args_list[-1].args[0])
    assert "Pressed 1" in prompt and "is now continued automatically" in prompt
    [ending] = [line for line in prompt.splitlines() if "The app restarted and cut it" in line]
    assert "or the message below goes on with it" in ending
