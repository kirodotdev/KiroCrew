"""A fast desktop run: read the window, ask, act, and stop as soon as anything is unclear.

:func:`run` finishes one request inside one window with no agent turn. The decision model
judges (:mod:`.decide`), code offers the moves and refuses some whatever was answered
(:mod:`.moves`, :mod:`.never`), and every move is an ordinary Computer Use call through
``structured.dispatch_structured``, so each refusal of ``tools._dispatch`` holds.

It ends one of these ways (:class:`Outcome`):

* ``unfit``: not a task for it, or no answer in time. Nothing was changed, and the ordinary
  turn goes on with the person's words;
* ``done``;
* ``needs_you``: the next move is one the person has to make: it may be hard to take back,
  it is on the closed list, or the window has a password field. Never handed to the agent;
* ``stopped``: the person's Stop, or Computer Use turned off;
* ``handover``: it could not finish. The ordinary turn goes on, and is told what was done.

A run never waits for the person and never starts again. It belongs to the hold as it was
when the ask was accepted, and reads it before each question, around each call and at the end
(:meth:`_Run.check`): a stop ends the run as stopped, and a pause, the person taking the app
back or a Resume meanwhile hands it over, with the agent held by the same pause. Its time
counts from the ask: a short limit up to the first look at the window, and one for all of it,
the last clean-up included.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field, replace
from typing import Any, Awaitable, Callable, Mapping, Protocol

from kiro_crew.computer_use import focus_guard, structured
from kiro_crew.computer_use.desktop_agent import decide, hold, moves, never
from kiro_crew.computer_use.desktop_agent.moves import AppName, Move
from kiro_crew.computer_use.structured import (
    OTHER_CONTROL,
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
    NO,
    YES,
)

logger = logging.getLogger(__name__)

UNFIT = "unfit"
DONE = "done"
NEEDS_YOU = "needs_you"
STOPPED = "stopped"
HANDOVER = "handover"

#: Why, as one word: for the summary the agent reads and for the log.
WHY_UNCLEAR = "unclear"
WHY_NO_ANSWER = "no_answer"
WHY_HARD_TO_UNDO = "hard_to_undo"
WHY_PASSWORD = "password_field"
WHY_PAUSED = "paused"
WHY_STUCK = "stuck"
WHY_OFF_PATH = "off_path"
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
)

#: One move's wait, and how many looks in a row may bring no move before the run is stuck.
WAIT_S = 0.3
MAX_IDLE = 3
#: How much sooner than the start's limit an answer of the start is given up.
GATE_LEAD_S = 0.05
#: Kept of the run's time for letting its windows go, and then for the person's last input to
#: be decided.
RELEASE_S = 1.0
SETTLE_S = hold.PANEL_INPUT_SETTLE_SECS


@dataclass(frozen=True)
class Outcome:
    kind: str
    why: str = ""
    app: str = ""
    #: What was done, in words, oldest first.
    done: tuple[str, ...] = ()
    #: A move that was sent and whose end nobody saw: it may have happened.
    maybe: str = ""
    #: The move that was left for the person.
    left: str = ""
    #: What its control is called and what it holds, where it has them.
    left_label: str = ""
    left_held: str = ""
    #: The line of the window that answers the request.
    result: str = ""
    decisions: int = 0
    seconds: float = 0.0
    #: The language of the request, by a code the reply setting has, or ``""``.
    language: str = ""


class Env(Protocol):
    """What :func:`run` needs of the gateway."""

    session_key: str
    #: How long after the ask the request must be known to be one for a run.
    start_s: float
    #: How long one answer is waited for.
    wait_s: float

    async def call(
        self, tool: str, args: Mapping[str, Any], only: "Only | None", leave: "Leave | None"
    ) -> Result: ...

    async def apps(self) -> "tuple[AppName, ...]": ...

    def held(self) -> hold.RunState: ...

    def turn_open(self) -> bool: ...

    def settle(self) -> None:
        """BLOCKING, 300 ms at most: input of the person that just came is decided."""

    def note_target(self, name: str, pid: int) -> None: ...

    def step_started(self, tool: str, args: Mapping[str, Any]) -> str: ...

    def step_ended(self, step: str, *, error: str) -> None: ...

    def stopped(self, outcome: Outcome) -> None: ...


class _End(Exception):
    """Ends the run from inside a helper."""

    def __init__(self, kind: str, why: str = "", left: "Move | None" = None) -> None:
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
    text: str = ""
    language: str = ""
    done: "list[str]" = field(default_factory=list)
    decisions: int = 0
    #: Looks in a row that brought no move.
    idle: int = 0
    #: The one window of this run, from the first read on.
    only: "Only | None" = None
    looked: bool = False
    #: The words of controls whose last press changed nothing.
    dropped: "frozenset[str]" = frozenset()
    #: The window that they left as it was.
    still: "Window | None" = None
    #: The last move, and the window it was made in.
    used: "tuple[Move, Window] | None" = None
    #: The places of the rows that changed with no move made.
    restless: "frozenset[int]" = frozenset()
    #: The window shows that the last move did what it should: a fact, so nobody is asked.
    took: bool = False
    #: The switches this run has seen to, by ``Row.what``, and whether each should be on.
    switches: "dict[tuple[str, str, str], bool]" = field(default_factory=dict)
    #: A desktop call was started, so there may be something to let go of.
    dispatched: bool = False
    #: The move that was sent and whose end nobody saw.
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

    async def answer(
        self, ask: "Callable[..., Awaitable[Any]]", *args: Any, wait_s: float = 0.0, **kw: Any
    ) -> Any:
        """One answer of the decision model: the only way this run waits for one."""
        self.check()
        self.decisions += 1
        return await ask(
            *args, session_key=self.env.session_key, wait_s=wait_s or self.env.wait_s, **kw
        )

    # ── the start ──

    async def start(self, front: "AppName | None", until: float) -> None:
        """Whether the request is one for a run, its app and its text. Nothing is done yet.
        An answer that comes after *until*, on the loop's clock, is none."""
        request, clock = self.request, self.clock

        def left() -> float:
            # The decision gate counts a late answer, so its own wait ends a little before.
            return max(0.01, until - clock() - GATE_LEAD_S)

        if never.names_hard_act(request) or not request.strip():
            raise _End(UNFIT, WHY_HARD_TO_UNDO)
        if clock() >= until:
            raise _End(UNFIT, WHY_NO_ANSWER)
        try:
            async with asyncio.timeout_at(until):
                app = moves.pick_app(request, front, await self.env.apps())
                if app is None or never.app_refused(name=app.name, bundle_id=app.bundle_id):
                    raise _End(UNFIT, WHY_UNCLEAR)
                if app.running:
                    if not app.bundle_id:
                        raise _End(UNFIT, WHY_UNCLEAR)
                    # The app in front is meant with the window it had then.
                    self.only = Only(app.bundle_id, app.pid, app.window_id)
                self.app = app
                fit = await self.answer(decide.fit, request, app.name, wait_s=left())
                if fit is None:
                    raise _End(UNFIT, WHY_NO_ANSWER)
                self.language = fit.language
                if app is not front and fit.language in ("", *decide.NOUNS_HAVE_CAPITALS):
                    # There "die Musik" is written as the app is. Not known, it could be there.
                    raise _End(UNFIT, WHY_UNCLEAR)
                if fit.types:
                    self.text = moves.text_in(request, app.name)
                if not fit.ok or fit.types and not self.text:
                    raise _End(UNFIT, WHY_UNCLEAR)
                if self.text and not await self.answer(
                    decide.check_text, request, self.text, wait_s=left()
                ):
                    raise _End(UNFIT, WHY_UNCLEAR)
        except asyncio.TimeoutError:
            raise _End(UNFIT, WHY_NO_ANSWER) from None

    # ── the app ──

    async def call(
        self,
        tool: str,
        args: "dict[str, Any]",
        move: str = "",
        judged: "Window | None" = None,
    ) -> Result:
        """One Computer Use call as a step the person sees. *move*: what it does, when it is
        not only a read; kept as :attr:`flying` when it was sent and nobody saw it end. *judged*:
        the window it was judged in."""
        self.check()
        step = self.env.step_started(tool, {**args, ARG_APP: self.app.name})
        self.dispatched, error = True, ROW_REFUSED
        leave = Leave(self.may_act, self.env.settle)
        try:
            only = (
                replace(
                    self.only,
                    title_mark=judged.title_mark,
                    rows=judged.rows,
                    restless=self.restless,
                )
                if self.only and judged is not None
                else self.only
            )
            result = await self.env.call(tool, args, only, leave)
            if result.ok:
                error = ROW_MAYBE if move and result.unsure else ""
            elif result.text in _HELD:
                error = result.text
            elif result.refusal or result.window is not None:
                error = ROW_CHANGED
        finally:
            # A call that is still on its way changes nothing from here on.
            if leave.close() and error:
                error, self.flying = ROW_MAYBE, move
            self.env.step_ended(step, error=error)
        if self.flying:
            if result.window is not None and result.window.secure:
                raise _End(NEEDS_YOU, WHY_PASSWORD)
            raise _End(HANDOVER, WHY_REFUSED)
        if result.ok and move:
            if not result.said:
                # The app was open by then, and not by this run.
                raise _End(HANDOVER, WHY_REFUSED)
            self.done.append(move)
        if result.refusal == PASSWORD:
            raise _End(NEEDS_YOU, WHY_PASSWORD)
        self.check()
        if result.refusal == TOO_BIG:
            raise _End(HANDOVER, WHY_TOO_BIG)
        if result.window is not None:
            self.look(result.window)
        elif result.refusal != OTHER_CONTROL:
            raise _End(HANDOVER, WHY_REFUSED)
        if focus_guard.NOTE_CAME_TO_FRONT in result.said:
            # The person's own app lost the front to it.
            raise _End(HANDOVER, WHY_FOCUS)
        return result

    def look(self, window: Window) -> None:
        """End the run unless it may work in *window*."""
        if never.app_refused(name=window.app, bundle_id=window.bundle_id):
            raise _End(HANDOVER, WHY_REFUSED)
        if window.secure:
            raise _End(NEEDS_YOU, WHY_PASSWORD)
        if window.cut:
            raise _End(HANDOVER, WHY_TOO_BIG)
        if not self.looked:
            self.looked = True
            self.only = Only(window.bundle_id, window.pid, window.window_id)
            # From here on the person's own input in this app pauses the run.
            self.env.note_target(window.app, window.pid)

    async def read(self) -> Window:
        """The window as it is now."""
        args = {ARG_APP: self.app.query, ARG_SCREENSHOT: False}
        result = await self.call(TOOL_GET_STATE, args)
        assert result.window is not None
        return result.window

    async def first_window(self) -> Window:
        """The app's window, started in the background when the app is not running."""
        if self.app.running:
            return await self.read()
        opened = f"Opened {self.app.name}"
        result = await self.call(TOOL_LAUNCH_APP, {ARG_APP: self.app.query}, opened)
        if not result.ok or result.window is None:
            raise _End(HANDOVER, WHY_REFUSED)
        self.app = AppName(self.app.name, result.window.bundle_id, running=True)
        return result.window

    async def act(self, move: Move, window: Window) -> Window:
        """Make *move*, and answer the window after it, or the window as it is now when
        *move* was not made because the window had changed."""
        args: "dict[str, Any]" = {ARG_APP: self.app.query, ARG_ELEMENT_INDEX: move.index}
        typed = self.text
        if move.kind == moves.TYPE:
            tool = TOOL_TYPE_TEXT
            args[ARG_TEXT] = self.text
        else:
            tool = TOOL_CLICK
            args[ARG_CLICK_METHOD] = CLICK_METHOD_ACCESSIBILITY
        result = await self.call(tool, args, decide.said(move), window)
        if not result.ok:
            self.rest()
            now = result.window or await self.read()
            # What changed by itself once is not waited for again. Other rows have other places.
            since = structured.changed(window.rows, now.rows)
            self.restless = frozenset() if since is None else self.restless | since
            return now
        after = result.window
        assert after is not None
        if move.kind == moves.TYPE:
            self.text = ""
        if after.rows == window.rows and after.title_mark == window.title_mark:
            # A press that changed nothing is not offered again until something changes.
            self.dropped, self.still = self.dropped | {move.words}, after
        self.used = (move, window)
        self.idle = 0
        self.took = move.kind == moves.TYPE and moves.took_text(move, typed, window, after)
        return after

    async def switch(self, move: Move, wanted: bool, window: Window) -> Window:
        """Have the switch of *move* be as *wanted*: pressed once, and only if it is not. A
        window can show the change late, so it is looked at again before the run gives up."""
        if move.on == wanted:
            self.done.append(f"Found {move.words} {moves.ON[wanted]} already")
        else:
            made = len(self.done)
            window = await self.act(move, window)
            if len(self.done) == made:
                return window
        self.switches[move.what] = wanted
        while not self.as_wanted(window):
            window = await self.wait()
        self.idle = 0
        return window

    def as_wanted(self, window: Window) -> bool:
        """Whether *window* shows every switch of this run as it should be."""
        return all(
            [row.on for row in window.rows if row.what == what] == [wanted]
            for what, wanted in self.switches.items()
        )

    def shows_itself(self, judged: Window, shown: Window) -> bool:
        """Whether the one control that this run used says itself that it is done, whatever else
        goes on in the window, as while music plays: a switch, which :meth:`as_wanted` sees to,
        a button that the press gave another name (Play is Pause now), or the field that was
        typed into, and that is in both windows the same."""
        if len(self.done) != 1 or self.switches or self.used is None:
            return len(self.done) == 1 and bool(self.switches)
        move, before = self.used

        def became(window: Window) -> "Row | None":
            kinds = [[row.what[:2] for row in one.rows] for one in (before, window)]
            if kinds[0] != kinds[1] or any(row.what == move.what for row in window.rows):
                return None
            row = next((row for row in window.rows if row.index == move.index), None)
            # A field needs no name to be the one that was typed into.
            return row if row is not None and (row.name or move.kind == moves.TYPE) else None

        now = became(shown)
        return now is not None and now == became(judged)

    async def wait(self) -> Window:
        self.rest()
        await asyncio.sleep(WAIT_S)
        return await self.read()

    def rest(self) -> None:
        """One more look with no move made."""
        self.idle += 1
        if self.idle > MAX_IDLE:
            raise _End(HANDOVER, WHY_STUCK)

    # ── the loop ──

    async def loop(self) -> str:
        """Moves until the request is done. Answers the result line, or ``""``."""
        first = window = await self.first_window()
        again = False  # The window changed under a yes to "done", which is asked once more.
        while True:
            if len(self.done) >= DEFAULT_STEPS or self.decisions >= DEFAULT_DECISIONS:
                raise _End(HANDOVER, WHY_BUDGET)
            if self.still and (window.rows, window.title_mark) != (
                self.still.rows,
                self.still.title_mark,
            ):
                self.dropped, self.still = frozenset(), None
            space = moves.offer(
                window, text=self.text, dropped=self.dropped, switches=self.switches
            )
            if space is None:
                raise _End(HANDOVER, WHY_TOO_BIG)
            step = await self.answer(
                decide.step,
                self.request,
                window,
                space,
                done=self.done,
                text=self.text,
                took=self.took,
            )
            if step is None:
                raise _End(HANDOVER, WHY_NO_ANSWER)
            if step.off_path >= YES or step.as_expected <= NO:
                raise _End(HANDOVER, WHY_OFF_PATH)
            if again and step.done < YES:
                raise _End(HANDOVER, WHY_UNCLEAR)
            if step.done >= YES:
                if not self.done or self.text:
                    # Nothing was done, or the text was not typed: that is not this request.
                    raise _End(HANDOVER, WHY_UNCLEAR)
                result = await self.result(first, window)
                # It can change while the model answers, as when an app takes a change back.
                shown = await self.read()
                if not self.as_wanted(shown):
                    raise _End(HANDOVER, WHY_OFF_PATH)
                # Under another title it can be another song or document.
                if shown.title_mark == window.title_mark:
                    if shown.rows == window.rows:
                        return result
                    if self.shows_itself(window, shown):
                        return ""
                if again:
                    # Nobody judged the window as it is now, and it does not come to rest.
                    raise _End(HANDOVER, WHY_UNCLEAR)
                window, again = shown, True
                continue
            if step.op == decide.OP_WAIT or not step.op and not self.idle:
                # Not sure what comes next: the window may still be changing.
                window = await self.wait()
                continue
            offered = {decide.OP_PRESS: space.press, decide.OP_TYPE: space.fields}
            move = offered.get(step.op, {}).get(step.target)
            if move is None:
                if step.op in offered and not self.idle:
                    # Sure of the kind of move and not of the control: asked once more.
                    self.rest()
                    continue
                raise _End(HANDOVER, WHY_STUCK)
            if moves.never_moves(move):
                raise _End(NEEDS_YOU, WHY_HARD_TO_UNDO, move)
            judged = await self.answer(decide.judge, self.request, window, space, move)
            if judged is None:
                # Nobody judged the move, so it is not made here. The agent goes on, with
                # its own permission cards.
                raise _End(HANDOVER, WHY_NO_ANSWER)
            if judged.undoable is not True:
                raise _End(NEEDS_YOU, WHY_HARD_TO_UNDO, move)
            if move.on is None:
                window = await self.act(move, window)
            elif judged.wanted is None:
                raise _End(HANDOVER, WHY_UNCLEAR)
            else:
                window = await self.switch(move, judged.wanted, window)

    async def result(self, first: Window, now: Window) -> str:
        rows = list(moves.new_rows(first, now))
        if not rows:
            return ""
        row = await self.answer(decide.shown_result, self.request, rows)
        return "" if row is None else row.words[len(row.role) :].strip()


async def run(
    request: str, front: "AppName | None", env: Env, *, began: hold.RunState, at: float
) -> Outcome:
    """Finish *request*, or say why not. Raises only on cancellation.

    *began*: the hold as it was when the ask was accepted, *at* on the loop's clock.
    """
    started = time.monotonic()
    until = at + DEFAULT_SECONDS - RELEASE_S - SETTLE_S
    current = _Run(env, request, began, until)

    def outcome(end: _End, result: str = "") -> Outcome:
        return Outcome(
            kind=end.kind,
            why=end.why,
            app=current.app.name,
            done=tuple(current.done),
            maybe=current.flying,
            left=end.left.words if end.left else "",
            left_label=end.left.label if end.left else "",
            left_held=end.left.held if end.left else "",
            result=result,
            decisions=current.decisions,
            seconds=round(time.monotonic() - started, 2),
            language=current.language,
        )

    end, result = _End(DONE), ""
    try:
        try:
            async with asyncio.timeout_at(until):
                await current.start(front, at + env.start_s)
                result = await current.loop()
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
        if end.kind == DONE:
            try:
                async with asyncio.timeout_at(at + DEFAULT_SECONDS):
                    await asyncio.to_thread(env.settle)
            except asyncio.TimeoutError:
                end = _End(HANDOVER, WHY_BUDGET)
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
    return outcome(end, result if end.kind == DONE else "")


async def _release(env: Env) -> None:
    """Drop the windows this run read, so no later call acts on an index it never saw. A call
    that takes longer than :data:`RELEASE_S`, or a stop meanwhile, is not waited for."""
    letting_go = asyncio.ensure_future(env.call(TOOL_END_TURN, {}, None, None))
    letting_go.add_done_callback(lambda done: done.cancelled() or done.exception())
    await asyncio.wait({letting_go}, timeout=RELEASE_S)


__all__ = [
    "DONE",
    "HANDOVER",
    "NEEDS_YOU",
    "ROW_CHANGED",
    "ROW_MAYBE",
    "ROW_REFUSED",
    "STOPPED",
    "UNFIT",
    "Env",
    "Outcome",
    "run",
]
