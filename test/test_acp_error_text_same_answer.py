"""Two readers of an agent's error text give the answer their one-pattern spellings give.

``_provider_detail`` drops a trailing ``(request_id: ...)`` and
``_is_model_substitution_advisory`` tells a model-substitution advisory from a real
``-32603``. Both run on the event loop over text an agent sends. Spelled the short way,
each costs the square of that text: a request-id pattern that starts with ``\\s*`` starts
again at every character of a whitespace run, and an advisory pattern with a gap between
its two phrases rescans the rest of the text after every ``is restricted``.

The shipped readers avoid both. These tests hold them to the short spellings' answers
on every generated text, so the cheaper scan is never a different answer. The short
spellings are quadratic and only ever see the short texts built here.
"""

from __future__ import annotations

import itertools
import random
import re
from typing import Any

import pytest

from kiro_crew.acp.runtime_models import (
    _MODEL_SUBSTITUTION_ADVISORY_RE,
    _is_model_substitution_advisory,
    _substitute_model_from_advisory,
)
from kiro_crew.acp.transport_errors import _RE_TRAILING_REQ_ID, _provider_detail

_SEED = 20261225

_STREAM_ENVELOPE = re.compile(r"^\s*Encountered an error in the response stream:\s*", re.IGNORECASE)
#: The request-id suffix with its own leading whitespace run.
_REQ_ID_WITH_LEADING_RUN = re.compile(
    r"\s*\(request(?:_|\s+)id\s*[:=]\s*[0-9a-fA-F-]+\)\s*$", re.IGNORECASE
)
#: The advisory as one pattern: both phrases and the gap between them.
_ADVISORY_WITH_GAP = re.compile(
    r"is\s+restricted\b.+\bUsing\s+\S+\s+instead", re.IGNORECASE | re.DOTALL
)

#: Every character ``str.isspace`` accepts, which is also every character ``\s`` takes.
_WHITESPACE = tuple(
    "\t\n\x0b\x0c\r\x1c\x1d\x1e\x1f \x85\xa0\u1680"
    "\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a"
    "\u2028\u2029\u202f\u205f\u3000"
)
#: Look like whitespace and are not: neither ``\s`` nor ``strip`` takes them.
_NOT_WHITESPACE = ("\u200b", "\ufeff", "\x00")

_REQ_ID_UNITS = (
    " ",
    "\n",
    "\t\u00a0",
    "\u200b",
    "x",
    "Something broke",
    "Encountered an error in the response stream: ",
    "(request_id: ab-12)",
    "(Request ID: 0F)",
    "(request \n id = 9)",
    "(REQUEST_ID:c)",
    # U+017F and U+0131 fold to "s" and "i" when case is ignored.
    "(reque\u017ft_\u0131d: e)",
    "(request_id: zz)",
    "(request_id: ab",
    "(request-id: ab)",
    "(",
    ")",
)

_ADVISORY_UNITS = (
    " ",
    "\n",
    ".",
    "x",
    "_",
    "\u00e9",
    "is restricted",
    "IS \t Restricted",
    "is\nrestricted",
    "isrestricted",
    "is restrictedly",
    # U+017F folds to "s" when case is ignored.
    "i\u017f re\u017ftricted",
    "Using X instead",
    "using\u3000y\nINSTEAD",
    "Using instead",
    "Using X insteadof",
    "Using",
    "instead",
)


def _provider_detail_with_leading_run(data: object) -> str:
    detail = _STREAM_ENVELOPE.sub("", str(data or "")).strip()
    return _REQ_ID_WITH_LEADING_RUN.sub("", detail).strip()


def _is_advisory_by_one_pattern(detail: str) -> bool:
    return bool(_ADVISORY_WITH_GAP.search(detail))


def _joined(units: tuple[str, ...], longest: int, seeded: int) -> list[str]:
    """Every text of up to ``longest`` units, then ``seeded`` longer seeded ones."""
    texts = ["".join(t) for n in range(longest + 1) for t in itertools.product(units, repeat=n)]
    rng = random.Random(_SEED)
    for _ in range(seeded):
        texts.append("".join(rng.choices(units, k=rng.randint(longest + 1, 24))))
    return texts


def _request_id_texts() -> list[str]:
    texts = _joined(_REQ_ID_UNITS, 3, 4_000)
    suffix = "(request_id: ab-12)"
    # A run of each kind of whitespace, and of each look-alike, on either side of
    # one suffix, of two, and of none.
    for char in _WHITESPACE + _NOT_WHITESPACE:
        for before, after in itertools.product(range(4), repeat=2):
            gap, tail = char * before, char * after
            texts.append(f"Something broke{gap}{suffix}{tail}")
            texts.append(f"{gap}{suffix}{tail}")
            texts.append(f"a{gap}{suffix}{gap}{suffix}{tail}")
            texts.append(f"a{gap}b{tail}")
    # Runs that mix the kinds.
    rng = random.Random(_SEED)
    for _ in range(2_000):
        gap = "".join(rng.choices(_WHITESPACE + _NOT_WHITESPACE, k=rng.randint(0, 12)))
        tail = "".join(rng.choices(_WHITESPACE, k=rng.randint(0, 3)))
        texts.append(f"a{gap}{suffix}{tail}")
    return texts


def _advisory_texts() -> list[str]:
    texts = _joined(_ADVISORY_UNITS, 3, 6_000)
    # One character between the phrases, each kind: the second search starts on the
    # character after it, and ``\b`` there reads this one.
    between = [chr(code) for code in range(128)]
    between += ["\u00e9", "\u0663", "\u00a0", "\u200b", "\u2028", "\u3000", "\U0001f600"]
    for char in between:
        texts.append(f"is restricted{char}Using X instead")
        texts.append(f"is restricted{char}{char}Using X instead")
        texts.append(f"is restricted {char}Using X instead")
        texts.append(f"is restricted{char}using\nX{char}instead{char}")
    # Many "is restricted", and "Using X instead" before, between, after or nowhere.
    using = "Using X instead"
    for count, at in itertools.product(range(5), range(-1, 6)):
        parts = ["is restricted"] * count
        if 0 <= at <= count:
            parts.insert(at, using)
        for joiner in (" ", "\n", ". ", ""):
            texts.append(joiner.join(parts))
    # Far after, across lines.
    texts.append("Model x is restricted by policy." + "\nline" * 40 + "\nUsing y instead.")
    texts.append("Using y instead." + "\nline" * 40 + "\nModel x is restricted by policy.")
    return texts


def test_provider_detail_gives_the_answer_of_the_leading_run_pattern() -> None:
    texts = _request_id_texts()
    differing = [
        (text, _provider_detail_with_leading_run(text), _provider_detail(text))
        for text in texts
        if _provider_detail(text) != _provider_detail_with_leading_run(text)
    ]
    assert not differing, f"{len(differing)} of {len(texts)} texts differ, first: {differing[:3]}"


@pytest.mark.parametrize("data", [None, "", 0, 7, b"(request_id: ab)", ["x"], {"a": 1}])
def test_provider_detail_reads_a_value_that_is_not_text_as_before(data: Any) -> None:
    assert _provider_detail(data) == _provider_detail_with_leading_run(data)


@pytest.mark.parametrize("space", _WHITESPACE)
def test_the_request_id_pattern_starts_at_the_bracket(space: str) -> None:
    """No whitespace character starts a match, so a run of them offers no place to
    start again; the run in front of the suffix is the caller's ``strip`` to remove."""
    text = f"Something broke{space * 3}(request_id: ab-12)"
    found = _RE_TRAILING_REQ_ID.search(text)
    assert found is not None
    assert found.start() == text.index("(")
    assert _provider_detail(text) == "Something broke"


def test_the_restricted_pattern_ends_at_its_own_phrase() -> None:
    """The pattern holds no gap, so a match never scans on for the second phrase; the
    check searches for that one itself, once, after the first match."""
    text = "Model x is  restricted by policy.\nUsing y instead."
    found = _MODEL_SUBSTITUTION_ADVISORY_RE.search(text)
    assert found is not None
    assert found.group() == "is  restricted"
    assert _is_model_substitution_advisory({"code": -32603, "data": text}) is True


def test_the_advisory_check_gives_the_answer_of_the_one_pattern_spelling() -> None:
    texts = _advisory_texts()
    differing = []
    for text in texts:
        was = _is_advisory_by_one_pattern(text)
        for data in (text, {"details": text}):
            now = _is_model_substitution_advisory({"code": -32603, "data": data})
            if now is not was:
                differing.append((data, was, now))
    assert not differing, f"{len(differing)} of {len(texts)} texts differ, first: {differing[:3]}"
    # The generated texts hold both answers, so agreement is not agreement on "no".
    answers = {_is_advisory_by_one_pattern(text) for text in texts}
    assert answers == {True, False}


@pytest.mark.parametrize(
    ("detail", "advisory", "substitute"),
    [
        # One character between the phrases is the least the gap takes.
        ("is restricted Using y instead", True, "y"),
        ("is restricted.Using y instead", True, "y"),
        ("is restricted\nUsing y instead", True, "y"),
        # None at all: "restricted" does not end at a word boundary.
        ("is restrictedUsing y instead", False, None),
        # The character in front of "Using" is a word character.
        ("is restricted xUsing y instead", False, None),
        ("is restricted _Using y instead", False, None),
        # "Using y instead" only in front of the first "is restricted".
        ("Using y instead. Model x is restricted.", False, None),
        # After a later "is restricted" is after the first one too.
        ("x is restricted. z is restricted. Using y instead.", True, "y"),
        ("x IS\tRESTRICTED\n\nusing Y\ninstead", True, "Y"),
    ],
)
def test_the_advisory_check_on_named_texts(
    detail: str, advisory: bool, substitute: str | None
) -> None:
    error = {"code": -32603, "data": detail}
    assert _is_advisory_by_one_pattern(detail) is advisory
    assert _is_model_substitution_advisory(error) is advisory
    assert _substitute_model_from_advisory(error) == substitute
