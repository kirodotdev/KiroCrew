"""Cost pins for the refuse-only extglob check: linear in the text, no backtracking.

The check runs first on every command that holds a ``(``, so its work must grow with the
command's length and must not depend on how a group's alternatives overlap. Work is counted
as the Python lines the check's own module executes, which is deterministic; the one wall
clock here is a ceiling on a child process, for the regex engine's C-level backtracking that
no line count can see.
"""

from __future__ import annotations

import subprocess
import sys

from kiro_crew.subprocess_utf8 import UTF8_TEXT

#: Far above the check's own time on the input (well under a second) and far below the
#: past-30-second stall a backtracking regex reading of the group would take.
_CEILING = 20.0


def _lines_run(text: str) -> int:
    """How many lines of the check's module run while it reads *text*."""
    from kiro_crew.security import argv_floor_ssh_extglob as check

    path = check.__file__
    count = [0]

    def tracer(frame, event, arg):  # type: ignore[no-untyped-def]
        if frame.f_code.co_filename != path:
            return None
        if event == "line":
            count[0] += 1
        return tracer

    sys.settrace(tracer)
    try:
        check.extglob_could_name_ssh_verb(text)
    finally:
        sys.settrace(None)
    return count[0]


def test_many_unclosed_openers_are_read_in_linear_work():
    # An opener's ``)`` is looked up, not scanned for, so unclosed openers cost linear work.
    small = _lines_run("echo " + "x@(" * 500)
    large = _lines_run("echo " + "x@(" * 2000)
    assert large <= 5 * small, (small, large)


def test_many_closed_groups_are_read_in_linear_work():
    small = _lines_run("echo " + "x@(a|b) " * 500)
    large = _lines_run("echo " + "x@(a|b) " * 2000)
    assert large <= 5 * small, (small, large)


def test_overlapping_quantified_alternatives_do_not_stall():
    # A ``+(..)`` group whose alternatives all match any run makes a backtracking regex
    # explore exponentially many paths; the check walks a set of positions instead.
    text = "printf '%s' '+(" + "|".join(["?*"] * 10) + ")z'"
    code = (
        "from kiro_crew.security.argv_floor_ssh_extglob import extglob_could_name_ssh_verb as f\n"
        "print(f(%r))\n" % text
    )
    try:
        out = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            check=True,
            timeout=_CEILING,  # flake-ok: wall-clock ceiling on a child; the stall it pins ran past 30 s
            **UTF8_TEXT,
        )
    except subprocess.TimeoutExpired:
        raise AssertionError("the extglob check did not answer within %ss" % _CEILING)
    assert out.stdout.strip() == "False"
