"""Control and format characters out of a short label, with no heavy imports.

The config loader cleans each Bot's conversation starters with this rule before any
server lists its tools, so it lives apart from :mod:`kiro_crew.members` (which pulls in
the artifact store and the hook layer). :mod:`kiro_crew.members` still serves the name.
A Bot's starters, display name, description and goal text keep an emoji newer than
this Python's Unicode table (:func:`_strip_keeping_new_emoji`).
"""

from __future__ import annotations

import unicodedata
from typing import Callable


def _strip_controls(raw: str, *, keep_newlines: bool) -> str:
    """*raw* with control and format characters removed.

    Whitespace controls separate words (a tab, a line break); with
    *keep_newlines* a line break survives as ``\\n`` so a multi-line description
    keeps its paragraphs. Every other control or format character is dropped
    outright, so a bidi override or a zero-width joiner never reaches a label.
    """
    out: list[str] = []
    for ch in raw:
        if ch == "\n" and keep_newlines:
            out.append("\n")
        elif ch.isspace():
            out.append(" ")
        elif not unicodedata.category(ch).startswith("C"):
            out.append(ch)
    return "".join(out)


#: The emoji blocks. A code point here that this Python's Unicode table calls unassigned
#: may be an emoji added since (Unicode 16.0 added U+1FAE9), so a label keeps it.
_EMOJI_BLOCKS = range(0x1F000, 0x1FB00)

#: Besides every control character, what a save names when the cleaning takes it out:
#: the joiners (U+200C, U+200D, U+2060) and the bidi controls.
_NAMED = frozenset(
    "\u200c\u200d\u2060\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"
)


def _strip_keeping_new_emoji(raw: str, *, keep_newlines: bool) -> str:
    """*raw* cleaned as :func:`_strip_controls` cleans it, except that a newer emoji stays."""
    return "".join(
        (
            ch
            if ord(ch) in _EMOJI_BLOCKS and unicodedata.category(ch) == "Cn"
            else _strip_controls(ch, keep_newlines=keep_newlines)
        )
        for ch in raw
    )


def _clean_keeping_new_emoji(
    raw: str, keep_newlines: bool, scrub: Callable[[str], str], flagged: Callable[[str], bool]
) -> str:
    """*raw* cleaned keeping a newer emoji, edges trimmed, unless that emoji splits a secret.

    The caller owns the masking and hands it in: *scrub*, the scrub its text leaves
    through, and *flagged*, its check for text that needs redaction. A kept emoji can
    split what either catches once it is out, so when *scrub* changes the text cleaned
    without it or *flagged* holds for that text, it is cleaned as :func:`_strip_controls`
    cleans it, and masked as before.
    """
    text = _strip_keeping_new_emoji(raw, keep_newlines=keep_newlines).strip()
    stripped = _strip_controls(raw, keep_newlines=keep_newlines).strip()
    if stripped != text and (scrub(stripped) != stripped or flagged(stripped)):
        return stripped
    return text


def _named_dropped(raw: str, *, tool_args: bool = False) -> tuple[str, ...]:
    """Each control, joiner or bidi control the cleaning takes out of *raw*, once, as
    ``U+XXXX``, in typed order.

    It asks the cleaner about each character alone, which matches the cleaning while
    the cleaner judges every character by itself, as it does; a whitespace control
    becomes a space, so it is not one of them. With *tool_args*, *raw* is a tool's
    argument as the Bot wrote it: the tool's argument pass (``sanitize_string``) drops
    every control character but a tab or a line break before the save sees the text,
    so any other whitespace control is one of them too.
    """
    named = (
        ch
        for ch in raw
        if (ch in _NAMED or unicodedata.category(ch) == "Cc")
        and (
            not _strip_keeping_new_emoji(ch, keep_newlines=False)
            or (tool_args and ch not in "\t\n\r")
        )
    )
    return tuple(dict.fromkeys(f"U+{ord(ch):04X}" for ch in named))
