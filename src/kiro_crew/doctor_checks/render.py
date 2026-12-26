"""Display helpers the ``kirocrew doctor`` sections share.

An inert rendering for a value read off disk, the detail indent, and wrapping that
never splits a token an operator may paste.
"""

from __future__ import annotations

import contextlib
import os
import shlex
import stat
import textwrap
from collections.abc import Callable, Iterator
from pathlib import Path


def _safe_display(value: object) -> str:
    """Render a value read off disk so a terminal cannot act on it.

    Agent specs are NOT all trusted input: a cloned repository can ship its own
    ``<project>/.kiro/agents/*.json``, and an installed app registers specs in
    the user-level directory, so a ``model`` string (or a configured agent name)
    can carry OSC/ANSI control sequences. ``repr`` escapes every non-printable
    character, so the value is shown verbatim-but-inert instead of executing
    terminal controls or spoofing the surrounding diagnostic lines.
    """
    return repr(value)


_INDENT = "               "


#: Stands in for a space inside a ``keep`` span while ``textwrap`` runs: not
#: whitespace, so no break lands there, and absent from any printable text.
_KEPT_SPACE = "\x00"


def _print_wrapped(text: str, keep: tuple[str, ...] = ()) -> None:
    """Print ``text`` wrapped to the doctor's detail indent, never splitting a token.

    Each non-empty string in ``keep`` is printed on one line even when it has
    spaces, such as a sign-in command whose quoted path is ``/Applications/Kiro
    Crew.app/...``: a break inside it would leave two halves that run as nothing.
    Its ``shlex.quote`` spelling is kept too, because the ``find`` remedies quote each path
    they name, and the quoted form of a path holding an apostrophe does not contain the path.

    ``textwrap``'s two splitting defaults are both off for every caller, because at width
    80 they break a long data-home path across lines and insert a break after an embedded
    hyphen -- which turns a remedy naming ``find <dir> -samefile <file>`` into fragments
    that run as nothing. Doctor's details are diagnostics an operator PASTES, so a line
    that overflows the width is the better failure: it can still be copied. That argument
    holds for every detail this function prints, so it is not a per-caller choice -- a flag
    here would leave the remedies that did not pass it broken for the same reason.
    """
    spellings = dict.fromkeys(form for span in keep if span for form in (span, shlex.quote(span)))
    # Longest first: a kept span inside a longer one (a directory inside a path under it)
    # would otherwise rewrite the longer one's spaces before it is matched.
    for span in sorted(spellings, key=len, reverse=True):
        if " " in span:
            text = text.replace(span, span.replace(" ", _KEPT_SPACE))
    for line in textwrap.wrap(
        text,
        width=80,
        break_long_words=False,
        break_on_hyphens=False,
    ):
        print(f"{_INDENT}{line.replace(_KEPT_SPACE, ' ')}")


def _probe_file(path: Path) -> tuple[bool, OSError | None]:
    """Whether *path* is a regular file, and the error when the host did not say.

    ``stat`` is called here rather than through ``Path.exists()`` or
    ``Path.is_file()``, whose answer to a refused ``stat`` depends on the
    interpreter: Python 3.12 and 3.13 raise it, which ends the whole doctor run,
    and 3.14 returns ``False``, which reads as "not there" on a host that has the
    file. An agent sandbox that hides a path refuses this ``stat``, and so does a
    directory this user lacks permission on. Only a missing file or a missing
    directory answers "not there".
    """
    try:
        return stat.S_ISREG(path.stat().st_mode), None
    except (FileNotFoundError, NotADirectoryError):
        return False, None
    except OSError as exc:
        return False, exc


def _known_confined(confined: Callable[[], bool] | None) -> bool:
    """*confined*'s answer, with a probe that raises read as "not known to be confined"."""
    if confined is None:
        return False
    try:
        return bool(confined())
    except Exception:  # noqa: BLE001 — a broken probe must not end the report
        return False


def _print_confined_skip(label: str, shown: str) -> None:
    """The row for a section whose data-home read a sandbox decides, not the data home."""
    print(f"  {label}: ⏭  skipped — {shown} is not readable from this shell")
    _print_wrapped(
        "This shell runs inside a sandbox (an agent's shell is one), which "
        "can hide part of the Kiro Crew data home. Run `kirocrew doctor` from "
        "your own terminal to check this section."
    )


@contextlib.contextmanager
def _unreadable_skips_section(
    issues: list[str],
    label: str,
    confined: Callable[[], bool] | None = None,
) -> Iterator[None]:
    """Let a denied read end ONE doctor section instead of the whole report.

    Inside the agent sandbox, parts of the data home (the task store, cron history,
    the crew log, ...) are hidden on purpose, so a section that reads them raises
    ``PermissionError``; uncaught, that ended ``kirocrew doctor`` half-way with a
    traceback and every later section unreported. Only ``PermissionError`` is
    absorbed: any other exception is still a bug in the section and propagates.

    ``confined`` answers whether THIS process is known to run inside a sandbox
    (the agent sandbox, or any other). When it is, the denial is the sandbox's, so the row is
    a skip and not an issue. Otherwise an unreadable file in the data home is a real
    problem and is counted, so a run from the operator's own terminal still fails on
    it. A probe that itself raises counts as "not known to be confined".
    """
    try:
        yield
    except PermissionError as exc:
        shown = (
            _safe_display(os.fsdecode(exc.filename))
            if exc.filename is not None
            else "a file it reads"
        )
        if _known_confined(confined):
            _print_confined_skip(label, shown)
            return
        print(f"  {label}: ❌ {shown} is not readable ({exc.strerror or exc})")
        _print_wrapped(
            "If this shell runs inside an agent sandbox, that sandbox hides part of "
            "the Kiro Crew data home on purpose: run `kirocrew doctor` from your own "
            "terminal. Otherwise check the ownership and permissions of that path."
        )
        issues.append(f"{label}: {shown} is not readable")
