"""What a live voice does by itself in the person's apps, with no chat.

Each step is an ordinary call (``structured.call``), so the switch, the target policy, the password
checks, the audit and the drift check of ``computer_use.tools`` hold. Nothing here is a second way
to the driver.

**The run.** A step runs under the desktop agent's one hold, for a key of the voice's own
(``identity.VOICE_PREFIX``), so the panel shows "Working in ...", and its Stop, its Pause and the
person taking an app back end the steps as they end an agent's. The first step of a wish starts it,
and a moment after the last one it is over. A stop since the person began to speak wins. While a
chat of the panel works there, the voice does not start.

**What the model gets.** Things in words, in reading order, with what each step changed
(``desktop_agent.items``). It names a thing by its words: the label first, then the decision model
where the owner turned it on, then the likely names go back to the model. No number is ever asked
of it, so none can be old. All of it was written by others: it stands under ``outside_text``.

**What waits for the person's own click**: what sends, deletes, pays, signs in or grants, by the
control's name and kind, and Return where it can send. The step is not done, and not handed to an
agent either. Everything else is done.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections import Counter
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field, replace
from functools import partial
from itertools import takewhile
from typing import Any, Awaitable, Callable, Final, Iterator, Mapping, Sequence

from kiro_crew import platform_compat
from kiro_crew.computer_use import line_breaks, saving, structured
from kiro_crew.computer_use.desktop_agent import apps, decide, hold, identity, items, never
from kiro_crew.computer_use.desktop_agent.items import Item
from kiro_crew.computer_use.desktop_agent.moves import AppName
from kiro_crew.computer_use.dispatch_pool import run_dispatch
from kiro_crew.computer_use.snapshot_macos import BROWSER_BUNDLE_IDS
from kiro_crew.computer_use.spot import ALL, CURSOR, END, OURS, Spot, comes_back
from kiro_crew.computer_use.tools import (
    ARG_APP,
    ARG_CLICK_COUNT,
    ARG_DIRECTION,
    ARG_ELEMENT_INDEX,
    ARG_KEY,
    ARG_PAGES,
    ARG_SCREENSHOT,
    ARG_TEXT,
    ARG_VALUE,
)
from kiro_crew.computer_use.types import (
    TOOL_CLICK,
    TOOL_GET_STATE,
    TOOL_LAUNCH_APP,
    TOOL_PRESS_KEY,
    TOOL_SCROLL,
    TOOL_SET_VALUE,
    TOOL_TYPE_TEXT,
)
from kiro_crew.dashboard import live_voice_fields as fields
from kiro_crew.dashboard import live_voice_words as spoken
from kiro_crew.dashboard.live_voice_fields import (
    Call,
    Change,
    Changes,
    Field,
    fold,
    plain,
    what_came,
    what_went,
)
from kiro_crew.dashboard.live_voice_hand_tools import (
    NAMES,
    SAME_AGAIN,
    TOOLS,
    TYPES_TEXT,
    must_say,
    saves,
    step_key,
    step_said,
)
from kiro_crew.dashboard.live_voice_places import (
    MAX_CANDIDATES,
    NOT_OPEN,
    NOT_SHOWN,
    OTHER_WINDOW,
    UNSEEN,
    Broken,
    Place,
    Refused,
    app_names,
    as_told,
    best_app,
    called,
    can_have_part,
    can_open,
    cut_short,
    ends_in,
    field_of,
    first_line,
    fold_name,
    has_only,
    holds,
    is_titled,
    kind_of,
    left_to_them,
    may_work_in,
    not_shown,
    offers,
    on_one_line,
    redacted,
    same_field,
    same_place,
    same_window,
    scrollable,
    sends,
    spot_for,
    still_answers,
    wrote_in,
)
from kiro_crew.decision_thresholds import TEXT_WAIT_S
from kiro_crew.platform.context import redact_via_context

logger = logging.getLogger(__name__)

#: How long after its last step a wish is over.
REST_SECS: Final = 1.5
#: The most steps of one wish: far more than any wish has.
MAX_STEPS: Final = 2000
#: How long an app may take to show what a press did, beyond the call's own wait.
LATE_SECS: Final = 0.35
#: How long a text that is stopped may take to say how much of it went in.
TYPED_SECS: Final = 1.0
#: How often, that far apart, it is looked whether another app opened what was asked for.
OPENS_IN: Final = 4
#: How often the same step may change nothing that is seen, in a row, before it is taken for a model
#: that goes round in circles: a press or a key can do something that no window tells, and a scroll
#: moves what is listed as before.
MAX_IDLE: Final = {"press_key": 8, "press": 3, "scroll": 30}
_PART_OF_IT: Final = "a part of the text, and how much of it is not known"
_ENDS: Final = 20.0

_STOPPED: Final = "the person stopped it. Do nothing more"
_IN_USE: Final = (
    "nothing was done, since the person was using that app themselves all the while. Tell them that, "
    "and that they can ask again when their hands are off it"
)
#: How the person ended a wish before it was done (:meth:`Hands.ended`).
_BY_STOP, _BY_PAUSE = "the person stopped it", "the person paused it"
_NOT_ALL: Final = (
    "{} Do nothing more. Tell them in one short sentence what is there and what is missing of what "
    "they asked for. Say that it is done only when nothing is missing"
)
_NO_APP: Final = (
    "no other app is in front, and their words have no name of this one, so nothing was opened. If "
    "they did name an app, also one that was heard wrongly, call this again with their words for it "
    "in 'called'. If not, ask which app, in one short question"
)
_ONLY_US: Final = "only Kiro Crew itself is in front: ask which app"
_US: Final = "Kiro Crew itself, where nothing can be written"
_OWN_CHOICE: Final = (
    "NOT DONE: their words do not name this app, so nothing is written there. If they did name it, "
    "also by what it is or heard wrongly, call open_app again with their own words for it in "
    "'called'. If not, ask which app they want it in, in one short question"
)
_CHANGED: Final = "the text there changed meanwhile, so nothing was done: look, and go on from that"
_FOR_THEM: Final = "that app is only for the person: tell them to open it themselves"
_CLICK: Final = "that sends, deletes, pays, signs in or grants something, or can"
_THEIRS: Final = (
    "Not done: {what} is for the person's own click ({why}). Tell them to press it themselves. "
    "Give it to no task."
)
_SHOWS_IT: Final = "a save there shows it to others, sends it or takes something away"
_RUNS: Final = "it can run or install something"
_STANDS: Final = (
    "that text is the end of that field already and was not typed again. If they want it there "
    "twice, put a space or a new line before it. For Return alone use press_key"
)
_PART_STANDS: Final = (
    "you typed a part of that text already, and it stands there or can stand there: nothing was typed "
    "now. Look what is there, and type only what is missing, or say what is missing. Only if they "
    "want that part twice, call this once more as it is"
)


_NO_ANSWER: Final = "the app did not say whether it took that"
_NOT_SAVED: Final = (
    "the save was sent, and nothing here shows that it was done. Say that, and not that it is saved"
)


#: The kinds of things that are counted before the model looks.
_COUNTED: Final = (
    *("tab", "button", "menu button", "switch", "choice", "field", "text area"),
    *("link", "item"),
)
#: The roles that Return or Space presses.
_PRESSED: Final = frozenset({"button", "link", "menuitem"})
#: Roles that can hold more than they show.
_LISTS: Final = frozenset({"table", "outline", "list", "tree", "treetable"})
_AREAS: Final = _LISTS | {"scrollarea", "webarea"}
#: What is an entry of a menu. A row of a list can be of another one.
_ENTRIES: Final = frozenset({"menu item", "choice"})
#: What opens such entries.
_MENUS: Final = frozenset({"menu button", "menu item", "field"})
_CURSOR: Final = frozenset({"cursor", "the cursor", "光标"})
_BACK: Final = frozenset(
    (
        "back, go back, previous page, 返回, 后退, 上一页, 戻る, 뒤로, atrás, retour, zurück, indietro, "
        "voltar, назад, geri, वापस, ফিরুন"
    ).split(", ")
)
#: What leads to another view when its name says so: an entry or a tab of that name does not.
_LEADS: Final = frozenset({"button", "link", "menu button"})
#: The apps in which Command-[ goes back.
_GOES_BACK: Final = BROWSER_BUNDLE_IDS | {
    "com.apple.finder",
    "com.apple.systempreferences",
    "com.apple.systemsettings",
}


class _Changed(Refused):
    """The place of a text is not any more what was judged."""


class _Loses(Exception):
    """They have to be asked: something would go that could not be put back, of so many characters,
    ``None`` when that is not known."""

    def __init__(self, count: "int | None") -> None:
        super().__init__()
        self.count = count


@dataclass
class _Wish:
    """The steps of what the person asked for last."""

    #: The hold's counts of stops and pauses as they began to speak.
    seen: "tuple[int, int]"
    #: What was done, in words, oldest first, and what may be done or not, or only in part.
    done: "list[str]" = field(default_factory=list)
    unsure: "list[str]" = field(default_factory=list)
    #: The texts that were typed whole, each with its field, oldest first, and what is there of one
    #: that was not.
    wrote: "list[tuple[Field, str]]" = field(default_factory=list)
    #: Those that were held back once, each with its app, since a part of them was there.
    held_back: "list[tuple[str, str]]" = field(default_factory=list)
    part: str = ""
    #: The app they had in front, and those that it opened itself, each with its name, the
    #: person's words for it, and the names of all others.
    front: str = ""
    opened: "dict[str, tuple[str, str, tuple[str, ...]]]" = field(default_factory=dict)
    #: The last step when it changed nothing, and how often it came: the same one again on the same
    #: screen is a model that goes round in circles.
    idle: "tuple[int, int]" = (0, 0)
    #: They said stop while a step of it had not begun yet.
    stopped: bool = False
    #: How they ended it, as far as that was seen: a pause is over with its run.
    ended: str = ""
    #: Where it works, ``None`` until it is read: what they have in front then is what they mean.
    place: "Place | None" = None
    #: The window that it was shown last: a step is meant for that one.
    only: "structured.Only | None" = None
    #: Only the note as they began to speak has read it: they can go to another app until the end
    #: of the sentence.
    noted: bool = False
    #: A step of it was asked for.
    tried: bool = False
    #: The number of its last run, and when the first call for it came in.
    run: int = 0
    began: float = 0.0


class Hands:
    """The steps of one voice socket. *may_act* says whether the owner's yes to them still stands,
    and is ``None`` where there is none: then nothing is read, told or done."""

    def __init__(
        self,
        agent: Any,
        may_act: "Callable[[], Awaitable[bool]] | None",
        changes: "Changes | None" = None,
    ) -> None:
        self._agent, self._hold = agent, agent.hold
        #: Of this one alone: the end of a page that was replaced stops nothing of the next.
        self.key = f"{identity.VOICE_PREFIX}{uuid.uuid4().hex}"
        self._may_act = may_act
        self.on = may_act is not None
        self._wish = self._before = _Wish(self._counts())
        #: The last text that is not whole, until one is.
        self._broken = Broken()
        #: The one that is worked for, or read for.
        self._at = self._wish
        #: What the step under way may go on with: the counts from when it was let in, and its run.
        self._base: "tuple[tuple[int, int], int]" = (self._counts(), 0)
        self._work: "asyncio.Task[dict[str, Any]] | None" = None
        #: The wishes of the calls that came and are not over, also those that wait to be let in.
        self._called: "list[_Wish]" = []
        #: Held while the place is read or used: the note as they begin to speak reads it too.
        self._using = asyncio.Lock()
        self._doing = ""
        #: What it replaced since the conversation began, also over another socket, and asked last.
        self._changes = changes or Changes()
        self._halted = self._closed = self._typing = False
        self._ending: "asyncio.TimerHandle | None" = None

    async def _admitted(self) -> bool:
        return self._may_act is not None and await self._may_act() and not self._closed

    async def _must_be_allowed(self) -> None:
        if not await self._admitted():
            raise Refused("not allowed any more: the owner turned it off", theirs=True)

    # ── the wish and its run ──

    @property
    def _place(self) -> "Place | None":
        return self._at.place

    @_place.setter
    def _place(self, place: "Place | None") -> None:
        self._at.place = place

    def _counts(self) -> "tuple[int, int]":
        run = self._hold.snapshot()
        return run.stops, run.pauses

    def person_speaks(self, *, again: bool = False) -> None:
        """They began to speak: a stop from now on is one of what they are about to ask. *again*:
        no word came of the sound before this one."""
        self._before = self._before if again else self._wish
        self._wish = _Wish(self._counts())

    def no_words_came(self) -> None:
        """That was a cough: the wish before it goes on, with the stops since it began."""
        self._wish = self._before

    def wish(self, at: float) -> _Wish:
        """What they asked for last: a call is for the one of the moment it came in, which is *at*,
        or 0 when it can be for the one before."""
        self._wish.began = self._wish.began or at
        return self._wish

    def done(self, wish: "_Wish | None") -> "list[str]":
        """What *wish*, or the last one, did so far, for an agent that goes on with it."""
        return list((wish or self._wish).done)

    def unsure(self, wish: "_Wish | None") -> "list[str]":
        """What of it may be done or not, or only in part."""
        return list((wish or self._wish).unsure)

    def _runs(self, run: hold.RunState) -> bool:
        return bool(run.turn_open) and run.session_key == self.key

    def _begin(self, wish: _Wish) -> int:
        """Have a run going for *wish*: its number, or raise."""
        run = self._hold.snapshot()
        if self._runs(run) and run.state == hold.RUN_PAUSED:
            raise Refused(f"{_BY_PAUSE}, so nothing is done. Ask them", theirs=True)
        if self._runs(run) and run.run_id != wish.run:
            # The last one of another wish, at rest: a Stop is for the one it was pressed for.
            self._hold.turn_ended(self.key, run_id=run.run_id)
            run = self._hold.snapshot()
        if not self._runs(run):
            if run.helpers or (run.turn_open and run.state in (hold.RUN_RUNNING, hold.RUN_PAUSED)):
                raise Refused(
                    "a task works in the apps now, and only one can. Pass this on to it with "
                    "send_message, or ask whether to stop it",
                    theirs=True,
                )
            run = self._hold.start_run(self.key, seen=wish.seen)
            if wish.began and not wish.run:
                # A Stop pressed before they asked, and sent again only now, was for something else.
                self._agent.asked_at = time.time() - (time.monotonic() - wish.began)
        if not self._runs(run) or run.state != hold.RUN_RUNNING or self._counts() != wish.seen:
            raise Refused(_STOPPED)
        if self._ending is not None:
            self._ending.cancel()
        wish.run = run.run_id
        return run.run_id

    def _go_on(self) -> None:
        """Raise when the step under way may do nothing more: they stopped or paused it since it
        was let in, or its run is over."""
        if not self._goes_on(self._base):
            raise Refused(_STOPPED)

    def _goes_on(self, base: "tuple[tuple[int, int], int]") -> bool:
        """Whether a step let in at *base* may go on. The driver's thread asks too."""
        (counts, run_id), run = base, self._hold.snapshot()
        same = (run.stops, run.pauses) == counts and not self._closed
        return same and (not run_id or (self._runs(run) and run.run_id == run_id))

    def _rest(self) -> None:
        """The last step is done: the run is over unless another one comes soon."""
        if self._ending is not None:
            self._ending.cancel()
        run = self._hold.snapshot()
        if self._runs(run):
            loop = asyncio.get_running_loop()
            self._ending = loop.call_later(REST_SECS, self._over, run.run_id)

    def _over(self, run_id: int) -> None:
        run = self._hold.snapshot()
        if self._runs(run) and run.run_id == run_id:
            self._agent.line.keep_paused()  # a pause is one of what waits behind this run too
            self._hold.turn_ended(self.key, run_id=run_id)
            if run.state == hold.RUN_PAUSED and not self._agent.line.pauses:
                self._hold.resume()  # nothing is left that a pause could hold

    def halt(self) -> str:
        """Stop what is being done, at once and with no lock: what it was, or ``""``."""
        run, work = self._hold.snapshot(), self._work
        if self._runs(run):
            # For this run alone: a request of the panel that is being read goes on.
            self._hold.stop(hold.REASON_PERSON, pressed=0.0)
            self._hold.turn_ended(self.key, run_id=run.run_id)
        for wish in self._called:
            wish.stopped = True
        busy = bool(self._called) or (work is not None and not work.done())
        if work is not None and not work.done():
            self._halted = True
            if self._typing:  # it ends before its next character, and then tells how much is there
                asyncio.get_running_loop().call_later(TYPED_SECS, work.cancel)
            else:
                work.cancel()
        # One that is over is not what a stop means, also while its run still rests.
        return (self._doing or "a step on the screen") if busy else ""

    def close(self) -> None:
        """The voice is over, and with it what it does: a step that waits to be let in too."""
        self._closed = True
        self.halt()
        if self._ending is not None:
            self._ending.cancel()

    # ── the tools ──

    @contextmanager
    def called(
        self, name: str, arguments: Mapping[str, Any], wish: "_Wish | None" = None
    ) -> "Iterator[_Wish]":
        """Held while a call waits to be let in and runs, for the *wish* it came in: they can speak
        on meanwhile, and a stop reaches it there."""
        wish = wish or self._wish
        wish.tried = True
        self._doing = step_said(name, arguments)
        self._called.append(wish)
        try:
            yield wish
        finally:
            self._called.remove(wish)

    async def call(
        self, name: str, arguments: Mapping[str, Any], heard: str, wish: "_Wish | None" = None
    ) -> dict[str, Any]:
        """Do one step: what it did, or an ``error``. Raises only on cancellation."""
        self._doing, self._halted = step_said(name, arguments), False
        self._work = asyncio.ensure_future(self._alone(name, arguments, heard, wish))
        try:
            answer = await self._work
        except Refused as refused:
            answer = refused.answer
            if self._counts() != self._base[0]:  # they stopped or paused it: no word of the screen
                answer = {"error": answer["error"], "step": self._doing, "for_no_task": True}
        except asyncio.CancelledError:
            if not self._halted:
                raise
            self._place = None
            answer = {"stopped": True, "maybe_done": self._doing}
        finally:
            self._work = None
            self.ended(wish or self._at)
            self._rest()
        return redacted(answer)

    async def _alone(
        self, name: str, arguments: Mapping[str, Any], heard: str, wish: "_Wish | None"
    ) -> dict[str, Any]:
        async with self._using:
            return await self._call(name, arguments, heard, wish or self._wish)

    async def _call(
        self, name: str, arguments: Mapping[str, Any], heard: str, wish: _Wish
    ) -> dict[str, Any]:
        if wish is not self._at and wish.place is not None:
            wish.place.items = None  # the window was read for another one since: new numbers
        self._at = wish
        wish.began = wish.began or time.monotonic()
        await self._must_be_allowed()
        if wish.stopped:
            raise Refused(_STOPPED, theirs=True)
        must_say(name, arguments)
        self._base = (wish.seen, 0)
        before = self._shown()
        if name == "look":
            answer = await self._look(str(arguments.get("about") or ""))
            self._go_on()  # what they stopped meanwhile is told to nobody
            if before != self._shown():
                wish.idle = (0, 0)
            return answer
        key = step_key(name, arguments)
        idle = wish.idle[1] if wish.idle[0] == key else 0
        if idle >= MAX_IDLE.get(name, 1):
            raise Refused("that was just done, and it changed nothing. Do not do it again: look")
        if len(wish.done) + len(wish.unsure) >= MAX_STEPS:
            raise Refused("too many steps for one wish: give it to a task")
        self._base = (wish.seen, self._begin(wish))
        step = getattr(self, f"_{name}")
        answer = await step(arguments, heard)
        if name == "open_item":  # what came with it is for what it opened
            answer.pop(OTHER_WINDOW, None)
        if "did" in answer:
            part = "not_all_typed" in answer
            did = f"{answer['did']}{', but only a part of the text' if part else ''}"
            known = not (part or {UNSEEN, NOT_OPEN} & answer.keys())
            (wish.done if known else wish.unsure).append(str(redacted({"did": did})["did"]))
        wish.idle = (key, idle + 1) if before and before == self._shown() else (0, 0)
        if not self._goes_on(self._base):  # no word of the screen once they stopped or paused it
            kept = ("not_all_typed", "there", "missing", UNSEEN, NOT_OPEN)
            left = {key: answer[key] for key in kept if key in answer}
            if "outside_replaced" in answer:
                left["replaced"] = fields.WENT
            return {"did": self._doing, **left, "for_no_task": True}
        return answer

    def _shown(self) -> "tuple[str, ...]":
        place = self._place
        if place is None:
            return ()
        return (place.title, *(item.said for item in place.items or ()))

    async def _look(self, about: str) -> dict[str, Any]:
        place = await self._here(fresh=True)
        found = place.items or []
        lines, left = items.listing(found, about)
        answer: "dict[str, Any]" = {"app": place.name, "outside_title": place.title}
        if about and not lines:
            lines, left = items.listing(found)
            all_ = "a part of a window that is too large" if place.cut else "all of it"
            answer["note"] = f"nothing there has the words {about!r}; this is {all_}"
        answer["outside_text"] = lines
        answer.update(not_shown(place, left))
        if closed := self.not_open():
            answer["outside_more_behind"] = closed
        return answer

    async def _open_app(self, arguments: Mapping[str, Any], heard: str) -> dict[str, Any]:
        wanted = str(arguments.get("name") or "")
        known = await run_dispatch(apps.known, lambda: ())
        app = best_app(wanted, known)
        if app is None:
            names, more = app_names(known)
            why = f"no app {wanted!r}. It may be something in the window in front: look there"
            left = f" and {more} more" if more else ""
            raise Refused(why, about=f"there are {', '.join(names)}{left}")
        if not may_work_in(app):
            raise Refused(_FOR_THEM, theirs=True)
        others = tuple(one.name for one in known if one.name != app.name)
        named = (app.name.rpartition(".")[2], str(arguments.get("called") or wanted), others)
        if not spoken.asks_for_an_app(heard, "", *named):
            try:
                await self._where()
            except Refused:
                raise Refused(_NO_APP, theirs=True) from None
        result = await self._structured(TOOL_LAUNCH_APP, app.query, {}, front=True)
        if result.window is None:
            if not result.ok:
                raise Refused(first_line(result.text))
            self._place, self._at.only, self._at.noted = Place(app.name, app.query), None, False
            if app.query != self._at.front:
                self._at.opened[app.query] = named  # and its window, once there (:meth:`_see`)
            return {"did": f"opened {app.name}", "note": "it has no window yet"}
        place = self._see(result.window)
        if place.app != self._at.front:
            self._at.opened[place.app] = named
        note = {UNSEEN: "it may not be in front yet"} if result.unsure else {}
        did = {"did": f"opened {place.name}", "outside_title": place.title}
        return {**did, **offers(place), **note}

    async def _press(self, arguments: Mapping[str, Any], heard: str) -> dict[str, Any]:
        words, final = str(arguments.get("target") or ""), arguments.get("final") is True
        place, item = await self._found(words, heard)
        if (
            items.is_an_act(words)
            and not items.waits_for_a_click(item, [], voice=True)
            and fold_name(words) != fold_name(item.label)
        ):
            # "Move to Trash" is not the folder "Trash": the act they mean is not here.
            raise Refused(f"nothing here is called {words!r}, but this is here", place.items or [])
        final = final and not self._saves(item, heard)
        row = item.kind == "item" or not item.presses
        if row and items.file_name(item).casefold().endswith(".app"):
            raise Refused("that is an app, which a press can open: use open_app", about=item.said)
        if row and items.runs_when_opened(item):  # a press opens some rows
            raise Refused(_THEIRS.format(what="that press", why=_RUNS), needs_click=item.said)
        answer = await self._pressed(place, item, final)
        if final and not items.may_commit(item):
            answer.setdefault("note", "that only picked it. Nothing was deleted, sent or changed")
        return answer

    async def _open_item(self, arguments: Mapping[str, Any], heard: str) -> dict[str, Any]:
        words = str(arguments.get("target") or "")
        # The button "Archive" of a mail app is not its mailbox: that one acts.
        place, item = await self._found(words, heard, among=can_open)
        self._theirs(place, items.pressed(item))
        if (app := await self._opens(item)) is not None:
            return await self._open_app(
                {"name": app.name}, heard
            )  # that knows which file it starts
        did = f"opened {called(item)}"
        answer = await self._acted(place, did, TOOL_CLICK, item, {ARG_CLICK_COUNT: 2})
        if not (platform_compat.IS_MACOS or place.chat or self._opened(place)):
            if (there := await self._came_forward(item, place, 1)) is not None:
                return there
            # There that only picks it, and Return opens what is picked.
            if (picked := self._again(item)) is not None and "selected" in picked.states:
                with suppress(Refused):  # it does not take the focus: the click is all there was
                    answer = await self._keyed(self._place or place, "return", picked, did)
        opened, now = self._opened(place), self._place
        if opened and now is not None and now.title != place.title:
            # With another name it can be the document that was open there before.
            if place.chat or is_titled(now.title, item.name or item.label, now.name):
                return answer
        # What only picks it can change the window too, as a preview does.
        if (there := await self._came_forward(item, place)) is not None:
            return there
        if opened and place.chat:
            return answer
        note = "nothing opened so far, and it can take a while: look before you say that it is open"
        if opened:  # the document can still be on its way in an app of its own
            note = "it is open there, or only shown in small so far: look before you go on"
        clicked = {"did": f"double-clicked {called(item)}", "note": note}
        return {**answer, **clicked, NOT_OPEN: True}

    async def _opens(self, item: Item) -> "AppName | None":
        """The app that *item* is the file of, by its name. Raises when what opens then is one for
        the person: a file that runs or installs something, or an app of theirs."""
        whole = items.file_name(item)
        if items.runs_when_opened(item):
            why = _THEIRS.format(what="opening that", why=_RUNS)
            raise Refused(why, needs_click=item.said)
        # Also one that the owner took from Kiro Crew.
        known, refused = await run_dispatch(apps.all_known, lambda: ((), ()))
        same = [app for app in known if fold_name(app.name) == fold_name(whole)]
        is_app = whole.casefold().endswith(".app")
        named = AppName(whole[: -len(".app")] if is_app else whole)
        very = [app for app in same if app.name.casefold() == named.name.casefold()]  # not "Notes+"
        theirs = any(fold_name(app.name) == fold_name(whole) for app in refused)
        if theirs or not all(map(may_work_in, (named, *same))) or (is_app and not very):
            raise Refused(_FOR_THEM, about=item.label, theirs=True)
        return very[0] if is_app else None

    def _opened(self, before: Place) -> bool:
        """Whether the place shows something else than *before* now, or can not be read: an entry
        that is only picked is no such thing."""
        now = self._place
        if now is None or now.items is None or now.app != before.app:
            return True
        named = [[(one.kind, one.label) for one in at.items or []] for at in (before, now)]
        return now.title != before.title or named[0] != named[1]

    async def _came_forward(
        self, item: Item, before: Place, tries: int = OPENS_IN
    ) -> "dict[str, Any] | None":
        """The app that came to the front instead of *before*, as a document's own app does. It is
        where the voice works on when its window has the name of *item* (:func:`is_titled`): they
        can have gone to another app themselves."""
        for _ in range(tries):
            clicked = {"did": f"double-clicked {called(item)}", NOT_OPEN: True}
            try:
                there, title = await self._in_front()
            except Refused as refused:
                self._place = None  # what follows is for that one, or for nothing
                return {**clicked, "note": f"another app is in front now: {refused}"}
            if there.app != before.app:
                if not is_titled(title, item.name or item.label, there.name):
                    note = "another app is in front now. If it opened there, open_app goes there"
                    return {**clicked, "outside_about": there.name, "note": note}
                stays, self._place = self._place, there
                did = f"opened {called(item)} in {there.name}"
                answer = await self._after(Place("", only=there.only), did)
                if OTHER_WINDOW in answer:  # another one of that app, before it was read
                    self._place, self._at.only = stays, before.only
                    note = "it has another window in front now"
                    return {**clicked, "outside_about": there.name, "note": note}
                return answer
            await asyncio.sleep(LATE_SECS)
        return None

    def _again(self, item: Item) -> "Item | None":
        """*item* as it is shown now. A window counts its rows anew each time, so its old number can
        be another element's."""
        alike = [
            one
            for one in self._shown_items()
            if (one.kind, one.label, one.name, one.nth, one.near)
            == (item.kind, item.label, item.name, item.nth, item.near)
        ]
        return alike[0] if len(alike) == 1 else None

    def _still(self, item: Item) -> Item:
        """*item* as it is shown now, or raise when that name stands there no more."""
        if (now := self._again(item)) is None:
            raise Refused("it changed meanwhile, and this is here now", self._shown_items())
        return now

    def _field_again(self, item: Item, text: str) -> Item:
        """The field *item* as it is shown now, or else the one with the cursor that holds the
        *text*, or raise."""
        found, cursor = self._again(item), [one for one in self._shown_items() if one.focused]
        if found is None and len(cursor) == 1 and cursor[0].types and cursor[0].kind == item.kind:
            found = cursor[0] if holds(cursor[0], text) else None
        if found is None:
            raise Refused("it is not where it was any more", self._shown_items(), about=item.said)
        return found

    async def _pressed(
        self, place: Place, item: Item, final: bool = False, *, on: "bool | None" = None
    ) -> dict[str, Any]:
        """Press *item*. *on*: what a switch is to be, which it can be by itself by now."""
        if never.only_answers(item.name or item.label) or item.nth[1] > 1:
            # What it says yes to stands elsewhere in its window, and can be another thing by now,
            # as the row can that one of several of its name is beside.
            place = await self._for_a_step(fresh=True)
            item = self._still(item)
        if on is not None and item.on is on:
            return {"did": f"found {called(item)} {'on' if on else 'off'} already"}
        if "disabled" in item.states:
            raise Refused("that can not be used now", about=item.said)
        if not item.types:
            self._theirs(place, items.pressed(item), final)
        return await self._acted(place, f"pressed {item.said}", TOOL_CLICK, item, {}, final=final)

    def _saves(self, item: Item, heard: str) -> bool:
        """Whether *item* only saves what is open and the person asked for that: an ordinary act,
        also when the model takes it for a final one."""
        return saving.is_name(item.name or item.label) and spoken.asks_to_save(heard)

    def _save_shows_it(self, place: Place) -> bool:
        """Whether the window of *place* says that a save shows it to others, sends it or takes
        something away."""
        texts = [one.said for one in place.items or [] if one.kind == "text" and not one.types]
        # "This sends it to all guests" has the word with an ending.
        texts += [
            " ".join(word.removesuffix(end) for word in text.split())
            for text in texts
            for end in ("s", "es")
        ]
        return never.makes_public(place.title) or any(map(never.names_hard_act, texts))

    def _theirs(self, place: Place, item: Item, final: bool = False) -> None:
        """Raise when the press of *item* is one for the person themselves: by what *place* shows
        now, whatever the model says, or by what the model says of it besides."""
        shown = place.items or []
        if saving.is_name(item.name or item.label) and self._save_shows_it(place):
            raise Refused(_THEIRS.format(what="that save", why=_SHOWS_IT), needs_click=item.said)
        waits = items.waits_for_a_click(item, shown, place.title, voice=True)
        if waits or (final and items.may_commit(item)):
            raise Refused(_THEIRS.format(what="that press", why=_CLICK), needs_click=item.said)

    async def _type_text(self, arguments: Mapping[str, Any], heard: str) -> dict[str, Any]:
        where = arguments.get("where")
        return await self._write_text(arguments, heard, where if where in ("end", "cursor") else "")

    async def _replace_all(self, arguments: Mapping[str, Any], heard: str) -> dict[str, Any]:
        return await self._write_text(arguments, heard, "all")

    async def _write_text(
        self,
        arguments: Mapping[str, Any],
        heard: str,
        where: str,
        *,
        only: "Field | None" = None,
    ) -> dict[str, Any]:
        """*where*: "end", "cursor", "all" for in place of all that stands there, or "" when that was
        not said. *only*: the field that it was judged for, once the place in it was another one."""
        asked, where = where, "" if where == "cursor" else where
        text = line_breaks.typed(str(arguments.get("text") or ""))
        into, enter = str(arguments.get("into") or "").strip(), arguments.get("enter") is True
        into = "" if into.casefold() in _CURSOR else into
        old = str(arguments.get("old") or "").strip() if where != "all" else ""
        if not text:
            more = "what stands around it in 'old' too, and that again in 'text'"
            raise Refused(f"there is no text to type. To take words out, put {more}")
        # Their cursor can be in another field by now, so for that one it is read anew; and what a
        # field holds, they can have typed since they began to speak.
        fresh = only is not None or not into or self._at.noted
        item = await self._field(await self._for_a_step(fresh=fresh), into, heard)
        place = self._place or Place("")
        mine = field_of(place, item)
        if only is not None and not same_field(mine, only):
            raise Refused(_CHANGED, place.items or [])
        self._must_be_meant(place, heard, text)
        where = "" if old else where
        over = bool(old) or where == "all"
        wrote, lately = (place.app, text), self._lately(mine)
        if text in lately and not (asked or over) and ends_in(item.held, text):
            return {"note": _STANDS}
        # Of a dictation with pauses the last piece went in alone, and then all of it behind that; and
        # after a pause the whole text came once more behind the part of it that was there. For a place
        # that was said only the latter is looked at, and nothing goes for it.
        parts = self._lately(mine, broken=bool(asked))
        again = any(can_have_part(item, text, one) for one in parts)
        if again and not over and wrote not in self._at.held_back:
            if asked or not has_only(item.held, lately) or fold(item.held) not in fold(text):
                self._at.held_back.append(wrote)
                raise Refused(_PART_STANDS)
            where = "all"
        gap = None if old else self._broken.gap(mine, item, text)
        if gap is not None:
            text = f"{gap}{text.lstrip()}"
        spot = spot_for(place, item, where or ("cursor" if asked == "cursor" else ""), text, old)
        if spot.at == END and item.held and gap is None:
            a_line = where == "end" and item.kind == "text area" and not sends(place, item)
            text = f"{chr(10) if a_line else ' ' * (not text[0].isspace())}{text}"
        try:
            answer = await self._write(
                place,
                item,
                text,
                spot,
                Call(TOOL_TYPE_TEXT, old or where, mine, plain(text)),
                heard,
            )
        except _Changed:
            if only is not None or (spot.span or (0, 0))[1]:  # what was selected is not any more
                raise
            return await self._write_text(arguments, heard, asked, only=mine)  # by what is there
        went = self._changes.last() if again and "replaced" in answer else None
        if went is not None and went.old and has_only(went.old, lately):
            if fold(went.old) in fold(text):  # its own text, and in the new one: nothing of theirs
                answer = {key: one for key, one in answer.items() if key not in fields.OF_REPLACING}
        if "not_all_typed" in answer:
            self._at.part = answer.get("there") or _PART_OF_IT
            self._broken = Broken(place.app, mine, self._at.part, answer.get("missing") or "")
        else:
            self._at.wrote.append((mine, wrote[1]))
            self._at.part = ""
            if self._broken.app == place.app:
                self._broken = Broken()
        if not enter or "not_all_typed" in answer:
            return answer
        if OTHER_WINDOW in answer:
            why = "the text is there, and then another window came to the front: no Return there"
            return {**answer, "note": why, "not_pressed": "Return"}
        did, waits = f"{answer['did']}, and Return", sends(place, item)
        try:
            now = item if waits else self._field_again(item, text)
            here = self._place or place
            if waits or sends(here, now):
                note = _THEIRS.format(what="Return", why=_CLICK)
                return {**answer, "note": note, "needs_click": "Return"}
            kept = {key: answer[key] for key in fields.OF_REPLACING if key in answer}
            return {**await self._keyed(here, "return", now, did), **kept}
        except Refused as refused:
            why = f"the text is there, and Return did not work: {refused}. Do not type it again: "
            why += "press the button that does the same"
            return {**answer, "note": why, "not_pressed": "Return"}

    async def _write(
        self, place: Place, item: Item, text: str, spot: Spot, call: "Call | None", heard: str
    ) -> dict[str, Any]:
        """Put *text* at *spot* in *item*, or raise for them to be asked about *call* first."""
        one_line = "\n" in text and sends(place, item)
        if one_line:
            # There a line break is a Return, and one at the end is nothing at all.
            text = " ".join((text.rstrip("\n") or text).split("\n"))
        # A document does not notice a value that is set, and would not save it.
        sets = item.kind != "text area" and (
            not any(spot.near) if spot.at == OURS else spot.at == ALL and bool(item.held)
        )
        tool, arg = (TOOL_SET_VALUE, ARG_VALUE) if sets else (TOOL_TYPE_TEXT, ARG_TEXT)
        did = f"typed into {called(item)}"
        with self._asking(call, spot, place, item, heard) as agreed:
            answer = await self._acted(place, did, tool, item, {arg: text}, spot=agreed)
        if one_line:
            answer.setdefault("note", "it is one line there: a line break can send it")
        if (
            call is not None
            and "did" in answer
            and not {"replaced", "not_all_typed"} & answer.keys()
        ):
            answer["wrote"] = fields.in_short(text)
        return answer

    @contextmanager
    def _asking(
        self, call: "Call | None", spot: Spot, place: Place, item: Item, heard: str
    ) -> "Iterator[Spot]":
        """*spot* with whether they agreed to lose what is there for *call*. Where something of theirs
        would be lost for good they are to be asked, and the *call* is remembered for their yes."""
        if call is not None:
            before = self._before if self._at is self._wish else None
            yes, blind = self._changes.agreed(call, heard, before=before, wish=self._at)
            own = has_only(item.held, self._lately(call.field))  # what it wrote itself is no loss
            spot = replace(spot, agreed=yes or own, blind=blind, one_line=sends(place, item))
        try:
            yield spot
        except _Loses as loses:
            if call is not None:
                self._changes.ask(call, self._at, loses.count is not None)
            where = f"{place.title or place.name}: {called(item)}"
            raise Refused(fields.OVERWRITES, about=where, theirs=True) from None

    async def _put_back(
        self, arguments: Mapping[str, Any], heard: str, *, again: bool = True
    ) -> dict[str, Any]:
        place = await self._for_a_step(fresh=True)
        if (change := self._changes.last()) is None:
            raise Refused(fields.NOTHING_BACK)
        if change.old is None:
            self._changes.drop_last()
            raise Refused(fields.GONE.format(change.app))
        was = change.said
        if not same_window(place.only, change.field.window):
            raise Refused(fields.NOT_THERE.format(change.app), about=was)
        alike = [
            one
            for one in place.items or []
            if one.types and same_field(change.field, field_of(place, one))
        ]
        if len(alike) != 1 or change.new is None:
            raise Refused(fields.NOT_OURS, about=was)
        if not comes_back(change.old, one_line=sends(place, alike[0])):
            raise Refused(fields.ONE_LINE, about=was)
        self._must_be_meant(place, heard, change.old)
        spot = Spot(OURS, ours=change.new, near=change.near)
        try:
            return await self._write(place, alike[0], change.old, spot, None, heard)
        except _Changed:
            if again:
                return await self._put_back(arguments, heard, again=False)
            raise Refused(fields.NOT_OURS, about=was) from None

    def _lately(self, field: Field, *, broken: bool = False) -> "list[str]":
        """The texts that went into *field* for this wish, and for the one before it when they broke
        that off, and the part of one that is not whole yet: this wish can go on with it. *broken*:
        only that part."""
        texts = [] if broken else [*self._at.wrote]
        if not broken and self._at is self._wish and self.ended(self._before):
            texts += self._before.wrote
        if self._broken.field is not None:
            texts.append((self._broken.field, self._broken.there))
        return [text for at, text in texts if same_place(at, field)]

    async def _field(self, place: Place, into: str, heard: str) -> Item:
        there = [item for item in place.items or [] if item.types]
        if not there:
            raise Refused("there is no field to type into: open or make one first")
        if into:
            found = await self._find(place, into, heard, among=lambda one: one.types)
            # As the window is by now: it can have come while the field was looked for.
            if (self._place or place).secure and items.meant(into)[0] != items.meant(found.label)[
                0
            ]:
                # That one has no name here, so it can be the one they mean.
                why = "a password field is there too, for the person alone: say the whole name"
                raise Refused(why, there)
            return found
        focused = [item for item in there if item.focused]
        if place.cut and not focused:
            raise Refused("the window is too large to see where the cursor is: say which", there)
        locked = any(one.focused and one.kind == "password field" for one in place.items or [])
        presses = any(
            one.focused and one.presses and one.kind != "item" for one in place.items or []
        )
        if locked or presses or place.elsewhere:
            raise Refused("the cursor is in no field that you may type into: say which one", there)
        # With the cursor in a list it is in none of them: only a document is meant without a word.
        in_a_list = any(one.focused and not one.types for one in place.items or [])
        in_a_list |= not focused and any(row.focused and row.role in _LISTS for row in place.rows)
        big = [item for item in there if item.kind == "text area"]
        for some in (focused, big, () if in_a_list else there):
            if len(some) == 1:
                return some[0]
        raise Refused("there are several fields: say which one", there)

    async def _choose(self, arguments: Mapping[str, Any], heard: str) -> dict[str, Any]:
        option, final = str(arguments.get("option") or ""), arguments.get("final") is True
        place, menu = await self._found(  # the press of a button is an act of its own
            str(arguments.get("menu") or ""), heard, among=lambda one: one.kind in _MENUS
        )
        known = {item.said for item in place.items or []}
        is_open = "expanded" in menu.states
        if menu.kind == "menu item" and not (is_open or self._entries(menu)):
            why = "that may be a command, and no menu: press it if that is what they mean"
            raise Refused(why, about=menu.said)
        if is_open:  # a press would close it
            known -= {item.said for item in self._entries(menu)}
        else:
            await self._pressed(place, menu)

        def came() -> "list[Item]":
            return [one for one in self._shown_items() if one.said not in known]

        if not (fresh := came()):
            await asyncio.sleep(LATE_SECS)
            await self._here(fresh=True)
            fresh = came()
        if not same_window(place.only, (self._place or place).only):
            raise Refused("another window is in front now, with this", self._shown_items())
        own = self._entries(menu)
        entries = [one for one in fresh if one.kind in _ENTRIES and (not own or one in own)]
        # Of what was there before, only an entry of this menu, which can list them while closed.
        if not (found := items.find(entries, option)):
            found = [one for one in own if fold_name(one.label) == fold_name(option)]
        if len(found) != 1:
            why = f"it is open, and has no one entry {option!r}. If it is one of these, press it"
            raise Refused(why, found or fresh or self._shown_items())
        now = self._place or place
        if final and not self._saves(found[0], heard):
            raise Refused(_THEIRS.format(what="that", why=_CLICK), needs_click=found[0].said)
        return await self._pressed(now, found[0])

    def _entries(self, menu: Item) -> "list[Item]":
        """The entries of *menu* as the window lists them: inside it, or right behind it up to
        another thing. A choice also stands beside a menu, in a group of its own, and what follows
        the entries of a menu in a menu is the rest of the outer one."""
        shown, now = self._shown_items(), self._again(menu)
        if now is None:
            return []
        depth, inner = now.depth, now.kind == "menu item"
        listed = takewhile(
            lambda one: one.depth > depth or (one.kind == "menu item" and not inner),
            shown[shown.index(now) + 1 :],
        )
        return [one for one in listed if one.kind in _ENTRIES or one.kind == "menu button"]

    async def _set_switch(self, arguments: Mapping[str, Any], heard: str) -> dict[str, Any]:
        wanted = arguments.get("on") is True
        target = str(arguments.get("target") or "")
        place, item = await self._found(  # read anew: it can have changed by itself
            target,
            heard,
            among=lambda one: one.on is not None or items.PARTLY in one.states,
            fresh=True,
        )
        word, final = "on" if wanted else "off", arguments.get("final") is True
        answer = await self._pressed(place, item, final, on=wanted)
        if answer["did"].startswith("found "):
            return answer
        now = self._again(item)
        if now is not None and now.on is not wanted:
            raise Refused(f"it is not {word} yet: {', '.join(now.states)}", about=now.said)
        return {**answer, "did": f"turned {called(item)} {word}"}

    async def _scroll(self, arguments: Mapping[str, Any], heard: str) -> dict[str, Any]:
        place = await self._for_a_step()
        asked = str(arguments.get("direction") or "down").casefold()
        way = {"top": "up", "bottom": "down"}.get(asked, asked)
        far = asked != way
        did = f"scrolled {way}" + (f", at most {_ENDS:.0f} pages" if far else "")
        more = {ARG_DIRECTION: way, ARG_PAGES: _ENDS if far else 1.0}
        why = "nothing here scrolls"
        for key in scrollable(place):
            result = await self._structured(
                TOOL_SCROLL, place.app, {ARG_ELEMENT_INDEX: key, **more}, only=place.only
            )
            if result.ok:
                return await self._after(place, did, window=result.window)
            why = first_line(result.text)
            if result.window is not None:  # by its numbers of now the next one is something else
                now = self._see(result.window).items or []
                raise Refused("the window changed meanwhile, and shows this now", now)
        raise Refused(why)

    async def _press_key(self, arguments: Mapping[str, Any], heard: str) -> dict[str, Any]:
        place = await self._for_a_step(fresh=True)
        key = str(arguments.get("key") or "").strip()
        if not items.known_key(key):
            raise Refused(f"there is no key {key!r}")
        shown = place.items or []
        focus = next((item for item in shown if item.focused), None)
        if (
            items.presses_focus(key)
            and focus is not None
            and focus.presses
            and focus.kind != "item"
        ):
            raise Refused("that would press what has the focus: use press", about=focus.said)
        # With no focus known a key goes to the first thing there.
        elsewhere = place.elsewhere or (focus is None and place.focus is None)
        waits = items.key_waits(key, focus, shown, elsewhere=elsewhere, **kind_of(place))
        if waits or items.pushes(key, place.name):
            raise Refused(_THEIRS.format(what=f"the key {key}", why=_CLICK), needs_click=key)
        self._must_be_meant(place, heard)
        if saving.is_key(key) and self._save_shows_it(place):
            raise Refused(_THEIRS.format(what=f"the key {key}", why=_SHOWS_IT), needs_click=key)
        writes = focus is not None and items.writes(key, lines=focus.kind == "text area")
        for item in shown if items.opens(key) else ():
            if item.picked and await self._opens(item):
                raise Refused("that opens an app: use open_app", about=item.said)
        did = f"pressed {key}"
        if focus is None or not (focus.types and writes):
            return await self._keyed(place, key, focus, did)
        call = Call(TOOL_PRESS_KEY, key, field_of(place, focus), "")
        with self._asking(call, Spot(CURSOR, place.caret), place, focus, heard) as agreed:
            return await self._keyed(place, key, focus, did, spot=agreed)

    def _must_be_meant(self, place: Place, heard: str, text: str = "") -> None:
        """Raise when *place* is an app that the voice opened by its own choice: what is written
        goes where the person is, or into an app that their words ask for, *text* apart."""
        names = self._at.opened.get(place.app)
        if names is not None and not spoken.asks_for_an_app(heard, text, *names):
            raise Refused(_OWN_CHOICE, about=place.name, theirs=True)

    async def _keyed(
        self,
        place: Place,
        key: str,
        focus: "Item | None",
        did: str,
        spot: "Spot | None" = None,
    ) -> dict[str, Any]:
        if focus is None and place.focus is not None:
            focus = Item(str(place.focus), "window")
        at = focus or next((item for item in place.items or [] if item.key), None)
        if at is None:
            raise Refused("the window shows nothing a key could go to")
        return await self._acted(place, did, TOOL_PRESS_KEY, at, {ARG_KEY: key}, spot=spot)

    async def _go_back(self, arguments: Mapping[str, Any], heard: str) -> dict[str, Any]:
        place = await self._for_a_step()
        usable = [item for item in place.items or [] if item.presses]
        for item in usable:
            if item.kind in _LEADS and item.label.casefold() in _BACK:
                return {**await self._pressed(place, item), "did": "went back"}
        # Elsewhere, and in a text, that key can do another thing: it moves a line, say.
        writes = any(item.focused and item.kind == "text area" for item in place.items or [])
        if place.only is None or place.only.bundle_id not in _GOES_BACK or writes:
            raise Refused("there is no Back here. Press what leads there", usable)
        return await self._keyed(place, "cmd+[", None, "went back")

    # ── one step ──

    async def _acted(
        self,
        place: Place,
        did: str,
        tool: str,
        item: Item,
        more: "dict[str, Any]",
        final: bool = False,
        spot: "Spot | None" = None,
    ) -> dict[str, Any]:
        """Do one thing to *item*, and say what changed. When the window was another by then, the
        one of the same name is looked for in it, once, and judged by what it shows now, but not for
        what goes to a *spot* in it: then the caller judges anew."""
        for again in (True, False):
            if place.settings and never.security_page(place.title):
                why = _THEIRS.format(what="that", why="a setting about security")
                raise Refused(why, needs_click=item.said, about=place.title)
            args = {ARG_ELEMENT_INDEX: int(item.key), **more}
            only = place.only
            if only is not None and item.nth[1] > 1:
                # Only what is beside it tells it from the others of its name.
                only = replace(only, beside=place.beside(int(item.key)))
            if only is not None and tool == TOOL_CLICK and never.only_answers(item.label):
                only = replace(only, still=partial(still_answers, items.pressed(item)))
            if only is not None and spot is not None:
                only = replace(only, spot=spot)
            self._typing = tool == TOOL_TYPE_TEXT
            try:
                result = await self._structured(tool, place.app, args, only=only)
            finally:
                self._typing = False
            if result.refusal == structured.OTHER_WINDOW:
                now = await self._here(fresh=True)
                raise Refused("another window is in front now, with this", now.items or [])
            if spot is not None and not result.ok and result.typed == (0, 0):
                if result.refusal == structured.LOSES:
                    raise _Loses(result.loses)
                if result.refusal == structured.PLACES:
                    raise Refused(fields.not_once(result.loses), about=item.said)
                if result.refusal == structured.NO_PLACE:
                    raise Refused(fields.NO_CURSOR, about=item.said)
                moved = result.refusal in (structured.MOVED, structured.OTHER_CONTROL)
                if moved or (result.window is not None and tool != TOOL_PRESS_KEY):
                    raise _Changed(_CHANGED, place.items or [])
            kept = self._keep(place, item, tool, more, result, spot)
            if result.ok:
                window = result.window
                if window is not None and tool == TOOL_CLICK and self._same(place, window):
                    await asyncio.sleep(LATE_SECS)  # some show it only then
                    window = None
                answer = await self._after(place, did, unsure=result.unsure, window=window)
                if tool == TOOL_TYPE_TEXT:
                    answer.update(cut_short(result, str(more[ARG_TEXT])))
                answer.update(kept)
                if saving.SAVED in result.said:
                    answer["saved"] = True
                elif saving.NOT_SHOWN in result.said:
                    answer[NOT_SHOWN] = _NOT_SAVED
                return answer
            if tool == TOOL_TYPE_TEXT and (part := cut_short(result, str(more[ARG_TEXT]))):
                self._place = None  # it failed after a part of the text
                return {"did": did, **part, **kept}
            if result.window is None or not again:
                break
            place = now = self._see(result.window)
            same = [
                one
                for one in now.items or []
                if (one.kind, one.label, one.name, one.on, one.nth, one.near)
                == (item.kind, item.label, item.name, item.on, item.nth, item.near)
            ]
            if len(same) != 1:
                raise Refused("the window changed meanwhile, and shows this now", now.items or [])
            item = same[0]
            if tool == TOOL_CLICK and not item.types:
                self._theirs(now, items.pressed(item), final)
            key = str(more.get(ARG_KEY) or "")
            if key and items.key_waits(key, item, now.items or [], **kind_of(now)):
                raise Refused(_THEIRS.format(what=f"the key {key}", why=_CLICK), needs_click=key)
        raise Refused(first_line(result.text))

    def _keep(
        self,
        place: Place,
        item: Item,
        tool: str,
        more: "dict[str, Any]",
        result: structured.Result,
        spot: "Spot | None",
    ) -> "dict[str, Any]":
        """Keep what went for the text or the key that *result* tells of, and what the voice says of
        it. Nothing for a text that took nothing away, or that is the person's own again."""
        took = result.took
        if took is None or not (result.ok or result.partly or result.typed != (0, 0)):
            return {}
        if took.goes is False:  # only the cursor was somewhere else
            return {}
        # What is there of it is looked at when it is to be put back.
        text = str(more.get(ARG_TEXT) or more.get(ARG_VALUE) or "")
        count = result.typed[0] if result.typed else 0
        sent = items.typed(str(more[ARG_KEY])) if tool == TOOL_PRESS_KEY else text[: count or None]
        if spot is not None and spot.at == OURS:
            why = self._changes.not_back(took, None if sent == text else sent)
            return {"note": why} if why else {"did": f"put back what was in {called(item)}"}
        new = what_came(took, sent)
        field, told = wrote_in(field_of(place, item), result.window), what_went(took)
        said = told.get("outside_replaced", "")
        self._changes.keep(Change(place.name, field, took.near, took.text, new, said))
        return told

    async def _after(
        self,
        before: Place,
        did: str,
        *,
        unsure: bool = False,
        window: "structured.Window | None" = None,
    ) -> dict[str, Any]:
        """What changed since *before*, by *window* or read now that the step is done. It counts as
        done also when that can not be read: a step that is told as failed is done again."""
        try:
            now = await self._here(fresh=True) if window is None else self._see(window)
        except Exception as exc:
            self._place = None  # it closed its own window, or a dialog is over it
            why = str(exc) if isinstance(exc, Refused) else "it does not answer"
            why = f"What is shown now can not be told: {why}"
            if unsure:
                return {"did": did, UNSEEN: f"{_NO_ANSWER}. {why}"}
            return {"did": did, "note": f"that is done. {why}"}
        return self._changed(before, now, did, unsure=unsure)

    def _changed(
        self,
        before: Place,
        place: Place,
        did: str,
        *,
        unsure: bool = False,
    ) -> dict[str, Any]:
        new = items.change(before.items or [], place.items or [])
        gone = items.change(place.items or [], before.items or [])[:MAX_CANDIDATES]
        lost = [f"gone: {one}" for one in gone] or "nothing on the screen changed"
        answer = {"did": did, "outside_title": place.title, "outside_text": new or lost}
        if unsure:
            answer[UNSEEN] = f"{_NO_ANSWER}: look before you go on"
        if before.only is not None and not same_window(before.only, place.only):
            answer[OTHER_WINDOW] = "this is another window than before"
        return answer

    def _same(self, before: Place, window: structured.Window) -> bool:
        return not items.change(before.items or [], self._see(window).items or [])

    def _shown_items(self) -> "list[Item]":
        return (self._place.items or []) if self._place is not None else []

    # ── where it works, and what is meant ──

    async def _here(self, *, fresh: bool = False) -> Place:
        """The place, with what it shows. For each wish it is what the person has in front as its
        first call is done."""
        place = await self._where()
        if place.items is None or fresh:
            result = await self._structured(TOOL_GET_STATE, place.app, {ARG_SCREENSHOT: False})
            if result.window is None:
                raise Refused(first_line(result.text))
            place = self._see(result.window)
        return place

    async def _where(self) -> Place:
        """The place, as it was read last, or only the window that they have in front."""
        wish = self._at
        if wish.place is None or wish.noted:
            there, _title = await self._in_front()
            if wish.place is None or not same_window(there.only, wish.place.only):
                wish.place, wish.front = there, there.app
            if wish.noted or wish.only is None:
                wish.only = there.only
            wish.noted = False
        return wish.place

    async def _for_a_step(self, *, fresh: bool = False) -> Place:
        """The place for a step. It is meant for the window that was shown for this wish, or else
        for the one in front: another window, also of the app behind one that closed, can have a
        button of the same name."""
        await self._where()
        only = self._at.only
        now = await self._here(fresh=fresh)
        if only is not None and not same_window(only, now.only):
            raise Refused("another window is in front now, with this", now.items or [])
        return now

    async def _in_front(self) -> "tuple[Place, str]":
        """What the person has in front, and the title of its window, which stays here. Raises when
        that is not known, or theirs alone, and does not say which app it is."""
        from kiro_crew.dashboard.handlers import computer_use_desktop_agent as panel

        front = await run_dispatch(panel.read_front_app, lambda: None)
        if front is None or front is panel.REFUSED_FRONT:
            raise Refused("no app is in front that may be used: ask which app", theirs=True)
        if front.behind:
            raise Refused(_ONLY_US, theirs=True)
        app = AppName(front.name, front.bundle_id, True, front.pid)
        if not may_work_in(app):
            raise Refused("what is in front is only for the person", theirs=True)
        only = structured.Only(front.bundle_id, front.pid, front.window_id)
        return Place(app.name, app.query, only=only), front.window_title

    def _see(self, window: structured.Window) -> Place:
        """The place is *window* now."""
        app = AppName(window.app, window.bundle_id, True, window.pid)
        came = self._place if self._place is not None and self._place.only is None else None
        if not may_work_in(app):
            self._place = None
            raise Refused("that is only for the person", theirs=True)
        self._place = Place(
            window.app,
            app.query,
            window.title,
            never.is_settings(name=app.name, bundle_id=app.bundle_id),
            items.is_chat(app.bundle_id),
            items.of_window(window),
            tuple(row.index for row in window.rows if row.role in _AREAS),
            focus=next((row.index for row in window.rows if row.focused), None),
            only=structured.Only(
                window.bundle_id, window.pid, window.window_id, reading=window.reading
            ),
            cut=window.cut,
            secure=window.secure,
            caret=window.caret,
            rows=window.rows,
        )
        if came is not None and came.app in self._at.opened:
            self._at.opened[app.query] = self._at.opened[came.app]  # the first window it has
        self._at.only, self._at.noted = self._place.only, False
        # A button with no name is not listed.
        self._place.elsewhere = not any(one.focused for one in self._shown_items()) and any(
            row.focused and row.role in _PRESSED for row in window.rows
        )
        return self._place

    async def _found(
        self,
        words: str,
        heard: str,
        among: "Callable[[Item], bool] | None" = None,
        *,
        fresh: bool = False,
    ) -> "tuple[Place, Item]":
        """What *words* mean where the voice works, and the place as it was read for that."""
        item = await self._find(await self._for_a_step(fresh=fresh), words, heard, among)
        return self._place or Place(""), item

    async def _find(
        self,
        place: Place,
        words: str,
        heard: str,
        among: "Callable[[Item], bool] | None" = None,
        *,
        again: bool = False,
    ) -> Item:
        """The one thing *words* mean, as it is shown when that is known."""
        choices = [one for one in place.items or [] if among is None or among(one)]
        found = items.find(choices, words)
        if len(found) == 1:
            return found[0]
        usable = [one for one in found or choices if one.types or one.presses]
        # "The second" that is no more is none of the others.
        judged = not items.asks_for_a_place(words)
        if judged and (key := await self._judged(place, words, heard, usable)):
            await self._for_a_step(fresh=True)  # the answer took a while
            return self._still(next(one for one in usable if one.key == key))
        if found:
            raise Refused("more than one is called that: say which", found)
        if not again:  # it can come a little after what brought it
            await asyncio.sleep(LATE_SECS)
            place = await self._for_a_step(fresh=True)
            return await self._find(place, words, heard, among, again=True)
        why = f"nothing here is called {on_one_line(words, 80)!r}, but this is here"
        raise Refused(why, choices, all_of_it=True)

    async def _judged(self, place: Place, words: str, heard: str, usable: "Sequence[Item]") -> str:
        """The decision model's pick, where the owner turned that on; else ``""``."""
        from kiro_crew.decisions import gate

        caps = gate.capabilities()
        if len(usable) < 2 or caps is None or not decide.qualifies(caps):
            return ""
        key = await decide.find_control(
            redact_via_context(heard),
            words,
            (place.name, place.title),
            {one.key: one.said for one in usable},
            session_key=self.key,
            wait_s=max(TEXT_WAIT_S, caps.latency_ms * 3 / 1000),
            still=partial(self._goes_on, self._base),  # else nothing of the window leaves
        )
        self._go_on()
        return key

    # ── the door ──

    async def _structured(
        self,
        tool: str,
        app: str,
        args: "dict[str, Any]",
        *,
        front: bool = False,
        only: "structured.Only | None" = None,
    ) -> structured.Result:
        await self._must_be_allowed()  # again: a call before this one can have taken long
        self._go_on()  # else it is another run's app that is named here
        result = await structured.call(
            tool,
            {ARG_APP: app, **args},
            session_key=self.key,
            front=front,
            only=only,
            leave=structured.Leave(partial(self._goes_on, self._base), strict=False),
        )
        if hold.REFUSAL_PERSON_THERE in result.text and result.typed == (0, 0):
            self._go_on()
            raise Refused(_IN_USE, theirs=True)
        return result

    def app(self) -> str:
        """The app that the last step was in, also when its window can not be read any more."""
        return self._place.name if self._place is not None else self._hold.snapshot().target_app

    def where(self) -> "tuple[object, ...]":
        """Which view is shown: its window, title and headings, what can be used there and what is
        picked, as a room in a list, and nothing of what those hold or how they are set."""
        place = self._place or Place("")
        fixed = [one for one in self._shown_items() if one.presses or one.types]
        heads = [one for one in self._shown_items() if one.kind == "heading"]
        picked = [one for one in self._shown_items() if "selected" in one.states]
        return (
            place.name,
            place.title,
            place.only,
            *((one.kind, one.label) for one in (*heads, *fixed)),
            *((one.kind, one.label, one.nth) for one in picked if one.kind in ("tab", "item")),
        )

    def stands(self, wish: "_Wish | None") -> bool:
        """Whether they neither stopped nor paused anything since they asked for *wish*."""
        return wish is None or not self.ended(wish)

    def ended(self, wish: _Wish) -> str:
        """How the person ended *wish*, or ``""``. The first that is seen counts: a pause is over
        with the run that it held, and then nothing says any more whose it was."""
        run = self._hold.snapshot()
        if wish.stopped or run.stops != wish.seen[0]:
            wish.ended = _BY_STOP
        elif run.pauses != wish.seen[1] and not wish.ended:
            wish.ended = _BY_PAUSE
        return wish.ended

    def paused(self, wish: "_Wish | None") -> str:
        """The app in which they paused *wish*, or ``""``."""
        return self.app() if wish is not None and self.ended(wish) == _BY_PAUSE else ""

    def goes_on_with(self, wish: "_Wish | None") -> bool:
        """Whether an agent may go on with *wish*: also when the voice did nothing for it itself."""
        return wish is None or not wish.tried or self.stands(wish)

    def told(self, answer: "dict[str, Any]", wish: "_Wish | None") -> "dict[str, Any]":
        """*answer* (:func:`as_told`), and once *wish* stands no more only what was done of it and
        what was not: with no word of the screen, which an error can hold too."""
        if wish is None or not (why := self.ended(wish)):
            return answer
        kept = {key: one for key, one in answer.items() if not key.startswith("outside_")}
        step = kept.pop("step", "") or "this step"
        if "not_all_typed" in kept:
            kept.pop("done", None)
            said = kept["not_all_typed"] = f"ONLY A PART of that text is there, since {why}."
        elif "maybe_done" in kept:
            said = f"That step was broken off, and may be done or not, since {why}."
        elif "done" in kept:
            said = f"That step is done, and then {why}."
        elif "error" in kept or kept.pop("not_done", ""):
            said = kept["error"] = f"NOT DONE: {step}, since {why}."
        else:
            said = f"{why[0].upper()}{why[1:]}."
        if wrote := [*(text for _app, text in wish.wrote), *filter(None, [wish.part])]:
            kept["written_so_far"] = wrote[-MAX_CANDIDATES:]
        elif "error" in kept:
            kept["written_so_far"] = "nothing"
        return {**kept, "note": _NOT_ALL.format(said), "for_no_task": True}

    def not_open(self) -> "list[str]":
        """The tabs in front that are not open: what is not found may be there."""
        return [
            item.said
            for item in self._shown_items()
            if item.presses and item.kind == "tab" and "selected" not in item.states
        ][:MAX_CANDIDATES]

    # ── what the model is told before it is asked ──

    async def in_front(self) -> dict[str, Any]:
        """Which app the person has in front as they begin to speak, how many controls of each kind
        it shows, and the names of the apps there are. Not one word of a window: a call that this
        led to could come after theirs, and those can be anybody's. With it the model knows that
        there is something to look at. Never raises."""
        told: "dict[str, Any]" = {}
        if not await self._admitted():
            return told
        try:
            known = await run_dispatch(apps.known, lambda: ())
            told["apps"], more = app_names(known)
            if more:
                told["more_apps"] = more
            if self._work is None:  # else a step reads it
                async with self._using:
                    wish = self._wish
                    # A call was sooner, and what it showed is what counts.
                    if wish.place is not None and not wish.noted:
                        return redacted(told)
                    self._at, self._base = wish, (self._counts(), 0)
                    place = await self._here(fresh=True)
                    wish.noted = True
                kinds = Counter(item.kind for item in place.items or [])
                shows = {kind: kinds[kind] for kind in _COUNTED if kinds[kind]}
                told = {"in_front": {"app": place.name, "shows": shows}, **told}
        except Refused as refused:
            told["in_front"] = _US if str(refused) == _ONLY_US else "nothing you may use"
        except Exception as exc:
            logger.debug("the live voice could not see the screen (%s)", type(exc).__name__)
        return redacted(told)


__all__ = [
    "Hands",
    "MAX_STEPS",
    "NAMES",
    "NOT_OPEN",
    "OTHER_WINDOW",
    "Refused",
    "SAME_AGAIN",
    "TOOLS",
    "TYPES_TEXT",
    "as_told",
    "left_to_them",
    "saves",
    "step_key",
]
