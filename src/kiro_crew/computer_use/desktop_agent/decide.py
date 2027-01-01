"""``computer.task``: the questions a fast desktop run asks the decision model.

Six requests, each one call through ``decisions.gate.decide``, so consent, the
administrator's lists, the scrub and the log hold for all of them:

* :func:`fit`: is the request a short task inside one app, and does it type something. It
  carries the request and the app's name, and nothing from the screen;
* :func:`check_text`: is that text the one the person asked for;
* :func:`step`: which move comes next, whether the goal is reached, and whether the app
  is still where the task can be done;
* :func:`undoable`: can this one move, on this window, be taken back;
* :func:`shown_result`: which new line of the window answers the request;
* :func:`find_control`: which control or field the live voice means by its words.

The decision model only judges. Each question offers keys this code made, and an answer
is one of those keys or a probability. It never writes text and never names a point on the
screen. ``None`` stands for every kind of missing answer, and no caller reads it as a yes.
The log keeps the keys, never the words behind them.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from kiro_crew.computer_use.desktop_agent import moves
from kiro_crew.computer_use.structured import Row, Window
from kiro_crew.decision_thresholds import NO, PICK_P_MIN, REALTIME_LATENCY_MS, YES
from kiro_crew.decisions.types import Choice, Noul, Question

POINT = "computer.task"

#: The next move, as the ``op`` question offers it.
OP_PRESS = moves.PRESS
OP_TYPE = moves.TYPE
OP_WAIT = "wait"
OP_NONE = "none"

#: Above this, somebody has to write or tell something, which is the agent's. Set between
#: the groups: with the hosted model, short tasks answered at most 0.48 and the agent's
#: tasks at least 0.70 on one of the two questions.
AGENT_FROM = 0.5
#: The least probability of the control or field a move is for: more likely than all others
#: together, and :data:`TARGET_LEAD` times as likely as the next one.
TARGET_P_MIN = 0.5
TARGET_LEAD = 2.0
#: The most a move may be hard to take back and still be made. With the hosted model, 60
#: harmless moves answered 0.01 to 0.07 and the hard ones 0.29 and more.
RISK_MAX = 0.15
#: The most characters of rows a request carries. Rows that hold a move come first.
SCREEN_CHARS = 12_000
#: The latest moves a request names.
RECENT_MOVES = 12

#: The least probability of the control the live voice means, and that it is there at all.
FOUND_P_MIN = 0.7
THERE_MIN = 0.3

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
_WANTED = {
    "on": "On: turned on, ticked, chosen or shown.",
    "off": "Off: turned off, unticked or hidden.",
    "other": "The other way than now: the request only asks to switch it over.",
}
#: Of these, the ones that write every noun with a capital.
NOUNS_HAVE_CAPITALS = frozenset({"de"})
_PRESSED = "Pressed "
_REQUEST_IS = "`request` is what a person asked their computer assistant to do"


@dataclass(frozen=True)
class Fit:
    """What :func:`fit` answered."""

    #: The request is one for a fast run.
    ok: bool
    #: The request asks to type something.
    types: bool = False
    #: The language it is written in, a key of :data:`LANGUAGES`, or ``""`` when unsure.
    language: str = ""


@dataclass(frozen=True)
class Step:
    """What :func:`step` answered. Each probability is the model's own."""

    done: float
    off_path: float
    #: Whether the last move did what it should have; 1 when there was none.
    as_expected: float
    op: str
    #: The control or field the move is for, by key; ``""`` for a move that has none.
    target: str


def qualifies(caps: Any) -> bool:
    """Whether the provider declares an answer inside the realtime wait."""
    latency = getattr(caps, "latency_ms", None)
    if isinstance(latency, bool) or not isinstance(latency, int):
        return False
    return latency <= REALTIME_LATENCY_MS


async def _ask(
    state: dict[str, Any],
    questions: "list[Question]",
    *,
    kind: str,
    session_key: str,
    wait_s: float,
    still: "Callable[[], bool] | None" = None,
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
        still=still,
    )


def _noul(answers: Any, qid: str, missing: float) -> float:
    value = getattr(answers.get(qid), "value", None)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return missing
    return float(value)


def _pick(answers: Any, qid: str, least: float) -> str:
    """The option picked with at least *least*, or ``""``."""
    answer = answers.get(qid)
    value, p = getattr(answer, "value", None), getattr(answer, "p", None)
    if not isinstance(value, str) or isinstance(p, bool) or not isinstance(p, (int, float)):
        return ""
    return value if p >= least else ""


def _target(answers: Any, qid: str) -> str:
    """The control or field picked clearly enough, or ``""``."""
    key = _pick(answers, qid, TARGET_P_MIN)
    if key:
        answer = answers[qid]
        after = 1.0 - answer.p if answer.next_p is None else answer.next_p
        if answer.p < TARGET_LEAD * after:
            return ""
    return key


async def fit(request: str, app: str, *, session_key: str, wait_s: float) -> "Fit | None":
    """Whether *request* is a short task inside *app*, and the text it types."""
    questions: "list[Question]" = [
        Noul(
            "short",
            f"{_REQUEST_IS}. Can it be finished in a few steps inside the app `app` alone, "
            "by opening it, pressing its buttons and typing?",
            true_means="A few presses or one piece of text in that one app finish it.",
            false_means="It needs another app, a search, reading, planning or many steps.",
        ),
        Noul(
            "wants_words",
            f"{_REQUEST_IS}. Does the person want to be told or shown something in words, "
            "such as an answer, a summary, an explanation or advice?",
            true_means="They ask a question or want text written for them to read.",
            false_means="They want something done in the app.",
        ),
        Noul(
            "new_text",
            f"{_REQUEST_IS}. Must somebody write text for it that is not already in "
            "`request`, such as a letter, a translation or a list to think up?",
        ),
        Noul(
            "types",
            f"{_REQUEST_IS}. Does it ask to put particular words, given in `request`, into "
            "a document, a note or a field?",
            true_means="Words of `request` have to be typed as they are.",
            false_means="Only buttons are pressed, or an app is opened.",
        ),
        Choice(
            "language",
            f"{_REQUEST_IS}. In which language is it written, apart from the names of apps and "
            "of controls in it?",
            options=list(LANGUAGES),
            criteria=LANGUAGES,
        ),
    ]
    answers = await _ask(
        {"request": request, "app": app},
        questions,
        kind="fit",
        session_key=session_key,
        wait_s=wait_s,
    )
    if answers is None:
        return None
    types = _noul(answers, "types", 0.5)
    return Fit(
        _noul(answers, "short", 0.0) >= YES
        and _noul(answers, "wants_words", 1.0) < AGENT_FROM
        and _noul(answers, "new_text", 1.0) < AGENT_FROM
        and not NO < types < YES,
        types >= YES,
        _pick(answers, "language", PICK_P_MIN),
    )


async def check_text(request: str, text: str, *, session_key: str, wait_s: float) -> bool:
    """Whether *text* is exactly what *request* asks to type. ``False`` without a clear yes."""
    answers = await _ask(
        {"request": request, "text": text},
        [
            Noul(
                "exact",
                f"{_REQUEST_IS}. Is `text` exactly the words it asks to type, with none "
                "missing and none too many?",
                true_means="`text` is the whole text to type and nothing else.",
                false_means="A word is missing, or a word of the instruction is in it.",
            )
        ],
        kind="text",
        session_key=session_key,
        wait_s=wait_s,
    )
    return answers is not None and _noul(answers, "exact", 0.0) >= YES


def _screen(window: Window, space: moves.Space) -> "dict[str, str]":
    """*window*'s rows as a request carries them, in the window's own order: what stands
    beside a control says what it is for."""
    rows = moves.rows_by_key(window)
    first = [key for key in rows if key in space.press or key in space.fields]
    kept: "set[str]" = set()
    room = SCREEN_CHARS
    for key in [*first, *(key for key in rows if key not in set(first))]:
        room -= len(rows[key])
        if room < 0:
            break
        kept.add(key)
    return {key: words for key, words in rows.items() if key in kept}


def _facts(request: str, window: Window, screen: "dict[str, str]") -> dict[str, Any]:
    return {
        "request": request,
        "app": window.app,
        "window_title": window.title,
        "screen": screen,
    }


async def step(
    request: str,
    window: Window,
    space: moves.Space,
    *,
    done: "list[str]",
    text: str,
    took: bool = False,
    session_key: str,
    wait_s: float,
) -> "Step | None":
    """The next move over *window*. *done*: what the run did so far; *text*: still to type;
    *took*: the window itself shows that the last move did what it should."""
    screen = _screen(window, space)
    state = _facts(request, window, screen)
    state["done_so_far"] = done[-RECENT_MOVES:]
    if text:
        state["text_to_type"] = text
    press = [key for key in space.press if key in screen]
    fields = [key for key in space.fields if key in screen]
    ops = {OP_WAIT: "Do nothing for a moment: the window is still loading or changing."}
    if press:
        ops = {OP_PRESS: "Press one control of the window.", **ops}
    if fields:
        ops = {OP_TYPE: "Type `text_to_type` into one field.", **ops}
    ops[OP_NONE] = "Nothing on offer moves the request forward."
    then = "`done_so_far` lists what was already done, oldest first. "
    made = [line.removeprefix(_PRESSED) for line in done if line.startswith(_PRESSED)]
    state["pressed_so_far"] = made[-RECENT_MOVES:]
    questions: "list[Question]" = [
        Choice(
            "op",
            f"{_REQUEST_IS}. {then}Which operation comes next to finish it?",
            options=list(ops),
            criteria=ops,
        ),
        Noul(
            "done",
            f"{_REQUEST_IS}. {then}Do `done_so_far` and `screen` show that everything it asks "
            "for is done?",
            true_means="Every part of the request is done and the window shows it.",
            false_means="Something the request asks for is still to be done.",
        ),
        Noul(
            "off_path",
            f"{_REQUEST_IS}. Does something in `screen` have to be dealt with first, before the "
            "request can go on: an error message, a sign-in or a permission question?",
            true_means="A message, a sign-in or a question stands in the way.",
            false_means=(
                "The window is ready for the request, whatever text or document it shows."
            ),
        ),
    ]
    if press:
        questions.append(
            Choice(
                "press_target",
                f"{_REQUEST_IS}. Work out every control to press for it, in order, one press "
                f"each. `pressed_so_far` holds the latest of the first {len(made)} of them. "
                "Which entry of `screen` is the next one in that order?",
                options=press,
            )
        )
    if fields:
        questions.append(
            Choice(
                "type_target",
                f"{_REQUEST_IS}. If `text_to_type` is typed next, into which entry of `screen`?",
                options=fields,
            )
        )
    if done:
        questions.append(
            Noul(
                "as_expected",
                "Does `screen` look as it should right after the last entry of `done_so_far`?",
                true_means="The window took that move, or simply shows no sign against it.",
                false_means="The window shows that the move did something else.",
            )
        )
    answers = await _ask(state, questions, kind="step", session_key=session_key, wait_s=wait_s)
    if answers is None:
        return None
    op = _pick(answers, "op", PICK_P_MIN)
    finished = _noul(answers, "done", 0.0)
    as_expected = _noul(answers, "as_expected", 0.0) if done and not took else 1.0
    target = _target(answers, f"{op}_target") if op in (OP_PRESS, OP_TYPE) else ""
    return Step(
        done=finished,
        off_path=_noul(answers, "off_path", 1.0),
        as_expected=as_expected,
        op=op,
        target=target,
    )


@dataclass(frozen=True)
class Judged:
    """What :func:`judge` answered about one move."""

    #: It can simply be taken back. ``False`` without a clear yes.
    undoable: bool
    #: How the switch it presses should be in the end; ``None`` for any other move and when
    #: that is not clear.
    wanted: "bool | None" = None


async def judge(
    request: str,
    window: Window,
    space: moves.Space,
    move: moves.Move,
    *,
    session_key: str,
    wait_s: float,
) -> "Judged | None":
    """Whether *move* on this window can simply be taken back, and what a switch is pressed
    for. ``None`` when no answer came.

    Asked for the one move about to be made, on the window as it is now, each time: the
    same button is another act in another window.
    """
    screen = _screen(window, space)
    state = _facts(request, window, screen)
    # The key as well: two controls can carry the same words.
    state["next_move"] = {"operation": move.kind, "entry": move.key, "words": move.words}
    questions: "list[Question]" = [
        Noul(
            "hard_to_undo",
            "`next_move` is about to be done to its `entry` of `screen`: a press, or typing "
            "into it. Would exactly that be hard to undo, such as paying, deleting, sending "
            "or publishing?",
            true_means="It commits something that cannot simply be taken back.",
            false_means=("It only opens, selects, adds or fills in, and can be undone or redone."),
        )
    ]
    if move.on is not None:
        now = moves.ON[move.on]
        questions.append(
            Choice(
                "wanted",
                f"{_REQUEST_IS}. `next_move` presses a switch that is {now} now. How should that "
                "switch be when the request is done?",
                options=[*_WANTED],
                criteria=_WANTED,
            )
        )
    answers = await _ask(state, questions, kind="risk", session_key=session_key, wait_s=wait_s)
    if answers is None:
        return None
    wanted = {"on": True, "off": False, "other": not move.on}.get(
        _pick(answers, "wanted", PICK_P_MIN)
    )
    return Judged(_noul(answers, "hard_to_undo", 1.0) <= RISK_MAX, wanted)


async def shown_result(
    request: str, rows: "list[Row]", *, session_key: str, wait_s: float
) -> "Row | None":
    """The one of *rows*, lines new in the window, that answers *request*, or ``None``."""
    offered = {f"e{row.index}": row for row in rows[: moves.MAX_OPTIONS - 1]}
    if not offered:
        return None
    lines = {key: row.words for key, row in offered.items()}
    answers = await _ask(
        {"request": request, "new_lines": lines},
        [
            Choice(
                "result",
                f"{_REQUEST_IS}, and it is done. Which entry of `new_lines` is the result the "
                f"person wants to know? Answer {OP_NONE} if there is no result to tell.",
                options=[*offered, OP_NONE],
            )
        ],
        kind="result",
        session_key=session_key,
        wait_s=wait_s,
    )
    if answers is None:
        return None
    return offered.get(_pick(answers, "result", PICK_P_MIN))


async def find_control(
    request: str,
    words: str,
    where: "tuple[str, str]",
    entries: "Mapping[str, str]",
    *,
    session_key: str,
    wait_s: float,
    still: "Callable[[], bool] | None" = None,
) -> str:
    """The key of the one of *entries* that *words* name, or ``""`` when that is not clear.
    *where*: the app and its window's title. *still*: nothing is sent once it says no. More entries than one question may offer are asked
    in parts at the same time, and then the picks of the parts once more."""

    async def ask(part: "list[str]") -> "tuple[str, float, float]":
        answers = await _ask(
            {
                "request": request,
                "control": words,
                "app": where[0],
                "window_title": where[1],
                "screen": {key: entries[key] for key in part},
            },
            [
                Choice(
                    "target",
                    f"{_REQUEST_IS}. `control` says in words which control of the window is to be used "
                    "next. Which entry of `screen` is that control?",
                    options=part,
                ),
                Noul("there", f"{_REQUEST_IS}. Is the control that `control` names in `screen`?"),
            ],
            kind="find",
            session_key=session_key,
            wait_s=wait_s,
            still=still,
        )
        if answers is None:
            return "", 0.0, 0.0
        key = _pick(answers, "target", 0.0)
        return key, answers["target"].p if key else 0.0, _noul(answers, "there", 0.0)

    keys = [*entries]
    parts = [keys[at : at + moves.MAX_OPTIONS] for at in range(0, len(keys), moves.MAX_OPTIONS)]
    if len(parts) > 1 and len(parts[-1]) == 1:  # a question needs two entries at least
        parts[-1].insert(0, parts[-2].pop())
    found = [one for one in await asyncio.gather(*map(ask, parts)) if one[0]]
    if len(found) > 1:
        found = [await ask([key for key, _p, _there in found])]
    if not found:
        return ""
    [(key, p, there)] = found
    return key if p >= FOUND_P_MIN and there >= THERE_MIN else ""


def said(move: moves.Move) -> str:
    """*move* in words, for a request and for the summary the next turn reads."""
    return (
        f"{_PRESSED}{move.words}"
        if move.kind == moves.PRESS
        else f"Typed the text into {move.words}"
    )


__all__ = [
    "Fit",
    "Judged",
    "LANGUAGES",
    "OP_NONE",
    "OP_PRESS",
    "OP_TYPE",
    "OP_WAIT",
    "POINT",
    "Step",
    "check_text",
    "find_control",
    "fit",
    "judge",
    "said",
    "shown_result",
    "step",
]
