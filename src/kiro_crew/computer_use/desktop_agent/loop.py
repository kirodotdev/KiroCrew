"""A fast desktop run: read the window, plan its steps, make them, and look whether it is done.

:func:`run` finishes one request inside one window with no agent turn. The decision model judges
(:mod:`.decide`), first what kind of request the words are, then what the window needs for them.
Code reads its answers (:mod:`.plan`) and refuses some steps whatever was answered
(:mod:`.never`). Where a request is the name of one control and words that code knows
(:mod:`.words`), they say what to do and no model does: that is all a run does where it may not
ask the decision model. Every step is an ordinary Computer Use call through
``structured.dispatch_structured``, so each refusal of ``tools._dispatch`` holds.

It ends one of these ways (:class:`Outcome`):

* ``unfit``: not a task for it, or no answer in time. Nothing was changed, and the ordinary
  turn goes on with the person's words;
* ``done``;
* ``needs_you``: the window has a password field now, which no agent types into either;
* ``stopped``: the person's Stop, or Computer Use turned off;
* ``handover``: it could not finish, or the next step is on the closed list or may be hard to
  take back. The ordinary turn goes on from there under the chat's own mode, and is told what
  was done and what was left.

A run asks the person nothing and never starts again. It belongs to the hold as it was
when the ask was accepted, and reads it before each question, around each call and at the end
(:meth:`_Run.check`): a stop ends the run as stopped, and a pause or a Resume meanwhile hands it
over, with the agent held by the same pause. While the person works in the same app its next call
waits as any call does (``hold.wait_for_person``), inside its time. Its time
counts from the ask: a short limit until the app and the kind of request are known, and one for
all of it, the last clean-up included.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field, replace
from typing import Any, Awaitable, Callable, Coroutine, Mapping, Protocol, Sequence, TypeVar

from kiro_crew.computer_use import focus_guard, structured
from kiro_crew.computer_use.desktop_agent import decide, hold, moves, never, plan, words
from kiro_crew.computer_use.desktop_agent.moves import AppName
from kiro_crew.computer_use.desktop_agent.page import Item, Page, What, page_left, page_of
from kiro_crew.computer_use.desktop_agent.plan import OFF, ON, OPEN, PRESS, TYPE, Plan, Step
from kiro_crew.computer_use.structured import (
    HIDDEN,
    OTHER_CONTROL,
    OTHER_WINDOW,
    PASSWORD,
    TOO_BIG,
    Leave,
    Only,
    Result,
    Row,
    Window,
)
from kiro_crew.computer_use.tools import (
    ARG_APP,
    ARG_CLICK_METHOD,
    ARG_ELEMENT_INDEX,
    ARG_SCREENSHOT,
    ARG_TEXT,
)
from kiro_crew.computer_use.types import (
    CLICK_METHOD_ACCESSIBILITY,
    ERROR_PREFIX,
    TOOL_CLICK,
    TOOL_END_TURN,
    TOOL_GET_STATE,
    TOOL_LAUNCH_APP,
    TOOL_TYPE_TEXT,
)
from kiro_crew.decision_thresholds import (
    DEFAULT_DECISIONS,
    DEFAULT_SECONDS,
    DEFAULT_STEPS,
    PICK_P_MIN,
)
from kiro_crew.validation import sanitize_string

logger = logging.getLogger(__name__)
_T = TypeVar("_T")

UNFIT = "unfit"
DONE = "done"
NEEDS_YOU = "needs_you"
STOPPED = "stopped"
#: What the gateway makes of a stop that was its own end.
CUT = "cut"
HANDOVER = "handover"

#: Why, as one word, for the log: one of these or of ``plan.Plan.why``.
WHY_UNCLEAR = "unclear"
WHY_ELSEWHERE = "elsewhere"
WHY_NO_ANSWER = "no_answer"
WHY_HARD_TO_UNDO = "hard_to_undo"
WHY_PASSWORD = "password_field"
WHY_PAUSED = "paused"
WHY_STUCK = "stuck"
WHY_BUDGET = "budget"
WHY_REFUSED = "refused"
WHY_TOO_BIG = "window_too_big"
WHY_FOCUS = "focus_taken"

#: What the row of a step that was not finished says. One of these or the hold's own refusal,
#: never a word of the call's answer, which can hold the window.
ROW_CHANGED = f"{ERROR_PREFIX}The window had changed, so nothing was done."
ROW_REFUSED = f"{ERROR_PREFIX}This step was refused or failed."
ROW_MAYBE = f"{ERROR_PREFIX}This step was not seen to finish, so it may have happened."
#: The refusals of the hold, which a row may quote.
_HELD: frozenset[str] = frozenset(
    ERROR_PREFIX + text
    for text in (hold.REFUSAL_PAUSED, hold.REFUSAL_STOPPED, hold.REFUSAL_NOT_RUNNING)
    + (hold.REFUSAL_PERSON_THERE,)
)

#: The wait before a window is looked at again, and how often that is done for one step, and for
#: a window that still changes and brings no step.
WAIT_S = 0.3
MAX_LOOKS = 3
#: The waits before each look for what a step opened: most of it is there at the first.
OPENING_S = (0.03, 0.07, 0.15, 0.3)
#: How often the steps are planned anew because the window had changed under them.
MAX_AGAIN = 2
#: How much sooner than the start's limit the answer about the words is given up: the decision
#: gate counts a late one.
GATE_LEAD_S = 0.05
#: Kept of the run's time for letting its windows go.
RELEASE_S = 1.0


@dataclass(frozen=True)
class Outcome:
    kind: str
    why: str = ""
    app: str = ""
    #: What was done, in words, oldest first.
    done: tuple[str, ...] = ()
    #: A step that was sent and whose end nobody saw: it may have happened.
    maybe: str = ""
    #: The control that was not used: the agent's to go on with.
    left: str = ""
    #: The line of the window that answers the request.
    result: str = ""
    decisions: int = 0
    seconds: float = 0.0
    #: The language of the request, by a code the reply setting has, or ``""``.
    language: str = ""


class Env(Protocol):
    """What :func:`run` needs of the gateway."""

    session_key: str
    #: The decision model may be asked.
    asks: bool
    #: An order that :mod:`.words` reads may be done by the words alone.
    orders: bool
    #: How long after the ask the app and the kind of request have to be known.
    start_s: float
    #: How long one answer is waited for.
    wait_s: float

    async def call(
        self, tool: str, args: Mapping[str, Any], only: "Only | None", leave: "Leave | None"
    ) -> Result: ...

    async def apps(self) -> "tuple[AppName, ...]": ...

    def held(self) -> hold.RunState: ...

    def turn_open(self) -> bool: ...

    def step_started(self, tool: str, args: Mapping[str, Any]) -> str: ...

    def step_ended(self, step: str, *, error: str) -> None: ...

    def stopped(self, outcome: Outcome) -> None: ...


class _End(Exception):
    """Ends the run from inside a helper."""

    def __init__(self, kind: str, why: str = "", left: "Item | None" = None) -> None:
        super().__init__(kind)
        self.kind, self.why, self.left = kind, why, left


@dataclass
class _Run:
    env: Env
    request: str
    #: The hold as it was when the ask was accepted.
    began: hold.RunState
    #: Nothing is changed from then on, on the loop's clock.
    until: float
    app: AppName = AppName("")
    #: The app is the one in front, so nobody has to ask which one is meant.
    in_front: bool = False
    #: The answers about the words alone, and the language they are in.
    heard: "Mapping[str, Any]" = field(default_factory=dict)
    language: str = ""
    done: "list[str]" = field(default_factory=list)
    decisions: int = 0
    #: The one window of this run, from the first read on.
    only: "Only | None" = None
    #: The places of the rows that changed with no step made.
    restless: "frozenset[int]" = frozenset()
    #: What this run used on the page that is open, by ``Item.what``: how each switch should be, and
    #: each text with what its field held before.
    used: "set[What]" = field(default_factory=set)
    #: The page that is open as it was before this run used it.
    base: "Window | None" = None
    switched: "dict[What, bool]" = field(default_factory=dict)
    #: The switches that a press came after, which can lead to a page without them.
    left: "set[What]" = field(default_factory=set)
    typed: "dict[What, tuple[str, str]]" = field(default_factory=dict)
    #: The ways it opened, and what the window had before the last of them.
    opened: "set[What]" = field(default_factory=set)
    #: The rows that it selected since its last press.
    chosen: "set[What]" = field(default_factory=set)
    old: "frozenset[What]" = frozenset()
    #: The window in which it opened that.
    left_in: "tuple[Window, int] | None" = None
    #: :attr:`old` as it was there.
    had: "frozenset[What]" = frozenset()
    #: The numbers its presses took from the words.
    taken: "set[str]" = field(default_factory=set)
    #: The line that answers the request, as the last answers have it.
    result: "Row | None" = None
    #: A desktop call was started, so there may be something to let go of.
    dispatched: bool = False
    #: The chat shows that the window was looked at.
    look_shown: bool = False
    #: The step that was sent and whose end nobody saw.
    flying: str = ""

    def __post_init__(self) -> None:
        self.clock = asyncio.get_running_loop().time

    def may_act(self) -> bool:
        """Asked by the driver, on its own thread, right before it acts."""
        now, began = self.env.held(), self.began
        return (
            (now.session_key, now.stops, now.generation, now.state)
            == (self.env.session_key, began.stops, began.generation, hold.RUN_RUNNING)
            and self.clock() < self.until
            and self.env.turn_open()
        )

    def check(self) -> None:
        """End the run unless the hold is just as it was when the ask was accepted."""
        now, began = self.env.held(), self.began
        if (
            now.session_key != self.env.session_key
            or now.stops != began.stops
            or now.state not in (hold.RUN_RUNNING, hold.RUN_PAUSED)
        ):
            raise _End(STOPPED)
        if now.state != hold.RUN_RUNNING or now.generation != began.generation:
            raise _End(HANDOVER, WHY_PAUSED)

    def end(self, why: str, left: "Item | None" = None) -> _End:
        """The agent's from here: told what was done, or as if there had been no run."""
        return _End(HANDOVER if self.done or left else UNFIT, why, left)

    async def answer(
        self, ask: "Callable[..., Awaitable[Any]]", *args: Any, wait_s: float = 0.0, **kw: Any
    ) -> "Mapping[str, Any]":
        """The answers of the decision model to one request: the only way this run waits for
        them."""
        self.check()
        if self.decisions >= DEFAULT_DECISIONS:
            raise self.end(WHY_BUDGET)
        self.decisions += 1
        answers = await ask(
            *args, session_key=self.env.session_key, wait_s=wait_s or self.env.wait_s, **kw
        )
        if answers is None:
            raise self.end(WHY_NO_ANSWER)
        return answers

    # ── the start ──

    async def start(self, front: "AppName | None", until: float) -> "tuple[Window, Plan] | None":
        """The app's window and the first plan for it, or ``None`` where the app has to be started
        first. Nothing is done yet. Where the words alone say what to do, no model is asked: it can
        take an exact order for a doubtful one. Only the window tells whether a request is one, so
        that is waited for first, and where it has not come by *until*, on the loop's clock, the
        request is the agent's. Any other one needs its answers about the words by then."""
        if not self.request.strip():
            raise _End(UNFIT, WHY_UNCLEAR)
        ahead: "asyncio.Future[Window | None] | None" = None
        try:
            try:
                async with asyncio.timeout_at(until):
                    named = words.names_a_control(self.request)
                    self.pick(front, () if named else await self.env.apps())
            except asyncio.TimeoutError:
                raise _End(UNFIT, WHY_NO_ANSWER) from None
            exact = self.env.orders and self.in_front and words.names_one(self.request)
            if self.in_front and self.app.running and (exact or self.env.asks):
                # A look takes about as long as the answer about the words. Another app than the
                # one in front is not touched for nothing.
                ahead = _aside(self.look_ahead())
            if exact and ahead is not None:
                await asyncio.wait({ahead}, timeout=max(0.0, until - self.clock()))
                if not ahead.done():
                    raise _End(UNFIT, WHY_NO_ANSWER)
                window = ahead.result()
                if window is not None and (now := self.ordered(window)) is not None:
                    return window, now
            if not self.env.asks:
                raise _End(UNFIT, WHY_UNCLEAR)
            self.heard = await self.hear(until)
            self.language = decide.language_of(self.heard)
            if not self.app.running:
                return None
            window = await ahead if ahead is not None else None
            window = window or await self.read()
            now = self.ordered(window) if exact else None
            return window, now or await self.ask(window)
        finally:
            if ahead is not None:
                ahead.cancel()

    def ordered(self, window: Window) -> "Plan | None":
        """What the words alone say to do in *window*."""
        if (now := words.read(self.request, page_of(window))) is not None:
            self.language = words.language_of(self.request, now.steps[0].item.name)
        return now

    async def still_ordered(self, first: Window, window: Window) -> Window:
        """*window*, or the one that comes next, where the words alone name what they named in the
        *first* one: the same control, in the same row and under the same title. Nobody else looks
        whether it is the one that is meant."""

        def says(there: Window) -> "list[Any]":
            now = words.read(self.request, page_of(there))
            steps = now.steps if now is not None else ()
            return [(one.item.what, one.item.row, there.title_mark) for one in steps]

        for left in range(MAX_AGAIN, -1, -1):
            if says(window) == says(first):
                return window
            if left:
                # A list that loads again has no rows for a moment.
                await asyncio.sleep(WAIT_S)
                window = await self.read()
        raise self.end(WHY_STUCK)

    def pick(self, front: "AppName | None", known: "tuple[AppName, ...]") -> None:
        """Keep the app that the request is for, or end the run."""
        app = moves.pick_app(self.request, front, known)
        if app is None or never.app_refused(name=app.name, bundle_id=app.bundle_id):
            raise _End(UNFIT, WHY_UNCLEAR)
        if app.running:
            if not app.bundle_id:
                raise _End(UNFIT, WHY_UNCLEAR)
            # The app in front is meant with the window it had then.
            self.only = Only(app.bundle_id, app.pid, app.window_id)
        self.app, self.in_front = app, app is front

    async def hear(self, until: float) -> "Mapping[str, Any]":
        """The answers about the words alone. Ends the run where they speak against one, or where
        none came before *until*, on the loop's clock."""
        try:
            async with asyncio.timeout_at(until):
                heard = await self.answer(
                    decide.ask_words,
                    self.request,
                    self.app.name,
                    wait_s=max(0.01, until - self.clock() - GATE_LEAD_S),
                )
        except asyncio.TimeoutError:
            raise _End(UNFIT, WHY_NO_ANSWER) from None
        language = decide.language_of(heard)
        if not self.in_front and language in ("", *decide.NOUNS_HAVE_CAPITALS):
            # There "die Musik" is written as the app is. Not known, it could be there.
            raise _End(UNFIT, WHY_UNCLEAR)
        if why := plan.against(heard):
            raise _End(UNFIT, why)
        # To hide or close the window in front is for this app too. None is started for that.
        places = (decide.HERE, decide.ITSELF) if self.in_front else (decide.HERE,)
        if heard["place"].value not in places:
            raise _End(UNFIT, WHY_ELSEWHERE)
        return heard

    async def ask(self, window: Window) -> Plan:
        """What the decision model says to do in *window*. What may be meant and had no questions of
        its own is asked about once more."""
        self.show_look()
        if self.left_in is not None and not self.old and not page_left(*self.left_in, window):
            self.old = self.had  # the new page could not be loaded, and the one before is back
        page = page_of(window, self.old)
        used = [item.key for item in page.items if item.what in self.used]
        texts = moves.texts_for(page, self.request, used)
        came = self.came(window)
        wanted: "tuple[str, ...]" = ()
        while True:
            answers = await self.answer(
                decide.ask_window,
                page,
                self.request,
                texts=texts,
                done=self.done,
                wanted=wanted,
                came=came,
                turned=self.left_in is not None and not self.old,
            )
            got = plan.read(
                {**self.heard, **answers},
                page,
                self.request,
                texts,
                used=() if page.keypad else used,
                taken=self.taken,
                begun=bool(self.done),
                opened=" ".join(text for what in self.opened for text in what[2:]),
            )
            if not got.wanted or wanted:
                break
            wanted = got.wanted
        line = answers.get("result")
        key = line.value if line is not None and line.p >= PICK_P_MIN else ""
        self.result = next((row for row in came if f"e{row.index}" == key), None)
        return got

    def came(self, window: Window) -> "Sequence[Row]":
        """The lines that came up in *window* since this run used the page."""
        return moves.new_rows(self.base, window) if self.base is not None else ()

    # ── the calls ──

    async def call(
        self, tool: str, args: "Mapping[str, Any]", only: "Only | None", step: "Step | None" = None
    ) -> Result:
        """One Computer Use call. *step*: what it does, when it is not only a look. Then the person
        sees it, and it is kept as :attr:`flying` when it was sent and nobody saw it end."""
        self.check()
        said = step.said if step is not None else ""
        row = self.env.step_started(tool, {**args, ARG_APP: self.app.name}) if said else ""
        self.dispatched, error = True, ROW_REFUSED
        leave = Leave(self.may_act)
        try:
            result = await self.env.call(tool, args, only, leave)
            if result.ok:
                error = ROW_MAYBE if said and result.unsure else ""
            elif result.text in _HELD:
                error = result.text
            elif result.refusal or result.window is not None:
                error = ROW_CHANGED
        finally:
            # A call that is still on its way changes nothing from here on.
            if leave.close() and error:
                error, self.flying = ROW_MAYBE, said
            if row:
                self.env.step_ended(row, error=error)
        if self.flying:
            if result.window is not None and result.window.secure:
                raise _End(NEEDS_YOU, WHY_PASSWORD)
            raise _End(HANDOVER, WHY_REFUSED)
        return result

    def judge(self, result: Result, *, more: bool = False) -> None:
        """End the run where it cannot go on after *result*. *more*: no window was asked for."""
        window = result.window
        if result.refusal == PASSWORD:
            # Before anything was done the agent can have a use for the rest of the window.
            raise _End(NEEDS_YOU if self.done else UNFIT, WHY_PASSWORD)
        self.check()
        if result.refusal == TOO_BIG:
            raise self.end(WHY_TOO_BIG)
        if window is not None:
            self.look(window)
        elif result.refusal != OTHER_CONTROL and not (result.ok and more):
            raise self.end(WHY_REFUSED)
        if focus_guard.NOTE_CAME_TO_FRONT in result.said:
            # The person's own app lost the front to it.
            raise self.end(WHY_FOCUS)

    def look(self, window: Window) -> None:
        """End the run unless it may work in *window*."""
        if never.app_refused(name=window.app, bundle_id=window.bundle_id):
            raise self.end(WHY_REFUSED)
        if window.secure:
            raise _End(NEEDS_YOU if self.done else UNFIT, WHY_PASSWORD)
        if window.cut:
            raise self.end(WHY_TOO_BIG)
        if self.only is None or not self.only.window_id:
            self.only = Only(window.bundle_id, window.pid, window.window_id)

    async def look_ahead(self) -> "Window | None":
        """The window before the words are known to be for a run, or ``None`` where the app shows
        it only once that is turned on in it: it stays on, so a mere question never does that."""
        assert self.only is not None
        args = {ARG_APP: self.app.query, ARG_SCREENSHOT: False}
        result = await self.call(TOOL_GET_STATE, args, replace(self.only, ahead=True))
        if result.refusal == HIDDEN:
            return None
        self.judge(result)
        return result.window

    async def read(self) -> Window:
        """The window as it is now."""
        window = await self.last_look(gone=False)
        assert window is not None
        return window

    async def last_look(self, *, gone: bool = True) -> "Window | None":
        """The window as it is now, or ``None`` where it may be *gone* and is: a press can open
        another one, or close this one."""
        args = {ARG_APP: self.app.query, ARG_SCREENSHOT: False}
        result = await self.call(TOOL_GET_STATE, args, self.only)
        if gone and result.window is None and result.refusal in ("", OTHER_WINDOW):
            return None
        self.judge(result)
        return result.window

    async def launch(self) -> Window:
        """The window of the app, started in the background."""
        step = Step(OPEN, Item(0, "app", "", self.app.name, self.app.name))
        result = await self.call(TOOL_LAUNCH_APP, {ARG_APP: self.app.query}, self.only, step)
        if result.ok:
            self.done.append(step.said)
        self.judge(result)
        if not result.ok or result.window is None:
            raise _End(HANDOVER, WHY_REFUSED)
        self.app = AppName(self.app.name, result.window.bundle_id, running=True)
        return result.window

    # ── the steps ──

    def show_look(self) -> None:
        """Have the chat show that the window was read, before its text is sent or something is
        done in it."""
        if not self.look_shown:
            self.look_shown = True
            args = {ARG_APP: self.app.name, ARG_SCREENSHOT: False}
            self.env.step_ended(self.env.step_started(TOOL_GET_STATE, args), error="")

    def allow(self, step: Step, page: Page) -> None:
        """End the run before a *step* that is none of its own: one that code refuses whatever was
        answered about it, or one more use of the same control."""
        if len(self.done) >= DEFAULT_STEPS:
            raise self.end(WHY_BUDGET)
        if step.refused and not step.is_so:
            raise self.end(WHY_HARD_TO_UNDO, step.item)
        again = step.item.what in (self.opened if step.how == OPEN else self.used)
        if again and not (step.how == PRESS and page.keypad):
            raise self.end(WHY_STUCK)

    async def carry_out(
        self, steps: "tuple[Step, ...]", window: Window, *, by_words: bool = False
    ) -> "tuple[Window, tuple[Step, ...]]":
        """Make *steps* in *window*. Answers the window after them, and those that were not made
        because it had changed. *by_words*: nobody asks what a press brought up."""
        page, acted = page_of(window, self.old), frozenset[int]()
        for at, step in enumerate(steps):
            if step.leads and (self.switched or self.typed):
                # Once something else is open, nobody sees any more what was done here.
                window, _sure = await self.settled(window)
                page = page_of(window, self.old)
            item = page.same(step.item)
            if item is None:
                return window, steps[at:]
            was_so, step = step.is_so, replace(step, item=item)
            if was_so and not step.is_so:
                return window, steps[at:]  # nobody asked what a press of it does
            if not (step.is_so or step.possible):
                return window, steps[at:]  # the app can have filled the field itself meanwhile
            self.allow(step, page)
            self.show_look()
            if step.is_so:
                if not structured.just_read(window.read_at):
                    # It can have been turned while the model answered.
                    window = await self.read()
                    page, acted = page_of(window, self.old), frozenset()
                    item = page.same(step.item)
                    if item is None or not replace(step, item=item).is_so:
                        return window, steps[at:]
                self.done.append(step.said_so)
                self.note(step, window)
                continue
            # A step that leads to another window is the only one of its plan.
            more = step.how == OPEN or step.how == PRESS and by_words or at + 1 < len(steps)
            after = await self.make(step, window, more, acted)
            if after is None:
                now = await self.read()
                # What changed by itself once is not waited for again. Other rows have other
                # places.
                since = structured.changed(window.rows, now.rows)
                self.restless = frozenset() if since is None else self.restless | since
                return now, steps[at:]
            self.note(step, window)
            if step.how == OPEN:
                after = await self.shown(window)
                self.restless = frozenset()
            elif step.how == PRESS:
                # It can take the texts, and lead to a page that shows no switch of this one.
                self.typed, self.chosen, self.left = {}, set(), set(self.switched)
            if after is window:
                acted |= {place for place, row in enumerate(window.rows) if row.index == item.index}
            else:
                window, page, acted = after, page_of(after, self.old), frozenset()
        return window, ()

    async def make(
        self, step: Step, window: Window, more: bool, acted: "frozenset[int]"
    ) -> "Window | None":
        """Do *step*. Answers the window after it, *window* itself where nobody looked (*more*), or
        ``None`` when nothing was done because the window had changed."""
        assert self.only is not None
        self.result = None  # a step can take the line away that was it
        args: "dict[str, Any]" = {ARG_APP: self.app.query, ARG_ELEMENT_INDEX: step.item.index}
        if step.how == TYPE:
            tool, args[ARG_TEXT] = TOOL_TYPE_TEXT, step.text
        else:
            tool, args[ARG_CLICK_METHOD] = TOOL_CLICK, CLICK_METHOD_ACCESSIBILITY
        item = step.item

        def in_its_row(rows: "tuple[Row, ...]") -> bool:
            # Rows can differ in a figure alone, such as the alarms of a clock.
            its = page_of(replace(window, rows=rows)).same(item)
            return its is not None and its.index == item.index

        by_row = bool(item.what[-1])
        # A press of "Favorite" is for whatever song the window shows by then. "Play" says it all,
        # and a switch stays the same one.
        says_all = step.how != PRESS or words.ordinary(item, page_of(window, self.old))
        only = replace(
            self.only,
            title_mark=window.title_mark,
            rows=window.rows,
            restless=self.restless | acted,
            by_row=in_its_row if by_row else None,
            read_at=window.read_at if says_all else 0.0,
            listed=window.listed,
        )
        after, told, made, again = window, len(self.done), 0, False
        while made < step.times:
            if made:
                # A press can put rows before its button, whose number is another one's then.
                its = page_of(after, self.old).same(item)
                if its is None:
                    raise self.end(WHY_STUCK)
                item, args[ARG_ELEMENT_INDEX] = its, its.index
            goes_on = more or made + 1 < step.times
            once = replace(step, times=1)
            result = await self.call(tool, args, replace(only, more=goes_on), once)
            if result.ok:
                made += 1
                self.done[told:] = [replace(step, times=made).said]
            self.judge(result, more=goes_on)
            if not result.ok and not made:
                return None
            # In front nobody looks between two presses, so the refusal is what shows where the
            # last one moved the button. Not where the person did something since: it can be for
            # another row now.
            if not result.ok and (
                again
                or hold.POINT_OLD in result.text
                or hold.get_hold().point_refusal(after.pid, after.read_at, True)
            ):
                raise self.end(WHY_STUCK)
            again, after = not result.ok, result.window or after
            if not by_row:
                # The press itself can have changed all of the window but the control. With another
                # title it can be that of another page, such as the next product's.
                only = replace(only, rows=None)
        return after

    def note(self, step: Step, window: Window) -> None:
        """Keep what *step* did in *window*, for the looks after it."""
        what = step.item.what
        if step.how == OPEN:
            self.opened.add(what)
            if step.item.selects:
                self.chosen.add(what)
            if not step.is_so:
                # The check box of a task that was opened is that task's, whatever page is there.
                items = (one for one in page_of(window).items if one.what[-1] != step.item.name)
                self.old = self.had = frozenset(item.what for item in items)
                self.left_in = window, step.item.index
                self.used, self.switched, self.typed, self.base = set(), {}, {}, None
                self.left = set()
            return
        self.base = self.base or window
        self.used.add(what)
        if step.how in (ON, OFF):
            self.switched[what] = step.how == ON
        elif step.how == TYPE:
            held = next(row.held for row in window.rows if row.index == step.item.index)
            self.typed[what] = (step.text, held)
            self.taken |= plan.numbers_in(step.text, page_of(window), self.language)
        else:
            self.taken.add(str(step.times))

    def turned(self, before: Window, now: Window) -> bool:
        """Whether *now* shows something else than *before*. A time that runs on is not that."""
        since = structured.changed(before.rows, now.rows)
        if since is None or now.title_mark != before.title_mark:
            return True
        return bool(since - self.restless)

    async def shown(self, window: Window) -> Window:
        """The window once it shows something else than *window*, in which a step opened
        something."""
        for wait_s in OPENING_S:
            await asyncio.sleep(wait_s)
            now = await self.read()
            if self.turned(window, now):
                return now
        raise self.end(WHY_STUCK)

    async def settled(self, window: Window, tab: "Item | None" = None) -> "tuple[Window, bool]":
        """The window once it shows each switch as it should be, each text in its field and *tab* as
        the open one, and whether all of them could say so. It can show a change late."""
        for left in range(MAX_LOOKS, -1, -1):
            shows = self.as_wanted(window, tab)
            if shows is not False:
                return window, shows is True
            if left:
                await asyncio.sleep(WAIT_S)
                window = await self.read()
        raise self.end(WHY_STUCK)

    def as_wanted(self, window: Window, tab: "Item | None" = None) -> "bool | None":
        """Whether *window* shows what this run switched, typed and selected, and *tab* as the open
        one. ``None`` when a field has more in it than a row shows."""
        sure: "bool | None" = True
        items = page_of(window).items
        if tab is not None and not any(one.what == tab.what and one.selected for one in items):
            return False
        # A row can take the place of the one that was selected before it.
        if len(self.chosen) > 1 and any(
            item.what in self.chosen and not item.selected for item in items
        ):
            return False
        rows = [(item.what, row) for item, row in zip(items, window.rows)]
        for what, wanted in self.switched.items():
            shown = [row.on for its, row in rows if its == what]
            if shown != [wanted] and (shown or what not in self.left):
                return False
        for what, (text, was) in self.typed.items():
            held = [row.held for its, row in rows if its == what]
            took = moves.took_text(text, was, held[0]) if len(held) == 1 else False
            if took is False:
                return False
            sure = sure if took else None
        return sure

    # ── the run ──

    async def work(self, begun: "tuple[Window, Plan] | None") -> None:
        """Steps until the request is done."""
        if begun is None:
            window = await self.launch()
            begun = window, await self.ask(window)
        window, now = begun
        first, again, looks, looked = window, 0, 0, False
        while True:
            if not (now.steps or now.ends or now.left):
                # An app that was just started or opened something can still be loading.
                looks += 1
                if not self.done or looks > MAX_LOOKS:
                    raise self.end(now.why)
                await asyncio.sleep(WAIT_S)
                before, window = window, await self.read()
                here = self.left_in is not None and page_left(*self.left_in, window)
                if self.old and here and not self.turned(before, window):
                    self.old = frozenset()  # the new page stands still: what it has is its own
                    now = await self.ask(window)
                elif window.rows != before.rows:
                    now = await self.ask(window)
                elif self.used:
                    raise self.end(now.why)
                continue
            looks, steps = 0, now.found or now.steps
            window, rest = await self.carry_out(steps, window, by_words=now.by_words)
            if rest:
                again = 0 if len(rest) < len(steps) else again + 1
                if again > MAX_AGAIN:
                    raise self.end(WHY_STUCK)
                if now.by_words:
                    window = await self.still_ordered(first, window)
                else:
                    now = await self.ask(window)
                continue
            # What came up in place of a page can be a question, and nobody asks what it says.
            opened = steps[-1].item if now.by_words and steps[-1].how == OPEN else None
            window, sure = await self.settled(window, opened)
            if now.by_words:
                return
            if now.left is not None:
                raise self.end(WHY_HARD_TO_UNDO, now.left)
            # A line that came up with a step can be an error or a question.
            if now.ends and (not steps or sure and not self.came(window)):
                if steps or looked or self.base is None:
                    return
                # So can one that came up while the model answered, or it is the result.
                looked, seen = True, {row.words for row in self.came(window)}
                if (last := await self.last_look()) is not None:
                    window, _sure = await self.settled(last)
                came = {row.words for row in self.came(window)} if last is not None else set()
                if self.result is not None and self.result.words not in came:
                    self.result = None
                if seen.issuperset(came):
                    return
            now = await self.ask(window)


async def run(
    request: str, front: "AppName | None", env: Env, *, began: hold.RunState, at: float
) -> Outcome:
    """Finish *request*, or say why not. Raises only on cancellation.

    *began*: the hold as it was when the ask was accepted, *at* on the loop's clock.
    """
    started = time.monotonic()
    until = at + DEFAULT_SECONDS - RELEASE_S
    # As a tool types it: accents in one sign with their letter, and no hidden signs.
    current = _Run(env, sanitize_string(request), began, until)

    def outcome(end: _End) -> Outcome:
        line = current.result if end.kind == DONE else None
        return Outcome(
            kind=end.kind,
            why=end.why,
            app=current.app.name,
            done=tuple(current.done),
            maybe=current.flying,
            left=end.left.line if end.left else "",
            result=line.words[len(line.role) :].strip() if line is not None else "",
            decisions=current.decisions,
            seconds=round(time.monotonic() - started, 2),
            language=current.language,
        )

    end = _End(DONE)
    try:
        try:
            async with asyncio.timeout_at(until):
                await current.work(await current.start(front, at + env.start_s))
        except _End as why:
            end = why
        except asyncio.TimeoutError:
            end = _End(HANDOVER if current.dispatched else UNFIT, WHY_BUDGET)
        except Exception as exc:
            # The class only: a message can quote the window.
            logger.warning("desktop fast run failed (%s)", type(exc).__name__)
            end = _End(HANDOVER if current.dispatched else UNFIT, WHY_REFUSED)
        finally:
            if current.dispatched:
                await _release(env)
        try:
            current.check()
        except _End as why:
            # Whatever the last answer was, the person's stop is the end of it. A pause takes
            # back only a success: nobody looks at the window until they resume.
            end = why if STOPPED == why.kind or end.kind == DONE else end
    except asyncio.CancelledError:
        # The person's Stop, most of all. What was done is still told to the next turn.
        env.stopped(outcome(_End(STOPPED)))
        raise
    return outcome(end)


async def _release(env: Env) -> None:
    """Drop the windows this run read, so no later call acts on an index it never saw. A call
    that takes longer than :data:`RELEASE_S`, or a stop meanwhile, is not waited for."""
    await asyncio.wait({_aside(env.call(TOOL_END_TURN, {}, None, None))}, timeout=RELEASE_S)


def _aside(work: "Coroutine[Any, Any, _T]") -> "asyncio.Task[_T]":
    """*work* in a task of its own. Where nobody waits for its end, nobody hears of its failure."""
    task = asyncio.create_task(work)
    task.add_done_callback(lambda done: done.cancelled() or done.exception())
    return task


__all__ = [
    "CUT",
    "DONE",
    "HANDOVER",
    "NEEDS_YOU",
    "ROW_CHANGED",
    "ROW_MAYBE",
    "ROW_REFUSED",
    "STOPPED",
    "UNFIT",
    "WHY_STUCK",
    "Env",
    "Outcome",
    "run",
]
