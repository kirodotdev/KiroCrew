#!/usr/bin/env python3
"""PR Policy: no added line assumes POSIX in Python that ships to Windows.

Reads the lines a change ADDS to ``src/kiro_crew/**/*.py`` and matches each one against
``RULES``. A line that was there before is not this change's problem. Left out: the
vendored tree, the tests that ship inside the package (they may assert POSIX behaviour
behind a skip marker), and ``platform_compat.py`` with its ``platform_compat_*.py``
owners, whose job is to name the primitives everything else routes through.

A line that is prose is not code: a whole-line comment, and a line that quotes a pattern
in reST double backticks (a docstring that names ``shell=True`` to say why it is avoided).

There is deliberately NO rule for a missing ``encoding=``. A line pattern cannot decide
it: a nested call (``write_text(json.dumps(x), encoding="utf-8")``) ends the lookahead at
the inner parenthesis, and a call over several lines puts ``encoding=`` on another line.
``scripts/check_subprocess_encoding.py`` reads the syntax tree instead.

CI runs this in ``pr-policy.yml``; ``pre_push_gate.py`` runs it before a push.

Usage:
    portability_scan.py BASE [HEAD]     without HEAD, the working tree is read

``EXEMPT=true`` (the ``posix-only-approved`` label in CI) reports findings and passes.
Exit: 0 no finding, or exempt | 1 findings | 2 the change could not be read, or usage
"""

from __future__ import annotations

import os
import re
import subprocess
import sys

PATHSPECS = (
    # ``:(glob)``: under git's default magic ``**/`` needs at least one directory, so no
    # module directly under src/kiro_crew/ would match.
    ":(top,glob)src/kiro_crew/**/*.py",
    ":(top,exclude)src/kiro_crew/_vendor/**",
    ":(top,exclude)src/kiro_crew/platform_compat.py",
    ":(top,exclude)src/kiro_crew/platform_compat_*.py",
    ":(top,exclude)src/kiro_crew/**/tests/**",
)

RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "Hardcoded shell or shell=True -- not available on Windows. Use a plain argv "
        "list, or platform_compat's helpers.",
        re.compile(
            r"""(subprocess\.(run|Popen|call|check_output)\([^)]*\[?["']((/bin/)?(ba)?sh)["']"""
            r"""|shell\s*=\s*True|os\.system\()"""
        ),
    ),
    (
        "Absolute POSIX path literal -- no such path on Windows. Use "
        "tempfile.gettempdir() / pathlib / platformdirs.",
        re.compile(r"""["']/(tmp|etc|usr|var|opt)/"""),
    ),
    (
        "POSIX-only process/signal primitive -- absent or different on Windows. Gate on "
        "sys.platform or route through platform_compat.",
        re.compile(
            r"\b(os\.(fork|kill|getuid|geteuid|setsid|getpgid|killpg)"
            r"|signal\.(SIGKILL|SIGHUP|SIGUSR[12]|SIGCHLD))\b"
        ),
    ),
    (
        "Manual '/' path assembly -- use pathlib or os.path.join so Windows separators work.",
        # ``^``: a line that starts with ``"/" +`` goes on with an assembly.
        re.compile(r"""\.(split|join|rsplit)\(["']/["']\)|(\+|^)\s*["']/["']\s*\+"""),
    ),
    (
        # Only an import with no indent: a guarded one (``if platform_compat.IS_POSIX:``,
        # ``try:``, inside a function) is indented, and its guard is not an added line.
        "Module-level import of a POSIX-only module -- it does not exist on Windows. Import "
        "it behind a platform_compat.IS_POSIX guard or use platform_compat's helper.",
        re.compile(r"^(import|from)\s+(fcntl|termios|resource|pty)(\s|,|$)"),
    ),
)

_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
_COMMENT = re.compile(r"\s*#")


def added_lines(patch: str) -> list[tuple[str, int, str]]:
    """``(path, line number, text)`` of every line a ``--unified=0`` patch adds.

    Each hunk is read by the counts in its header, so an added line that begins with
    ``++ b/`` is never taken for a file header.
    """
    found = []
    path, number, left = "", 0, 0
    for line in patch.split("\n"):
        if left and line.startswith("+"):
            found.append((path, number, line[1:].rstrip("\r")))
            number, left = number + 1, left - 1
            continue
        hunk = _HUNK.match(line)
        if hunk:
            number, left = int(hunk[1]), int(hunk[2] or 1)
        elif line.startswith("+++ "):
            path = line[4:].rstrip("\t").strip('"').removeprefix("b/")
    return found


def findings(lines: list[tuple[str, int, str]]) -> list[tuple[str, list[str]]]:
    """Each rule that matched, with the ``path:line: text`` it matched on."""
    code = [ln for ln in lines if not _COMMENT.match(ln[2]) and "``" not in ln[2]]
    hits = []
    for message, pattern in RULES:
        where = ["{}:{}: {}".format(p, n, t.strip()) for p, n, t in code if pattern.search(t)]
        if where:
            hits.append((message, where))
    return hits


def _patch(revisions: list[str]) -> str:
    done = subprocess.run(
        ["git", "-c", "core.quotePath=false", "-c", "diff.noprefix=false"]
        + ["-c", "diff.mnemonicPrefix=false", "diff", "--unified=0", "--no-color"]
        # --text: a `-diff` attribute in .gitattributes would leave no line to read.
        + ["--no-ext-diff", "--no-textconv", "--text", "--src-prefix=a/", "--dst-prefix=b/"]
        + [*revisions, "--", *PATHSPECS],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
    )
    if done.returncode != 0:
        raise OSError(done.stderr.strip() or "git diff exited {}".format(done.returncode))
    return done.stdout


def _report(hits: list[tuple[str, list[str]]], exempt: bool) -> None:
    in_ci = os.environ.get("GITHUB_ACTIONS") == "true"
    mark = "::warning::" if exempt else "::error::"
    summary = ["### Cross-platform portability findings"]
    for message, where in hits:
        print((mark if in_ci else "") + message)
        print("\n".join("    " + line for line in where))
        summary += ["- **{}**".format(message), "", *("    " + line for line in where), ""]
    summary += [
        "Each finding is on a line THIS PR adds. Fix the line, or, if this code path is",
        "POSIX-only on purpose and says so, add the `posix-only-approved` label and re-run.",
    ]
    if exempt:
        print(mark + "'posix-only-approved' label present -- reported, not blocking.")
    target = os.environ.get("GITHUB_STEP_SUMMARY")
    if target:
        with open(target, "a", encoding="utf-8") as handle:
            handle.write("\n".join(summary) + "\n")


def main(argv: list[str]) -> int:
    if len(argv) not in (2, 3) or any(not a or a.startswith("-") for a in argv[1:]):
        print("usage: portability_scan.py BASE [HEAD]", file=sys.stderr)
        return 2
    try:
        lines = added_lines(_patch(argv[1:]))
    except OSError as exc:
        # A change that cannot be read is not a change with nothing in it.
        print("portability_scan: cannot read the change: {}".format(exc), file=sys.stderr)
        return 2
    if not lines:
        print("No added Python lines under src/kiro_crew/ to scan.")
        return 0
    hits = findings(lines)
    if not hits:
        print("No non-portable patterns in {} added line(s).".format(len(lines)))
        return 0
    exempt = os.environ.get("EXEMPT") == "true"
    _report(hits, exempt)
    return 0 if exempt else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
