"""The question a guard asks the tree: which files hold certain words.

A guard over a whole tree names the words without which a file cannot interest it, and
`test/source_corpus.py` (`texts_with`) shows it the files that hold them. The guard never
sees the others, so nothing it finds depends on them. `ci_test_deps_trace.py` therefore
notes the question in place of the files looked through, and `ci_test_deps_select.py`
selects the guard when a changed file holds the words, before the change or after it.
Both judge a text with `Question.holds`, so they cannot disagree.

Standard library only: CI reads the record with the system interpreter.
"""

from __future__ import annotations

import functools
import json
import re
import unicodedata
from collections.abc import Callable, Iterable
from typing import NamedTuple, Union

Word = Union[str, "re.Pattern[str]"]

#: How far a pattern is followed up and down from a name whose letters `nfkc` changes.
NEAR = 5
#: What `changed_by_nfkc` answered, by the text's hash: never the text itself, which would
#: keep the whole tree in memory.
_changed_lines: dict[int, str] = {}


def nfkc(text: str) -> str:
    """*text* the way CPython reads its identifiers.

    A call written with a compatibility homoglyph of a name (``delete_items_b\uff41tch``) is
    that name to the parser but not in the text, and a guard that looks at the text alone
    would pass it. So words are looked for in this form too.
    """
    return unicodedata.normalize("NFKC", text)


def changed_by_nfkc(text: str) -> str:
    """The lines of *text* that `nfkc` writes differently, as it writes them.

    Empty for most files. A word without a line break is in the normalised text only if it is
    in the text itself or in one of these lines, so the two are searched instead of a
    normalised copy of each file, which took three times as long as reading it. A pattern can
    go on over line breaks from a name, so a line with a letter that changes brings `NEAR`
    lines on each side. Kept for the later passes of the process: most lines that change have
    no such letter (an ``…`` becomes ``...``).
    """
    if text.isascii():
        return ""
    key = hash(text)
    if key not in _changed_lines:
        lines = [] if unicodedata.is_normalized("NFKC", text) else text.split("\n")
        kept: set[int] = set()
        for at, line in enumerate(lines):
            if not unicodedata.is_normalized("NFKC", line):
                around = NEAR if any(map(_changes_a_name, set(line))) else 0
                kept.update(range(max(0, at - around), min(len(lines), at + around + 1)))
        _changed_lines[key] = "\n".join(nfkc(lines[at]) for at in sorted(kept))
    return _changed_lines[key]


def _changes_a_name(character: str) -> bool:
    """Whether Python reads another name when it meets this character in one."""
    return nfkc(character) != character and f"a{character}".isidentifier()


@functools.lru_cache(maxsize=None)
def _inside(places: tuple[str, ...]) -> Callable[[str], re.Match[str] | None]:
    """The match of a path that is one of *places* or below one."""
    patterns = []
    for place in places:
        anywhere, name = place.startswith("**/"), place.removeprefix("**/")
        patterns.append(
            ("(?:.*/)?" if anywhere else "") + ("" if name == "." else re.escape(name) + "(?:/|$)")
        )
    return re.compile("|".join(patterns), re.DOTALL).match


class Question(NamedTuple):
    """Which files of *places* hold *words*."""

    #: Folders and files, relative to the repository. "." is all of it and ``**/tests`` is
    #: every folder of that name.
    places: tuple[str, ...]
    #: What the names of the files end with.
    suffixes: tuple[str, ...]
    #: A text must hold one of each group.
    words: tuple[tuple[Word, ...], ...]

    def written(self) -> str:
        groups = [
            [w if isinstance(w, str) else {"pattern": w.pattern, "flags": w.flags} for w in group]
            for group in self.words
        ]
        return json.dumps([self.places, self.suffixes, groups])

    def shown(self) -> str:
        """The words as a person reads them."""
        groups = [
            " or ".join(w if isinstance(w, str) else f"/{w.pattern}/" for w in group)
            for group in self.words
        ]
        return " and ".join(groups)

    def about(self, path: str) -> bool:
        """Whether the file *path*, relative to the repository, is one of those looked through."""
        return path.endswith(self.suffixes) and _inside(self.places)(path) is not None

    def holds(self, text: str) -> bool:
        changed = changed_by_nfkc(text)
        for group in self.words:
            for word in group:
                if isinstance(word, str):
                    if word in text or word in changed:
                        break
                elif word.search(text) or (changed and word.search(changed)):
                    break
            else:
                return False
        return True


def question(
    places: Iterable[str], suffixes: Iterable[str], words: Iterable[Iterable[Word]]
) -> Question:
    groups = tuple(
        tuple(nfkc(word) if isinstance(word, str) else word for word in group) for group in words
    )
    for group in groups:
        for word in group:
            if isinstance(word, str) and (not word or "\n" in word):
                raise ValueError(f"{word!r} is not a word or phrase on one line")
    return Question(tuple(places), tuple(suffixes), groups)


def read(text: str) -> Question:
    """What `Question.written` wrote."""
    places, suffixes, groups = json.loads(text)
    words = [
        [w if isinstance(w, str) else re.compile(w["pattern"], w["flags"]) for w in group]
        for group in groups
    ]
    return Question(tuple(places), tuple(suffixes), tuple(map(tuple, words)))
