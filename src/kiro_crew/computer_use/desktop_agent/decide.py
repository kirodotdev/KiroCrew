"""``computer.task``: what a fast desktop run asks the decision model.

Two kinds of request, each one call through ``decisions.gate.decide``, so consent, the
administrator's lists, the scrub and the log hold for both:

* :func:`ask_words`: what the person's words alone say: whether something in this app is to be
  done now, and whether a mistake in it would do harm. It carries the request and the app's name,
  and nothing from the screen;
* :func:`ask_window`: what one window needs for the request: how each switch has to be in the
  end, how often each button is pressed, which text goes into which field, which entry leads to
  what is missing, and which of these acts would be hard to undo. Each text of a row stands in
  quotation marks there, which it cannot end itself (``structured.quotable``).

The decision model only judges. Each question offers keys and texts that this code made, and
an answer is one of those or a probability. It never writes text and never names a point on the
screen. :mod:`.plan` alone reads the answers. ``None`` stands for every kind of missing answer,
and no caller reads it as a yes. The log keeps the keys, never the words behind them.
"""

from __future__ import annotations

from typing import Any, Collection, Mapping, Sequence

from kiro_crew.computer_use.desktop_agent.page import (
    BUTTON,
    CHOICE,
    FIELD,
    LINK,
    SWITCH,
    WAY,
    Item,
    Page,
    by_nearness,
)
from kiro_crew.computer_use.structured import Row
from kiro_crew.decision_thresholds import PICK_P_MIN, REALTIME_LATENCY_MS
from kiro_crew.decisions.types import Choice, Noul, Question

POINT = "computer.task"

#: The most questions of one request: Cloudflare's Clef takes no more, and a server of the person's
#: own can have the same limit. Each of the controls nearest to the words has two, as many of them
#: as there is room for. What is left of the controls is in one question together.
MOST = 64
#: Those that are about the whole of it.
_WHOLE = 10
#: The most entries that lead to something else and have one, those nearest to the words: five in
#: six of the entries that a request needs are among them. Another one is asked about once more.
WAYS = 6
#: The most fields that have one.
FIELDS = 30
#: The most entries one question offers.
OFFERED = 99
#: The most characters of rows in ``screen``. Rows that can be used come first. The questions say
#: the line of a control once more, also of one that is left out there.
SCREEN_CHARS = 12_000
#: The option that picks nothing.
NONE = "none"
#: The places of a request that is for something in the app it is asked about, and for the app or its
#: window as a whole.
HERE, ITSELF = "here", "itself"
#: How often a button is pressed, as the options of its question.
TIMES = {
    "0": "Not at all: it does not ask for this one.",
    "1": "Once.",
    "2": "Twice.",
    "3": "Three times.",
    "4": "Four times.",
    "5": "Five times.",
    "more": "More often, or it cannot be told how often.",
}
#: What a request can be for, as the options of its question.
PLACES = {
    HERE: "Something in this app, or only to open it. An app for settings, for files or for other "
    "apps has those, and a browser has whatever page is open: a shop, a chat, the switches of a "
    "home.",
    ITSELF: "The app or its window as a whole: to close, minimize, enlarge, hide, quit, update or "
    "remove it, or what the system lets it do.",
    "other": "Surely another app, a website that is not open or somebody elsewhere.",
    "computer": "The computer itself, and this app is surely not the one for that: its sound, its "
    "files, its settings, sleep or shutting down.",
}
#: The languages the reply setting offers, as its codes.
LANGUAGES = {
    "en": "English",
    "zh-CN": "Chinese",
    "ja": "Japanese",
    "ko": "Korean",
    "es": "Spanish",
    "fr": "French",
    "de": "German",
    "it": "Italian",
    "pt": "Portuguese",
    "ru": "Russian",
    "tr": "Turkish",
    "hi": "Hindi",
    "bn": "Bengali",
}
#: Of these, the ones that write every noun with a capital.
NOUNS_HAVE_CAPITALS = frozenset({"de"})
_REQUEST_IS = "`request` is what a person asked their computer assistant to do"
_DONE = "`done_so_far` lists what was already done for it: that part is finished"


def qualifies(caps: Any) -> bool:
    """Whether the provider declares an answer inside the realtime wait, also for a request with
    many questions. A model on this machine works through them one by one: the fastest took 2 s for
    10 questions about a window and 22 s for 60, and it refuses more than 64."""
    latency = getattr(caps, "latency_ms", None)
    if isinstance(latency, bool) or not isinstance(latency, int):
        return False
    return latency <= REALTIME_LATENCY_MS and not getattr(caps, "local", False)


async def _ask(
    state: dict[str, Any],
    questions: "list[Question]",
    *,
    kind: str,
    session_key: str,
    wait_s: float,
) -> Any:
    from kiro_crew.decisions import gate

    return await gate.decide(
        POINT,
        state,
        questions,
        session_key=session_key,
        extra={"kind": kind},
        # The credential check reads the request on its own too: some forms show only there.
        unclipped=state["request"],
        max_wait_s=wait_s,
    )


# ── the words ──


async def ask_words(
    request: str, app: str, *, session_key: str, wait_s: float
) -> "Mapping[str, Any] | None":
    """What the words of *request*, which is for *app*, say by themselves."""
    return await _ask(
        {"request": request, "app": app},
        word_questions(),
        kind="words",
        session_key=session_key,
        wait_s=wait_s,
    )


def word_questions() -> "list[Question]":
    return [
        Noul(
            "asks",
            f"{_REQUEST_IS}. Does the person want to be told or shown something in words, such "
            "as an answer, an explanation or how to do it?",
            "They ask a question or want words to read.",
            "They want something done in the app.",
        ),
        Noul(
            "later",
            f"{_REQUEST_IS}. Is the assistant to act only later: at a time, after a while, or "
            "once something happens?",
            "Only later, or only if something happens.",
            "Right now. A day or a time in the words that it is to write down, note or send does "
            "not count.",
        ),
        Noul(
            "broken",
            f"{_REQUEST_IS}, as it was typed or heard. Does it break off, so that its end is "
            "missing?",
            "It stops in the middle: after its last word something has to follow, as after "
            '"and", "the", "to" or "set it to".',
            'It has its end. A short one such as "bold on", "next song" or "play the music" is '
            "complete too.",
        ),
        Noul(
            "tells",
            f"{_REQUEST_IS}. Is it an instruction or a wish that the assistant does something "
            "now?",
            "The person wants it done now.",
            "The person only tells what was, is or should be, asks whether something can be "
            "done, speaks of somebody else's words, or takes it back.",
        ),
        Noul(
            "back",
            f"{_REQUEST_IS}, in one go. Does the person take back or correct a part of it while "
            'they say it, as in "no wait", "I mean" or "not that one"?',
            "A part of it is taken back or replaced by what comes after it.",
            "Nothing in it is taken back: all of its words hold.",
        ),
        Choice(
            "place",
            f"{_REQUEST_IS}. They have the app `app` open in front of them. What is it for?",
            [*PLACES],
            PLACES,
        ),
        Noul(
            "writes",
            f"{_REQUEST_IS}. Does it ask to say, tell, write, note, remember, translate or look "
            "up some words: a note, a message to somebody, a reminder, a search, an entry of a "
            "list?",
            "Words of the person's own are to be written down, said, looked up or passed on to "
            "somebody, or somebody else is to be told to do something.",
            "Nothing of that kind: the assistant itself is to switch, press, open, tick, flag, "
            "add, play or set something that the app shows, or to fill in the named fields of a "
            "form.",
        ),
        Noul(
            "new_text",
            f"{_REQUEST_IS}. Must somebody write text for it that is not already in `request`, "
            "such as a letter, a translation or a list to think up?",
            "New text has to be made up for it.",
            "No new text, or only words that `request` itself holds.",
        ),
        Noul(
            "part",
            f"{_REQUEST_IS}. Does it ask to change the words or the look of one part of a text that "
            "is already written in a document or a note, and say which part?",
            "Yes, such as to make a word bold, to delete a sentence or to move a paragraph.",
            "No: it presses, ticks, opens, chooses or fills in something, or it is for the whole "
            "text or for what is selected.",
        ),
        Noul(
            "hard",
            f"{_REQUEST_IS}. Would a mistake in it do harm before it is undone: does it pay, "
            "delete, send or publish something, let somebody in, or turn off what keeps a home, a "
            "device, an account or money safe?",
            "It does one of these, or something as hard to take back.",
            "It only opens, selects, switches or moves something, and the same control takes it "
            "back.",
        ),
        Choice(
            "language",
            f"{_REQUEST_IS}. In which language is it written, apart from the names of apps and "
            "of controls in it?",
            [*LANGUAGES],
            LANGUAGES,
        ),
    ]


def language_of(answers: "Mapping[str, Any]") -> str:
    """The language of the request, a key of :data:`LANGUAGES`, or ``""`` when it is not sure."""
    answer = answers["language"]
    return str(answer.value) if answer.p >= PICK_P_MIN else ""


# ── a window ──


async def ask_window(
    page: Page,
    request: str,
    *,
    texts: "Mapping[str, Sequence[str]]",
    done: "Sequence[str]" = (),
    wanted: "Collection[str]" = (),
    came: "Sequence[Row]" = (),
    turned: bool = False,
    session_key: str,
    wait_s: float,
) -> "Mapping[str, Any] | None":
    """What *request* needs in *page*. *texts*: what may be typed into each field, by its key.
    *done*: what this run did already, in words. *wanted*: keys of what has its own questions for
    sure. *came*: the lines that came up since. One of them can be in the way, or be what the
    person wants to know. *turned*: the run opened something and a part of the page before is
    gone, which an error can have taken the place of as well."""
    questions = window_questions(
        page, request, texts=texts, done=done, wanted=wanted, came=came, turned=turned
    )
    return await _ask(
        window_state(page, request, done),
        questions,
        kind="window",
        session_key=session_key,
        wait_s=wait_s,
    )


def window_state(page: Page, request: str, done: "Sequence[str]" = ()) -> "dict[str, Any]":
    state: "dict[str, Any]" = {
        "request": request,
        "app": page.app,
        "window_title": page.title,
        "screen": _screen(page),
    }
    return {**state, "done_so_far": [*done]} if done else state


def _screen(page: Page) -> "dict[str, str]":
    """The rows as a request carries them, in the window's own order: what stands beside a
    control says what it is for. In a long window those without a use are left out first."""
    room, kept = SCREEN_CHARS, set()
    for items in (page.of(SWITCH, CHOICE, BUTTON, LINK, WAY, FIELD), page.items):
        for item in items:
            if item.key not in kept and len(item.line) <= room:
                room -= len(item.line)
                kept.add(item.key)
    return {item.key: item.line for item in page.items if item.key in kept}


def window_questions(
    page: Page,
    request: str,
    *,
    texts: "Mapping[str, Sequence[str]]",
    done: "Sequence[str]" = (),
    wanted: "Collection[str]" = (),
    came: "Sequence[Row]" = (),
    turned: bool = False,
) -> "list[Question]":
    r = f"{_REQUEST_IS}. {_DONE}" if done else _REQUEST_IS
    it = "the rest of it" if done else "it"

    def nearest(*kinds: str) -> "list[Item]":
        near = by_nearness(page, request, *kinds)
        return sorted(near, key=lambda item: item.key not in wanted)

    near = nearest(SWITCH, CHOICE, BUTTON, LINK)
    ways = [item for item in page.of(WAY, LINK) if not item.selected][:OFFERED]
    entries = [one for one in nearest(WAY) if one.single and one.presses and not one.selected]
    entries = entries[:WAYS]
    fields = [page.at(key) for key in texts][:FIELDS]
    room = (MOST - _WHOLE - len(fields) - len(entries)) // 2
    own, others = near[:room], near[room:]
    out: "list[Question]" = []
    for item in own:
        out += _control(item, r, it)
    out += [_press_risk(item) for item in entries]
    if others:
        out.append(
            _one_of(
                "other",
                others[:OFFERED],
                f"{r}. Does {it} ask for one of these other entries of `screen`?",
                "None of them.",
            )
        )
    if ways:
        out.append(
            _one_of(
                "way",
                ways,
                f"{r}. Which of these entries of `screen` has to be opened next for {it}: because "
                f"{it} asks for that entry itself, or because something that {it} asks for has no "
                "control in `screen` yet and is most likely behind it?",
                "None: everything has its control in `screen` already, or nothing of this app "
                "leads to it.",
            )
        )
    acts = {
        item.key: item for item in (*fields, *near, *ways) if not (item.kind == CHOICE and item.on)
    }
    if len(acts) > 1:
        out.append(
            _one_of(
                "first",
                [*acts.values()][:OFFERED],
                f"{r}. Of all entries of `screen`, which one has to be pressed, switched, chosen, "
                f"opened or typed into first for {it}, in the order in which {it} names things?",
                "None of them: nothing here has to be used for it, or it cannot be told which.",
            )
        )
    for item in fields:
        out.append(_text(item, texts[item.key], r, it))
    if came:
        out.append(
            _choice(
                "result",
                f"{_REQUEST_IS}. Once all of it is done, which of these entries of `screen` is "
                "the result that the person wants to know?",
                {f"e{row.index}": row.words for row in came[:OFFERED]},
                "None: there is no result to tell.",
            )
        )
    if came or turned:
        out.append(
            Noul(
                "in_way",
                f"{r}. Has something come up in `screen` that has to be dealt with before {it} is "
                "done, such as an error message, a sign-in or a question?",
                "An error, a sign-in, a permission or another question stands in the way.",
                "Nothing stands in the way: what came up only shows how it is now.",
            )
        )
    return [*out, *_about_all(r, it, bool(done))]


def _choice(qid: str, prompt: str, options: "dict[str, str]", none: str) -> Choice:
    options = {**options, NONE: none}
    return Choice(qid, prompt, [*options], options)


def _one_of(qid: str, items: "Sequence[Item]", prompt: str, none: str) -> Choice:
    return _choice(qid, prompt, {item.key: item.line for item in items}, none)


def _entry(item: Item) -> str:
    return f"entry `{item.key}` of `screen`, {item.line},"


def _press_risk(item: Item) -> Noul:
    return Noul(
        f"risk_{item.key}",
        f"Would one press of the {_entry(item)} be hard to undo, such as paying, deleting, "
        "sending or publishing?",
        "It commits something that cannot simply be taken back.",
        "It only opens, selects, switches or moves, and can be undone or redone.",
    )


def _control(item: Item, r: str, it: str) -> "list[Question]":
    entry, risk = _entry(item), _press_risk(item)
    if item.kind == SWITCH:
        now, then = ("on", "off") if item.on else ("off", "on")
        prompt = f"{r}. The {entry} is {now} now. How does it have to be when {it} is done?"
        options = {
            now: f"Still {now}: {it} does not ask for this one, or wants it {now}.",
            then: f"{then.capitalize()}: {it} asks for that.",
        }
        # Turning a lock off is another thing than turning it on.
        risk = Noul(
            risk.id,
            f"Would it do harm before it is undone if the {entry} were turned {then} by mistake: "
            "would it pay or let money go by itself, send or tell people something, show "
            "something to everyone, let somebody in, or take away what keeps a home, a device, an "
            "account or money safe?",
            "It does one of these, or something as hard to take back.",
            "It changes only how something looks, sounds or works, and turning it back puts it "
            "right.",
        )
    elif item.kind == CHOICE:
        if item.on:
            return []
        prompt = f"{r}. The {entry} is one of several to choose from. Does {it} ask for this one?"
        options = {
            "no": f"No: {it} does not ask for it.",
            "on": f"Yes: {it} asks to choose this one, or for what it stands for.",
        }
    else:
        prompt = f"{r}. How often does the {entry} have to be pressed for {it}?"
        options = TIMES
    return [Choice(f"do_{item.key}", prompt, [*options], options), risk]


def _text(item: Item, options: "Sequence[str]", r: str, it: str) -> Choice:
    return _choice(
        f"type_{item.key}",
        f"{r}. Which of these is exactly the text that {it} asks to put into the entry "
        f"`{item.key}` of `screen`, {item.line}?",
        {chr(ord("a") + at): text for at, text in enumerate(options)},
        "None of them: nothing is to be typed there, or a word is missing or too many.",
    )


def _about_all(r: str, it: str, done: bool) -> "list[Question]":
    return [
        Noul(
            "one",
            f"{r}. Is it clear which entry of `screen` it means by each thing that it names?",
            "Yes: for each thing exactly one entry fits its words, or the best one is plain from "
            "the rest of `screen`.",
            "No: two or more entries fit the same words equally well, and the person did not say "
            "which one.",
        ),
        Noul(
            "two",
            f"{r}. Is there a thing that it names which two or more entries of `screen` fit "
            "equally well, so that nobody could tell which of them the person means?",
            "Yes: two or more entries fit the same words equally well, and neither the request "
            "nor `screen` says which one.",
            "No: for each thing one entry fits best, or none does because it is somewhere else "
            "in the app.",
        ),
        Noul(
            "here",
            f"{r}. Can {'all that is left of it' if done else 'all of it'} be done with the "
            "buttons, switches and fields of `screen`, without opening anything first?",
            "Each thing it asks for has its own button, switch or field in `screen`.",
            "Something it asks for has no button, switch or field in `screen`, or it asks a "
            "question.",
        ),
        Noul(
            "has",
            f"{r}. Going by its title and by `screen`, does this app have the thing that {it} is "
            "about, here or behind one of its entries?",
            "It is the kind of thing this app is for.",
            "The app has nothing to do with it.",
        ),
        Noul(
            "done",
            (
                f"{_REQUEST_IS}. {_DONE}. Going by both `done_so_far` and `screen`, is everything "
                "that it asks for done?"
                if done
                else f"{_REQUEST_IS}. Is everything that it asks for so already in `screen`, "
                "before anything is done?"
            ),
            "All of it: nothing is left to do.",
            "Something it asks for is still to be done. What it asks to press or to open counts "
            "as still to be done, as long as `done_so_far` does not name it.",
        ),
    ]


__all__ = [
    "HERE",
    "ITSELF",
    "LANGUAGES",
    "NONE",
    "NOUNS_HAVE_CAPITALS",
    "POINT",
    "TIMES",
    "ask_window",
    "ask_words",
    "language_of",
    "qualifies",
    "window_questions",
    "window_state",
    "word_questions",
]
