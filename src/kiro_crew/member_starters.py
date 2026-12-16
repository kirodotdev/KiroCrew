"""A Bot's conversation starters: short prompts its owner pins to the empty chat.

A starter is the Bot owner's own text. It is shown as a button on the Bot's empty
chat and a press sends it as the person's first message, so it is cleaned as the
Bot's display name is (control and format characters removed, whitespace collapsed),
refused when credential-shaped as its description is, and bounded in length and in
how many a Bot keeps. Unlike a display name, it keeps an emoji newer than this
Python's Unicode table: a code point in the emoji blocks (U+1F000..U+1FAFF) that the
table calls unassigned is let through, so a new emoji saves as typed.

The rule is *drop, never refuse*. A value that does not pass is left out and named by
its place in the list, never quoted, so no text it held reaches a log or an API
answer; what passes is kept. A hand-edited ``config.json`` therefore never fails to
load over a starter, and a save that carries a bad starter keeps the others. A
control, a joiner or a bidi control the cleaning takes out of a starter that is kept,
or that held nothing else, is named too, by its code point (``U+202E``), since the
owner cannot see it go. Whatever else the cleaning takes out goes without a word, as
it does from a display name, and a starter left out for another reason, a repeat
included, is named by that reason alone.

The credential check needs the platform's redactor, which the config load runs
before (an enterprise boot loads the config to compose the platform), so the load
passes ``check_credentials=False`` and the save and the roster row, which run after
boot, keep a credential-shaped value out.
"""

from __future__ import annotations

import unicodedata
from typing import NamedTuple

# The display name's own cleaner, from its light home: the config load runs this, and
# kiro_crew.members would pull the roster and hook graph into every server's floor.
from kiro_crew.control_chars import _strip_controls
from kiro_crew.external_text import external_text_requires_redaction

#: How many starters a Bot keeps. Four stacked buttons fit an empty chat on a phone.
STARTER_MAX_COUNT = 4
#: The longest starter, in characters, once it is cleaned.
STARTER_MAX_CHARS = 120

#: The emoji blocks. A code point here that this Python's Unicode table calls unassigned
#: may be an emoji added since (Unicode 16.0 added U+1FAE9), so a starter keeps it.
_EMOJI_BLOCKS = range(0x1F000, 0x1FB00)

#: Besides every control character, what a save names when the cleaning takes it out:
#: the joiners (U+200C, U+200D, U+2060) and the bidi controls.
_NAMED = frozenset(
    "\u200c\u200d\u2060\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"
)


class LeftOut(NamedTuple):
    """One value :func:`clean_starters` left out: its 1-based place and why.

    The place lets the editor that sent the list name the line without the text
    travelling back; the reason is one of ``not_text``, ``empty``, ``too_long``,
    ``credential``, ``repeated`` and ``over_limit``, so the editor words it itself.
    """

    place: int
    reason: str


#: The reason of a starter the cleaning took a control, a joiner or a bidi control out of.
DROPPED_CHARACTERS = "dropped_characters"


class DroppedCharacters(NamedTuple):
    """A starter the cleaning took a control, a joiner or a bidi control out of: its
    place, the reason :data:`DROPPED_CHARACTERS`, and each such character, once, by its
    code point. The rest is kept when anything is left; a starter of nothing else is
    left out."""

    place: int
    reason: str
    characters: tuple[str, ...]


class CleanedStarters(NamedTuple):
    """What :func:`clean_starters` kept, a warning per value left out or cut, and each one."""

    kept: list[str]
    warnings: list[str]
    left_out: list[LeftOut | DroppedCharacters]


def _clean(raw: str) -> str:
    """*raw* cleaned as a display name is, except that a newer emoji stays."""
    return "".join(
        (
            ch
            if ord(ch) in _EMOJI_BLOCKS and unicodedata.category(ch) == "Cn"
            else _strip_controls(ch, keep_newlines=False)
        )
        for ch in raw
    )


def _dropped(raw: str) -> tuple[str, ...]:
    """Each control, joiner or bidi control the cleaning takes out of *raw*, once, as
    ``U+XXXX``, in typed order.

    It asks the cleaner about each character alone, which matches the cleaning while
    the cleaner judges every character by itself, as it does; a whitespace control
    becomes a space, so it is not one of them.
    """
    named = (
        ch for ch in raw if (ch in _NAMED or unicodedata.category(ch) == "Cc") and not _clean(ch)
    )
    return tuple(dict.fromkeys(f"U+{ord(ch):04X}" for ch in named))


def clean_starters(raw: object, *, check_credentials: bool = True) -> CleanedStarters:
    """The starters in *raw* that pass, and a warning for each value left out.

    ``None`` is "no starters" and says nothing. Anything else that is not a list is
    left out whole. Each string is cleaned as a display name is, keeping a newer
    emoji; then a value that is not text, is empty, is too long, looks like a
    credential with or without that emoji (only with *check_credentials*) or repeats
    an earlier starter is left out, and so is every one past
    :data:`STARTER_MAX_COUNT`. A starter that kept its
    place but lost a control, a joiner or a bidi control, or that held nothing but
    such characters, is named with them (:class:`DroppedCharacters`).
    """
    if raw is None:
        return CleanedStarters([], [], [])
    if not isinstance(raw, list):
        return CleanedStarters([], ["starters must be a list of text; none were kept"], [])
    kept: list[str] = []
    warnings: list[str] = []
    left_out: list[LeftOut | DroppedCharacters] = []
    for place, item in enumerate(raw, start=1):
        text = None
        stripped = ""
        dropped: tuple[str, ...] = ()
        if isinstance(item, str):
            text = " ".join(_clean(item).split())
            # As a display name is cleaned, so an emoji-block code point the starter keeps
            # cannot hide from the credential check a token it splits.
            stripped = " ".join(_strip_controls(item, keep_newlines=False).split())
            dropped = _dropped(item)
        if text is None:
            reason, why = "not_text", "is not text"
        elif not text and dropped:
            reason, why = DROPPED_CHARACTERS, f"holds only {', '.join(dropped)}"
        elif not text:
            reason, why = "empty", "is empty"
        elif len(text) > STARTER_MAX_CHARS:
            reason, why = "too_long", f"is longer than {STARTER_MAX_CHARS} characters"
        elif check_credentials and (
            external_text_requires_redaction(text)
            or (stripped != text and external_text_requires_redaction(stripped))
        ):
            reason, why = "credential", "looks like a credential"
        elif text in kept:
            reason, why = "repeated", "repeats an earlier starter"
            if dropped:
                why += f" without {', '.join(dropped)}"
        elif len(kept) >= STARTER_MAX_COUNT:
            reason, why = "over_limit", f"is past the first {STARTER_MAX_COUNT}"
        else:
            kept.append(text)
            if dropped:
                warnings.append(f"starter {place} was kept without {', '.join(dropped)}")
                left_out.append(DroppedCharacters(place, DROPPED_CHARACTERS, dropped))
            continue
        warnings.append(f"starter {place} {why} and was left out")
        if reason == DROPPED_CHARACTERS:
            left_out.append(DroppedCharacters(place, reason, dropped))
        else:
            left_out.append(LeftOut(place, reason))
    return CleanedStarters(kept, warnings, left_out)
