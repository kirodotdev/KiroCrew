"""Each core text check answers as it did on ``main`` wherever ``main`` knew the marks.

Two properties, each over the case tables in ``test_sentence_marks_cases.py`` and a
seeded random corpus, with no difference allowed:

1. On text whose sentence marks are all ones the check already knew on ``main``, the
   check answers byte for byte as ``main`` did. ``main``'s regexes and the STT
   filter's functions are copied below as they were.
2. A danda, double danda or Urdu full stop answers as ``main`` answered for a ``.``
   in the same place, and the Arabic question mark as ``main`` answered for a ``?``,
   quotes, brackets and spacing included.
"""

from __future__ import annotations

import random
import re
import unicodedata
from collections.abc import Callable

import pytest
from test_sentence_marks_cases import SHAPES

from kiro_crew import lesson_validation, memory_graph_names, memory_recall_tools, memory_v2
from kiro_crew.dashboard import chat_utils_turn_text as turn_text
from kiro_crew.model_registry import MODEL_ID_LITERAL_PATTERN
from kiro_crew.sentence_marks import SPACED_SENTENCE_ENDS, SPACELESS_SENTENCE_ENDS
from kiro_crew.stt import hallucinations

# ---- main's checks, as they were ------------------------------------------------------

_MAIN_STT_SPLIT = re.compile(r"(?<=[.!?])\s+")


def _main_collapse(text: str) -> str:
    sentences = _MAIN_STT_SPLIT.split(text)
    if len(sentences) <= 1:
        return text
    output: list[str] = []
    i = 0
    while i < len(sentences):
        current_norm = sentences[i].strip().lower()
        j = i + 1
        while j < len(sentences) and sentences[j].strip().lower() == current_norm:
            j += 1
        if j - i >= hallucinations._REPEAT_THRESHOLD:
            output.append(sentences[i])
        else:
            output.extend(sentences[i:j])
        i = j
    return " ".join(output)


def _main_is_boilerplate(line: str) -> bool:
    stripped = line.strip().rstrip(".!?,;:").strip().lower()
    return bool(stripped) and stripped in hallucinations._WHISPER_BOILERPLATE


def _main_filter(text: str) -> str:
    if not text:
        return text
    text = _main_collapse(text)
    kept = [s for s in _MAIN_STT_SPLIT.split(text) if not _main_is_boilerplate(s)]
    return " ".join(kept).strip()


_MAIN_PROMISE_NOW_RE = re.compile(
    r"\b(?:i(?:'|’)?ll|i\s+will|let\s+me|i(?:'|’)?m\s+going\s+to)\b"
    r"[^.!?\n]*?"
    r"\b(?:now|right\s+away|right\s+now|immediately)\b"
    r"[^.!?\n]*[.!?]?\s*$",
    re.IGNORECASE,
)
_MAIN_NEGATED_PROMISE_RE = re.compile(
    r"\b(?:not\s+going\s+to|never\s+going\s+to|won(?:'|’)?t|will\s+not"
    r"|i(?:'|’)?ll\s+not|can(?:'|’)?t|cannot|not\s+able\s+to|unable\s+to"
    r"|do(?:es)?n(?:'|’)?t|do(?:es)?\s+not|no\s+longer)\b"
    r"[^.!?\n]*?"
    r"\b(?:now|right\s+away|right\s+now|immediately)\b",
    re.IGNORECASE,
)
_MAIN_SENTENCE_BOUNDARY_RE = re.compile(r"[.!?\n]+")
_MAIN_UNFINISHED_PROGRESS_RE = re.compile(
    r"(?:^|[.!?\n]\s*)(?P<claim>(?:next[,:]?\s+)?"
    r"(?:"
    r"(?:i(?:'|’)?m|i\s+am)\s+(?:still\s+)?"
    r"(?:continuing\s+(?:with|to)|proceeding\s+(?:with|to)|working\s+(?:on|through)"
    r"|running\b(?!\s+(?:on|as|under|inside|within)\b)|checking\b|validating\b|testing\b"
    r"|building\b|reviewing\b"
    r"|preparing\b|investigating\b)"
    r"|i(?:'|’)?ll\s+(?:keep|continue)\s+"
    r"(?:working|running|checking|validating|testing|building|reviewing|preparing|investigating)\b"
    r"))",
    re.IGNORECASE,
)
_MAIN_TITLE_CLAUSE = re.compile(r"(?<=[.;:!?])\s+|\s[\u2014\u2013-]\s|,\s")
_MAIN_RECALL_END = re.compile(r"[.!?](?:\s|$)|[。！？]|\n")
_MAIN_SUPERSESSION_CLAUSE_END = re.compile(r"[!?;\n。！？；]|\.\s+")


_MAIN_MODEL_ID_RE = rf"{MODEL_ID_LITERAL_PATTERN}" r"(?:\w|[.-](?=\w))*" r"(?!\w|[.-](?=\w))"
_MAIN_MODEL_CLAUSE_END_RE = (
    r"(?=$|\n|[.,;:!?)\]]|\s+(?:"
    r"for|when|whenever|if|unless|in|on|at|to|over|instead|rather|and|or|but|as|"
    r"with|without|because|since|by|until|while|so|only|from|during|before|after|"
    r"except|via|per|not"
    r")\b)"
)
_MAIN_RUNNING_AS_MODEL_IDENTITY_RE = (
    r"(?:(?:the\s+)?(?:current|active|selected)\s+model\b"
    r"|(?:the\s+)?(?:current|active|selected)\s+backend\s+model\b"
    rf"|(?:the\s+)?(?:current|active|selected)\s+backend\b{_MAIN_MODEL_CLAUSE_END_RE}"
    r"|(?:the\s+)?(?:model\s+backend|backend\s+model)\b"
    r"|(?:the\s+)?model\b"
    rf"|(?:(?:the\s+)?(?:model|backend)\s+)?{_MAIN_MODEL_ID_RE})"
)
_MAIN_VOLATILE_MODEL_FACT_RE = re.compile(
    r"\b(?:current|active)\s+model(?:\s+identity)?\s*"
    r"(?:is\b|was\b|changes?\b|shown\b|[:=])"
    rf"|\b(?:selected|session)\s+model(?:\s+identity)?\s*"
    rf"(?:is\b|was\b|[:=])\s*{MODEL_ID_LITERAL_PATTERN}"
    r"|\b(?:selected|session)\s+model\s+identity\s*(?:changes?\b|shown\b)"
    rf"|\brunning\s+as\s+{_MAIN_RUNNING_AS_MODEL_IDENTITY_RE}",
    re.IGNORECASE,
)
_MAIN_MODEL_SELECTION_VERB_RE = (
    r"(?:(?:use|choose|select|prefer)\b(?!\s+of\b)" r"|switch\s+to\b|stick\s+with\b)"
)
_MAIN_MODEL_OBJECT_RE = (
    r"(?:(?:the|a|an|this|that|our|your)\s+)?"
    r"(?:(?:default|primary|fallback|cheaper|newer|latest|same)\s+)?"
    r"(?:(?:model|backend|provider)\s+)?"
    rf"{_MAIN_MODEL_ID_RE}"
    r"(?:\s+(?:model|backend|provider)\b)?"
    rf"{_MAIN_MODEL_CLAUSE_END_RE}"
)
_MAIN_BEHAVIORAL_MODEL_PIN_RE = re.compile(
    rf"(?:\b(?:always|never|should|must)\s+{_MAIN_MODEL_SELECTION_VERB_RE}"
    rf"|(?:^|[.!?]\s+|\n\s*)"
    rf"\s*(?:(?:for|when)\b[^,\n]{{0,120}},\s*)?"
    rf"(?:(?:please|kindly)\s+)?(?:do\s+)?"
    rf"{_MAIN_MODEL_SELECTION_VERB_RE})"
    rf"\s+{_MAIN_MODEL_OBJECT_RE}",
    re.IGNORECASE,
)


def _main_lesson_check(text: str) -> bool:
    return bool(
        _MAIN_VOLATILE_MODEL_FACT_RE.search(text) or _MAIN_BEHAVIORAL_MODEL_PIN_RE.search(text)
    )


# ---- what each check answers ----------------------------------------------------------


def _spans(pattern: re.Pattern[str], text: str) -> list[tuple[int, int]]:
    return [m.span() for m in pattern.finditer(text)]


def _search(pattern: re.Pattern[str], text: str) -> tuple[int, int] | None:
    found = pattern.search(text)
    return found.span() if found else None


def _supersession_clause_ends(pattern: re.Pattern[str], text: str) -> list[tuple[int, int]]:
    return _spans(pattern, unicodedata.normalize("NFKC", text).casefold())


#: Each check: the marks it knew on main, its answer here, and its answer on main.
CHECKS: dict[str, tuple[str, Callable[[str], object], Callable[[str], object]]] = {
    "stt loop collapse": (".!?", hallucinations._collapse_repeated_phrases, _main_collapse),
    "stt filter": (".!?", hallucinations.filter_hallucinations, _main_filter),
    "promise gate": (
        ".!?",
        lambda t: _search(turn_text._PROMISE_NOW_RE, t),
        lambda t: _search(_MAIN_PROMISE_NOW_RE, t),
    ),
    "negated promise": (
        ".!?",
        lambda t: _search(turn_text._NEGATED_PROMISE_RE, t),
        lambda t: _search(_MAIN_NEGATED_PROMISE_RE, t),
    ),
    "turn sentence boundary": (
        ".!?",
        lambda t: _spans(turn_text._SENTENCE_BOUNDARY_RE, t),
        lambda t: _spans(_MAIN_SENTENCE_BOUNDARY_RE, t),
    ),
    "progress claim": (
        ".!?",
        lambda t: _search(turn_text._UNFINISHED_PROGRESS_RE, t),
        lambda t: _search(_MAIN_UNFINISHED_PROGRESS_RE, t),
    ),
    "memory title clause": (
        ".!?",
        lambda t: _spans(memory_graph_names._CLAUSE, t),
        lambda t: _spans(_MAIN_TITLE_CLAUSE, t),
    ),
    "recall row cut": (
        ".!?。！？",
        lambda t: _spans(memory_recall_tools._SENTENCE_END_RE, t),
        lambda t: _spans(_MAIN_RECALL_END, t),
    ),
    "supersession clause": (
        ".!?。！？",
        lambda t: _supersession_clause_ends(memory_v2._CLAUSE_END, t),
        lambda t: _supersession_clause_ends(_MAIN_SUPERSESSION_CLAUSE_END, t),
    ),
    "lesson model pin": (
        ".!?",
        lesson_validation.contains_volatile_lesson_fact,
        _main_lesson_check,
    ),
}

# ---- the corpus -----------------------------------------------------------------------

_WORDS = (
    "done I'll i will let me I'm still checking running on the tests now right away "
    "immediately won't not next keep working Use use prefer switch to gpt-5.6-sol "
    "claude-opus-4.5 for reviews when pref.color red blue is = : ; , - — 3.5 v2.0 e.g. "
    "U.S. Deploy Rollback owner Priya Thank you watching Subtitles by Amara.org 完了 "
    "しました 谢谢 काम हुआ کام گیا هل انتهى"
).split()
#: Whole phrases each check looks for, so the corpus reaches what each one matches.
_PHRASES = [
    "I'll run the tests now",
    "let me push it right away",
    "I won't merge it now",
    "I'm still checking the logs",
    "next, I'll keep working",
    "Use gpt-5.6-sol for reviews",
    "always use claude-opus-4.5",
    "for reviews, use gpt-5.6-sol",
    "pref.color: red",
    "pref.color is red",
    "Subtitles by Amara.org",
    "Thank you for watching",
    "Rollback owner is Priya",
]
_QUOTES = ['"', "'", "“", "”", "‘", "’", "「", "」", "(", ")", "[", "]"]
_GAPS = [" ", " ", " ", "", "  ", "\n", " \n "]
MARK = "\x00"


def _random_text(rng: random.Random, marks: str, placeholder: bool, banned: str = "") -> str:
    """Random text from words, phrases, runs of *marks*, quotes and gaps.

    *placeholder* puts :data:`MARK` in place of a mark more often than not; no word or
    phrase holding a *banned* character is used.
    """
    words = [word for word in _WORDS if not banned or banned not in word]
    phrases = [phrase for phrase in _PHRASES if not banned or banned not in phrase]
    pieces: list[str] = []
    for _ in range(rng.randint(1, 24)):
        roll = rng.random()
        if roll < 0.35:
            pieces.append(rng.choice(words))
        elif roll < 0.55:
            pieces.append(rng.choice(phrases))
        elif roll < 0.8:
            pieces.append(
                "".join(
                    MARK if placeholder and rng.random() < 0.6 else rng.choice(marks)
                    for _ in range(rng.choice([1, 1, 1, 2, 3]))
                )
            )
        else:
            pieces.append(rng.choice(_QUOTES))
        pieces.append(rng.choice(_GAPS))
    if rng.random() < 0.3:
        loop = rng.choice(words) + (MARK if placeholder else rng.choice(marks))
        pieces.append(" ".join([loop] * rng.randint(6, 9)))
    return "".join(pieces)


def _case_table_texts() -> list[str]:
    texts = []
    for sentence, end, gap in SHAPES.values():
        between = gap or " "
        texts += [
            f"Start. {sentence}{between}Ship.",
            f"{sentence}{between}Use gpt-5.6-sol for reviews",
            f"I'll run the tests now{end}{gap}What next?",
            f"{sentence}{between}I'm still checking the logs",
            f"Deploy {sentence}{gap}Rollback owner is Priya",
            f"{sentence}{between}pref.color: red",
            gap.join([sentence] * 8),
        ]
    return texts


#: Checks that end a sentence at a line break with no mark before it, where ``main``
#: did not; ``test_sentence_marks_cases.py`` pins that, so here their corpus holds a
#: space in place of each line break and the comparison stays about the marks.
_LINE_BREAK_ENDS_A_SENTENCE = frozenset({"stt loop collapse", "stt filter", "memory title clause"})


def _main_known_only(text: str, known: str) -> str:
    """*text* with every mark the check did not know on main put back as ``.``."""
    new = set(SPACED_SENTENCE_ENDS + SPACELESS_SENTENCE_ENDS) - set(known)
    return "".join("." if char in new else char for char in text)


def _without_line_breaks(check: str, texts: list[str]) -> list[str]:
    if check not in _LINE_BREAK_ENDS_A_SENTENCE:
        return texts
    return [text.replace("\n", " ") for text in texts]


@pytest.mark.parametrize("check", CHECKS)
def test_the_marks_main_knew_answer_as_on_main(check: str) -> None:
    known, here, on_main = CHECKS[check]
    rng = random.Random(f"main-knew:{check}")
    texts = [_main_known_only(text, known) for text in _case_table_texts()]
    texts += [_random_text(rng, known, placeholder=False) for _ in range(3000)]
    texts = _without_line_breaks(check, texts)
    differences = [text for text in texts if here(text) != on_main(text)]
    assert differences == []


@pytest.mark.parametrize(("mark", "latin"), [("।", "."), ("॥", "."), ("۔", "."), ("؟", "?")])
@pytest.mark.parametrize("check", CHECKS)
def test_a_spaced_mark_answers_as_main_did_for_its_latin_counterpart(
    check: str, mark: str, latin: str
) -> None:
    # The corpus holds *latin* only where a placeholder sits, so main's answer for
    # the text with *latin* there turns into the expected answer for *mark* by
    # swapping the one character back. Every answer but the STT filter's text is a
    # span or a yes or no, which a one-character swap leaves as it is.
    known, here, on_main = CHECKS[check]
    rng = random.Random(f"counterpart:{check}:{mark}")
    marks = known.replace(latin, "")
    corpus = [_random_text(rng, marks, placeholder=True, banned=latin) for _ in range(1500)]
    corpus += [_main_known_only(text, known).replace(latin, MARK) for text in _case_table_texts()]
    corpus = _without_line_breaks(check, corpus)
    differences = []
    for text in corpus:
        expected = on_main(text.replace(MARK, latin))
        if isinstance(expected, str):
            expected = expected.replace(latin, mark)
        if here(text.replace(MARK, mark)) != expected:
            differences.append(text)
    assert differences == []


def test_a_cjk_full_stop_before_a_closer_is_a_head_only_answer() -> None:
    # Pinned on purpose: the CJK full stop ends a sentence whatever follows it, so
    # the STT filter splits between "。" and "」" and collapses the run to two
    # copies. ``main`` knew no "。" here; with "." in the same place both ``main``
    # and this head split nothing and keep all eight.
    cjk = "「完了しました。」" * 8
    latin = "「完了しました.」" * 8
    assert hallucinations.filter_hallucinations(cjk) == "「完了しました。」" * 2
    assert hallucinations.filter_hallucinations(latin) == _main_filter(latin) == latin
