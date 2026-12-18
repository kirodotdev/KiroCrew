"""Text checks on a script a model authored: its code fence, and a reply cut off.

``WorkflowService`` uses both while it authors a workflow; they live here to keep
``service.py`` under the file-line cap, and ``service`` imports them by their names.
"""

from __future__ import annotations

import ast

# Best-effort substrings of the SyntaxError messages CPython raises when the
# source ENDS inside an unfinished construct: an open bracket, an open
# triple-quoted string, or bare end of input. The list is not exhaustive and
# the wording is CPython's, so ``_ends_mid_construct`` also treats any syntax
# error reported on the source's last line as cut off; that fallback covers
# shapes with other messages, such as an unterminated one-line string or a
# statement left unfinished at end of input.
_CUT_OFF_SYNTAX_MARKERS = (
    "was never closed",
    "unterminated triple-quoted string",
    "unexpected EOF",
)


def _strip_fence(text: str) -> str:
    """Strip a leading/trailing ``` fence if the model wrapped the script."""
    t = text.strip()
    if t.startswith("```"):
        # Peel ONLY the opening-fence line and the trailing fence — never split
        # on every ```, or a literal triple-backtick inside the script body
        # (e.g. ``return "```"``) would truncate the script mid-statement.
        if t.endswith("```"):
            t = t[:-3]
        newline = t.find("\n")
        if newline != -1:
            t = t[newline + 1 :]  # drop ``` / ```python / ```py opening line
        else:
            t = t[3:]  # single-line fence: drop just the opening ```
            if t.startswith("python"):
                t = t[len("python") :]
            elif t.startswith("py"):
                t = t[len("py") :]
    return t.strip() + "\n"


def _ends_mid_construct(source: str, errors: list[str]) -> bool:
    """True when ``source`` failed to parse because it stops mid-construct.

    That is what a reply cut off at the output limit looks like: an open
    bracket or string at end of input, or a syntax error on the last line.
    Only consulted after ``validate`` reported a syntax error, so the re-parse
    runs on the failure path and never on a size-rejected script.
    """
    if not any(error.startswith("syntax error:") for error in errors):
        return False
    try:
        ast.parse(source)
    except SyntaxError as exc:
        if any(marker in (exc.msg or "") for marker in _CUT_OFF_SYNTAX_MARKERS):
            return True
        last_line = len(source.rstrip().splitlines())
        return exc.lineno is not None and exc.lineno >= last_line
    except (RecursionError, MemoryError, ValueError):
        return False
    return False
