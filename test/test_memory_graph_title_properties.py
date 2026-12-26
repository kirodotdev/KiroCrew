"""Properties of a memory's graph title (memory_graph_names.memory_title) over
generated text: letters of several scripts, combining marks, variation
selectors, ZWJ sequences and keycaps, glued or spaced.

1. A sentence holding a word of a non-Latin script gets a title.
2. A title holds only characters of its text (and the spaces between words),
   and each of its words opens with a letter.
3. On ASCII text with no line break the title is the one ``main`` gave before
   titles read other scripts; that title picker is copied below as it was. A line
   break ends the first clause (``test_sentence_marks_cases.py``).
"""

from __future__ import annotations

import re
import unicodedata
from typing import AbstractSet

from hypothesis import given, settings
from hypothesis import strategies as st

from kiro_crew import memory_graph_names as names

# ---- main's title picker, as it was ----------------------------------------------------

_MAIN_CLAUSE = re.compile(
    r"(?<=[.;:!?\u0964\u0965\u06d4\u061f])\s+|(?<=[\u3002\uff01\uff1f\uff61])\s*(?=\S)"
    r"|\s[\u2014\u2013-]\s|,\s"
)


def _main_title(text: str, known: AbstractSet[str] = frozenset()) -> str:
    flat = re.sub(r"\s+", " ", text or "").strip()
    body = names._LEADING_STAMP.sub("", flat) or flat
    clause = next(
        (p.strip() for p in _MAIN_CLAUSE.split(body) if len(re.findall(r"[A-Za-z]", p)) >= 3),
        body,
    )
    words = [
        w
        for w in re.findall(r"[A-Za-z]+", clause)
        if w.lower() not in names.STOPWORDS
        and w.lower() not in names.DANGLING
        and len(w) >= 3
        and not names.looks_like_handle(w, known)
    ]
    title = names.clean_term(" ".join(words[: names.TITLE_WORDS])) or ""
    return "" if " " not in title and title.lower().endswith("ed") else title


# ---- the generated text ----------------------------------------------------------------

#: Words of scripts other than Latin: Cyrillic, Greek, Arabic, Devanagari, Hangul,
#: Han (one outside the Basic Multilingual Plane), kana and Thai.
_OTHER_SCRIPT_WORDS = [
    "Откат",
    "Ανάπτυξη",
    "التراجع",
    "पूरा",
    "롤백",
    "回滚",
    "\U00020b9f",
    "ロールバック",
    "เสร็จ",
]
#: ASCII words, none ending in "ed" (a lone past-tense verb is no title by design).
_ASCII_WORDS = ["Deploy", "rollback", "the", "OK", "Ray", "cr3119", "SDO", "owner", "is"]
_LATIN_WORDS = ["Réunion", "café", "naïve"]
#: Characters that are no letter: combining marks, variation selectors, ZWJ
#: sequences, keycaps, emoji, digits and in-sentence punctuation.
_NON_LETTERS = [
    "\u0301",
    "\u093f",
    "\ufe0f",
    "\U000e0100",
    "\u200d",
    "👩\u200d💻",
    "1\ufe0f\u20e3",
    "#\u20e3",
    "*\ufe0f\u20e3",
    "🎉",
    "42",
    "(",
    "'",
]
_GAPS = ["", " "]

_one_sentence = st.lists(
    st.tuples(
        st.sampled_from(_OTHER_SCRIPT_WORDS + _ASCII_WORDS + _LATIN_WORDS + _NON_LETTERS),
        st.sampled_from(_GAPS),
    ),
    max_size=10,
).map(lambda parts: "".join(atom + gap for atom, gap in parts))

_ascii_text = st.lists(
    st.tuples(
        st.sampled_from(_ASCII_WORDS + ["finished", "Opened", "merged", "42", "2026-08-13"]),
        st.sampled_from(["", " ", ". ", "! ", ": ", "; ", ", ", " - ", "'", "\t"]),
    ),
    max_size=12,
).map(lambda parts: "".join(atom + gap for atom, gap in parts))


@settings(max_examples=500, deadline=None)
@given(_one_sentence)
def test_a_sentence_with_a_word_of_another_script_gets_a_title_from_its_own_text(
    text: str,
) -> None:
    title = names.memory_title(text)
    if any(word in text for word in _OTHER_SCRIPT_WORDS):
        assert title, text
    assert set(title) <= set(text) | {" "}, (text, title)
    # A mark with no letter under it (a keycap's) never opens a word.
    assert all(unicodedata.category(word[0]).startswith("L") for word in title.split()), title


@settings(max_examples=500, deadline=None)
@given(_ascii_text, st.sampled_from([frozenset(), frozenset({"ray"})]))
def test_an_ascii_title_is_the_one_main_gave(text: str, known: AbstractSet[str]) -> None:
    assert names.memory_title(text, known) == _main_title(text, known), text
