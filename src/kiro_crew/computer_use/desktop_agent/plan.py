"""What the decision model's answers say to do in a window. Code alone reads them.

:func:`read` answers a :class:`Plan`: every step, where each part of the request is sure, else the
one step that surely comes first, else why there is none. A doubt is never acted on: the request
is the agent's then. An act needs :data:`SURE` and a control that is to be left alone
:data:`CLEAR`; nothing that may be hard to undo is in a plan.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, replace
from typing import Any, Collection, Mapping, Sequence

from kiro_crew.computer_use.desktop_agent import never
from kiro_crew.computer_use.desktop_agent.decide import NONE, TIMES
from kiro_crew.computer_use.desktop_agent.moves import as_name
from kiro_crew.computer_use.desktop_agent.page import (
    BUTTON,
    CHOICE,
    FIELD,
    LINK,
    ROW_ROLES,
    SWITCH,
    TEXT,
    TEXT_AREAS,
    WAY,
    Item,
    Page,
    named,
    named_whole,
    spaceless,
    words_of,
)
from kiro_crew.decision_thresholds import NO, PICK_P_MIN, YES

#: What a step does to its item.
ON, OFF, PRESS, TYPE, OPEN = "on", "off", "press", "type", "open"

#: The least probability of an act, and of what is left alone where the run is to end without
#: another question.
SURE = 0.9
#: The least probability of a way, of what comes first, of a control that is to be left as it is,
#: and that all of the request has its controls in the window.
CLEAR = 0.8
#: More likely than not.
HALF = 0.5
#: The most that a press may be hard to undo.
RISK = 0.15

#: Why there is no step, for the log: one of these or the question that spoke against it.
WHY_UNSURE = "unsure"
WHY_TWO_FIT = "two_fit"
WHY_WORDS = "words"
WHY_RISK = "risk"
WHY_SELECT = "select"
WHY_CANNOT = "cannot"
WHY_IN_WAY = "in_way"
WHY_SO = "so_already"


@dataclass(frozen=True)
class Step:
    #: :data:`ON`, :data:`OFF`, :data:`PRESS`, :data:`TYPE` or :data:`OPEN`.
    how: str
    item: Item
    times: int = 1
    text: str = ""

    @property
    def is_so(self) -> bool:
        """Whether the window shows its item like that already."""
        if self.how in (ON, OFF):
            return self.item.on is (self.how == ON)
        return self.how == OPEN and self.item.selected

    @property
    def possible(self) -> bool:
        """Whether a run can do it: only the agent can look which one of two it is, open a menu
        or replace what a field holds."""
        item = self.item
        return item.single and (not item.filled if self.how == TYPE else item.presses)

    @property
    def leads(self) -> bool:
        """Whether the window can be another one after it."""
        return self.how in (PRESS, OPEN)

    @property
    def _name(self) -> str:
        item = self.item
        return (item.name or item.beside or item.role) + (f' of "{item.of}"' if item.of else "")

    @property
    def said(self) -> str:
        """What it did, for a request and for the agent's next prompt."""
        if self.how == PRESS:
            times = "" if self.times == 1 else f" {self.times} times"
            return f"Pressed {self._name}{times}."
        if self.how == TYPE:
            return f'Typed "{self.text}" into {self._name}.'
        if self.how == OPEN:
            return f"{'Selected' if self.item.selects else 'Opened'} {self._name}."
        return f"Turned {self._name} {self.how}."

    @property
    def said_so(self) -> str:
        """The same where :attr:`is_so` holds and nothing was done."""
        # A file whose row is selected is not open.
        how = "selected" if self.item.selects else self.how
        return f"Found {self._name} {how} already."

    @property
    def refused(self) -> bool:
        """Whether code refuses it, whatever was answered about it. A field is judged by its
        label: what it holds already is not what is done to it."""
        if self.how == TYPE:
            return never.names_hard_act(self.item.name)
        return hard_to_undo(self.item)


@dataclass(frozen=True)
class Plan:
    steps: "tuple[Step, ...]" = ()
    #: All of the request is done after the steps, so nothing is asked again.
    ends: bool = False
    #: The words alone gave the one step (:mod:`.words`): no answer did, and none is asked for after
    #: it.
    by_words: bool = False
    #: What the window shows as it was asked for before anything was done.
    found: "tuple[Step, ...]" = ()
    #: The control that comes after the steps and may be hard to undo: it is the agent's.
    left: "Item | None" = None
    #: The keys of what may be meant and had no questions of its own.
    wanted: "tuple[str, ...]" = ()
    why: str = ""


def hard_to_undo(item: Item) -> bool:
    """Whether code calls a press of *item* hard to undo."""
    return never.control_refused(item.name, player=item.player) or never.names_hard_act(item.words)


def against(a: "Mapping[str, Any]") -> str:
    """What in the words themselves makes a request the agent's, or ``""``. *a*: the answers to
    ``decide.ask_words``."""
    for qid in ("asks", "later", "new_text"):
        if a[qid].value >= HALF:
            return qid
    if a["broken"].value >= NO:
        return "broken"
    return "not_tells" if a["tells"].value < HALF else ""


def read(
    a: "Mapping[str, Any]",
    page: Page,
    request: str,
    texts: "Mapping[str, Sequence[str]]",
    *,
    used: "Collection[str]" = (),
    taken: "Collection[str]" = (),
    begun: bool = False,
    opened: str = "",
) -> Plan:
    """What the answers *a* to both requests say to do in *page*. *texts*: what each field was
    offered. *used*: the keys of what this run used already, which is not pressed again.
    *taken*: the numbers that its presses took from the words. *begun*: it has done something.
    *opened*: what the entries are called that it opened."""
    reading = _Reading(a, page, request, texts, used, taken, begun, opened)
    plan = reading.plan()
    if plan.why in (WHY_UNSURE, WHY_RISK) and (step := reading.first_step()) is not None:
        plan = Plan((step,))
    if not all(step.possible for step in plan.steps):
        return Plan(why=WHY_CANNOT)
    return replace(plan, wanted=reading.wanted) if plan.why == WHY_UNSURE else plan


class _Reading:
    """One reading of the answers, for :func:`read`."""

    def __init__(
        self,
        a: "Mapping[str, Any]",
        page: Page,
        request: str,
        texts: "Mapping[str, Sequence[str]]",
        used: "Collection[str]",
        taken: "Collection[str]",
        begun: bool,
        opened: str,
    ) -> None:
        self.a, self.page, self.request = a, page, request
        self.used, self.begun, self.opened = frozenset(used), begun, opened
        self.here, self.has, self.done = (a[qid].value for qid in ("here", "has", "done"))
        self.taken = frozenset(taken)
        #: The acts that are sure and those that are not; the ones that may be hard to undo, each
        #: with whether it is sure; and whether something else may be meant as well.
        self.steps: "list[Step]" = []
        self.doubt: "list[Item]" = []
        self.hard: "dict[str, bool]" = {}
        self.maybe = False
        #: The least probability that a control is to be left as it is.
        self.stays = 1.0
        self.typed: "list[Step]" = []
        for key, offered in texts.items():
            self._text(page.at(key), offered)
        # A number in what is typed is no number of presses.
        self.told = numbers_in(_untyped(request, self.typed), page, a["language"].value)
        for item in page.of(SWITCH, CHOICE, BUTTON, LINK):
            self._control(item)

    def _text(self, item: Item, offered: "Sequence[str]") -> None:
        answer = self.a.get(f"type_{item.key}")
        if answer is None or answer.value == NONE:
            self.maybe |= answer is None or answer.p < CLEAR
        elif answer.p >= SURE:
            self.typed.append(Step(TYPE, item, text=offered[ord(answer.value) - ord("a")]))
        else:
            self.maybe = True

    def _control(self, item: Item) -> None:
        act = self._act(item)
        if act is None:
            return
        step, p, counted = act
        if p < HALF:
            self.stays = min(self.stays, 1.0 - p)
            self.maybe |= 1.0 - p < CLEAR
        elif self._risky(item):
            self.hard[item.key] = p >= SURE and counted
        elif p >= SURE and counted:
            self.steps.append(step)
        else:
            self.doubt.append(item)

    def _act(self, item: Item) -> "tuple[Step, float, bool] | None":
        """What the answer about *item* asks for, how likely that is, and whether the number of
        presses is the person's own. ``None`` when it was not asked, and for a button that was
        pressed already."""
        answer = self.a.get(f"do_{item.key}")
        if answer is None or item.kind == BUTTON and item.key in self.used:
            return None
        if item.kind in (SWITCH, CHOICE):
            how = ON if item.kind == CHOICE or not item.on else OFF
            return Step(how, item), answer.p if answer.value == how else 1.0 - answer.p, True
        each = {**dict.fromkeys(TIMES, 0.0), "0": 1.0 - answer.p, answer.value: answer.p}
        if answer.probabilities:
            each = dict(zip(TIMES, answer.probabilities))
        times = max((option for option in each if option != "0"), key=each.__getitem__)
        p = 1.0 - each["0"]
        if item.kind == LINK:
            return Step(OPEN, item), p, times == "1"
        counted = self._counted(times, each[times] / (p or 1.0))
        return Step(PRESS, item, int(times) if times != "more" else 0), p, counted

    def _counted(self, times: str, p: float) -> bool:
        """Whether *times* is how often the person said, or once where they said no number that
        another press has not taken. *p* is how sure the answer is of it."""
        # Each digit is another place of a number, so how often a key is needed says nothing.
        if times == "more" or self.page.keypad and times != "1":
            return False
        if times == "1":
            return "1" in self.told or self.told <= self.taken
        if not self.told:
            # "Go to July", or a number in a language that code does not know.
            return p >= SURE
        return times in self.told and (len(self.told) == 1 or p >= PICK_P_MIN)

    def _risky(self, item: Item) -> bool:
        """Whether a press of *item* may be hard to undo, or turning it may do harm by mistake. It
        may where nobody asked about it."""
        answer = self.a.get(f"risk_{item.key}")
        return answer is None or answer.value > RISK or hard_to_undo(item)

    def _picked(self, qid: str, least: float) -> str:
        """The key of the entry that the answer to *qid* names with *least*, or ``""``."""
        answer = self.a.get(qid)
        return "" if answer is None or answer.value == NONE or answer.p < least else answer.value

    def _none(self, qid: str, least: float) -> bool:
        """Whether the answer to *qid* is that it is none of the entries, with *least*. It is where
        there was nothing to ask about."""
        answer = self.a.get(qid)
        return answer is None or answer.value == NONE and answer.p >= least

    @property
    def wanted(self) -> "tuple[str, ...]":
        """What may be meant and had no questions of its own: a control, and what may be opened."""
        opens = [(self._picked("way", CLEAR), (WAY, LINK)), (self._picked("first", CLEAR), (WAY,))]
        unasked = [
            key
            for key, kinds in opens
            if key and f"risk_{key}" not in self.a and self.page.at(key).kind in kinds
            # Nobody has to ask about one that only the agent can open.
            if Step(OPEN, self.page.at(key)).possible
        ]
        return tuple(dict.fromkeys(filter(None, (self._picked("other", 0.0), *unasked))))

    def _named_alone(self) -> bool:
        """Whether *request* says the whole name of each control to use, which no other has."""
        names = Counter(item.name.casefold() for item in self.page.items if item.kind != TEXT)
        return bool(self.steps) and all(
            names[step.item.name.casefold()] == 1 and named_whole(step.item, self.request)
            for step in self.steps
        )

    def plan(self) -> Plan:
        a, page, request = self.a, self.page, self.request
        if (in_way := a.get("in_way")) is not None and in_way.value >= HALF:
            return Plan(why=WHY_IN_WAY)
        if self.begun and not (self.steps or self.typed or self.hard) and self._all_done():
            olds = (one for one in page.of(SWITCH, CHOICE) if one.before)
            if not self.used and any(named(one, request, self.opened) for one in olds):
                return Plan(why=WHY_CANNOT)  # it says how the page before was
            return Plan(ends=True, why=WHY_SO)
        # Only the agent can select a part of what is written. A page that draws its text itself
        # shows none of it, so there the answer has to be sure.
        written = any(item.filled and item.role in TEXT_AREAS for item in page.of(FIELD))
        if a["part"].value >= (HALF if written else SURE):
            return Plan(why=WHY_SELECT)
        if (a["one"].value + 1.0 - a["two"].value) / 2 < HALF and not self._named_alone():
            return Plan(why=WHY_TWO_FIT)
        if len({step.text for step in self.typed}) < len(self.typed):
            return Plan(why=WHY_TWO_FIT)  # no text goes into two fields
        if self.steps and a["writes"].value >= NO:
            return Plan(why=WHY_WORDS)  # a step can come from words that are only to be written
        if self.doubt or self.wanted:
            return Plan(why=WHY_UNSURE)
        kept = [step for step in self.steps if not _unsaid(step, self.steps, request)]
        self.maybe |= len(kept) < len(self.steps)
        presses = any(step.how == PRESS for step in kept)
        if presses and rows_meant(page, request, kept, a.get("way")):
            return Plan(why=WHY_SELECT)
        way = self._way()
        risky = way is not None and Step(OPEN, way).possible and self._risky(way)
        if way is not None and risky:
            self.hard[way.key] = True
        if not self.hard:
            return self._in_order(kept, way)
        if kept or self.typed:
            # They come before the "Send" that is meant as well, which is asked about after them.
            now = self._in_order(kept, way)
            if risky and any(step.how == OPEN for step in now.steps):
                return Plan(why=WHY_RISK)
            return replace(now, ends=False)
        return self._before_hard([page.at(key) for key in self.hard])

    def _before_hard(self, items: "list[Item]") -> Plan:
        """What there is to do where nothing but *items* is left, each of them hard to undo."""
        sure = any(self.hard.values())
        said = any(named(one, self.request) for one in items)
        if self.begun and self.done >= YES and not (sure or said):
            return Plan(ends=True, why=WHY_SO)
        if self.begun and sure and len(items) == 1 and not self.maybe:
            return Plan(left=items[0])
        return Plan(why=WHY_RISK if sure else WHY_UNSURE)

    def _way(self) -> "Item | None":
        """The entry that leads to what is missing."""
        key = self._picked("way", CLEAR)
        return self.page.at(key) if key and self.has >= HALF else None

    def _in_order(self, steps: "list[Step]", way: "Item | None") -> Plan:
        """The steps as far as they can be made in one go. Where one of several can lead to another
        window, that is the one which comes first, and the rest is asked again in the window as it
        is then."""
        first, key = self.a.get("first"), self._picked("first", PICK_P_MIN)
        every = [*self.typed, *steps]
        if way is not None and way.key not in {step.item.key for step in every}:
            every.append(Step(OPEN, way))
        named_first = next((step for step in every if step.item.key == key), None)
        if key and named_first is None:
            return Plan(why=WHY_UNSURE)
        if not every:
            sure = not self.begun and self.done >= YES and not self.maybe
            return self._so() if sure else Plan(why=WHY_UNSURE)
        if way is None and self.here < NO:
            return Plan(why=WHY_UNSURE)
        if any(step.leads for step in every):
            if self.a["back"].value >= HALF:
                return Plan(why=WHY_UNSURE)  # what was taken back may be the one that is pressed
            if len(every) == 1:
                none = first is not None and first.value == NONE and first.p >= HALF
                return Plan(why=WHY_UNSURE) if none and way is None else Plan(tuple(every))
            # A text that is typed too early can be in another person's chat.
            least = SURE if named_first is not None and named_first.how == TYPE else PICK_P_MIN
            if named_first is None or first is None or first.p < least:
                return Plan(why=WHY_UNSURE)
            return Plan((named_first,))
        # As the person names them, and what comes first before the others.
        every = sorted(
            every, key=lambda step: (step is not named_first, _place(step, every, self.request))
        )
        ends = self.here >= CLEAR and len(every) >= parts(self.request, every)
        # A message is not sent and an entry not added by typing it.
        ends = ends and not (self.typed and self.a["writes"].value >= NO)
        return Plan(tuple(every), ends=ends and self._nothing_else())

    def _nothing_else(self) -> bool:
        none = self._none("way", CLEAR) and self._none("other", CLEAR)
        return none and not self.maybe and self.stays >= SURE

    def _all_done(self) -> bool:
        """Whether two answers say that nothing is left after what was done. One alone is seldom
        sure: a press can change nothing in sight."""
        none = self._none("first", PICK_P_MIN) and self._none("other", PICK_P_MIN)
        wrote = any(self.page.at(key).kind == FIELD for key in self.used)
        least = YES if wrote and self.a["writes"].value >= NO else HALF
        return none and self._none("way", 0.0) and self.done >= least

    def _so(self) -> Plan:
        """All of it is so before anything was done. That holds only for a switch that the words
        name: a button that was not pressed shows nothing of it."""
        found = []
        for item in self.page.of(SWITCH, CHOICE):
            act = self._act(item)
            # There is no question about what is chosen already.
            stays = item.kind == CHOICE and item.on if act is None else act[1] <= 1.0 - SURE
            if item.single and named_whole(item, self.request) and stays:
                found.append(Step(ON if item.on else OFF, item))
        return Plan(ends=bool(found), found=tuple(found), why=WHY_SO)

    def first_step(self) -> "Step | None":
        """The one step that surely comes first, where the whole is not clear."""
        key = self._picked("first", CLEAR)
        if not key or self.a["back"].value >= NO or self.done >= HALF:
            return None
        item = self.page.at(key)
        if item.kind == WAY:
            return Step(OPEN, item) if self.has >= HALF and not self._risky(item) else None
        if self.here < NO and not self._picked("way", 0.0):
            return None
        if item.kind == FIELD:
            key = self._picked("first", SURE)  # as in _in_order
            return next((step for step in self.typed if step.item.key == key), None)
        act = self._act(item)
        if act is None or self._risky(item):
            return None
        step, p, counted = act
        if item.kind == BUTTON and self.page.keypad:
            # Each digit of a number is a press of its own, whatever number it is.
            step, counted = Step(PRESS, item), True
        if p < SURE or not counted:
            return None
        meant = step.how == PRESS and rows_meant(self.page, self.request, [step], self.a.get("way"))
        return None if meant else step


# ── what code can tell from the words ──

_NUMBERS = {
    "1": "one once 1 一 eine ein einmal uno una une un",
    "2": "two twice 2 二 两 兩 zwei zweimal dos deux due",
    "3": "three thrice 3 三 drei dreimal tres trois tre",
    "4": "four 4 四 vier cuatro quatre quattro",
    "5": "five 5 五 fünf cinco cinq cinque",
}
#: The numbers of one language that are other words in the next: "due today", "o resumo dos
#: pedidos", "le four".
_ONLY_IN = {"due": "it", "dos": "es", "four": "en"}
#: What stands between two wishes, and the words and signs that join them.
_BETWEEN = ",;:\n，；：、。" + "再和并並然后後还還也"
_JOINING = frozenset(
    "and then und dann danach y luego e poi et puis ensuite depois ve sonra и затем en daarna".split()
)


def parts(request: str, steps: "Sequence[Step]" = ()) -> int:
    """In how many pieces *request* is said. A run that made fewer steps asks once more whether
    all of it is done. What *steps* type is no piece of its own."""
    request = _untyped(request, steps)
    pieces = [""]
    for sign in _BETWEEN:
        request = request.replace(sign, " \n ")
    for word in request.casefold().split(" "):
        if word == "\n" or word in _JOINING:
            pieces.append("")
        else:
            pieces[-1] += f" {word}"
    return sum(bool(words_of(piece)) for piece in pieces)


def _place(step: Step, steps: "Sequence[Step]", request: str) -> int:
    """Where *request* says the text that *step* types, else where it names its item, or -1: where
    it has said the last of the words that only this one of *steps* has, or of all its words when
    it says none of those. "The hall, the kitchen and the desk lights" says "light" for each."""
    said = request.casefold()
    if step.text and (at := said.rfind(step.text.casefold())) >= 0:
        return at
    its = words_of(step.item.called)
    own = its.difference(*(words_of(one.item.called) for one in steps if one is not step))
    at = max(map(said.find, own), default=-1)
    return at if at >= 0 else max(map(said.find, its), default=-1)


def _untyped(request: str, steps: "Sequence[Step]") -> str:
    """*request* without what *steps* type."""
    for step in steps:
        request = request.replace(step.text, " ") if step.text else request
    return request


def numbers_in(request: str, page: Page, language: str) -> "frozenset[str]":
    """The numbers up to five that *request*, in *language*, says, as options of ``decide.TIMES``. A
    figure in the name of a control is no number of presses."""

    def figure(word: str) -> str:
        return (word.lstrip("0") or "0") if word.isdigit() else ""

    figures = {figure(word) for item in page.items for word in words_of(item.name)} - {""}
    words = {
        word
        for word in words_of(request)
        if figure(word) not in figures and _ONLY_IN.get(word, language) == language
    }
    got = {key for key, names in _NUMBERS.items() if not words.isdisjoint(names.split())}
    return frozenset(got or ({"more"} if any(map(str.isdigit, words)) else ()))


def _unsaid(step: Step, steps: "Sequence[Step]", request: str) -> bool:
    """Whether the words give no ground for the switch of *step*: it goes the other way than
    those they speak of."""
    if step.how not in (ON, OFF):
        return False
    said = words_of(request)
    mine = said & words_of(step.item.called)
    opposite = [s.item for s in steps if s.how in (ON, OFF) and s.how != step.how]
    theirs = [said & words_of(other.called) for other in opposite]
    return bool(theirs) and mine <= frozenset().union(*theirs) and any(t - mine for t in theirs)


#: Two signs that stand in a sentence of any kind.
_NO_NAMES = frozenset("一下 一个 一個 这个 這個 那个 那個 我的".split())


def _telling(text: str) -> "set[str]":
    """What of *text* can tell one row from another: its words and, where words are written
    without spaces, each two signs side by side. One alone says nothing, and neither do the
    letters of hiragana, which most of the small words are written in."""

    def sign(char: str) -> bool:
        return spaceless(char) and not "\u3040" <= char <= "\u309f"

    pairs = {a + b for a, b in zip(text, text[1:]) if sign(a) and sign(b)}
    return {word for word in words_of(text) if not spaceless(word[0])} | (pairs - _NO_NAMES)


def _by_name(item: Item, request: str, app: str, told: "Collection[str]") -> bool:
    """Whether *request* has all of the name of *item*, but for the ending of a file, and not only
    words that are *told* by something else. Such a name can be one short word, one sign, or
    hiragana alone, of which the parts tell nothing."""
    name = item.name.casefold()
    if name in ("", app.casefold()):
        return False
    if spaceless(name[0]):
        return name in request.casefold()
    stem, _dot, ending = name.rpartition(".")
    its = words_of(stem if stem and ending.isalnum() else name)
    return its <= words_of(request) and not its.issubset(told)


def rows_meant(page: Page, request: str, steps: "Sequence[Step]", way: Any) -> bool:
    """Whether *request* speaks of a row that is not the selected one: a button would work on
    another, or on others too. The words of a control tell nothing of a row."""
    used = {step.item.key for step in steps} | ({way.value} if way is not None else set())
    # "In Notes" names the app, also where a folder is called "Notes".
    told = _telling(page.app)
    for item in page.items:
        if item.key in used:
            told |= _telling(item.called)
        elif item.kind in (SWITCH, CHOICE, BUTTON, FIELD):
            told |= _telling(item.name or item.beside)
    said = {
        word
        for word in _telling(request) - told
        # A short word can be in a row by chance, but not where it is a name: "Tom".
        if len(word) > 3 or spaceless(word[0]) or as_name(word, request)
    }
    rows = [
        item
        for item in page.of(WAY)
        if item.role in ROW_ROLES
        and item.key not in used
        and (said & _telling(item.words) or _by_name(item, request, page.app, told))
    ]
    if len(rows) != 1 or not rows[0].selected:
        return bool(rows)
    # A button works on all that is selected in that list.
    return any(
        one.selected and one.home == rows[0].home and one.key != rows[0].key
        for one in page.of(WAY)
        if one.role in ROW_ROLES
    )


__all__ = [
    "HALF",
    "OFF",
    "ON",
    "OPEN",
    "PRESS",
    "RISK",
    "TYPE",
    "Plan",
    "Step",
    "against",
    "hard_to_undo",
    "read",
]
