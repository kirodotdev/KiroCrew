"""Control and format characters out of a short label, with no heavy imports.

The config loader cleans each Bot's conversation starters with this rule before any
server lists its tools, so it lives apart from :mod:`kiro_crew.members` (which pulls in
the artifact store and the hook layer). :mod:`kiro_crew.members` still serves the name.
"""

from __future__ import annotations

import unicodedata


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
