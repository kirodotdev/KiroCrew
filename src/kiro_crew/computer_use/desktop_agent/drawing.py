"""What the desktop agent has drawn on the screen: placing it, keeping it right, ending it.

One :class:`Drawings` per gateway holds the marks of every desktop chat. :meth:`Drawings.draw`
has the drawing child (:mod:`..annotation`) measure the texts, finds the app and its elements,
reads the screen once, and places and judges each new item by that one reading
(:func:`..drawing_screen_macos.why_not`).

**What ends a mark** is one of these, each logged with its reason: the time its call gave, if it
gave one (kept by the child too), :meth:`Drawings.clear` of
the chat that drew it, the person's Stop, Computer Use or Ask Kiro Crew turned off, its chat
closed, its display gone, the end of the gateway. Nothing else does: no click, no action, no ask,
no turn and no slow read.

**What hides it for a while.** A watch reads the screen every :data:`WATCH_SECS` while a mark is
kept, and the child shows just what may be there now, where it belongs now: a mark on a window
follows that window, and waits while the window is away or covered there. Nothing is shown beside a
password field or a macOS prompt, nor while the screen cannot be read; the child sees to that
itself when this process is stalled (:data:`..annotation_proc.STALE_SECS`). A child that ended or does
not answer is started again. The table is in ``computer-use.md``, "Writing and drawing on the
screen".

An end is noted on the calls under way (:meth:`Drawings.begin`), and one it is for draws nothing.
Neither does a call whose run was paused, stopped, over or followed by another one meanwhile: that
is asked of new marks alone.

:func:`shared` makes the one instance; the hooks below reach it only once it was made.
"""

from __future__ import annotations

import asyncio
import logging
import math
import secrets
import time
import weakref
from concurrent.futures import Future
from dataclasses import dataclass, field, replace
from functools import cache, partial
from typing import Any, Callable, Final

from kiro_crew.computer_use import drawing_items as di
from kiro_crew.computer_use import drawing_screen_macos as ds
from kiro_crew.computer_use import floors
from kiro_crew.computer_use.annotation import DrawingChild, in_time
from kiro_crew.computer_use.desktop_agent import hold
from kiro_crew.platform import redact_via_context

logger = logging.getLogger(__name__)

WATCH_SECS: Final = 0.25
#: How long the watch waits after a child that could not be made to show the marks.
RETRY_SECS: Final = 5.0
#: How long one reading of the screen may take before it counts as unreadable.
READ_SECS: Final = 2.0
#: How long the app and its elements may take to find.
AIM_SECS: Final = 15.0
MAX_APP_CHARS: Final = 200
#: What a row of a list, a table or an outline is.
ROWS: Final = frozenset({"AXRow"})

FAILED: Final = "the drawing could not be shown"
UNREADABLE: Final = "the screen could not be read, so nothing was drawn"
WHY_UNREADABLE: Final = "the screen cannot be read"
#: Why one mark, or all, is not in sight, for the log.
WHY_AWAY: Final = "its window is closed, minimized or on another desktop"
WHY_LOST: Final = "its window's place cannot be read"
WHY_OUTSIDE: Final = "its window no longer reaches that place, or lies on no display"
WHY_CUT: Final = "its text does not fit whole on the display"
WHY_UNSIGNED: Final = "there is no free place for its ghost"
WHY_NO_DISPLAY: Final = "its display is not there"
WHY_PROCESS: Final = "its process did not show it"
WHY_FAULT: Final = "a look at the screen failed"
WHY_LATE: Final = "Kiro Crew is very busy, and its last look at the screen is too old"
NO_APP: Final = "name the app to draw on its window or an element"
ELEMENT_MOVED: Final = (
    "that element moved, or cannot be told from another; call computer_get_state again, or "
    "place the item by points"
)
NOT_IN_VIEW: Final = "that element is not in view; scroll it into view and read again"
UNSIGNED: Final = (
    "there is no free place beside it for the ghost that signs it; draw it larger or elsewhere"
)
OTHER_DESKTOP: Final = (
    "that window is on another desktop, and a new drawing needs it on the one the person has "
    "on the screen. Read the window and tell the person in words, or ask them to switch to it"
)
OFF_SCREEN: Final = (
    "that app has no window on the screen now: it is hidden, or its window is minimized. Read "
    "the window and tell the person in words, or ask them to open it"
)
OTHER_WINDOW: Final = (
    "the last computer_get_state read another window of that app; call it again for this one"
)
ENDED: Final = "it was cleared, or its run was stopped, paused or replaced, before it was drawn"
STUCK: Final = "the drawing's process was told to end and has not, so it may still be shown"
#: What a call's answer says of its items' time. The agent tells the person no more than this.
STAYS: Final = (
    "until screen_clear, the person's Stop, Computer Use or Ask Kiro Crew turned off, or this chat "
    "closed. An item on a display, not on a window, goes with that display, and all go when Kiro "
    "Crew quits. Nothing else ends it"
)
STAYS_FOR: Final = "for {seconds} seconds, or if sooner "


class DrawRefused(Exception):
    """Why a whole call draws nothing, as a sentence for the model."""


@dataclass(frozen=True)
class Request:
    """The checked arguments of one ``screen_draw``; each item is checked on its own."""

    items: tuple[Any, ...]
    app: str = ""
    display: int = 0
    #: ``None``: until somebody clears it.
    seconds: "int | None" = None


@dataclass(frozen=True)
class Shown:
    """One mark that is kept, where it was placed."""

    id: str
    #: The call that drew it: one ghost signs each call's strokes on each display.
    call: int
    mark: di.Mark
    #: The display it is on, and that display's id.
    display: di.Rect
    display_id: int
    window: "ds.WindowAt | None"
    chat: str = ""
    until: float = 0.0
    #: When its call began.
    at: float = 0.0
    #: Asked on a worker: why its chat may not draw any more, or ``""``.
    why_off: Callable[[], str] = field(default=lambda: "", compare=False)
    #: The ghost that signs its call's strokes, when it stands by this one.
    sign: "di.Mark | None" = None


@dataclass(eq=False)
class Begun:
    """A call under way: the run it is of, and the chats whose drawings ended since it began
    (``""``: every chat's)."""

    run: int
    at: float = 0.0
    ended: set[str] = field(default_factory=set)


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
    seconds = _whole(body, "seconds", 1, 1) if "seconds" in body else None
    return Request(tuple(items), app.strip(), display, seconds)


def _whole(body: "dict[str, Any]", key: str, default: int, low: int, high: float = math.inf) -> int:
    value = body.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        most = "" if high == math.inf else f" to {high}"
        raise DrawRefused(f"{key} is a whole number from {max(low, 1)}{most}")
    return value


class Drawings:
    """The marks that are kept, and the watch that shows them where they belong."""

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
        #: Begins each item's id, so an id of an earlier gateway names nothing of this one's.
        self._born = f"{secrets.token_hex(3)}."
        self._loop: "asyncio.AbstractEventLoop | None" = None
        self._watch: "asyncio.Task[None] | None" = None
        self._ending: "Future[None] | None" = None
        #: The calls under way; one that is over is forgotten with its request.
        self._begun: "weakref.WeakSet[Begun]" = weakref.WeakSet()
        # Event loop only. One call draws at a time, one change of what is shown, one reading.
        self._drawing = asyncio.Lock()
        self._turn = asyncio.Lock()
        self._seeing = asyncio.Lock()
        #: The reading that is under way, also when nobody waits for it any more.
        self._reading: "asyncio.Future[Any] | None" = None
        #: The marks that are kept, and the last reading; ``None`` when it failed.
        self.shown: tuple[Shown, ...] = ()
        self._screen: "ds.Screen | None" = None
        #: What the child has, those of it that are in sight, and the marks it has had once.
        self._sent: "tuple[Any, tuple[Shown, ...]]" = (None, ())
        self._in_sight: tuple[Shown, ...] = ()
        self._late = False
        self._drawn: set[str] = set()
        #: Which marks are hidden, and why, as the log last said.
        self._hiding: dict[str, str] = {}

    # ── drawing ──

    async def draw(
        self,
        request: Request,
        *,
        session_key: str,
        call: Begun,
        why_off: Callable[[], str],
        refusal: Callable[[], "str | None"],
        near_pid: int = 0,
    ) -> "dict[str, Any]":
        """Draw *request* for the desktop chat *session_key*. Raises :class:`DrawRefused`.

        *call* is :meth:`begin` from before the call's first wait. *why_off*, asked on a worker
        thread before anything is read and with every read of the screen, says why this chat may
        not draw. *refusal* is the hold's answer to a new act of this run. *near_pid* is the app
        the person asked about: without a display or an app in the request, its display is drawn
        on.
        """
        scrub = cache(redact_via_context)
        if why := await _within(READ_SECS, lambda: why_off() or refusal()):
            raise DrawRefused(why)
        texts = await _within(READ_SECS, partial(di.texts, request.items, scrub))
        async with self._drawing:
            try:
                await self._child_runs()
                measured = await self._child.measure(texts)
                if measured is None:
                    raise DrawRefused(FAILED)
                aim = await _within(AIM_SECS, partial(_aim, request, session_key))
                screen, off = await self._see({session_key: why_off})
                async with self._turn:
                    self._drop_ended(screen, off)
                    run = hold.get_hold().snapshot()
                    going = run.state == hold.RUN_RUNNING and run.generation == call.run
                    if not going or call.ended & {"", session_key}:
                        raise DrawRefused(ENDED)
                    if session_key in off:
                        raise DrawRefused(off[session_key])
                    if screen is None:
                        raise DrawRefused(UNREADABLE)
                    place = partial(_item, aim=aim, screen=screen, scrub=scrub, measured=measured)
                    made, answer = self._placed(request, aim, screen, near_pid, place)
                    marks = _signed(made, screen)
                    _unsigned(answer, made, marks)
                    ends = request.seconds
                    # A number no clock can hold is no end either.
                    until = math.inf if ends is None or ends > 1e15 else self._clock() + ends
                    new = {s.id for s in marks}
                    self.shown += tuple(
                        replace(
                            s, sign=None, chat=session_key, until=until, at=call.at, why_off=why_off
                        )
                        for s in marks
                    )
                    if marks:
                        fine = await self._refresh(screen)
                        if not new & {s.id for s in self.shown}:
                            raise DrawRefused(ENDED)
                        if not fine:
                            self._drop(FAILED, lambda s: s.id in new)
                            raise DrawRefused(FAILED)
                    answer["on_screen"] = sum(s.chat == session_key for s in self._in_sight)
                    if marks and (why := _hidden(screen, not self._late)):
                        answer["hidden"] = f"{why}. It shows by itself once that is over"
                    return answer
            finally:
                if not self.shown:
                    await self._child_ends()
                elif self._watch is None or self._watch.done():
                    self._start_watch()

    def begin(self) -> Begun:
        """Note that a call begins, before its first wait."""
        self._loop = asyncio.get_running_loop()
        call = Begun(hold.get_hold().snapshot().generation, self._clock())
        self._begun.add(call)
        return call

    async def clear(self, session_key: str, ids: "frozenset[str] | None" = None) -> int:
        """End what the chat *session_key* has drawn, or of it only the items *ids*, and without
        them also what it has in the making: how many items there were. Nothing of another chat's
        is touched. All of it is off the screen when this returns; raises :class:`DrawRefused`
        when the process that shows it did not end."""
        if ids is None:
            self._note_end(session_key)
        went = await self._end(
            "its chat cleared it", lambda s: s.chat == session_key and (ids is None or s.id in ids)
        )
        if self._child.stuck:
            raise DrawRefused(STUCK)
        return went

    def _placed(
        self,
        request: Request,
        aim: "_Aim | None",
        screen: ds.Screen,
        near_pid: int,
        place: Callable[..., "tuple[di.Mark, ds.WindowAt | None, di.Rect]"],
    ) -> "tuple[tuple[Shown, ...], dict[str, Any]]":
        """Each item as a mark on its display, and the answer with what was cut or refused."""
        window = _window(aim, screen)
        display = _display(request, screen, window, near_pid)
        self._calls += 1
        room = di.MAX_SHOWN - len(self.shown)
        shown: list[Shown] = []
        cut: list[dict[str, Any]] = []
        refused: list[dict[str, Any]] = []
        elsewhere: list[dict[str, Any]] = []
        for number, raw in enumerate(request.items, 1):
            try:
                if len(shown) >= room:
                    raise di.ItemRefused(
                        f"{di.MAX_SHOWN} items are the most at once, other chats' too; clear "
                        "yours, or ask the person to press Stop, which clears every chat's"
                    )
                mark, on, where = place(raw, window=window, display=display)
            except di.ItemRefused as exc:
                refused.append({"item": number, "why": str(exc)})
                continue
            if mark.cut:
                cut.append({"item": number, "what": mark.cut})
            at = screen.displays.index(where)
            if where != display:
                elsewhere.append({"item": number, "display": at + 1})
            name = f"{self._born}{self._calls}.{number}"
            shown.append(Shown(name, self._calls, mark, where, screen.ids[at], on))
        answer: dict[str, Any] = {
            "drawn": len(shown),
            "stays": (
                STAYS
                if request.seconds is None
                else STAYS_FOR.format(seconds=request.seconds) + STAYS
            ),
            "display": screen.displays.index(display) + 1,
            "displays": [f"{int(d[2])} x {int(d[3])}" for d in screen.displays],
        }
        said = {"on_another_display": elsewhere, "cut": cut, "refused": refused}
        return tuple(shown), {**answer, **{key: value for key, value in said.items() if value}}

    # ── the child ──

    async def _child_runs(self) -> None:
        if await self._child.start():
            self._sent, self._in_sight = (None, ()), ()  # a new one shows nothing

    async def _child_ends(self) -> None:
        self._sent, self._in_sight = (None, ()), ()
        if not await self._child.stop():
            logger.warning("desktop agent drawing: its process was told to end and has not")

    async def _refresh(self, screen: "ds.Screen | None") -> bool:
        """Have the child show just what may be on *screen* now; the caller has the turn. A
        child that does not is started again, once. Whether it is done."""
        self._screen = screen
        for _try in range(2):
            if not self.shown and not self._drawing.locked():
                await self._child_ends()
                return True
            if self._judged(screen)[0]:
                await self._child_runs()
            elif not self._child.running:
                self._tell(self._judged(screen)[1])
                return True  # with nothing to show, none is started
            marks, hidden = self._judged(screen)
            sent = (screen.displays if screen and marks else None, marks)
            if sent == self._sent:
                # Nothing changed, and the process must know that somebody looked.
                if screen is None or not marks:
                    self._tell(hidden)
                    return True
                if kept := await self._child.keep(screen.at):
                    self._note(marks, hidden, kept[1])
                    return True
                await self._child_ends()
                continue
            displays, at = (screen.displays, screen.at) if screen else ((), 0.0)
            scene = _scene(marks, displays, self._drawn, at)
            has = await self._child.show(scene)
            if has and has[0] == len(scene["items"]):
                self._sent = sent
                self._note(marks, hidden, has[1])
                self._drawn = {s.id for s in self.shown} & (self._drawn | {s.id for s in marks})
                return True
            await self._child_ends()
        self._tell(dict.fromkeys((s.id for s in self.shown), WHY_PROCESS))
        return False

    def _note(self, marks: tuple[Shown, ...], hidden: "dict[str, str]", seen: bool) -> None:
        """Note which *marks* are in sight, and say which are *hidden* when that changed. With
        *seen* false the process hides them all, on a reading that is too old."""
        now = self._clock()
        # One whose time ran out since the process took it down by itself.
        self._in_sight = tuple(s for s in marks if seen and s.until > now)
        self._late = not seen
        self._tell(hidden if seen else {**hidden, **dict.fromkeys((s.id for s in marks), WHY_LATE)})

    def _tell(self, hidden: "dict[str, str]", *, fault: bool = False) -> None:
        """Log which marks are *hidden* and why, once for each change of that and not for each
        look. At WARNING, so that the default log says why a drawing is not there."""
        kept = {s.id for s in self.shown}
        was = {name: why for name, why in self._hiding.items() if name in kept}
        self._hiding = {name: why for name, why in hidden.items() if name in kept}
        if self._hiding == was:
            return
        if self._hiding:
            whys = sorted(set(self._hiding.values()))
            logger.warning(
                "desktop agent drawing: %d of %d items hidden: %s",
                len(self._hiding),
                len(kept),
                "; ".join(whys),
                exc_info=fault,
            )
        else:
            logger.warning("desktop agent drawing: %d items in sight again", len(was))

    def _judged(self, screen: "ds.Screen | None") -> "tuple[tuple[Shown, ...], dict[str, str]]":
        """The kept marks that may be on *screen* now, each where it belongs now, and why each
        other one may not, by its id."""
        now = self._clock()
        kept = [s for s in self.shown if s.until > now]
        why = ds.hides_all(screen) if screen else WHY_UNREADABLE
        if screen is None or why:
            by = f" ({', '.join(screen.asking)})" if screen and why == ds.WHY_PROMPT else ""
            return (), {s.id: f"{why}{by}" for s in kept}
        hidden: dict[str, str] = {}
        there: list[Shown] = []
        for s in kept:
            at = _there(s, screen)
            if isinstance(at, str):
                hidden[s.id] = at
            elif ds.why_not(at.mark, at.window, screen):
                hidden[s.id] = _why_hidden(at, screen)
            else:
                there.append(at)
        marks = _signed(tuple(there), screen)
        signed = {s.id for s in marks}
        hidden |= {s.id: WHY_UNSIGNED for s in there if s.id not in signed}
        return marks, hidden

    # ── the watch ──

    def _start_watch(self) -> None:
        self._watch = asyncio.ensure_future(self._run_watch())

    async def _run_watch(self) -> None:
        wait = WATCH_SECS
        while self.shown:
            await asyncio.sleep(wait)
            try:
                wait = WATCH_SECS if await self.look_again() else RETRY_SECS
            except Exception:
                # Nobody can say that it may be there, so it is hidden until the next look.
                self._tell(dict.fromkeys((s.id for s in self.shown), WHY_FAULT), fault=True)
                await self._child_ends()

    async def look_again(self) -> bool:
        """One look of the watch. Whether the child shows what it should."""
        screen, off = await self._see({})
        async with self._turn:
            self._drop_ended(screen, off)
            return await self._refresh(screen)

    def _drop_ended(self, screen: "ds.Screen | None", off: "dict[str, str]") -> None:
        """Drop the marks whose end one reading (:meth:`_see`) or the clock tells of."""
        now = self._clock()
        self._drop("its time is over", lambda s: s.until <= now)
        self._drop_off(off)
        if screen is not None:
            ids = screen.ids
            self._drop(
                "its display is gone", lambda s: s.window is None and s.display_id not in ids
            )

    def _drop_off(self, off: "dict[str, str]") -> None:
        for chat, why in off.items():
            self._drop(why, lambda s: s.chat == chat)

    async def _see(
        self, asking: "dict[str, Callable[[], str]]"
    ) -> "tuple[ds.Screen | None, dict[str, str]]":
        """The screen now, or ``None`` when it cannot be read in time, and why a chat may not
        draw any more: those with a mark, and *asking*. One reading at a time, so one that hangs
        holds one worker. Of one that came too late the screen is old, and what it says of the
        chats that had a mark then still ends those."""
        async with self._seeing:
            if self._reading is not None:
                if not await in_time(self._reading, READ_SECS):
                    return None, {}
                self._drop_off(_told(self._reading)[1])
            chats = {**{s.chat: s.why_off for s in self.shown}, **asking}
            self._reading = asyncio.ensure_future(_on_worker(partial(self._look, chats)))
            if not await in_time(self._reading, READ_SECS):
                return None, {}
            done, self._reading = self._reading, None
            return _told(done)

    def _look(
        self, chats: "dict[str, Callable[[], str]]"
    ) -> "tuple[ds.Screen | None, dict[str, str]]":
        """BLOCKING. :meth:`_see` on a worker."""
        off = {chat: why for chat, why_off in chats.items() if (why := why_off())}
        try:
            return self._read(), off
        except Exception:
            logger.debug("the screen could not be read", exc_info=True)
            return None, off

    # ── the ends ──

    def end(self, reason: str, session_key: str = "", *, ago: float = 0.0) -> None:
        """The person ended what *session_key* has drawn and has in the making, or for ``""``
        what every chat has, *ago* seconds before: what was asked for since then stays. From any
        thread. Never raises."""
        if self._loop is None:
            return

        async def finish() -> None:
            then = self._clock() - ago
            self._note_end(session_key, then)
            await self._end(reason, lambda s: session_key in ("", s.chat) and s.at <= then)

        going = finish()
        try:
            self._ending = asyncio.run_coroutine_threadsafe(going, self._loop)  # type: ignore[assignment]
        except RuntimeError:
            logger.debug("the drawing's loop is closed", exc_info=True)
            going.close()

    async def shutdown(self) -> None:
        """The gateway ends."""
        self._note_end("")
        self._drop("the gateway ends", lambda s: True)
        if self._watch is not None:
            self._watch.cancel()
        await self._child_ends()

    def _note_end(self, session_key: str, then: float = math.inf) -> None:
        for call in self._begun:
            if call.at <= then:
                call.ended.add(session_key)

    async def _end(self, why: str, over: Callable[[Shown], bool]) -> int:
        went = self._drop(why, over)
        if not self.shown and not self._drawing.locked():
            await self._child_ends()  # at once, whoever has the turn
        async with self._turn:
            await self._refresh(self._screen)
        return went

    def _drop(self, why: str, over: Callable[[Shown], bool]) -> int:
        """Keep no mark that is *over*, and log why: how many there were."""
        left = tuple(s for s in self.shown if not over(s))
        went = len(self.shown) - len(left)
        if went:
            # At WARNING, as each stop of an auto-nudge: the default log must say why it went.
            logger.warning("desktop agent drawing: %d items end: %s", went, why)
        self.shown = left
        return went


def _told(reading: "asyncio.Future[Any]") -> "tuple[ds.Screen | None, dict[str, str]]":
    """What *reading*, which is over, says; nothing for a fault."""
    return (None, {}) if reading.exception() is not None else reading.result()


def _hidden(screen: "ds.Screen | None", seen: bool) -> str:
    """Why nothing at all is in sight, or ``""``."""
    why = ds.hides_all(screen) if screen else WHY_UNREADABLE
    return why or ("" if seen else WHY_LATE)


def _why_hidden(shown: Shown, screen: ds.Screen) -> str:
    """Why *shown* may not be where it is on *screen*, for the log: what covers it is named by
    its program, never by a title."""
    over = ds.covering(shown.mark, shown.window, screen)
    if over is None:
        return "System Settings lies under its text"
    lost = ", its place cannot be read" if over.bounds == ds.EVERYWHERE else ""
    return f"{ds.WHY_COVERED} ({over.program or 'unknown program'}, layer {over.layer}{lost})"


def _there(shown: Shown, screen: ds.Screen) -> "Shown | str":
    """*shown* where its display or its window is on *screen*, or why that is not there to be
    drawn on. Its place in the window stays, however large the window is now."""
    if shown.window is None:
        if shown.display_id not in screen.ids:
            return WHY_NO_DISPLAY
        display = screen.displays[screen.ids.index(shown.display_id)]
        mark = di.refit(shown.mark, shown.display, display)
        return _fits(replace(shown, mark=mark, display=display))
    was = shown.window
    now = next(
        (w for w in screen.windows if (w.window_id, w.pid) == (was.window_id, was.pid)), None
    )
    if now is None:
        return WHY_AWAY
    if now.bounds == ds.EVERYWHERE:
        return WHY_LOST
    mark = di.shifted(shown.mark, now.bounds[0] - was.bounds[0], now.bounds[1] - was.bounds[1])
    on = ds.display_of((mark.near or (mark.rect,))[0], screen.displays)
    # What it marks lies in the window: the elements it names, or else what is drawn itself.
    if mark.near:
        inside = all(di.overlap(rect, now.bounds) for rect in mark.near)
    else:
        inside = di.covers(now.bounds, mark)
    if on is None or not (inside and di.points_into(mark, now.bounds)):
        return WHY_OUTSIDE
    return _fits(replace(shown, mark=mark, display=on, window=now))


def _fits(shown: Shown) -> "Shown | str":
    """*shown*, or :data:`WHY_CUT` for a text that is not whole on its display, with its ghost."""
    whole = not shown.mark.lines or di.within(shown.mark, shown.display)
    return shown if whole else WHY_CUT


def _scene(
    marks: tuple[Shown, ...], displays: tuple[di.Rect, ...], drawn: "set[str]", at: float
) -> "dict[str, Any]":
    """What is shown, as the child reads it: the marks, and a ghost for each call's strokes.
    One that is not among the *drawn* appears as a hand draws it."""
    # The ghosts first, so no stroke is there before what says whose it is.
    items: list[dict[str, Any]] = []
    signs = [(f"g{s.id}", s, s.sign) for s in marks if s.sign is not None]
    for name, s, mark in [*signs, *((s.id, s, s.mark) for s in marks)]:
        items.append(
            {
                "id": name,
                "display": displays.index(s.display),
                # A tenth of a point: all that may be shown then fits one command.
                "strokes": [[[round(x, 1), round(y, 1)] for x, y in line] for line in mark.strokes],
                "lines": [[line.text, list(line.rect)] for line in mark.lines],
                "color": mark.color,
                "width": mark.width,
                "size": mark.size,
                "until": None if s.until == math.inf else s.until,
                "fresh": s.id not in drawn,
            }
        )
    return {"displays": [list(d) for d in displays], "items": items, "at": at}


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
        while group:
            off = [(*s.window.bounds[:2], *di.WINDOW_BUTTONS) for s in group if s.window]
            off += [b for s in group for b in ds.above(s.window, screen)]
            index, sign = di.glyph_mark([s.mark for s in group], display, off)
            by = group[index]
            if sign is not None and not ds.why_not(sign, by.window, screen):
                signs[by.id] = sign
                break
            out.add(by.id)
            group.remove(by)
    return tuple(replace(s, sign=signs.get(s.id)) for s in marks if s.id not in out)


def _unsigned(answer: "dict[str, Any]", made: tuple[Shown, ...], marks: tuple[Shown, ...]) -> None:
    """Say in *answer* which of the new marks are kept, and which were left out for want of a
    place to sign."""
    kept = [s.id for s in marks]
    answer["ids"] = kept
    if left_out := [s for s in made if s.id not in kept]:
        answer["drawn"] -= len(left_out)
        answer.setdefault("refused", []).extend(
            {"item": int(s.id.split(".")[-1]), "why": UNSIGNED} for s in left_out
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


async def _on_worker(step: Callable[[], Any]) -> Any:
    """*step*'s answer from a worker of computer use. Raises :class:`DrawRefused` once the
    gateway stops."""
    from kiro_crew.computer_use.dispatch_pool import run_dispatch

    def stopping() -> Any:
        raise DrawRefused(ENDED)

    return await run_dispatch(step, stopping)


async def _within(seconds: float, step: Callable[[], Any]) -> Any:
    """:func:`_on_worker`, or :class:`DrawRefused` for no answer in time."""
    from kiro_crew.computer_use.types import ComputerUseError

    try:
        return await asyncio.wait_for(_on_worker(step), seconds)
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
