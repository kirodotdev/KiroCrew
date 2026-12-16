#!/usr/bin/env python3
"""Spec Touch: warn when a pull request changes code but not the spec that owns it.

``.github/workflows/pr-policy.yml`` (step ``Spec Touch``) runs
``spec_touch.py AGENTS.md`` with the PR's changed paths on stdin, one per line.
Each row of the "Read before you touch" table in ``AGENTS.md`` pairs code paths
(backticked tokens ending in ``/`` or ``.py``, relative to ``src/kiro_crew/``)
with the docs its right-hand column links. A row whose code changed while none
of its docs did gets one ``::warning::`` naming those docs.

It always exits 0: not every code change alters what a spec documents. A
``**Spec not affected:** <reason>`` line in the PR body (``PR_BODY``) silences
it; the workflow step handles the ``spec-not-affected`` label.
"""

from __future__ import annotations

import os
import re
import sys
from fnmatch import fnmatchcase
from pathlib import Path

SECTION = "## Read before you touch"
SRC = "src/kiro_crew/"
WAIVER = "**spec not affected:**"
_TOKEN = re.compile(r"`([^`]+)`")
_LINK = re.compile(r"\]\(([^)#]*)")


def table_rows(agents_md: str) -> list[tuple[list[str], set[str]]]:
    """(code path tokens, linked docs) for each table row that names both."""
    section = agents_md.partition(SECTION)[2].partition("\n## ")[0]
    rows = []
    for line in section.splitlines():
        cells = line.strip().strip("|").split("|")
        if len(cells) < 2:
            continue
        tokens = [t for t in _TOKEN.findall(cells[0]) if t.endswith(("/", ".py"))]
        docs = {d for d in _LINK.findall(cells[-1]) if d}
        if tokens and docs:
            rows.append((tokens, docs))
    return rows


def _owns(token: str, path: str) -> bool:
    if not path.startswith(SRC):
        return False
    rel = path[len(SRC) :]
    if token.endswith("/"):
        return rel.startswith(token)
    return rel.count("/") == token.count("/") and fnmatchcase(rel, token)


def warnings(rows: list[tuple[list[str], set[str]]], changed: set[str]) -> list[str]:
    out = []
    for tokens, docs in rows:
        code = sorted(p for p in changed if any(_owns(t, p) for t in tokens))
        if code and not docs & changed:
            more = f" (and {len(code) - 1} more)" if len(code) > 1 else ""
            out.append(
                f"{code[0]}{more} changed but none of its specs did: {', '.join(sorted(docs))}. "
                "Update the spec in this PR if the change alters what it documents; "
                "otherwise add a '**Spec not affected:** <reason>' line to the PR description."
            )
    return out


def waived(body: str) -> bool:
    for line in body.splitlines():
        line = line.strip()
        if line.lower().startswith(WAIVER) and line[len(WAIVER) :].strip(" *"):
            return True
    return False


def main(argv: list[str]) -> int:
    if waived(os.environ.get("PR_BODY", "")):
        print("Spec Touch silenced by a '**Spec not affected:**' line in the PR description.")
        return 0
    rows = table_rows(Path(argv[0]).read_text(encoding="utf-8"))
    if not rows:
        name = SECTION[3:]
        print(f"::warning::{argv[0]} has no '{name}' table rows, so Spec Touch checked nothing.")
        return 0
    changed = {line.strip() for line in sys.stdin if line.strip()}
    found = warnings(rows, changed)
    for message in found:
        print(f"::warning::{message}")
    if not found:
        print("No owned code changed without its spec.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
