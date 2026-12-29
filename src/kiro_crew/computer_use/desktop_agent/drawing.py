"""What the desktop agent has drawn on the screen: placing it, watching it, taking it down.

One :class:`Drawings` per gateway, and one way onto the screen. :meth:`Drawings.draw` asks
first whether the chat may draw. It has the drawing child (:mod:`..annotation`) measure the
texts, and finds the app and its elements. Then it takes the turn, reads the screen once, judges
by that one reading every mark that is there and every new one, and passes one gate straight
into the send. While anything is shown, a watch reads and judges every :data:`WATCH_SECS`. The
rule is the same (:func:`..drawing_screen_macos.why_not`), so a mark goes when its reason to be
there does. What cannot be read, or not in time, is a no: from one read of the screen to the end
of the next look there are :data:`LATE_SECS`, showing the scene included, or all goes. The child
is told that end with every scene and every keep, and keeps it when this process is stalled.

**What ends a drawing.** All that is shown is one scene with one end: a call that draws sets
it anew for everything (:data:`..drawing_items.MAX_SECONDS` at most, by the child's own clock
too). What ends it sooner, and what takes only the marks on a window away, is the table in
``computer-use.md``, "Writing and drawing on the screen". A turn that ends as it should leaves
the drawing: "look here" must outlive the reply that says it.

The ends may be called from any thread. Each raises one counter, which a call notes before its
first wait (:meth:`Drawings.begin`); a clear is noted on the calls under way, for its own chat.
The gate sends nothing for a call that is over by then, and a scene on its way is taken down
again.

:func:`shared` makes the one instance; the hooks below reach it only once it was made.
"""

from __future__ import annotations

import asyncio
import logging
import time
import weakref
from concurrent.futures import Future
from contextlib import suppress
from dataclasses import dataclass, field, replace
from functools import cache, partial
from typing import Any, Callable, Final

from kiro_crew.computer_use import drawing_items as di
from kiro_crew.computer_use import drawing_screen_macos as ds
from kiro_crew.computer_use import floors
from kiro_crew.computer_use.annotation import DrawingChild
from kiro_crew.computer_use.annotation_proc import LATE_SECS
from kiro_crew.computer_use.desktop_agent import hold
from kiro_crew.platform import redact_via_context

logger = logging.getLogger(__name__)

WATCH_SECS: Final = 0.25
#: How long a call waits for one reading of the screen.
READ_SECS: Final = 2.0
#: How long the app and its elements may take to find.
AIM_SECS: Final = 15.0
MAX_APP_CHARS: Final = 200
#: What a row of a list, a table or an outline is.
ROWS: Final = frozenset({"AXRow"})
#: How long an acting call waits for the drawing to be gone.
GONE_SECS: Final = 0.3

FAILED: Final = "the drawing could not be shown"
UNREADABLE: Final = "the screen could not be read, so nothing was drawn"
OFF: Final = "Computer Use or Ask Kiro Crew is off"
NO_APP: Final = "name the app to draw on its window or an element"
ELEMENT_MOVED: Final = (
    "that element moved, or cannot be told from another; call computer_get_state again, or "
    "place the item by points"
)
NOT_IN_VIEW: Final = "that element is not in view; scroll it into view and read again"
UNSIGNED: Final = (
    "there is no free place beside it for the ghost that signs it; draw it larger or elsewhere"
)
TOUCHED: Final = "the person scrolled, clicked or typed meanwhile; look at the window again"
OTHER_DESKTOP: Final = (
    "that window is on another desktop, and a drawing shows only on the one the person has "
    "on the screen. Read the window and tell the person in words, or ask them to switch to it"
)
OFF_SCREEN: Final = (
    "that app has no window on the screen now: it is hidden, or its window is minimized. Read "
    "the window and tell the person in words, or ask them to open it"
)
OTHER_WINDOW: Final = (
    "the last computer_get_state read another window of that app; call it again for this one"
)
STUCK: Final = "the drawing's process was killed but has not ended, so it may still be shown"
ENDED: Final = (
    "it was stopped or cleared, an action began, or the request ended, before it was drawn"
)


class DrawRefused(Exception):
    """Why a whole call draws nothing, as a sentence for the model."""


@dataclass(frozen=True)
class Request:
    """The checked arguments of one ``screen_draw``; each item is checked on its own."""

    items: tuple[Any, ...]
    app: str = ""
    display: int = 0
    seconds: int = di.DEFAULT_SECONDS


@dataclass(frozen=True)
class Shown:
    """One mark on the screen."""

    id: str
    #: The call that drew it: one ghost signs each call's strokes on each display.
    call: int
    mark: di.Mark
    display: di.Rect
    window: "ds.WindowAt | None"
    #: The ghost that signs its call's strokes, when it stands by this one.
    sign: "di.Mark | None" = None


@dataclass(eq=False)
class Begun:
    """A call under way: what it found as it began, and when, its chat once that is known, and
    the chats that cleared since."""

    ends: int
    run: int
    at: float
    session_key: str = ""
    cleared: set[str] = field(default_factory=set)


@dataclass(frozen=True)
class _Aim:
    """The window of the app a request names, and its elements' frames inside it."""

    window_id: int
    pid: int
    #: The window as it was when the frames were read; ``None`` when none was.
    bounds: "di.Rect | None" = None
    #: Each named element's frame in the window, or why it has none.
    frames: "dict[int, di.Rect | str]" = field(default_factory=dict)


def read_request(body: "dict[str, Any]") -> Request:
    """The arguments of a call. Raises :class:`DrawRefused`."""
    if unknown := sorted(set(body) - {"items", "app", "display", "seconds"}):
        raise DrawRefused(f"unknown argument {str(unknown[0])[:20]}")
    items = body.get("items")
    if not isinstance(items, list) or not 1 <= len(items) <= di.MAX_ITEMS:
        raise DrawRefused(f"items is a list of 1 to {di.MAX_ITEMS} items")
    app = body.get("app", "")
    if not isinstance(app, str) or len(app) > MAX_APP_CHARS:
        raise DrawRefused("app is the name of an app")
    display = _whole(body, "display", 0, 0, 16)
    seconds = _whole(body, "seconds", di.DEFAULT_SECONDS, 1, di.MAX_SECONDS)
    return Request(tuple(items), app.strip(), display, seconds)


def _whole(body: "dict[str, Any]", key: str, default: int, low: int, high: int) -> int:
    value = body.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise DrawRefused(f"{key} is a whole number from {max(low, 1)} to {high}")
    return value


class Drawings:
    """The marks on the screen, and the watch that takes them down."""

    def __init__(
        self,
        *,
        child: "DrawingChild | None" = None,
        read: Callable[[], ds.Screen] = ds.read,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._child = child if child is not None else DrawingChild()
        self._read = read
        self._clock = clock
        self._calls = 0
        self._loop: "asyncio.AbstractEventLoop | None" = None
        #: The watch of the scene that is shown, and that scene's own mark: each scene has one.
        self._watch: "asyncio.Task[None] | None" = None
        self._scene: object = None
        self._ending: "Future[None] | None" = None
        #: How often what is in the making was called off.
        self._ends = 0
        self._begun: "weakref.WeakSet[Begun]" = weakref.WeakSet()
        # Event loop only. One call draws at a time, and one change of what is shown; an end
        # waits for neither.
        self._drawing = asyncio.Lock()
        self._turn = asyncio.Lock()
        #: What is on the screen.
        self.shown: tuple[Shown, ...] = ()
        self._displays: tuple[Any, ...] = ()
        #: When the scene ends, and when the screen was last read and allowed what is shown.
        self._until = 0.0
        self._read_at = 0.0
        #: The desktop chat whose drawing is shown, and whether it may stay. Neither is kept
        #: once nothing is shown.
        self._owner = ""
        self._allowed: Callable[[], bool] = lambda: False

    # ── drawing ──

    async def draw(
        self,
        request: Request,
        *,
        session_key: str,
        call: Begun,
        allowed: Callable[[], bool],
        refusal: Callable[[], "str | None"],
        near_pid: int = 0,
    ) -> "dict[str, Any]":
        """Draw *request* for the desktop chat *session_key*. Raises :class:`DrawRefused`.

        *call* is :meth:`begin` from before the call's first wait. *allowed*, asked on a worker
        thread before anything is read and with every read of the screen, says whether this
        chat may still draw. *refusal* is the hold's answer to a new act of this run.
        *near_pid* is the app the person asked about: without a display or an app in the
        request, its display is drawn on.
        """
        call.session_key = session_key
        scrub = cache(redact_via_context)
        self._loop = asyncio.get_running_loop()
        if why := await _within(READ_SECS, lambda: refusal() if allowed() else OFF):
            raise DrawRefused(why)
        texts = await _within(READ_SECS, partial(di.texts, request.items, scrub))
        async with self._drawing:
            try:
                # Without the turn, so the watch goes on meanwhile.
                await self._child.start()
                measured = await self._child.measure(texts)
                if measured is None:
                    raise DrawRefused(FAILED)
                aim = await _within(AIM_SECS, partial(_aim, request, session_key))
                async with self._turn:
                    await self._child.start()
                    if self.shown and not await self._child.keep(self._late_at()):
                        self._forget()  # the child is a new one, or cleared itself
                    try:
                        screen = await _within(READ_SECS, partial(self._look, allowed))
                    except DrawRefused:
                        # Nor is there anything to say that what is shown may stay.
                        await self._finish()
                        raise
                    # The gate: from here to the send nothing waits.
                    if self._is_over(call):
                        raise DrawRefused(ENDED)
                    if screen is None:
                        raise DrawRefused(OFF)
                    mine = self.shown if session_key == self._owner else ()
                    stay = self._stay(mine, screen)
                    place = partial(_item, aim=aim, screen=screen, scrub=scrub, measured=measured)
                    made, answer = self._placed(
                        request, aim, screen, near_pid, len(stay), call.at, place
                    )
                    marks = _signed(stay + made, screen)
                    _unsigned(answer, made, marks)
                    if marks != mine:
                        until = self._clock() + request.seconds if answer["drawn"] else self._until
                        self._scene = object()  # so the watch of the old one has no say in it
                        await self._put(marks, screen, until, partial(self._is_over, call))
                        if self._is_over(call):
                            await self._finish()
                            raise DrawRefused(ENDED)
                        if marks and not self.shown:
                            raise DrawRefused(FAILED)
                        if marks:
                            self._owner, self._allowed = session_key, allowed
                    return answer
            finally:
                if not self.shown:
                    await self._finish()

    def begin(self) -> Begun:
        """Note that a call begins, before its first wait."""
        call = Begun(self._ends, hold.get_hold().snapshot().generation, self._clock())
        self._begun.add(call)
        return call

    def _is_over(self, call: Begun) -> bool:
        """Whether an end, a newer run or a clear of its own chat came since *call* began."""
        now = self._ends, hold.get_hold().snapshot().generation
        return now != (call.ends, call.run) or call.session_key in call.cleared

    async def clear(self, session_key: str) -> int:
        """Take down what the chat *session_key* has drawn, and what it has in the making: how
        many items there were. Nothing of another chat's is touched. All of it is off the screen
        when this returns; raises :class:`DrawRefused` when the child did not end."""
        calls = list(self._begun)
        for call in calls:
            call.cleared.add(session_key)
        if self._child.stuck:
            await self._child.stop()
            if self._child.stuck:
                raise DrawRefused(STUCK)
        if session_key not in (self._owner, *(call.session_key for call in calls)):
            return 0
        count = len(self.shown) if session_key == self._owner else 0
        if count:
            await self._finish()
        async with self._turn:  # a scene on its way is gone when its call gives the turn back
            if self._child.stuck:
                raise DrawRefused(STUCK)
            return count

    def _placed(
        self,
        request: Request,
        aim: "_Aim | None",
        screen: ds.Screen,
        near_pid: int,
        there: int,
        began: float,
        place: Callable[..., "tuple[di.Mark, ds.WindowAt | None, di.Rect]"],
    ) -> "tuple[tuple[Shown, ...], dict[str, Any]]":
        """Each item as a mark on its display, and the answer with what was cut or refused."""
        window = _window(aim, screen)
        display = _display(request, screen, window, near_pid)
        self._calls += 1
        room = di.MAX_SHOWN - there
        shown: list[Shown] = []
        cut: list[dict[str, Any]] = []
        refused: list[dict[str, Any]] = []
        elsewhere: list[dict[str, Any]] = []
        for number, raw in enumerate(request.items, 1):
            try:
                if len(shown) >= room:
                    raise di.ItemRefused(f"{di.MAX_SHOWN} items are the most at once; clear first")
                mark, on, where = place(raw, window=window, display=display)
                if on is not None and screen.touched_at > began:
                    raise di.ItemRefused(TOUCHED)
            except di.ItemRefused as exc:
                refused.append({"item": number, "why": str(exc)})
                continue
            if mark.cut:
                cut.append({"item": number, "what": mark.cut})
            if where != display:
                elsewhere.append({"item": number, "display": screen.displays.index(where) + 1})
            name = f"{self._calls}.{number}"
            shown.append(Shown(name, self._calls, mark, where, on))
        answer: dict[str, Any] = {
            "drawn": len(shown),
            "seconds": request.seconds,
            "display": screen.displays.index(display) + 1,
            "displays": [f"{int(d[2])} x {int(d[3])}" for d in screen.displays],
        }
        said = {"on_another_display": elsewhere, "cut": cut, "refused": refused}
        return tuple(shown), {**answer, **{key: value for key, value in said.items() if value}}

    # ── the child ──

    async def _put(
        self,
        marks: tuple[Shown, ...],
        screen: ds.Screen,
        until: float,
        over: Callable[[], bool] = lambda: False,
    ) -> None:
        """Show exactly *marks* until *until*, a scene of its own with its own watch, unless it
        is *over* by the time it is sent. Nothing is left when not all are shown."""
        self._read_at, count = screen.at, 0
        scene = _scene(marks, screen.displays, until - self._clock(), self._late_at())
        if marks:
            with suppress(asyncio.TimeoutError, TimeoutError):
                count = await asyncio.wait_for(self._child.show(scene, over), self._left())
        if not count or count != len(scene["items"]):
            await self._finish()
            return
        self.shown, self._displays = marks, (screen.displays, screen.ids)
        self._until, self._scene = until, object()
        self._start_watch()

    def _late_at(self) -> float:
        """Until when what is shown may stand on the last read of the screen."""
        return self._read_at + LATE_SECS

    def _left(self) -> float:
        return max(0.0, self._late_at() - self._clock())

    def _forget(self) -> None:
        self.shown, self._owner, self._allowed, self._scene = (), "", lambda: False, None

    async def _finish(self) -> None:
        self._forget()
        await self._child.stop()

    # ── the watch ──

    def _start_watch(self) -> None:
        self._watch = asyncio.ensure_future(self._run_watch(self._scene))

    async def _run_watch(self, scene: object) -> None:
        while self._scene is scene:
            # From one read to the next, however long the child took to answer.
            await asyncio.sleep(max(0.0, self._read_at + WATCH_SECS - self._clock()))
            if self._scene is scene:
                await self.look_again()

    async def look_again(self) -> None:
        """One look of the watch. When it is not over in time (:meth:`_late_at`), for a slow read,
        a call that has the turn or a child that does not answer, everything goes, unless
        another scene is shown by then."""
        scene = self._scene
        try:
            await asyncio.wait_for(self._look_once(scene), self._left())
        except (asyncio.TimeoutError, TimeoutError):
            logger.debug("a look at the screen took too long")
            if self._scene is scene:
                await self._finish()

    async def _look_once(self, scene: object) -> None:
        """Drop what may not be there now, and say so to the child."""
        async with self._turn:
            before = self.shown
            left: tuple[Shown, ...] = ()
            if self._scene is not scene or not before:
                return
            try:
                screen = await _within(READ_SECS, partial(self._look, self._allowed))
                left = _signed(self._stay(before, screen), screen) if screen else ()
            except DrawRefused:
                logger.debug("the drawing may not stay", exc_info=True)
            if self._scene is not scene:
                return  # ended meanwhile
            if not left:
                await self._finish()
            elif left != before:
                await self._put(left, screen, self._until)
            else:
                self._read_at = screen.at
                if not await self._child.keep(self._late_at()):
                    await self._finish()

    def _look(self, allowed: Callable[[], bool]) -> "ds.Screen | None":
        """BLOCKING. The screen now, or ``None`` when the chat may not draw any more."""
        screen = self._read() if allowed() else None
        return screen if allowed() else None

    def _stay(self, marks: tuple[Shown, ...], screen: ds.Screen) -> tuple[Shown, ...]:
        """Which of the shown *marks* may stay on *screen*."""
        if (screen.displays, screen.ids) != self._displays or self._clock() >= self._until:
            return ()
        return tuple(
            s
            for s in marks
            if not ds.why_not(s.mark, s.window, screen)
            and (s.sign is None or not ds.why_not(s.sign, s.window, screen))
            and (s.window is None or screen.touched_at <= self._read_at)
        )

    # ── the ends, from any thread ──

    def end(self, reason: str) -> "Future[None] | None":
        """Take everything down, and let nothing in the making be shown. What is done when
        all of it is gone, or ``None`` when nothing was ever drawn. Never raises."""
        logger.debug("the drawing ends: %s", reason)
        self._ends += 1
        loop, finish = self._loop, self._finish()
        try:
            if loop is not None:
                self._ending = asyncio.run_coroutine_threadsafe(finish, loop)
                return self._ending
        except RuntimeError:
            logger.debug("the drawing's loop is closed", exc_info=True)
        finish.close()
        return None

    def acted(self) -> None:
        """BLOCKING, for a moment: the run is about to act on an app, so the drawing goes
        first. Its child is killed from this thread, whatever the gateway's loop does. Returns
        when it has exited, or after :data:`GONE_SECS`; at once when no child runs. Never
        raises."""
        running, ending = self._child.running, self.end("the run acts")
        if running and ending is not None:
            self._child.kill()
            try:
                ending.result(GONE_SECS)
            except Exception:
                logger.debug("the drawing did not go in time", exc_info=True)

    def run_changed(self, run: hold.RunState) -> None:
        """The hold moved. A Pause, a Stop and another chat's run end the drawing. A run that
        is over calls off only what is in the making."""
        if run.state in (hold.RUN_PAUSED, hold.RUN_STOPPED):
            self.end(f"run {run.state}")
        elif self._owner and run.session_key != self._owner:
            self.end("another chat's run")
        elif run.state == hold.RUN_IDLE:
            self._ends += 1

    def turn_failed(self, session_key: str) -> None:
        """The turn of the chat *session_key*, of whatever kind, was stopped or failed. What it
        has in the making went with its run (:meth:`run_changed`)."""
        if session_key == self._owner:
            self.end("turn stopped")

    async def shutdown(self) -> None:
        """The gateway ends."""
        self._ends += 1
        await self._finish()
        if self._watch is not None:
            self._watch.cancel()


def _scene(
    shown_marks: tuple[Shown, ...], displays: tuple[di.Rect, ...], seconds: float, late: float
) -> "dict[str, Any]":
    """What is shown, as the child reads it: the marks, and a ghost for each call's strokes."""
    items: list[dict[str, Any]] = []
    # The ghosts first, so no stroke is there before what says whose it is.
    marks = [(f"g{s.id}", s.display, s.sign) for s in shown_marks if s.sign is not None]
    for name, display, mark in [*marks, *((s.id, s.display, s.mark) for s in shown_marks)]:
        items.append(
            {
                "id": name,
                "display": displays.index(display),
                # A tenth of a point: all that may be shown then fits one command.
                "strokes": [[[round(x, 1), round(y, 1)] for x, y in s] for s in mark.strokes],
                "lines": [[line.text, list(line.rect)] for line in mark.lines],
                "color": mark.color,
                "width": mark.width,
                "size": mark.size,
            }
        )
    places = [list(d) for d in displays]
    return {"displays": places, "items": items, "seconds": seconds, "late": late}


def _signed(marks: tuple[Shown, ...], screen: ds.Screen) -> tuple[Shown, ...]:
    """*marks* with one ghost for each call's strokes on each display; a text carries its own.

    The ghost is judged as a mark is. Where *screen* leaves no place for it, the shape it
    would stand by is left out.
    """
    groups: dict[tuple[int, di.Rect], list[Shown]] = {}
    for shown in marks:
        if not shown.mark.lines:
            groups.setdefault((shown.call, shown.display), []).append(shown)
    signs: dict[str, di.Mark] = {}
    out: set[str] = set()
    for (_call, display), group in groups.items():
        while group and not any(s.sign for s in group):
            off = [(*s.window.bounds[:2], *di.WINDOW_BUTTONS) for s in group if s.window]
            off += [b for s in group for b in ds.above(s.window, screen)]
            index, sign = di.glyph_mark([s.mark for s in group], display, off)
            by = group[index]
            if sign is not None and not ds.why_not(sign, by.window, screen):
                signs[by.id] = sign
                break
            out.add(by.id)
            group.remove(by)
    return tuple(
        replace(s, sign=signs[s.id]) if s.id in signs else s for s in marks if s.id not in out
    )


def _unsigned(answer: "dict[str, Any]", made: tuple[Shown, ...], marks: tuple[Shown, ...]) -> None:
    """Say in *answer* which of the new marks were left out for want of a place to sign, and
    how many are shown."""
    answer["on_screen"] = len(marks)
    kept = {s.id for s in marks}
    if left_out := [s for s in made if s.id not in kept]:
        answer["drawn"] -= len(left_out)
        answer.setdefault("refused", []).extend(
            {"item": int(s.id.split(".")[1]), "why": UNSIGNED} for s in left_out
        )


def _item(
    raw: Any,
    *,
    aim: "_Aim | None",
    window: "ds.WindowAt | None",
    screen: ds.Screen,
    display: di.Rect,
    scrub: Callable[[str], str],
    measured: "dict[tuple[str, float], list[float]]",
) -> "tuple[di.Mark, ds.WindowAt | None, di.Rect]":
    """One item as a mark, the window it belongs to and its display. Raises
    :class:`~..drawing_items.ItemRefused`."""
    kind = di.kind_of(raw)
    element, start = (
        None if index is None else _frame(index, aim, window)
        for index in (di.element_of(raw, kind), di.start_of(raw, kind))
    )
    # What its points are fractions of is one question, and whose window it is on another: an
    # item at an element is on that element's.
    frame = display
    inside = di.place_of(raw, di.IN_DISPLAY if aim is None else di.IN_WINDOW) == di.IN_WINDOW
    if not inside and element is None:
        window = None
    elif window is None:
        raise di.ItemRefused(NO_APP)
    else:
        frame = window.bounds if inside else display
        # Where the item itself is: a window can lie on two displays.
        on = ds.display_of(element or di.span(raw, frame) or frame, screen.displays)
        if on is None:
            raise di.ItemRefused("that place is on no display")
        display = on
    place = di.Place(frame, display, element, start)
    mark = di.make(raw, place, scrub, lambda text, size: measured[text, size])
    if why := ds.why_not(mark, window, screen):
        free = ds.free_of_settings(mark.rect, display, screen) if why == ds.WHY_SETTINGS else ""
        raise di.ItemRefused(why + free)
    if not di.within(mark, display):
        raise di.ItemRefused("it would go past the edge of its display; draw it further in")
    return mark, window, display


def _frame(index: int, aim: "_Aim | None", window: "ds.WindowAt | None") -> di.Rect:
    """Where the element *index* is now. Raises :class:`~..drawing_items.ItemRefused`."""
    if aim is None or window is None:
        raise di.ItemRefused(NO_APP)
    found = aim.frames[index]
    if isinstance(found, str):
        raise di.ItemRefused(found)
    rect = (window.bounds[0] + found[0], window.bounds[1] + found[1], found[2], found[3])
    if min(rect[2:]) <= 0 or not _in_view(rect, window.bounds):
        raise di.ItemRefused(NOT_IN_VIEW)
    return rect


def _window(aim: "_Aim | None", screen: ds.Screen) -> "ds.WindowAt | None":
    """The aimed window as it is on *screen*. Raises :class:`DrawRefused` when it is not
    there, or not where its elements were read."""
    if aim is None:
        return None
    for window in screen.windows:
        if window.bounds != ds.EVERYWHERE and (window.window_id, window.pid, window.layer) == (
            aim.window_id,
            aim.pid,
            0,
        ):
            if aim.bounds is None or floors.same_frame(aim.bounds, window.bounds):
                return window
            raise DrawRefused("its window is moving; try again")
    raise DrawRefused("the app has no window on the screen to draw on")


def _display(
    request: Request, screen: ds.Screen, window: "ds.WindowAt | None", near_pid: int
) -> di.Rect:
    """The display the items not placed in a window are on. Raises :class:`DrawRefused`."""
    displays = screen.displays
    if request.display:
        if request.display > len(displays):
            raise DrawRefused(f"there are {len(displays)} displays, the main one is 1")
        return displays[request.display - 1]
    near = (
        w
        for w in screen.windows
        if w.pid == near_pid and w.layer == 0 and w.bounds != ds.EVERYWHERE
    )
    window = window or next(near, None)
    found = ds.display_of(window.bounds, displays) if window is not None else None
    return found or displays[0]


async def _within(seconds: float, step: Callable[[], Any]) -> Any:
    """*step*'s answer from a worker of computer use, or :class:`DrawRefused` for none in
    time, or once the gateway stops."""
    from kiro_crew.computer_use.dispatch_pool import run_dispatch
    from kiro_crew.computer_use.types import ComputerUseError

    def stopping() -> Any:
        raise DrawRefused(ENDED)

    try:
        return await asyncio.wait_for(run_dispatch(step, stopping), seconds)
    except DrawRefused:
        raise
    except ComputerUseError as exc:
        raise DrawRefused(redact_via_context(str(exc))) from exc
    except Exception as exc:
        logger.debug("a drawing's read failed", exc_info=True)
        raise DrawRefused(UNREADABLE) from exc


def _aim(request: Request, session_key: str) -> "_Aim | None":
    """BLOCKING. The window and the elements *request* names, by the rules of the
    ``computer_*`` tools, or ``None`` when it names no app."""
    if not request.app:
        return None
    from kiro_crew.computer_use import enable_state, policy, service
    from kiro_crew.computer_use.types import StaleIndex

    svc = service.get_shared_service()
    target = svc.resolve_app(request.app)
    cfg = enable_state.load_policy_config(enable_state.load_state())
    if refused := policy.check_app(target, cfg, verify_anchor=svc.anchor_verifier()):
        raise DrawRefused(redact_via_context(refused))
    if target.other_space:
        raise DrawRefused(OTHER_DESKTOP)
    if target.off_screen:
        raise DrawRefused(OFF_SCREEN)
    wanted = {
        raw[key]
        for raw in request.items
        for key in ("element", "from")
        if isinstance(raw, dict) and type(raw.get(key)) is int
    }
    if not wanted:
        return _Aim(target.window_id, target.pid)
    frames: dict[int, di.Rect | str] = {}
    try:
        last = svc.index.last_read(target, session_key=session_key)
        if last is not None and last != target.window_key:
            raise StaleIndex(OTHER_WINDOW)
        snap = svc.cached(target, session_key=session_key)
    except StaleIndex as exc:
        frames = dict.fromkeys(wanted, redact_via_context(str(exc)))
        return _Aim(target.window_id, target.pid, None, frames)
    # The window is read again, by the budget its indices came from: each element is taken
    # where it is now, and must still be the one the model was shown.
    budget = snap.walk_budget or service.snapshot_request()
    walk = svc.backend.snapshot(target, replace(budget, want_image=False))
    fresh = walk.snapshot if walk.ok else None
    whole = (
        fresh is not None
        and snap.window_bounds == fresh.window_bounds
        # What was not read can hold another one just like it.
        and not any(
            s.truncated or s.depth_truncated or (s.narrowed and not s.walked) for s in (snap, fresh)
        )
    )
    # The rows the reply had no room for count too: one of them may be just like it.
    walked = snap.walked or snap.elements
    for index in wanted:
        try:
            svc.element(snap, index)
        except StaleIndex as exc:
            frames[index] = redact_via_context(str(exc))
            continue
        at = _found(index, walked, fresh.elements) if whole and fresh else None
        frames[index] = ELEMENT_MOVED if at is None or not fresh else _seen(fresh.elements, at)
    bounds = fresh.window_bounds if fresh is not None else None
    return _Aim(target.window_id, target.pid, bounds, frames)


def _in_view(rect: di.Rect, area: di.Rect) -> bool:
    """Whether the middle of *rect* lies in *area*."""
    return di.overlap((rect[0] + rect[2] / 2, rect[1] + rect[3] / 2, 0.001, 0.001), area)


def _seen(walk: "tuple[Any, ...]", at: int) -> "di.Rect | str":
    """The frame of the element at *at*, or why it has none that can be seen: its middle must lie
    in every container around it that has a frame, a scroll area for one, and not under what the
    list around its row shows beside the rows, such as the header the rows scroll behind."""
    line, frame = _line(walk, at), walk[at].frame
    if frame is None or any(walk[i].frame and not _in_view(frame, walk[i].frame) for i in line[1:]):
        return NOT_IN_VIEW
    for row, parent in zip(line, line[1:]):
        for rec in walk[parent + 1 : parent + len(_holds(walk, parent))]:
            head = rec.depth == walk[row].depth and rec.role not in (*ROWS, "AXColumn")
            if walk[row].role in ROWS and head and rec.frame and _in_view(frame, rec.frame):
                return NOT_IN_VIEW
    return frame


def _found(index: int, shown: "tuple[Any, ...]", now: "tuple[Any, ...]") -> "int | None":
    """Where in *now* the element is that surely is the one the model was *shown* at *index*, or
    ``None``. Both are whole walks of one window, in the order of its tree.

    It is at the same path from the window down: each container on the way, and the element, has
    the same role, subrole and title and the same place among its siblings. It has a title or a
    value of its own, which is the same, and nothing beside it is just like it. In a row the
    whole row must hold the same besides, and no row beside it may hold just that; a row is known
    by what it holds.
    """
    at = next(i for i, rec in enumerate(shown) if rec.index == index)
    path, was = _path(shown, at), _company(shown, at)
    for i, rec in enumerate(now):
        if _says(rec) == _says(shown[at]) and _path(now, i) == path:
            return i if was and _company(now, i) == was else None
    return None


def _says(rec: Any) -> "tuple[str, str, str, str]":
    from kiro_crew.computer_use import render

    return rec.role, rec.subrole, *render.known_by(rec)


def _line(walk: "tuple[Any, ...]", at: int) -> "list[int]":
    """The positions of the element at *at* and of each container around it, nearest first."""
    line = [at]
    for i in range(at - 1, -1, -1):
        if walk[i].depth < walk[line[-1]].depth:
            line.append(i)
    return line


def _path(walk: "tuple[Any, ...]", at: int) -> "list[tuple[Any, ...]]":
    """The way to the element at *at*: what each step below the window is, and its place."""
    line = _line(walk, at)
    return [
        (*_says(walk[i])[:3], sum(r.depth == walk[i].depth for r in walk[parent + 1 : i]))
        for i, parent in zip(line, line[1:])
    ]


def _company(walk: "tuple[Any, ...]", at: int) -> "list[tuple[Any, ...]]":
    """All that the row around the element at *at* holds, or outside rows what it says itself.
    Empty when it says nothing, when another in the row, or beside it, says just the same, or
    when another row beside that row, or beside one around it, holds just the same."""
    line, own = _line(walk, at), _says(walk[at])
    rows = [i for i in line if walk[i].role in ROWS]
    held = _holds(walk, rows[0]) if rows else _holds(walk, line[min(1, len(line) - 1)], 1)
    said = held if rows[:1] == [at] else [(0, *own)]
    twins = sum(tuple(rest) == own for _below, *rest in held)
    if twins > 1 or not any(title or value for *_what, title, value in said):
        return []
    for row, parent in zip(line, line[1:]):
        if row in rows and _alike(walk, row, parent) > 1:
            return []
    return held if rows else said


def _alike(walk: "tuple[Any, ...]", row: int, parent: int) -> int:
    """How many in *parent* hold just what the *row* in it holds, itself included."""
    held, end = _holds(walk, row), parent + len(_holds(walk, parent))
    beside = (i for i in range(parent + 1, end) if walk[i].depth == walk[row].depth)
    return sum(_holds(walk, i) == held for i in beside)


def _holds(walk: "tuple[Any, ...]", top: int, deep: int = 99) -> "list[tuple[Any, ...]]":
    """The element at *top* and all it holds, *deep* levels of it, each by what it is and says."""
    rows = []
    for i in range(top, len(walk)):
        rec, below = walk[i], walk[i].depth - walk[top].depth
        if i > top and below <= 0:
            break
        if below <= deep:
            rows.append((below, *_says(rec)))
    return rows


_shared: "Drawings | None" = None


def shared() -> Drawings:
    """The gateway's one :class:`Drawings`. Event loop only."""
    global _shared
    if _shared is None:
        _shared = Drawings()
    return _shared


def made() -> "Drawings | None":
    """The one :func:`shared` made, or ``None`` when nothing was ever drawn."""
    return _shared


def reset() -> None:
    """Forget the shared one, for tests."""
    global _shared
    _shared = None


__all__ = [
    "DrawRefused",
    "Drawings",
    "Request",
    "Shown",
    "made",
    "read_request",
    "reset",
    "shared",
]
