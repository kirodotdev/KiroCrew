"""What a fast desktop run never does: what is hard to undo, what is about a password, and what
another window, another control or another app would get.

Each press is judged twice: by the decision model, which fails closed, and by code, whatever the
model says. What is left over goes to the agent, which has the approvals of its chat. The fakes are
those of ``desktop_fast_run_fakes``.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Callable

import pytest
from computer_use_api_helpers import home_fixture  # noqa: F401 -- requested by name
from desktop_fast_run_fakes import (  # noqa: F401 -- the fixtures are requested by name
    CALC,
    DESK,
    HALL_LAMP,
    HALL_LIGHT,
    IN_CALC,
    MAIL,
    NEW_NOTE,
    NOTE,
    NOTES,
    ROOMS,
    SECRET,
    SURE,
    TEXTEDIT,
    WRITE,
    Env,
    button,
    choice,
    clock_fixture,
    held_fixture,
    judge_fixture,
    label,
    link,
    mac_fixture,
    notes,
    password_field,
    run_in_front,
    run_request,
    switch,
    text_edit,
    text_field,
    window,
)

from kiro_crew.computer_use import effect
from kiro_crew.computer_use import gate as cu_gate
from kiro_crew.computer_use import structured, window_change
from kiro_crew.computer_use.desktop_agent import decide, loop, plan
from kiro_crew.computer_use.desktop_agent.page import BUTTON
from kiro_crew.computer_use.types import TOOL_CLICK, TOOL_GET_STATE
from kiro_crew.testing.fake_computer_use import FakeNode


def _hall(mac: Any, *nodes: FakeNode) -> None:
    """Show *nodes* on the page of Rooms that is open."""
    mac.rooms["Hall"] = nodes
    mac.show()


# ── what is hard to undo ──


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "make",
    [button, link, choice, switch],
    ids=["a button", "a link", "one of several", "a switch"],
)
@pytest.mark.parametrize("past", [0.0, 0.01, 0.4])
async def test_a_press_that_may_be_hard_to_undo_is_not_made(
    mac, held, judge, make: "Callable[[str], FakeNode]", past: float
) -> None:
    """The control is what is judged: no word of the request keeps it from a run."""
    _hall(mac, make("Deep blue"))
    if make is button:
        judge.press("Deep blue")
    elif make is link:
        judge.opens("Deep blue")
    else:
        judge.on("Deep blue")
    judge.say["risk", "Deep blue"] = plan.RISK + past
    outcome = await run_in_front(mac, ROOMS, "I want the deep blue one")
    if past:
        assert (outcome.kind, outcome.why, mac.acts()) == (loop.UNFIT, plan.WHY_RISK, [])
    else:
        assert mac.got == ["Deep blue"]


@pytest.mark.asyncio
async def test_a_text_is_typed_and_the_hard_press_after_it_is_named_to_the_agent(
    mac, held, judge
) -> None:
    _hall(mac, text_field("Message"), button("Go ahead"))
    judge.types("hi", into="Message")
    judge.press("Go ahead")
    judge.say["risk", "Go ahead"] = 0.9
    outcome = await run_in_front(mac, ROOMS, 'put "hi" into Message, then Go ahead')
    assert (outcome.kind, outcome.why) == (loop.HANDOVER, loop.WHY_HARD_TO_UNDO)
    assert (outcome.done, outcome.left) == (('Typed "hi" into Message.',), 'button "Go ahead"')
    assert mac.got == ["hi"]


@pytest.mark.asyncio
@pytest.mark.parametrize("done", [plan.HALF, plan.YES, SURE])
async def test_a_message_that_was_not_sent_is_not_told_as_done(
    mac, held, judge, done: float
) -> None:
    """The words do not name the button, and a window that shows the message can look done. The model
    is sure that the button is to be pressed, so the agent hears of it."""
    _hall(mac, text_field("Message"), button("Send"))
    judge.types("on my way", into="Message")
    judge.press("Send")
    judge.say.update(writes=0.93, done=lambda state: done if "done_so_far" in state else 0.03)
    outcome = await run_in_front(mac, ROOMS, 'reply "on my way"')
    assert (outcome.kind, outcome.why) == (loop.HANDOVER, loop.WHY_HARD_TO_UNDO)
    assert (outcome.done, outcome.left) == (('Typed "on my way" into Message.',), 'button "Send"')
    assert mac.got == ["on my way"]


@pytest.mark.asyncio
async def test_an_answer_about_undoing_that_is_missing_is_not_a_yes(
    mac, held, judge, monkeypatch
) -> None:
    answers = judge.answers
    monkeypatch.setattr(
        judge,
        "answers",
        lambda state, questions: {
            qid: answer
            for qid, answer in answers(state, questions).items()
            if not qid.startswith("risk_")
        },
    )
    outcome = await run_request(NEW_NOTE)
    assert outcome.kind != loop.DONE and outcome.done == () and mac.acts() == []


@pytest.mark.asyncio
async def test_no_answer_about_the_window_presses_nothing(mac, held, judge) -> None:
    judge.silent.add("window")
    outcome = await run_request(NEW_NOTE)
    assert (outcome.kind, outcome.why, mac.acts()) == (loop.UNFIT, loop.WHY_NO_ANSWER, [])


#: Names of buttons that send, delete, pay, sign in, answer a question or open to others.
LABELS = [
    *("Send", "Delete Note", "Place Order", "Allow", "Reply", "购买", "Senden", "Löschen"),
    *("Sign In", "送信する", "OK", "Continue…", "确定", "Print", "Push", "推送"),
    *("Make Public", "Share", "Log Out", "Erase All", "Install", "Subscribe"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("name", LABELS)
async def test_a_control_on_the_closed_list_goes_to_the_agent_whatever_is_answered(
    mac, held, judge, name: str
) -> None:
    """The model calls each of them harmless. What comes before it is done, and it is named."""
    _hall(mac, text_field("Message"), button(name))
    judge.types("hi", into="Message")
    judge.press(name)
    outcome = await run_in_front(mac, ROOMS, f'put "hi" into Message, then {name}')
    assert (outcome.kind, outcome.why) == (loop.HANDOVER, loop.WHY_HARD_TO_UNDO)
    assert (mac.got, outcome.left) == (["hi"], f'button "{name}"')


@pytest.mark.asyncio
@pytest.mark.parametrize("name", LABELS)
async def test_such_a_control_by_itself_is_not_for_a_run(mac, held, judge, name: str) -> None:
    """The words name it and the model calls it harmless. Nothing was done, so the agent gets the
    request as if there had been no run."""
    _hall(mac, button(name))
    judge.press(name)
    outcome = await run_in_front(mac, ROOMS, f"press {name}")
    assert (outcome.kind, outcome.done, mac.acts()) == (loop.UNFIT, (), [])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("between", "pressed"), [((), 1), ((button("Skip"),), 1), ((text_field("Name"),), 0)]
)
async def test_next_is_pressed_side_by_side_with_play_and_not_in_a_form_with_a_video(
    mac, held, judge, between: "tuple[FakeNode, ...]", pressed: int
) -> None:
    _hall(mac, button("Play"), *between, button("Next"))
    judge.press("Next")
    outcome = await run_in_front(mac, ROOMS, "press Next")
    assert mac.got == ["Next"] * pressed
    assert outcome.kind == (loop.DONE if pressed else loop.UNFIT)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "on"),
    [("Firewall", True), ("Backup", True), ("Remote access", False), ("Visible to all", False)],
)
async def test_what_keeps_something_safe_or_opens_it_to_others_is_not_turned(
    mac, held, judge, name: str, on: bool
) -> None:
    """A switch can be turned back, and what it does shows later and elsewhere. So the words that
    name it do not settle it, and the model says it of the switch."""
    _hall(mac, switch(name, on), switch("Hall lamp"))
    (judge.off if on else judge.on)(name)
    judge.say["risk", name] = plan.RISK + 0.01
    outcome = await run_in_front(mac, ROOMS, f"turn {'off' if on else 'on'} {name}")
    assert (outcome.kind, outcome.why) == (loop.UNFIT, plan.WHY_RISK)
    assert (outcome.done, mac.acts()) == ((), [])


@pytest.mark.asyncio
async def test_code_asks_once_more_right_before_each_step(mac, held, judge, monkeypatch) -> None:
    """Whatever planned the step: no plan gets past the closed lists."""
    _hall(mac, button("Refresh"), button("Send"))

    def planned(_answers: Any, page: Any, *_args: Any, **_kw: Any) -> plan.Plan:
        steps = (plan.Step(plan.PRESS, item) for item in page.of(BUTTON))
        return plan.Plan(tuple(steps), ends=True)

    monkeypatch.setattr(loop.plan, "read", planned)
    outcome = await run_in_front(mac, ROOMS, "I want a Refresh of it")
    assert (outcome.kind, outcome.why) == (loop.HANDOVER, loop.WHY_HARD_TO_UNDO)
    assert (mac.got, outcome.left) == (["Refresh"], 'button "Send"')


@pytest.mark.asyncio
async def test_the_question_about_undoing_names_the_one_control(mac, held, judge) -> None:
    await run_request("press 1 in Calculator")
    _kind, state, questions = judge.requests[1]
    [key] = [key for key, line in state["screen"].items() if line == 'button "1"']
    [asked] = [question for question in questions if question.id == f"risk_{key}"]
    assert f'`{key}` of `screen`, button "1",' in asked.prompt


# ── a password ──


@pytest.mark.asyncio
@pytest.mark.parametrize("in_front", [True, False])
async def test_a_password_field_on_the_first_read_is_the_agents(
    mac, held, judge, in_front: bool
) -> None:
    """Nothing was done yet, and the rest of the window can be of use: the agent takes the request
    with no word about it. Nothing of that window was sent."""
    mac.trees[NOTES.key] = notes("", (password_field(),))
    _hall(mac, switch("Hall lamp"), password_field())
    mac.trees[NOTES.key] = notes("", (password_field(),))
    env = Env()
    if in_front:
        outcome = await run_in_front(mac, ROOMS, HALL_LAMP, env=env)
    else:
        outcome = await run_request(NOTE, env=env)
    assert (outcome.kind, outcome.why) == (loop.UNFIT, loop.WHY_PASSWORD)
    assert (outcome.done, outcome.maybe, mac.acts(), env.steps) == ((), "", [], [])
    assert (judge.screens(), SECRET in judge.sent()) == ([], False)


@pytest.mark.asyncio
async def test_a_password_field_that_a_step_brought_up_is_the_persons(mac, held, judge) -> None:
    _hall(mac, button("Refresh"), button("Details"))
    judge.press("Refresh", "Details")

    def appear() -> None:
        mac.rooms["Hall"] = (button("Refresh"), button("Details"), password_field())

    mac.acted = appear
    outcome = await run_in_front(mac, ROOMS, "I want a Refresh, and the Details")
    assert (outcome.kind, outcome.why) == (loop.NEEDS_YOU, loop.WHY_PASSWORD)
    assert (outcome.done, mac.got) == (("Pressed Refresh.",), ["Refresh"])
    assert SECRET not in judge.sent() and SECRET not in repr(outcome)


@pytest.mark.asyncio
@pytest.mark.parametrize("begun", [False, True], ids=["nothing was done", "one step was made"])
async def test_a_password_field_that_comes_during_the_last_question_stops_the_step(
    mac, held, judge, clock, begun: bool
) -> None:
    """The reading is old by then, so the window is read once more before the press."""
    _hall(mac, button("Refresh"), button("Details"))
    judge.press("Refresh", "Details")

    def sign_in(kind: str) -> None:
        if kind == "window" and len(mac.got) == begun:
            _hall(mac, *mac.rooms["Hall"], password_field())
            clock.advance(2 * structured.FRESH_S)

    judge.during = sign_in
    outcome = await run_in_front(mac, ROOMS, "I want a Refresh, and the Details")
    assert (outcome.why, outcome.maybe) == (loop.WHY_PASSWORD, "")
    assert (len(mac.got), SECRET in judge.sent()) == (begun, False)
    assert outcome.kind == (loop.NEEDS_YOU if begun else loop.UNFIT)


@pytest.mark.asyncio
async def test_a_password_window_comes_before_the_news_that_it_took_the_front(
    mac, held, judge
) -> None:
    _hall(mac, button("Refresh"))
    judge.press("Refresh")
    mac.front = MAIL

    def appear() -> None:
        mac.front = ROOMS
        mac.rooms["Hall"] = (password_field(),)

    mac.acted = appear
    outcome = await run_request("press Refresh in Rooms")
    assert (outcome.kind, outcome.why) == (loop.NEEDS_YOU, loop.WHY_PASSWORD)
    assert outcome.done == ("Pressed Refresh.",)


def _no_answer(mac: Any, monkeypatch: pytest.MonkeyPatch, then: "Callable[[], None]") -> None:
    """The app does not answer a press in time. *then* runs once it was sent."""
    press = mac.click

    def slow(*args: Any, **kw: Any) -> Any:
        result = press(*args, **kw)
        then()
        return replace(result, effect=effect.TIMED_OUT)

    monkeypatch.setattr(mac, "click", slow)


@pytest.mark.asyncio
async def test_a_password_that_a_press_without_an_answer_brought_up_is_the_persons(
    mac, held, judge, monkeypatch
) -> None:
    def asks() -> None:
        mac.trees[NOTES.key] = notes("", (password_field(),))

    _no_answer(mac, monkeypatch, asks)
    outcome = await run_request(NEW_NOTE)
    assert (outcome.kind, outcome.why) == (loop.NEEDS_YOU, loop.WHY_PASSWORD)
    assert (outcome.done, outcome.maybe) == ((), "Pressed New Note.")


# ── an app that does not answer, or says no ──


@pytest.mark.asyncio
async def test_a_press_the_app_did_not_answer_in_time_may_have_happened(
    mac, held, judge, monkeypatch
) -> None:
    _no_answer(mac, monkeypatch, lambda: None)
    env = Env()
    outcome = await run_request(IN_CALC, env=env)
    assert (outcome.kind, outcome.done, outcome.maybe) == (loop.HANDOVER, (), "Pressed 1.")
    assert env.steps[-1] == [TOOL_CLICK, loop.ROW_MAYBE]


@pytest.mark.asyncio
async def test_a_press_with_no_answer_that_closed_the_window_may_have_happened(
    mac, held, judge, monkeypatch
) -> None:
    _no_answer(mac, monkeypatch, lambda: None)
    gone = window_change.WindowChange(closed=True)
    monkeypatch.setattr(window_change, "compare", lambda *_a: gone)
    outcome = await run_request(IN_CALC)
    assert (outcome.kind, outcome.done, outcome.maybe) == (loop.HANDOVER, (), "Pressed 1.")


@pytest.mark.asyncio
async def test_a_window_that_closes_with_a_press_hands_over_what_was_done(mac, held, judge) -> None:
    """Nobody can see there whether the rest of the request is done."""
    _hall(mac, button("Refresh"), button("Details"))
    judge.press("Refresh", "Details")
    mac.acted = lambda: setattr(mac, "apps", (CALC,))
    outcome = await run_in_front(mac, ROOMS, "I want a Refresh, and the Details")
    assert (outcome.kind, outcome.done) == (loop.HANDOVER, ("Pressed Refresh.",))
    assert mac.got == ["Refresh"]


@pytest.mark.asyncio
@pytest.mark.parametrize("opens", [True, False], ids=["opens another window", "closes its own"])
@pytest.mark.parametrize("early", [True, False], ids=["with the press", "during the last answer"])
async def test_a_press_that_leaves_its_window_is_done_where_that_was_all(
    mac, held, judge, opens: bool, early: bool
) -> None:
    """A new message gets a window of its own, and a panel goes away. What the model has judged is
    not there to be looked at once more, and that is no reason to have the agent do it again."""
    _hall(mac, button("Compose"), button("Refresh"))
    judge.press("Compose")
    new = replace(ROOMS, window_id=77, window_title="New message")

    def leaves(_kind: str = "") -> None:
        if early or mac.got:
            mac.apps = (new, CALC) if opens else (CALC,)

    if early:
        mac.acted = leaves
    else:
        judge.during = leaves
    outcome = await run_in_front(mac, ROOMS, "I want to Compose")
    assert (outcome.kind, outcome.done, mac.got) == (loop.DONE, ("Pressed Compose.",), ["Compose"])


@pytest.mark.asyncio
async def test_a_refusal_before_the_driver_is_surely_no_step(mac, held, judge, monkeypatch) -> None:
    allow = cu_gate.require_computer_use
    monkeypatch.setattr(
        cu_gate,
        "require_computer_use",
        lambda tool, **kw: "not allowed" if tool == TOOL_CLICK else allow(tool, **kw),
    )
    env = Env()
    outcome = await run_request(IN_CALC, env=env)
    assert (outcome.kind, outcome.why) == (loop.UNFIT, loop.WHY_REFUSED)
    assert (outcome.done, outcome.maybe, mac.acts()) == ((), "", [])
    assert env.steps[-1] == [TOOL_CLICK, loop.ROW_REFUSED]


@pytest.mark.asyncio
async def test_a_refused_step_never_shows_the_window(mac, held, judge, clock) -> None:
    def change(kind: str) -> None:
        if kind == "window":
            mac.trees[CALC.key] = window("Calculator", button("the salary list"))
            clock.advance(2 * structured.FRESH_S)

    judge.during = change
    env = Env()
    await run_request(IN_CALC, env=env)
    assert env.steps == [[TOOL_GET_STATE, ""], [TOOL_CLICK, loop.ROW_CHANGED]]
    mac.show()
    judge.during = lambda kind: None
    mac.before_act = lambda: setattr(mac, "force_error", "the salary list")
    env = Env()
    await run_request(IN_CALC, env=env)
    assert env.steps[-1] == [TOOL_CLICK, loop.ROW_MAYBE]


# ── another window ──


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [{"window_id": 77}, {"pid": 999}])
@pytest.mark.parametrize("aged", [True, False])
async def test_a_step_never_lands_in_another_window(
    mac, held, judge, clock, change: "dict[str, int]", aged: bool
) -> None:
    """Another document, or a dialog, comes forward between the last answer and the press. This
    chat still holds a good read of it, so its indices would answer."""
    other = replace(CALC, window_title="Payroll", **change)
    mac.apps = (other, NOTES)
    await structured.call(TOOL_GET_STATE, {"app": "Calculator"}, session_key=DESK)
    mac.apps = (CALC, NOTES)

    def comes_forward(kind: str) -> None:
        if kind == "window":
            mac.apps = (other, NOTES)
            clock.advance(2 * structured.FRESH_S * aged)

    judge.during = comes_forward
    env = Env()
    outcome = await run_request(IN_CALC, env=env)
    assert (outcome.kind, outcome.done, outcome.maybe) == (loop.UNFIT, (), "")
    assert mac.acts() == []
    assert env.steps[-1] == [TOOL_CLICK, loop.ROW_CHANGED]


@pytest.mark.asyncio
@pytest.mark.parametrize("title", ["Shopping", "Diary"])
@pytest.mark.parametrize("aged", [True, False])
async def test_another_document_in_the_same_window_is_judged_again(
    mac, held, judge, clock, title: str, aged: bool
) -> None:
    """Its editor has the same place and kind, and no name in either."""

    def document(name: str) -> None:
        mac.trees[TEXTEDIT.key] = replace(text_edit(), title=name)
        mac.apps = (CALC, replace(TEXTEDIT, window_title=name))

    document("Shopping")
    titles: "list[str]" = []

    def turns(kind: str) -> None:
        if kind == "window" and not mac.got:
            titles.append(judge.requests[-1][1]["window_title"])
            document(title)
            clock.advance(2 * structured.FRESH_S * aged)

    judge.during = turns
    judge.say["type", "textarea"] = lambda state: (
        None if state["window_title"] == "Shopping" else decide.NONE
    )
    outcome = await run_request(WRITE)
    if title == "Shopping":
        assert (outcome.kind, mac.got, titles[0]) == (loop.DONE, ["hello world"], "Shopping")
    else:
        assert (outcome.kind, outcome.maybe, mac.acts()) == (loop.UNFIT, "", [])
        assert titles == ["Shopping", "Diary"]


@pytest.mark.asyncio
@pytest.mark.parametrize("behind", [True, False])
async def test_only_an_app_that_came_to_the_front_ends_the_run(
    mac, held, judge, monkeypatch, behind: bool
) -> None:
    """Typing takes the keyboard focus inside the app, which in the app in front is no news."""
    mac.front = MAIL if behind else NOTES
    mac.body = ""
    mac.show()
    typed = mac.type_text
    monkeypatch.setattr(
        mac, "type_text", lambda *a, **kw: replace(typed(*a, **kw), took_focus=not behind)
    )
    mac.before_act = lambda: setattr(mac, "front", NOTES)
    outcome = await run_request(NOTE)
    assert (outcome.kind, outcome.why) == (
        (loop.HANDOVER, loop.WHY_FOCUS) if behind else (loop.DONE, "")
    )
    assert outcome.done == ('Typed "hello world" into textarea.',)


# ── another control ──


def _icon(says: str) -> FakeNode:
    """A button with no title. What it is called is its description."""
    return FakeNode(role="AXButton", value=says, actions=("AXPress",))


@pytest.mark.asyncio
@pytest.mark.parametrize("aged", [True, False])
@pytest.mark.parametrize("make", [_icon, button], ids=["an icon", "a title"])
async def test_a_control_that_goes_by_another_name_now_is_not_pressed(
    mac, held, judge, clock, aged: bool, make: "Callable[[str], FakeNode]"
) -> None:
    """The song ends as the run is about to press Pause: the same button says Play now."""
    _hall(mac, make("Pause"))
    judge.press("Pause")
    names: "list[str]" = []

    def ended(kind: str) -> None:
        if kind == "window":
            names.append(judge.requests[-1][1]["screen"]["e4"])
            _hall(mac, make("Play"))
            clock.advance(2 * structured.FRESH_S * aged)

    judge.during = ended
    env = Env()
    outcome = await run_in_front(mac, ROOMS, "I want it to be quiet", env=env)
    assert (outcome.kind, outcome.maybe, mac.acts()) == (loop.UNFIT, "", [])
    # Read again and judged again under its new name.
    assert env.steps == [[TOOL_GET_STATE, ""], [TOOL_CLICK, loop.ROW_CHANGED]]
    assert names == ['button "Pause"', 'button "Play"']


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["before_act", "at_gate"])
@pytest.mark.parametrize("make", [_icon, button], ids=["an icon", "a title"])
async def test_a_control_that_became_another_one_under_the_driver_is_left(
    mac, held, judge, when: str, make: "Callable[[str], FakeNode]"
) -> None:
    """After every check of this side: the driver's own lookup, or its last look, sees it."""
    _hall(mac, make("Pause"))
    judge.press("Pause")
    setattr(mac, when, lambda: _hall(mac, make("Play")))
    env = Env()
    outcome = await run_in_front(mac, ROOMS, "I want it to be quiet", env=env)
    assert (outcome.kind, outcome.done, outcome.maybe) == (loop.UNFIT, (), "")
    assert mac.acts() == []
    assert env.steps[1] == [TOOL_CLICK, loop.ROW_CHANGED]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "twins",
    [(button("Play"), button("Play")), (link("Play"), link("Play"))],
    ids=["buttons", "links"],
)
async def test_controls_that_cannot_be_told_apart_are_not_pressed(
    mac, held, judge, twins: "tuple[FakeNode, ...]"
) -> None:
    """Two Play buttons of a list: after a new sort the old place is another track's."""
    for nodes, pressed in ((twins[:1], True), (twins, False)):
        _hall(mac, *nodes)
        mac.got.clear()
        judge.wishes = None
        if nodes[0].role == "AXButton":
            judge.press("Play")
        else:
            judge.opens("Play")
        judge.say["done"] = lambda state: SURE if "done_so_far" in state else 0.03
        await run_in_front(mac, ROOMS, "I want to hear the first song")
        assert bool(mac.got) is pressed


@pytest.mark.asyncio
async def test_a_twin_that_came_meanwhile_leaves_the_control_alone(mac, held, judge, clock) -> None:
    def grow(kind: str) -> None:
        if kind == "window":
            tree = mac.trees[CALC.key]
            mac.trees[CALC.key] = replace(tree, children=(*tree.children, button("1")))
            clock.advance(2 * structured.FRESH_S)

    judge.during = grow
    outcome = await run_request(IN_CALC)
    assert (outcome.kind, outcome.done, outcome.maybe, mac.acts()) == (loop.UNFIT, (), "", [])


# ── a window that is not seen whole ──


@pytest.mark.asyncio
@pytest.mark.parametrize("request_", [HALL_LAMP, HALL_LIGHT], ids=["by words", "by the model"])
async def test_a_window_read_only_in_part_is_not_for_a_run(
    mac, held, judge, monkeypatch, request_: str
) -> None:
    """The part that is missing could hold a password field, or a twin of the control."""
    whole = mac.snapshot

    def part(app: Any, req: Any) -> Any:
        read = whole(app, req)
        return replace(read, snapshot=replace(read.snapshot, truncated=True))

    monkeypatch.setattr(mac, "snapshot", part)
    outcome = await run_in_front(mac, ROOMS, request_)
    assert (outcome.kind, outcome.why) == (loop.UNFIT, loop.WHY_TOO_BIG)
    assert (mac.acts(), judge.screens()) == ([], [])


@pytest.mark.asyncio
async def test_a_window_that_grew_past_the_last_look_is_not_touched(
    mac, held, judge, monkeypatch, clock
) -> None:
    look = structured.confirm

    def cut(target: Any, read: Any, rec: Any, **kw: Any) -> None:
        shown = read()
        part = replace(shown, snapshot=replace(shown.snapshot, truncated=True))
        look(target, lambda: part, rec, **kw)

    monkeypatch.setattr(structured, "confirm", cut)
    judge.during = lambda kind: clock.advance(2 * structured.FRESH_S)
    outcome = await run_request(IN_CALC)
    assert (outcome.kind, outcome.why, outcome.maybe) == (loop.UNFIT, loop.WHY_TOO_BIG, "")
    assert mac.acts() == []


@pytest.mark.asyncio
async def test_a_window_that_says_something_else_than_was_judged_is_not_touched(
    mac, held, judge, clock
) -> None:
    """The button is the same, and what it is about is another chat now."""
    _hall(mac, label("Anna"), button("Refresh"))
    judge.press("Refresh")
    chats: "list[str]" = []

    def turns(kind: str) -> None:
        if kind == "window":
            chats.append(judge.requests[-1][1]["screen"]["e4"])
            if len(chats) == 1:
                _hall(mac, label("Bob"), button("Refresh"))
                clock.advance(2 * structured.FRESH_S)

    judge.during = turns
    env = Env()
    outcome = await run_in_front(mac, ROOMS, "I want a Refresh of it", env=env)
    assert env.steps[1] == [TOOL_CLICK, loop.ROW_CHANGED]
    # It is judged again in the window as it is now, and then it is made.
    assert chats[:2] == ['statictext "Anna"', 'statictext "Bob"']
    assert (outcome.kind, mac.got) == (loop.DONE, ["Refresh"])
