"""How a fast desktop run starts: whose request it takes, what it asks, and in which order.

The words alone are asked about first, while the window in front is read. The text of a window goes
to the decision model only after nothing in the words speaks against a run, and another app than
the one in front is not even read before. An order that code reads by itself waits for none of
that: ``test_computer_use_desktop_fast_run_exact.py``. The fakes are those of
``desktop_fast_run_fakes``.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from computer_use_api_helpers import home_fixture  # noqa: F401 -- requested by name
from desktop_fast_run_fakes import (  # noqa: F401 -- the fixtures are requested by name
    CALC,
    DESK,
    FRONT,
    HALL_LAMP,
    HALL_LIGHT,
    IN_CALC,
    NOTE,
    NOTES,
    OPEN_APPS,
    ROOMS,
    Env,
    button,
    calculator,
    clock_fixture,
    held_fixture,
    judge_fixture,
    label,
    limits_fixture,
    mac_fixture,
    notes,
    page_from,
    run_in_front,
    run_request,
    switch,
    window,
)

from kiro_crew.computer_use import gate as ceiling
from kiro_crew.computer_use import structured
from kiro_crew.computer_use.desktop_agent import decide, loop, plan
from kiro_crew.computer_use.desktop_agent.moves import AppName
from kiro_crew.computer_use.types import (
    TOOL_CLICK,
    TOOL_END_TURN,
    TOOL_GET_STATE,
    TOOL_LAUNCH_APP,
    AppRef,
)
from kiro_crew.decision_thresholds import NO
from kiro_crew.decisions import gate
from kiro_crew.testing.wait import await_until, finished, until_parked

#: Notes is there but does not run.
NOTES_CLOSED = (OPEN_APPS[0], AppName(NOTES.name))

# ── what is asked, and when ──


@pytest.mark.asyncio
async def test_nothing_from_the_screen_is_in_the_first_request(mac, held, judge) -> None:
    mac.body = "secret plan of the window"
    mac.show()
    await run_request(NOTE)
    kind, state, questions = judge.requests[0]
    assert (kind, state) == ("words", {"request": NOTE, "app": "Notes"})
    assert "secret plan" not in json.dumps([vars(question) for question in questions])
    # And it was there to be seen.
    assert "secret plan" in str(judge.screens()[0])


@pytest.mark.asyncio
async def test_the_window_in_front_is_read_meanwhile_and_sent_only_after_the_words(
    mac, held, judge
) -> None:
    order: "list[tuple[str, tuple[str, ...]]]" = []
    judge.during = lambda kind: order.append((kind, tuple(judge.answered)))
    env = ReadsFirst(judge.holds.setdefault("words", asyncio.Event()))
    outcome = await run_in_front(mac, ROOMS, HALL_LIGHT, env=env)
    assert (outcome.kind, mac.got) == (loop.DONE, ["Hall lamp"])
    assert order == [("words", ()), ("window", ("words",))]


@pytest.mark.asyncio
@pytest.mark.parametrize("runs", [True, False], ids=["it runs", "it does not run"])
async def test_another_app_is_not_touched_before_the_words_are_answered(
    mac, held, judge, runs: bool
) -> None:
    mac.body = ""
    mac.show()
    if not runs:
        mac.apps, mac.launchable = (CALC,), (NOTES,)
    heard = judge.holds["words"] = asyncio.Event()
    env = Env(OPEN_APPS if runs else NOTES_CLOSED)
    run = asyncio.ensure_future(run_request(NOTE, env=env))
    await until_parked(heard)
    assert (env.sent, mac.calls) == ([], [])
    heard.set()
    assert (await finished(run, "the run")).kind == loop.DONE
    assert mac.body == "hello world"


#: Each answer about the words that makes a request the agent's, and why.
AGAINST = [
    ("asks", plan.HALF, "asks"),
    ("later", plan.HALF, "later"),
    ("broken", NO, "broken"),
    ("new_text", plan.HALF, "new_text"),
    ("tells", plan.HALF - 0.01, "not_tells"),
]
#: What else than something in the app a request can be for.
ELSEWHERE = [place for place in decide.PLACES if place != decide.HERE]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("question", "value", "why"),
    [*AGAINST, *(("place", place, loop.WHY_ELSEWHERE) for place in ELSEWHERE)],
)
@pytest.mark.parametrize("apps", [OPEN_APPS, NOTES_CLOSED], ids=["it runs", "it does not run"])
async def test_words_that_speak_against_a_run_leave_another_app_alone(
    mac, held, judge, question: str, value: Any, why: str, apps: "tuple[AppName, ...]"
) -> None:
    """It is neither read nor started."""
    mac.launchable = (NOTES,)
    judge.say[question] = value
    env = Env(apps)
    outcome = await run_request(NOTE, env=env)
    assert (outcome.kind, outcome.why) == (loop.UNFIT, why)
    assert (outcome.done, outcome.maybe, env.sent, env.steps) == ((), "", [], [])
    assert judge.kinds() == ["words"]


class ReadsFirst(Env):
    """Has the answer about the words wait until the window was read."""

    def __init__(self, heard: asyncio.Event) -> None:
        super().__init__()
        self.heard = heard

    async def call(self, tool: str, args: Any, only: Any, leave: Any) -> structured.Result:
        result = await super().call(tool, args, only, leave)
        # Had the run waited for the words before its look, this never came.
        asyncio.get_running_loop().call_soon(self.heard.set)
        return result


@pytest.mark.asyncio
@pytest.mark.parametrize(("question", "value", "why"), AGAINST)
@pytest.mark.parametrize("read", [True, False], ids=["a late answer", "an early answer"])
async def test_words_that_speak_against_a_run_keep_the_window_in_front_here(
    mac, held, judge, question: str, value: float, why: str, read: bool
) -> None:
    """It may have been read meanwhile. Nothing of it is sent, done or shown."""
    env = Env()
    if read:
        env = ReadsFirst(judge.holds.setdefault("words", asyncio.Event()))
    judge.say[question] = value
    outcome = await run_in_front(mac, ROOMS, HALL_LIGHT, env=env)
    assert (outcome.kind, outcome.why) == (loop.UNFIT, why)
    assert (outcome.done, outcome.maybe, mac.acts(), env.steps) == ((), "", [], [])
    assert (judge.kinds(), judge.screens()) == (["words"], [])


class NeverLooked(Env):
    """Its look at a window does not come to an end, and the words are answered meanwhile."""

    def __init__(self, heard: asyncio.Event) -> None:
        super().__init__()
        self.heard, self.let_go = heard, False

    async def call(self, tool: str, args: Any, only: Any, leave: Any) -> structured.Result:
        if tool != TOOL_GET_STATE:
            return await super().call(tool, args, only, leave)
        self.sent.append(tool)
        self.heard.set()
        try:
            await await_until(asyncio.Event(), what="the end of a look that has none")
        except asyncio.CancelledError:
            self.let_go = True
            raise
        raise AssertionError("nobody sets it")


@pytest.mark.asyncio
async def test_a_look_that_the_words_made_needless_is_let_go(mac, held, judge) -> None:
    """It would keep a window for the next call that this run has let go."""
    judge.say["asks"] = plan.HALF
    env = NeverLooked(judge.holds.setdefault("words", asyncio.Event()))
    outcome = await run_in_front(mac, ROOMS, HALL_LIGHT, env=env)
    assert (outcome.kind, outcome.why) == (loop.UNFIT, "asks")
    assert (env.let_go, env.sent) == (True, [TOOL_GET_STATE, TOOL_END_TURN])


@pytest.mark.asyncio
@pytest.mark.parametrize("place", [place for place in ELSEWHERE if place != decide.ITSELF])
async def test_a_request_that_is_for_another_place_keeps_the_window_in_front_here(
    mac, held, judge, place: str
) -> None:
    """Nearly each request to the panel is asked with some window in front."""
    judge.say["place"] = place
    env = Env()
    outcome = await run_in_front(mac, ROOMS, HALL_LIGHT, env=env)
    assert (outcome.kind, outcome.why) == (loop.UNFIT, loop.WHY_ELSEWHERE)
    assert (judge.kinds(), judge.screens(), mac.acts(), env.steps) == (["words"], [], [], [])


@pytest.mark.asyncio
async def test_what_is_for_the_window_itself_is_for_the_app_in_front(mac, held, judge) -> None:
    """To hide or close it. No other app is read or started for that."""
    judge.say["place"] = decide.ITSELF
    outcome = await run_in_front(mac, ROOMS, HALL_LIGHT)
    assert (outcome.kind, mac.got) == (loop.DONE, ["Hall lamp"])
    assert judge.kinds() == ["words", "window"]


@pytest.mark.asyncio
async def test_text_that_is_not_surely_the_one_asked_for_is_not_typed(mac, held, judge) -> None:
    mac.body = ""
    mac.show()
    judge.say["type", "textarea"] = (None, plan.SURE - 0.01)
    outcome = await run_request(NOTE)
    assert (outcome.kind, mac.acts()) == (loop.UNFIT, [])


@pytest.mark.asyncio
async def test_a_request_that_is_not_surely_about_this_window_presses_nothing(
    mac, held, judge
) -> None:
    judge.wishes = []
    judge.say.update({"has": 0.1, "here": 0.05})
    outcome = await run_in_front(mac, ROOMS, "book me a flight to Lisbon for the 12th")
    assert (outcome.kind, outcome.done, mac.acts()) == (loop.UNFIT, (), [])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("request_", "front"),
    [
        ("in Notes and Calculator write hi", FRONT),
        ("open System Settings", FRONT),
        ("press Return in Terminal", FRONT),
        ("press Return", AppName("Terminal", "com.apple.Terminal", True, 9, 9)),
        ("press Return", AppName("Tool", "", True, 9, 9)),
        ("press New Note", None),
        ("", FRONT),
        (" \n", FRONT),
    ],
    ids=[
        *(
            "two apps",
            "settings",
            "a terminal",
            "a terminal in front",
            "an app without an identity",
        ),
        *("no app", "nothing", "space"),
    ],
)
async def test_code_leaves_these_to_the_agent_before_any_request(
    mac, held, judge, request_: str, front: "AppName | None"
) -> None:
    known = (
        *OPEN_APPS,
        AppName("System Settings"),
        AppName("Terminal", "com.apple.Terminal", True),
    )
    env = Env(known)
    outcome = await run_request(request_, env=env, front=front)
    assert (outcome.kind, outcome.why) == (loop.UNFIT, loop.WHY_UNCLEAR)
    assert (judge.requests, env.sent, env.steps) == ([], [], [])


@pytest.mark.asyncio
@pytest.mark.parametrize("in_front", [True, False])
async def test_a_provider_that_pauses_leaves_each_request_to_the_agent(
    mac, held, judge, in_front: bool
) -> None:
    """It may refuse a decision point for a while. Each request then ends as one that does not
    fit: after the first answer that is none, with nothing done and no step to show."""
    judge.silent = {"words", "window"}
    env = Env()
    outcome = await (
        run_in_front(mac, ROOMS, HALL_LIGHT, env=env) if in_front else run_request(IN_CALC, env=env)
    )
    assert (outcome.kind, outcome.why) == (loop.UNFIT, loop.WHY_NO_ANSWER)
    assert (outcome.done, env.steps, judge.kinds()) == ((), [], ["words"])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("language", "kind"),
    [("de", loop.UNFIT), (("de", 0.4), loop.UNFIT), (("en", 0.4), loop.UNFIT), ("en", loop.DONE)],
)
async def test_a_capital_says_nothing_where_every_noun_has_one(
    mac, held, judge, language: Any, kind: str
) -> None:
    """ "die Musik pausieren" is written as the app Musik is. Not known, it could be there."""
    judge.say["language"] = language
    env = Env()
    assert (await run_request(IN_CALC, env=env)).kind == kind
    assert bool(env.sent) is (kind == loop.DONE)


@pytest.mark.asyncio
async def test_in_the_app_in_front_every_language_will_do(mac, held, judge) -> None:
    """Nobody has to find out there which app is meant."""
    judge.say["language"] = "de"
    judge.on("Hall lamp")
    outcome = await run_in_front(mac, ROOMS, "Bitte die Hall lamp einschalten")
    assert (outcome.kind, outcome.language, mac.got) == (loop.DONE, "de", ["Hall lamp"])


# ── which app, and which window of it ──


@pytest.mark.asyncio
async def test_an_app_that_is_not_open_is_started_in_the_run(mac, held, judge, monkeypatch) -> None:
    every = frozenset({"accessibility_tree", ceiling.OBS_SCREENSHOT})
    monkeypatch.setattr(ceiling, "permitted_observation_channels", lambda **_kw: every)
    mac.apps, mac.launchable = (NOTES,), (CALC,)
    env = Env((OPEN_APPS[1], AppName(CALC.name)))
    outcome = await run_request(IN_CALC, env=env)
    assert (outcome.kind, mac.typed_keys) == (loop.DONE, "12+30=")
    assert outcome.done[0] == "Opened Calculator."
    assert env.steps[0] == [TOOL_LAUNCH_APP, ""]
    # The run reads no picture, so none is taken, not of the window that just opened either.
    assert not any(call["want_image"] for name, call in mac.calls if name == "snapshot")


@pytest.mark.asyncio
async def test_to_open_an_app_is_a_whole_request(mac, held, judge) -> None:
    mac.apps, mac.launchable = (CALC,), (NOTES,)
    judge.opens("Notes")
    outcome = await run_request("open Notes", env=Env(NOTES_CLOSED))
    assert (outcome.kind, outcome.done) == (loop.DONE, ("Opened Notes.",))
    assert [name for name, _ in mac.acts()] == ["launch_app"]


@pytest.mark.asyncio
@pytest.mark.parametrize("looks", range(loop.MAX_LOOKS))
async def test_an_app_that_was_just_started_may_still_be_loading(
    mac, held, judge, looks: int
) -> None:
    """Its window is there, and says "Loading" for so many looks more."""
    mac.apps, mac.launchable = (NOTES,), (CALC,)
    mac.trees[CALC.key] = window("Calculator", label("Loading"))
    mac.after_looks(1 + looks, lambda: mac.trees.update({CALC.key: calculator("0")}))
    outcome = await run_request(IN_CALC, env=Env((OPEN_APPS[1], AppName(CALC.name))))
    assert (outcome.kind, mac.typed_keys) == (loop.DONE, "12+30=")


@pytest.mark.asyncio
async def test_an_app_that_opened_meanwhile_was_not_opened_by_the_run(mac, held, judge) -> None:
    outcome = await run_request(IN_CALC, env=Env((OPEN_APPS[1], AppName(CALC.name))))
    assert (outcome.why, outcome.done, outcome.maybe) == (loop.WHY_REFUSED, (), "")
    # It was asked for, and refused: a second window of it would be another document.
    assert outcome.kind != loop.DONE and [name for name, _ in mac.acts()] == ["launch_app"]


@pytest.mark.asyncio
@pytest.mark.parametrize("window_id", [ROOMS.window_id, 77])
async def test_the_app_in_front_is_meant_with_the_window_it_had_then(
    mac, held, judge, window_id: int
) -> None:
    """Another document came forward between the summon and the first read."""
    mac.front = ROOMS
    front = AppName(ROOMS.name, ROOMS.bundle_id, True, ROOMS.pid, window_id)
    outcome = await run_request(HALL_LAMP, front=front)
    its = window_id == ROOMS.window_id
    assert outcome.kind == (loop.DONE if its else loop.UNFIT)
    assert len(mac.acts()) == its
    assert judge.screens() == []
    if its:
        assert held.snapshot().target_pid == ROOMS.pid


@pytest.mark.asyncio
async def test_an_excluded_app_under_another_name_is_not_started(mac, held, judge) -> None:
    """Its real identity is known only once the name was looked up."""
    copy = AppRef("Helper", 88, "com.apple.Automator", window_id=8, window_title="Helper")
    mac.launchable = (copy,)
    outcome = await run_request("press Go in Helper", env=Env((AppName("Helper"),)))
    assert (outcome.kind, outcome.done, outcome.maybe) == (loop.UNFIT, (), "")
    assert copy not in mac.apps
    # The agent's own call is not held to the run's list.
    assert structured.launch_refusal("Helper", "com.apple.Automator", "Helper") is None


@pytest.mark.asyncio
async def test_an_app_that_its_window_calls_a_terminal_is_left_alone(mac, held, judge) -> None:
    """The list knows it under another name. What the window says of itself counts as well."""
    shell = AppRef("Terminal", 88, "x.helper", window_id=8, window_title="Helper")
    mac.apps = (shell,)
    mac.trees[shell.key] = window("Helper", switch("Hall lamp"))
    helper = AppName("Helper", "x.helper", running=True)
    outcome = await run_request("in Helper, light from the hall lamp", env=Env((helper,)))
    assert (outcome.kind, outcome.why) == (loop.UNFIT, loop.WHY_REFUSED)
    assert (judge.screens(), mac.acts()) == ([], [])


@pytest.mark.asyncio
async def test_an_app_that_only_starts_with_the_name_is_not_started(mac, held, judge) -> None:
    """The app of that name is gone by the time it is looked up, and its beta is there."""
    beta = AppRef("Helper Beta", 88, "x.helper.beta", window_id=8, window_title="Helper Beta")
    mac.launchable = (beta,)
    outcome = await run_request("press Go in Helper", env=Env((AppName("Helper"),)))
    assert (outcome.kind, outcome.done, outcome.maybe) == (loop.UNFIT, (), "")
    assert beta not in mac.apps
    assert structured.launch_refusal("Helper Beta", "x.helper.beta", "Helper") is None


@pytest.mark.asyncio
async def test_an_app_with_a_longer_name_does_not_stand_in_for_the_one_chosen(
    mac, held, judge
) -> None:
    """The app's last window closed after it was chosen: the name now finds its neighbour."""
    beta = AppRef("Calculator Beta", 900, "com.apple.calculator.beta", window_id=9)
    mac.apps = (beta,)
    mac.trees[beta.key] = notes("the salary list")
    outcome = await run_request(IN_CALC)
    assert (outcome.kind, outcome.why) == (loop.UNFIT, loop.WHY_REFUSED)
    assert "salary" not in judge.sent()
    assert judge.kinds() == ["words"]


# ── its time ──


@pytest.mark.asyncio
@pytest.mark.parametrize("slow", ["apps", "words"])
@pytest.mark.parametrize("request_", [NOTE, HALL_LIGHT], ids=["another app", "the app in front"])
async def test_one_deadline_covers_the_apps_and_the_answer_about_the_words(
    mac, held, judge, limits, slow: str, request_: str
) -> None:
    """The person then has the ordinary agent, as if there had been no run."""
    never = asyncio.Event()

    class Slow(Env):
        async def apps(self) -> "tuple[AppName, ...]":
            if slow == "apps":
                limits.over()
                await never.wait()
            return await super().apps()

    judge.during, judge.holds = lambda kind: limits.over(), {"words": never}
    outcome = await run_in_front(mac, ROOMS, request_, env=Slow())
    assert (outcome.kind, outcome.why, mac.acts()) == (loop.UNFIT, loop.WHY_NO_ANSWER, [])
    assert judge.kinds() == ["words"] * (slow == "words")


@pytest.mark.asyncio
async def test_time_spent_before_the_run_is_not_given_back(mac, held, judge) -> None:
    """The start is over as the run begins, the run as a whole is not."""
    judge.holds["words"] = asyncio.Event()
    env = Env()
    env.start_s = loop.DEFAULT_SECONDS / 2
    late = asyncio.get_running_loop().time() - env.start_s
    outcome = await run_request(IN_CALC, env=env, at=late)
    assert (outcome.kind, outcome.why) == (loop.UNFIT, loop.WHY_NO_ANSWER)
    assert (judge.answered, env.sent) == ([], [])


@pytest.mark.asyncio
async def test_the_answer_about_the_words_is_given_up_before_the_start_is_over(
    mac, held, judge
) -> None:
    """The gate counts an answer that comes too late, so its own wait has to end first. Later
    answers have the wait of their own."""
    env = Env()
    env.start_s, env.wait_s = 900.0, 7.0
    assert (await run_request(IN_CALC, env=env)).kind == loop.DONE
    words, *later = judge.waits
    assert 0 < words <= env.start_s - loop.GATE_LEAD_S
    assert later == [env.wait_s] * 7


# ── what leaves no trace ──


@pytest.mark.asyncio
async def test_a_first_read_that_fails_still_lets_its_windows_go(mac, held, judge) -> None:
    mac.force_error = "the app said no"
    env = Env()
    outcome = await run_request(IN_CALC, env=env)
    assert (outcome.kind, outcome.why, outcome.done) == (loop.UNFIT, loop.WHY_REFUSED, ())
    assert env.sent == [TOOL_GET_STATE, TOOL_END_TURN]
    assert (env.steps, judge.kinds()) == ([], ["words"])


@pytest.mark.asyncio
async def test_the_model_hears_nothing_once_computer_use_is_off(mac, held, judge) -> None:
    class Off(Env):
        async def apps(self) -> "tuple[AppName, ...]":
            held.computer_use_off()
            return await super().apps()

    outcome = await run_in_front(mac, ROOMS, HALL_LAMP, env=Off())
    assert (outcome.kind, judge.requests, mac.acts()) == (loop.STOPPED, [], [])


@pytest.mark.asyncio
@pytest.mark.parametrize("request_", [IN_CALC, HALL_LAMP], ids=["by the model", "by the words"])
async def test_the_look_is_shown_before_the_text_of_the_window_is_sent_or_used(
    mac, held, judge, request_: str
) -> None:
    """The chat has one row for it, however often the window is read, and none while only the
    words are asked about."""
    shown: "dict[str, list[str]]" = {}

    def now(what: str) -> None:
        shown.setdefault(what, [tool for tool, _error in env.steps])

    judge.during, mac.before_act = now, lambda: now("act")
    env = Env()
    if request_ == IN_CALC:
        assert (await run_request(request_, env=env)).kind == loop.DONE
        assert shown["window"] == [TOOL_GET_STATE]
        # Each press brings the window with it, and the last answer is followed by a look.
        assert env.sent.count(TOOL_GET_STATE) == 2 and mac.reads() == 8
    else:
        assert (await run_in_front(mac, ROOMS, request_, env=env)).kind == loop.DONE
    assert shown.get("words", []) == []
    assert shown["act"] == [TOOL_GET_STATE, TOOL_CLICK]
    assert [tool for tool, _error in env.steps].count(TOOL_GET_STATE) == 1


@pytest.mark.asyncio
async def test_the_credential_check_reads_the_request_on_its_own(monkeypatch) -> None:
    """A password of a command shows only where the command starts the text."""
    seen: "list[Any]" = []

    async def door(_point: str, _state: Any, _questions: Any, **kw: Any) -> None:
        seen.append((kw["extra"]["kind"], kw["unclipped"]))

    monkeypatch.setattr(gate, "decide", door)
    page = page_from(window("Rooms", switch("Hall lamp"), button("Refresh")))
    asked = "curl -u me:pw x.example"
    await decide.ask_words(asked, "Rooms", session_key=DESK, wait_s=1.0)
    await decide.ask_window(page, asked, texts={}, session_key=DESK, wait_s=1.0)
    assert seen == [("words", asked), ("window", asked)]
