#!/usr/bin/env python3
"""PR Hygiene: each new commit subject follows the AGENTS.md subject line.

AGENTS.md, section Git, gives the shape:

    <type>: <summary — max 72 chars, imperative, lowercase, no period>

This checks the parts a script can read: on a commit, a type the PR-title step
accepts (with its optional `(scope)` and `!`; that step checks the title's), a summary of at most 72 characters that
does not start with a capital letter, and no period at the end. "Imperative"
is left to reviewers.

Two kinds of subject are new: each commit between the merge-base and the
head, and the PR title, which becomes the squash-merge commit on main. The
history already on main is never read, so it never fails a pull request.

Usage:
    commit_subject_check.py LOG_FILE

LOG_FILE holds `git log --no-merges --format='%H %s' <merge-base>..<head>`:
one commit per line, its SHA, a space, its subject. The PR title comes from
the PR_TITLE environment variable and is only ever read as data.

Exit 0 = pass; 1 = at least one subject breaks the shape; 2 = usage.
"""

from __future__ import annotations

import os
import re
import sys

TYPES = (
    "feat",
    "fix",
    "docs",
    "style",
    "refactor",
    "perf",
    "test",
    "chore",
    "ci",
    "build",
    "revert",
)
MAX_SUMMARY = 72
_SUBJECT = re.compile(r"^(?P<type>[a-z]+)(?:\([a-z0-9_-]+\))?!?: (?P<summary>.+)$")


def problems(subject: str, *, title: bool = False) -> list[str]:
    """What breaks the AGENTS.md shape in one subject line; empty when none.

    A title's type is left to the `Validate PR title` step, so it is reported once.
    """
    match = _SUBJECT.match(subject)
    if not match or match["type"] not in TYPES:
        return [] if title else ["does not start with '<type>: ' (types: %s)" % ", ".join(TYPES)]
    summary = match["summary"]
    found = []
    if len(summary) > MAX_SUMMARY:
        found.append("summary is %d chars, max %d" % (len(summary), MAX_SUMMARY))
    if summary[0].isupper():
        found.append("summary starts with a capital letter (wrap a code name in backticks)")
    if summary.endswith("."):
        found.append("summary ends with a period")
    return found


def check(log_text: str, title: str) -> list[str]:
    """One message per problem in the PR title and each commit of a `%H %s` log."""
    messages = ["PR title %s: %s" % (title, p) for p in problems(title, title=True)]
    for line in log_text.splitlines():
        if not line.strip():
            continue
        sha, _, subject = line.partition(" ")
        for problem in problems(subject):
            messages.append("%s %s: %s" % (sha[:10], subject, problem))
    return messages


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: commit_subject_check.py LOG_FILE", file=sys.stderr)
        return 2
    with open(argv[1], encoding="utf-8", errors="replace") as fh:
        messages = check(fh.read(), os.environ.get("PR_TITLE", ""))
    if not messages:
        print("The PR title and every new commit subject follow '<type>: <summary>'.")
        return 0
    # Built, not literal: see the note above the pr-hygiene job.
    print(
        "::%s::%s"
        % (
            "error",
            "A subject breaks AGENTS.md's '<type>: <summary — max 72 chars, lowercase,"
            " no period>'. Edit the PR title, or reword the commit and push.",
        )
    )
    for message in messages:
        print(message)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
