"""How the person and the limits end a fast desktop run, and what is told of it then.

Stop wins over everything, at any moment. Pause takes nothing back that was done and lets nothing
more happen. While the person works in the same app the next step waits. The time, the steps and
the answers of a run have limits, and a call that is still on its way when it ends changes
nothing later. The fakes are those of ``desktop_fast_run_fakes``.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any, Callable

import pytest
from computer_use_api_helpers import home_fixture  # noqa: F401 -- requested by name
from desktop_fast_run_fakes import (  # noqa: F401 -- the fixtures are requested by name
    CALC,
    DESK,
    HALL_LAMP,
    IN_CALC,
    LONG_S,
    NEW_NOTE,
    NOTE,
    NOTES,
    OPEN_APPS,
    ROOMS,
    TWO_LIGHTS,
    Env,
    FakeMac,
    button,
    clock_fixture,
    held_fixture,
    judge_fixture,
    label,
    limits_fixture,
    mac_fixture,
    password_field,
    run_in_front,
    run_request,
    switch,
)

from kiro_crew.computer_use import desktop_agent, structured
from kiro_crew.computer_use.desktop_agent import decide
from kiro_crew.computer_use.desktop_agent import hold as hold_mod
from kiro_crew.computer_use.desktop_agent import loop
from kiro_crew.computer_use.desktop_agent.moves import AppName
from kiro_crew.computer_use.types import (
    ERROR_PREFIX,
    TOOL_CLICK,
    TOOL_END_TURN,
    TOOL_GET_STATE,
    TOOL_LAUNCH_APP,
    TRAIT_SELECTED,
)
from kiro_crew.testing.fake_computer_use import FakeNode
from kiro_crew.testing.wait import await_until, finished

#: Notes is there but does not run.
NOTES_CLOSED = (OPEN_APPS[0], AppName(NOTES.name))

#: Each way a step is made: one by one with a look after each, two with no look between them, and by
#: the words alone.
WAYS = pytest.mark.parametrize("request_", [IN_CALC, TWO_LIGHTS, HALL_LAMP])


async def _run(mac: FakeMac, request_: str, env: "Env | None" = None) -> loop.Outcome:
    """One run of *request_*: Rooms is in front for its own, and Calculator is named."""
    if request_ == IN_CALC:
        return await run_request(request_, env=env)
    return await run_in_front(mac, ROOMS, request_, env=env)


def _pause_and_resume(held: Any) -> None:
    held.pause()
    held.resume()


# ── Stop ──


@pytest.mark.asyncio
@WAYS
async def test_a_stop_during_a_step_is_the_end_after_that_step(
    mac, held, judge, request_: str
) -> None:
    """Also where the next one would follow at once, with no look between them."""
    mac.acted = held.stop
    outcome = await _run(mac, request_)
    assert (outcome.kind, len(mac.got), len(outcome.done)) == (loop.STOPPED, 1, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["stop", "computer_use_off"])
@pytest.mark.parametrize(
    ("kind", "at", "keys"),
    [("words", 1, ""), ("window", 1, ""), ("window", 3, "12"), ("window", 7, "12+30=")],
    ids=["the words", "the first plan", "in the middle", "is it done?"],
)
async def test_a_stop_during_any_question_ends_the_run_as_stopped(
    mac, held, judge, kind: str, at: int, keys: str, how: str
) -> None:
    def during(asked: str) -> None:
        if asked == kind and judge.kinds().count(kind) == at:
            getattr(held, how)()

    judge.during = during
    env = Env()
    outcome = await run_request(IN_CALC, env=env)
    assert (outcome.kind, outcome.result, mac.typed_keys) == (loop.STOPPED, "", keys)
    assert judge.kinds().count(kind) == at
    # No step was begun after it, so the chat shows none that was stopped.
    assert [tool for tool, _error in env.steps if tool == TOOL_CLICK] == [TOOL_CLICK] * len(keys)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "say",
    [{"tells": 0.1}, {"one": 0.05, "two": 0.95}, {"here": 0.05, "first": decide.NONE}],
    ids=["not for a run", "two fit", "not here"],
)
async def test_a_stop_wins_over_an_answer_that_is_the_agents(
    mac, held, judge, say: "dict[str, Any]"
) -> None:
    """The agent does not go on with what the person just stopped."""
    judge.say.update(say)
    when = "words" if "tells" in say else "window"
    judge.during = lambda kind: held.stop() if kind == when else None
    outcome = await run_request(IN_CALC)
    assert (outcome.kind, mac.acts()) == (loop.STOPPED, [])


@pytest.mark.asyncio
async def test_a_stop_wins_over_a_step_that_failed_and_still_says_what_may_have_happened(
    mac, held, judge
) -> None:
    mac.past_gate = lambda: setattr(mac, "force_error", "the app said no")
    mac.acted = held.stop
    outcome = await run_request(IN_CALC)
    assert (outcome.kind, outcome.done, outcome.maybe) == (loop.STOPPED, (), "Pressed 1.")


@pytest.mark.asyncio
async def test_a_newer_ask_does_not_keep_a_stopped_run_going(mac, held, judge) -> None:
    def stop_and_ask_again(kind: str) -> None:
        if mac.typed_keys == "1":
            held.stop()
            held.start_run(DESK)

    judge.during = stop_and_ask_again
    outcome = await run_request(IN_CALC)
    assert (outcome.kind, mac.typed_keys) == (loop.STOPPED, "1")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "gives_up",
    [lambda held: held.start_run("dashboard:chat-2-200"), lambda held: held.turn_ended(DESK)],
    ids=["another chat has it", "the turn is over"],
)
async def test_a_run_that_has_the_desktop_no_more_ends_as_stopped(
    mac, held, judge, gives_up: "Callable[[Any], Any]"
) -> None:
    """Its agent does not go on either."""
    judge.during = lambda kind: gives_up(held) if mac.typed_keys == "1" else None
    outcome = await run_request(IN_CALC)
    assert (outcome.kind, mac.typed_keys) == (loop.STOPPED, "1")


@pytest.mark.asyncio
async def test_a_cancelled_run_tells_what_was_done_and_lets_its_windows_go(
    mac, held, judge
) -> None:
    reached = asyncio.Event()

    def hangs(kind: str) -> None:
        if mac.typed_keys == "1":
            judge.holds["window"] = asyncio.Event()
            reached.set()

    judge.during = hangs
    env = Env()
    task = asyncio.ensure_future(run_request(IN_CALC, env=env))
    await await_until(reached, what="the question after the first key")
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await finished(task, "the cancelled run")
    assert [(told.kind, told.done) for told in env.cancelled] == [(loop.STOPPED, ("Pressed 1.",))]
    refused = await structured.call(
        TOOL_CLICK, {"app": "Calculator", "element_index": 2}, session_key=DESK
    )
    assert refused.ok is False


@pytest.mark.asyncio
async def test_a_stop_while_a_step_is_under_way_says_that_it_may_have_happened(
    mac, held, judge
) -> None:
    sent = asyncio.Event()

    class Hangs(Env):
        """The second key is pressed, and its answer never comes."""

        async def call(self, tool: str, args: Any, only: Any, leave: Any) -> structured.Result:
            result = await super().call(tool, args, only, leave)
            if tool == TOOL_CLICK and mac.typed_keys == "12":
                sent.set()
                await asyncio.Event().wait()
            return result

    env = Hangs()
    task = asyncio.ensure_future(run_request(IN_CALC, env=env))
    await await_until(sent, what="the second key")
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await finished(task, "the cancelled run")
    [told] = env.cancelled
    assert (told.kind, told.done, told.maybe) == (loop.STOPPED, ("Pressed 1.",), "Pressed 2.")
    assert env.steps[-1] == [TOOL_CLICK, loop.ROW_MAYBE]


@pytest.mark.asyncio
async def test_a_stop_while_the_windows_are_let_go_still_tells_what_was_done(
    mac, held, judge
) -> None:
    letting_go = asyncio.Event()

    class Slow(Env):
        async def call(self, tool: str, args: Any, only: Any, leave: Any) -> structured.Result:
            if tool == TOOL_END_TURN:
                letting_go.set()
                await asyncio.Event().wait()
            return await super().call(tool, args, only, leave)

    env = Slow()
    task = asyncio.ensure_future(run_request(NEW_NOTE, env=env))
    await await_until(letting_go, what="the end of the run")
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await finished(task, "the cancelled run")
    [told] = env.cancelled
    assert (told.kind, told.done) == (loop.STOPPED, ("Pressed New Note.",))


# ── Pause ──


@pytest.mark.asyncio
@pytest.mark.parametrize("over", [True, False], ids=["resumed meanwhile", "still paused"])
@pytest.mark.parametrize(
    ("kind", "at", "keys"),
    [("words", 1, ""), ("window", 1, ""), ("window", 3, "12"), ("window", 7, "12+30=")],
    ids=["the words", "the first plan", "in the middle", "is it done?"],
)
async def test_a_pause_during_any_question_ends_the_run_and_the_agent_goes_on(
    mac, held, judge, kind: str, at: int, keys: str, over: bool
) -> None:
    def take_back(asked: str) -> None:
        if asked == kind and judge.kinds().count(kind) == at:
            held.pause()
            if over:
                held.resume()

    judge.during = take_back
    outcome = await run_request(IN_CALC)
    assert (outcome.kind, outcome.why) == (loop.HANDOVER, loop.WHY_PAUSED)
    assert (mac.typed_keys, len(outcome.done)) == (keys, len(keys))
    assert judge.kinds()[-1] == kind


@pytest.mark.asyncio
@pytest.mark.parametrize("over", [True, False], ids=["resumed meanwhile", "still paused"])
async def test_a_pause_during_a_step_lets_no_other_follow(mac, held, judge, over: bool) -> None:
    """Two steps with no look between them: the second asks the hold once more."""
    mac.acted = (lambda: _pause_and_resume(held)) if over else held.pause
    outcome = await run_in_front(mac, ROOMS, TWO_LIGHTS)
    assert (outcome.kind, outcome.why) == (loop.HANDOVER, loop.WHY_PAUSED)
    assert (mac.got, outcome.done) == (["Hall lamp"], ("Turned Hall lamp on.",))


@pytest.mark.asyncio
async def test_a_pause_as_a_step_is_sent_was_surely_no_step(mac, held, judge) -> None:
    env = Env()
    env.at_call = lambda tool: held.pause() if tool == TOOL_CLICK else None
    outcome = await run_request(IN_CALC, env=env)
    assert (outcome.kind, outcome.why) == (loop.HANDOVER, loop.WHY_PAUSED)
    assert (outcome.done, outcome.maybe, mac.acts()) == ((), "", [])
    assert env.steps[-1] == [TOOL_CLICK, ERROR_PREFIX + hold_mod.REFUSAL_PAUSED]


@pytest.mark.asyncio
@WAYS
async def test_a_pause_at_the_very_end_takes_back_the_success(
    mac, held, judge, request_: str
) -> None:
    """Nobody looks at the window again until the person resumes."""
    env = Env()
    env.at_call = lambda tool: held.pause() if tool == TOOL_END_TURN else None
    outcome = await _run(mac, request_, env)
    assert (outcome.kind, outcome.why, outcome.result) == (loop.HANDOVER, loop.WHY_PAUSED, "")
    assert len(outcome.done) == len(mac.got) >= 1


@pytest.mark.asyncio
@pytest.mark.parametrize("what", ["a password", "a control that is left"])
async def test_a_pause_at_the_very_end_changes_no_other_end(mac, held, judge, what: str) -> None:
    """The password stays the person's, and the agent is told what it has to do itself."""
    mac.rooms["Hall"] = (switch("Hall lamp"), button("Send"))
    mac.show()
    judge.on("Hall lamp")
    judge.press("Send")
    end = (loop.HANDOVER, loop.WHY_HARD_TO_UNDO, 'button "Send"')
    if what == "a password":
        mac.acted = lambda: mac.rooms.update(Hall=(*mac.rooms["Hall"], password_field()))
        end = (loop.NEEDS_YOU, loop.WHY_PASSWORD, "")
    env = Env()
    env.at_call = lambda tool: held.pause() if tool == TOOL_END_TURN else None
    outcome = await run_in_front(mac, ROOMS, "I want the hall lamp, and then Send", env=env)
    assert (outcome.kind, outcome.why, outcome.left) == end
    assert outcome.done == ("Turned Hall lamp on.",)


@pytest.mark.asyncio
async def test_a_pause_and_resume_before_the_run_begins_ends_it(mac, held, judge) -> None:
    accepted = held.snapshot()
    _pause_and_resume(held)
    outcome = await run_request(IN_CALC, began=accepted)
    assert (outcome.kind, outcome.why) == (loop.HANDOVER, loop.WHY_PAUSED)
    assert (judge.requests, mac.calls) == ([], [])


# ── right before the driver acts ──


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("meanwhile", "kind"),
    [
        (lambda held, env: held.stop(), loop.STOPPED),
        (lambda held, env: held.pause(), loop.HANDOVER),
        (lambda held, env: _pause_and_resume(held), loop.HANDOVER),
        (lambda held, env: setattr(env, "open", False), loop.UNFIT),
    ],
    ids=["stop", "pause", "pause and resume", "turn over"],
)
@pytest.mark.parametrize("what", ["a press", "a text", "the start of an app"])
async def test_the_driver_itself_asks_right_before_it_acts(
    mac, held, judge, meanwhile: Any, kind: str, what: str
) -> None:
    """The last lookup takes its time, and the call is past every check by then."""
    mac.body = ""
    mac.show()
    env = Env()
    if what == "the start of an app":
        mac.apps, mac.launchable = (CALC,), (NOTES,)
        env = Env(NOTES_CLOSED)
    mac.at_gate = lambda: meanwhile(held, env)
    outcome = await run_request(IN_CALC if what == "a press" else NOTE, env=env)
    assert (outcome.kind, outcome.done, outcome.maybe) == (kind, (), "")
    assert (mac.got, NOTES in mac.apps) == ([], what != "the start of an app")
    assert env.steps[-1][1] not in ("", loop.ROW_MAYBE)


@pytest.mark.asyncio
async def test_the_driver_asks_before_each_step_of_a_row(mac, held, judge) -> None:
    mac.at_gate = lambda: mac.got and held.stop()
    outcome = await run_in_front(mac, ROOMS, TWO_LIGHTS)
    assert (outcome.kind, mac.got) == (loop.STOPPED, ["Hall lamp"])
    assert (outcome.done, outcome.maybe) == (("Turned Hall lamp on.",), "")


@pytest.mark.asyncio
async def test_a_call_that_is_still_on_its_way_when_the_time_is_up_does_nothing(
    mac, held, judge, limits
) -> None:
    """The worker cannot be cancelled, so its driver is not let through later."""
    leaves: "list[structured.Leave]" = []

    class Late(Env):
        async def call(self, tool: str, args: Any, only: Any, leave: Any) -> structured.Result:
            if tool == TOOL_CLICK:
                leaves.append(leave)
                limits.over(0)
                await asyncio.Event().wait()
            return await super().call(tool, args, only, leave)

    env = Late()
    outcome = await run_request(IN_CALC, env=env)
    assert (outcome.kind, outcome.why) == (loop.HANDOVER, loop.WHY_BUDGET)
    assert (outcome.done, outcome.maybe) == ((), "")
    assert [leave.take() for leave in leaves] == [False]
    assert env.steps[-1] == [TOOL_CLICK, loop.ROW_REFUSED]


@pytest.mark.asyncio
async def test_no_leave_is_given_once_the_time_is_up(held) -> None:
    now = asyncio.get_running_loop().time()
    for until, given in ((now + LONG_S, True), (now, False)):
        run = loop._Run(Env(), IN_CALC, hold_mod.get_hold().snapshot(), until)
        assert await asyncio.to_thread(structured.Leave(run.may_act).take) is given


def test_a_late_call_of_a_run_that_is_over_names_no_target(held) -> None:
    """An app that opens after the stop is not what the next run works in."""
    desktop_agent.note_target("Notes", 502)
    for may, target in ((False, "Notes"), (True, "Helper")):
        with structured._collecting(None, structured.Leave(lambda may=may: may)):
            desktop_agent.note_target("Helper", 88)
        assert held.snapshot().target_app == target


# ── the person works in the same app ──


@pytest.mark.asyncio
@WAYS
async def test_a_step_waits_for_the_person_and_the_run_goes_on(
    mac, held, judge, monkeypatch, request_: str
) -> None:
    """They typed in the app as the model answered: each step comes once they stop."""
    idle = [0.1]
    monkeypatch.setattr(held, "_idle_reader", lambda _type: idle[0])
    monkeypatch.setattr(held, "_frontmost", lambda _pid: True)
    waited: "list[tuple[str, ...]]" = []

    def passes(_secs: float) -> None:
        waited.append(tuple(app for _mark, app in held.snapshot().waiting))
        idle[0] = LONG_S

    monkeypatch.setattr(held, "_wait", passes)
    mac.acted = lambda: idle.__setitem__(0, 0.1)
    outcome = await _run(mac, request_)
    assert outcome.kind == loop.DONE
    assert (
        mac.got
        == {
            IN_CALC: ["1", "2", "Add", "3", "0", "Equals"],
            TWO_LIGHTS: ["Hall lamp", "Porch lamp"],
            HALL_LAMP: ["Hall lamp"],
        }[request_]
    )
    assert waited == [(outcome.app,)] * len(mac.got)


@pytest.mark.asyncio
async def test_a_run_whose_time_is_over_does_not_act_after_its_wait(
    mac, held, judge, monkeypatch
) -> None:
    env = Env()
    monkeypatch.setattr(held, "_idle_reader", lambda _type: 0.1)
    monkeypatch.setattr(held, "_frontmost", lambda _pid: True)
    monkeypatch.setattr(held, "_wait", lambda _secs: setattr(env, "open", False))
    outcome = await run_request(IN_CALC, env=env)
    assert (outcome.kind, outcome.done, outcome.maybe) == (loop.UNFIT, (), "")
    assert mac.acts() == []


@pytest.fixture(name="their_hands")
def their_hands_fixture(mac, held, clock, monkeypatch) -> "Callable[[], None]":
    """The person does something in the app in front. What they do and each reading of a window have
    one clock here, which moves on with each look and while a step waits for them."""
    did_at, look = [clock.monotonic() - LONG_S], mac.snapshot

    def snapshot(app: Any, req: Any) -> Any:
        clock.advance(0.01)
        seen = look(app, req)
        return replace(seen, snapshot=replace(seen.snapshot, captured_at=clock.monotonic()))

    def act() -> None:
        clock.advance(0.01)
        did_at[0] = clock.monotonic()

    monkeypatch.setattr(mac, "snapshot", snapshot)
    monkeypatch.setattr(held, "_clock", clock.monotonic)
    monkeypatch.setattr(held, "_idle_reader", lambda _type: clock.monotonic() - did_at[0])
    monkeypatch.setattr(held, "_frontmost", lambda _pid: True)
    monkeypatch.setattr(held, "_wait", clock.advance)
    return act


@pytest.mark.asyncio
@pytest.mark.parametrize("request_", ["I want it Louder 3 times", TWO_LIGHTS])
async def test_what_they_did_before_the_first_step_is_no_reason_to_end_at_the_next(
    mac, held, judge, their_hands, request_: str
) -> None:
    """They used the app while the model was asked. The steps follow each other with no look between
    them, and each changes what stands around the next one."""
    bars = [""]

    def shows() -> None:
        bars[0] += "I"
        mac.rooms["Hall"] = (*mac.rooms["Hall"][:-1], label(f"Volume {bars[0]}"))

    if request_ != TWO_LIGHTS:
        mac.rooms["Hall"] = (button("Louder"),)
        judge.press("Louder", times=3)
    mac.rooms["Hall"] = (*mac.rooms["Hall"], label("Volume"))
    mac.show()
    mac.acted = shows
    judge.during = lambda kind: their_hands() if kind == "window" and not mac.got else None
    outcome = await run_in_front(mac, ROOMS, request_)
    assert outcome.kind == loop.DONE
    assert mac.got == (["Hall lamp", "Porch lamp"] if request_ == TWO_LIGHTS else ["Louder"] * 3)
    assert judge.kinds() == ["words", "window", "window"]


@pytest.mark.asyncio
async def test_no_other_button_is_pressed_after_a_press_that_was_looked_at(
    mac, held, judge, their_hands
) -> None:
    """They used the app as the model was asked, so the first press is looked at and the second is
    not. Each puts a row before the button, whose number is another one's then."""

    def adds() -> None:
        mac.rooms["Hall"] = (button(f"Delete {'ABC'[len(mac.got)]}"), *mac.rooms["Hall"])

    mac.rooms["Hall"] = (button("Add"),)
    mac.show()
    mac.acted = adds
    judge.press("Add", times=3)
    judge.during = lambda kind: their_hands() if kind == "window" and not mac.got else None
    outcome = await run_in_front(mac, ROOMS, "press Add and do so 3 times")
    assert mac.got == ["Add"] * 3
    assert (outcome.kind, outcome.done) == (loop.DONE, ("Pressed Add 3 times.",))


@pytest.mark.asyncio
@pytest.mark.parametrize("moves", [False, True])
async def test_a_row_that_they_choose_between_two_presses_is_left_alone(
    mac, held, judge, their_hands, moves: bool
) -> None:
    """The button works on the row that is selected. The rest of the presses were meant for
    another one. *moves*: a press puts a line before the button, and they choose as the driver looks
    for it, so its number alone refuses the next press and that says nothing of them."""
    chosen, moved = ["Apples"], []

    def shows() -> None:
        rows = (
            FakeNode(
                role="AXRow",
                children=(label(name),),
                traits=(TRAIT_SELECTED,) if name == chosen[0] else (),
            )
            for name in ("Apples", "Pears", "Plums")
        )
        lines = (label(f"Line {'ABC'[at]}") for at in range(len(moved) if moves else 0))
        mac.rooms["Hall"] = (*lines, button("Down"), FakeNode(role="AXTable", children=tuple(rows)))

    def chooses() -> None:
        if len(moved) == 1 and chosen[0] == "Apples":
            chosen[0] = "Plums"
            shows()
            mac.show()
            their_hands()

    def acted() -> None:
        moved.append(chosen[0])
        shows()
        if not moves:
            chooses()

    shows()
    mac.show()
    mac.acted = acted
    if moves:
        mac.before_act = chooses
    judge.press("Down", times=3)
    outcome = await run_in_front(mac, ROOMS, "I want it Down 3 times")
    assert (outcome.kind, moved) == (loop.HANDOVER, ["Apples"])
    assert outcome.done == ("Pressed Down.",)


# ── the limits ──


@pytest.mark.asyncio
@pytest.mark.parametrize("stuck", [TOOL_GET_STATE, TOOL_CLICK, TOOL_END_TURN])
async def test_no_call_outlives_the_time_of_a_run(
    mac, held, judge, monkeypatch, limits, stuck: str
) -> None:
    monkeypatch.setattr(loop, "RELEASE_S", 0.0)

    class Stuck(Env):
        async def call(self, tool: str, args: Any, only: Any, leave: Any) -> structured.Result:
            if tool != stuck:
                return await super().call(tool, args, only, leave)
            self.sent.append(tool)
            if tool == TOOL_CLICK:
                # The driver was let through, and never came back.
                assert leave.take()
            if tool != TOOL_END_TURN:
                limits.over(0)
            await asyncio.Event().wait()
            raise AssertionError("nothing wakes this call")

    env = Stuck()
    outcome = await run_request(IN_CALC, env=env)
    assert env.sent[-1] == TOOL_END_TURN
    if stuck == TOOL_END_TURN:
        # Letting the windows go is not waited for, and takes nothing back.
        assert (outcome.kind, outcome.result) == (loop.DONE, '"42"')
    else:
        assert (outcome.kind, outcome.why) == (loop.HANDOVER, loop.WHY_BUDGET)
        assert (outcome.done, outcome.maybe) == ((), "Pressed 1." if stuck == TOOL_CLICK else "")


@pytest.mark.asyncio
async def test_a_run_that_is_out_of_time_tells_what_was_done(mac, held, judge, limits) -> None:
    def late(kind: str) -> None:
        if mac.typed_keys == "12":
            judge.holds["window"] = asyncio.Event()
            limits.over(0)

    judge.during = late
    outcome = await run_request(IN_CALC)
    assert (outcome.kind, outcome.why) == (loop.HANDOVER, loop.WHY_BUDGET)
    assert (mac.typed_keys, outcome.done) == ("12", ("Pressed 1.", "Pressed 2."))


@pytest.mark.asyncio
async def test_the_time_of_a_run_counts_from_the_ask(mac, held, judge, monkeypatch) -> None:
    """Its last clean-up is inside of it too."""
    limits: "list[float | None]" = []
    timeout_at = asyncio.timeout_at
    monkeypatch.setattr(asyncio, "timeout_at", lambda when: limits.append(when) or timeout_at(when))
    asked = asyncio.get_running_loop().time() - 5.0
    env = Env()
    env.start_s = 900.0
    await run_request(IN_CALC, env=env, at=asked)
    each = [*dict.fromkeys(limits)]
    assert each == [asked + loop.DEFAULT_SECONDS - loop.RELEASE_S, asked + env.start_s]


@pytest.mark.asyncio
@pytest.mark.parametrize("most", [0, 1, 3])
async def test_a_run_makes_no_more_steps_than_its_limit(
    mac, held, judge, monkeypatch, most: int
) -> None:
    monkeypatch.setattr(loop, "DEFAULT_STEPS", most)
    outcome = await run_request(IN_CALC)
    assert (outcome.why, len(mac.got), len(outcome.done)) == (loop.WHY_BUDGET, most, most)
    assert outcome.kind == (loop.HANDOVER if most else loop.UNFIT)


@pytest.mark.asyncio
async def test_the_steps_of_one_plan_count_one_by_one(mac, held, judge, monkeypatch) -> None:
    monkeypatch.setattr(loop, "DEFAULT_STEPS", 1)
    outcome = await run_in_front(mac, ROOMS, TWO_LIGHTS)
    assert (outcome.kind, outcome.why) == (loop.HANDOVER, loop.WHY_BUDGET)
    assert mac.got == ["Hall lamp"]


@pytest.mark.asyncio
@pytest.mark.parametrize("most", [0, 1, 4])
async def test_a_run_asks_no_more_often_than_its_limit(
    mac, held, judge, monkeypatch, most: int
) -> None:
    monkeypatch.setattr(loop, "DEFAULT_DECISIONS", most)
    outcome = await run_request(IN_CALC)
    assert (outcome.why, outcome.decisions, len(judge.requests)) == (loop.WHY_BUDGET, most, most)
    # One answer about the words and one for each key.
    assert len(mac.got) == max(0, most - 1)
    assert outcome.kind == (loop.HANDOVER if mac.got else loop.UNFIT)


@pytest.mark.asyncio
async def test_a_launch_that_nobody_saw_end_may_have_happened(mac, held, judge, limits) -> None:
    mac.apps, mac.launchable = (CALC,), (NOTES,)

    class Hangs(Env):
        async def call(self, tool: str, args: Any, only: Any, leave: Any) -> structured.Result:
            result = await super().call(tool, args, only, leave)
            if tool == TOOL_LAUNCH_APP:
                limits.over(0)
                await asyncio.Event().wait()
            return result

    outcome = await run_request(NOTE, env=Hangs(NOTES_CLOSED))
    assert (outcome.kind, outcome.done, outcome.maybe) == (loop.HANDOVER, (), "Opened Notes.")
