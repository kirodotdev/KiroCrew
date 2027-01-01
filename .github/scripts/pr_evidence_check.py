#!/usr/bin/env python3
"""PR Hygiene: the body's evidence is filled in and belongs to this head.

Reviewers send PRs back most often for three things a script can read. This check
reads them; whether the evidence is convincing stays with the reviewers.

1. Real-machine verification. When the diff changes code that runs (a non-test,
   non-markdown file under ``src/kiro_crew/`` or ``website/src/``, locale catalogs
   excluded), ``## Real-machine verification`` must:

   - not open a line or a value with "Not run", "Pending", "Planned", "TBD" or
     "to follow", nor keep the template's ``<sha12>``/``<command>`` slots;
   - not be ``N/A``, unless the reason starts with one of ``NA_REASONS`` (a diff
     whose code edits change nothing that runs);
   - not be empty;
   - hold a ``Before (main|base <sha>)`` line and an ``After (head <sha>)`` line whose
     sha is this head, or an ancestor of it after which only files that run nothing
     changed (tests, docs, CI). A head from before a rebase is not in the branch's
     history, so After is re-run on the rebased head.

2. Screenshots. ``## Screenshots / video`` never holds "to follow", "TBD",
   "pending" or "coming soon". When the diff changes a watched frontend path (the
   set PR Policy's Screenshot Evidence watches) and the section has a frame, the
   text above its first frame names ``head <sha>`` by the same rule as After, with
   "changed" meaning a watched frontend path.

3. RFC status. Each ``docs/request-for-change/rfc-*.md`` the diff adds or edits
   whose front matter says ``status: draft`` or ``proposed`` needs a body line
   ``RFC status: draft -- <why it lands as a draft>``; otherwise the author sets
   ``status: accepted`` with a link to the maintainer's sign-off. Each also needs a
   one-line ``summary:`` in its front matter, as no table lists it. ``docs/decisions/``
   entries carry no status (every one has ``Decided by:``, and
   ``check_decisions_history.py`` keeps them immutable), so they are out of scope.

LIMIT, stated plainly: this reads the body's shape and compares shas with the git
history. It cannot tell a real run from an invented one, nor judge whether a run
drives the changed path.

Environment (read only as data, never interpolated into code):
    PR_BODY         the pull request body
    PR_CREATED_AT   optional ISO-8601 time the pull request was opened
    MERGE_BASE      merge-base commit of the pull request
    HEAD_SHA        head commit of the pull request
    GITHUB_ACTIONS  when "true", findings print as workflow annotations

Mode: WARN until ENFORCE_FROM. A finding prints a warning and exits 0; a pull
request opened on or after ENFORCE_FROM exits 1 on a finding.

Exit: 0 pass, or findings in warn mode | 1 findings in enforce mode | 2 environment error
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from datetime import date, datetime, timezone
from typing import Callable

# Warn first, then block pull requests opened on or after this date.
ENFORCE_FROM: str | None = "2027-01-18"

# The body reader is the one `pr-description-check.sh`, `proof_line_check.py` and
# `sibling_list_check.py` use; keep the copies identical.
HEADING_RE = re.compile(r"^ {0,3}(#{1,6})(?:[ \t].*)?$")
FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
COMMENT_OPEN_RE = re.compile(r"^ {0,3}<!--")

RMV_NEEDLE = "## real-machine verification"
SHOTS_NEEDLE = "## screenshots"

# `N/A -- <reason>` on a diff that changes code: the reason must start with one of these.
NA_REASONS = ("comments only", "types only")
NA_RE = re.compile(
    r"^(?:[-*+][ \t]+)?`?n/?a\b[ \t]*(?:--|\u2014|\u2013|:)?[ \t]*(?P<why>.*)$", re.I
)
# A not-run note opens a line or a label's value: "Not (yet) run ..." with any
# reason after it, or a whole value that is only "pending", "planned", "TBD" or
# "to follow". Run output that merely holds such a word ("-> 3 pending approvals",
# "pending approvals now render") is not one.
NOT_RUN_RE = re.compile(
    r"(?:^|:)[ \t`*_]*(?:not (?:yet )?run\b|(?:pending|planned|tbd|to follow)[ \t`*_.]*$)",
    re.I | re.M,
)
SLOT_RE = re.compile(
    r"<(?:sha12|command|ec2|my computer|your computer|failing output|passing output)", re.I
)
# A placeholder line: "Screenshots to follow", "TBD", "Pending" -- a short line that
# ends on the word, so a caption like "the pointer moves to follow the cursor" is not.
SHOTS_PLACEHOLDER_RE = re.compile(
    r"^[^\n]{0,40}?\b(?:to follow|tbd|coming soon|pending)[ \t`*_.!]*$", re.I | re.M
)
BEFORE_RE = re.compile(r"\bBefore \((?:main|base) [0-9a-f]{7,40}\)", re.I)
AFTER_RE = re.compile(r"\bAfter \(head (?P<sha>[0-9a-f]{7,40})\)", re.I)
HEAD_CAPTION_RE = re.compile(r"\bhead `?(?P<sha>[0-9a-f]{7,40})\b", re.I)
FRAME_RE = re.compile(r"!\[[^\]]*\]\([^)]+\)|<img[\s>]|<video[\s>]|user-attachments/assets/", re.I)
WAIVER = "<!-- no-visual-delta -->"
RFC_RE = re.compile(r"^docs/request-for-change/rfc-[^/]+\.md$")
STATUS_RE = re.compile(r"^status:[ \t]*(?P<status>[A-Za-z-]+)", re.M)
# One line: of a folded or literal block a search shows only the marker.
SUMMARY_RE = re.compile(r'summary:[ \t]+"((?:[^"\\]|\\.)*)"[ \t]*')
DRAFT_LINE_RE = re.compile(r"^(?:[-*+][ \t]+)?RFC status: *draft *(?:--|\u2014) *\S", re.I)

GIT_PINNED = ("-c", "color.ui=never", "-c", "core.quotePath=true", "-c", "diff.renames=false")
_RELOCATION_VARS = frozenset(
    {
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_COMMON_DIR",
        "GIT_DIR",
        "GIT_INDEX_FILE",
        "GIT_NAMESPACE",
        "GIT_OBJECT_DIRECTORY",
        "GIT_WORK_TREE",
    }
)


def _cut_comments(line: str) -> str:
    out: list[str] = []
    rest = line
    while True:
        start = rest.find("<!--")
        end = rest.find("-->", start + 4) if start >= 0 else -1
        if end < 0:
            return "".join(out) + rest
        out.append(rest[:start])
        rest = rest[end + 3 :]


def visible_lines(text: str) -> list[str]:
    """Lines of ``text`` outside fenced blocks and HTML comments, as the template check reads them."""
    kept: list[str] = []
    fence: tuple[str, int] | None = None
    in_comment = False
    for raw in text.replace("\r", "").split("\n"):
        if in_comment:
            in_comment = "-->" not in raw
            continue
        m = FENCE_RE.match(raw)
        if fence is not None:
            if (
                m
                and m.group(1)[0] == fence[0]
                and len(m.group(1)) >= fence[1]
                and not raw.strip().strip(fence[0])
            ):
                fence = None
            continue
        if m:
            fence = (m.group(1)[0], len(m.group(1)))
            continue
        if COMMENT_OPEN_RE.match(raw):
            in_comment = "-->" not in raw
            continue
        kept.append(_cut_comments(raw))
    return kept


def section(body: str, needle: str) -> list[str] | None:
    """Stripped visible lines of the first level-2 section starting with ``needle``, or None."""
    inside: list[str] | None = None
    for line in visible_lines(body):
        h = HEADING_RE.match(line)
        if inside is not None and h and len(h.group(1)) <= 2:
            break
        if inside is None:
            if h and line.lstrip(" ").lower().startswith(needle):
                inside = []
            continue
        if line.strip():
            inside.append(line.strip())
    return inside


def _is_test(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    parts = path.split("/")[:-1]
    return (
        any(p in ("test", "tests", "__tests__", "__mocks__") for p in parts)
        or ".test." in name
        or ".spec." in name
        or name.startswith("test_")
        or name == "conftest.py"
    )


def runs_code(path: str) -> bool:
    """Whether a change to ``path`` changes what a running Kiro Crew does."""
    if not (path.startswith("src/kiro_crew/") or path.startswith("website/src/")):
        return False
    if path.endswith(".md") or path.startswith("website/src/i18n/locales/"):
        return False
    return not _is_test(path)


# The pathspecs PR Policy's Screenshot Evidence step watches, mirrored here because
# this script cannot run that step's `git diff`; test_pr_evidence_check.py fails when
# the two lists differ.
WATCHED_UI_DIRS = ("website/src/components/", "website/src/pages/", "website/src/apps/")
WATCHED_UI_FILES = ("website/index.html",)
WATCHED_UI_EXCLUDED_SUFFIXES = (".test.ts", ".test.tsx", ".d.ts")
WATCHED_UI_EXCLUDED_DIRS = ("website/src/test/",)


def watched_ui(path: str) -> bool:
    """Whether PR Policy's Screenshot Evidence step watches ``path``."""
    if path in WATCHED_UI_FILES:
        return True
    if not path.startswith("website/src/") or path.endswith(WATCHED_UI_EXCLUDED_SUFFIXES):
        return False
    if path.startswith(WATCHED_UI_EXCLUDED_DIRS):
        return False
    return path.endswith(".css") or path.startswith(WATCHED_UI_DIRS)


# ------------------------------------------------------------ git


def _git(args: list[str]) -> subprocess.CompletedProcess:
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in _RELOCATION_VARS and not k.startswith("GIT_TRACE")
    }
    env["GIT_TERMINAL_PROMPT"] = "0"
    return subprocess.run(
        ["git", *GIT_PINNED, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
    )


def changed_paths(a: str, b: str) -> list[str]:
    r = _git(["diff", "--name-only", "-z", "--no-renames", a, b])
    if r.returncode != 0:
        raise RuntimeError(f"git diff failed: {r.stderr.strip()}")
    return [p for p in r.stdout.split("\0") if p]


def _commit(sha: str) -> str | None:
    r = _git(["rev-parse", "--verify", "-q", f"{sha}^{{commit}}"])
    return r.stdout.strip() if r.returncode == 0 else None


def sha_problem(sha: str, head: str, counts: Callable[[str], bool]) -> str | None:
    """Why ``sha`` is not this head's evidence, or None.

    ``sha`` passes when it is ``head``, or an ancestor of it after which only paths
    ``counts`` rejects changed. A head from before a rebase or force-push is not in
    the branch's history and fails: its run is for code this branch no longer holds.
    """
    if head.startswith(sha.lower()):
        return None
    full = _commit(sha)
    if full is None or _git(["merge-base", "--is-ancestor", full, head]).returncode != 0:
        return f"names {sha}, which is not in this branch's history (a head from before a rebase?)"
    moved = [p for p in changed_paths(full, head) if counts(p)]
    if not moved:
        return None
    return f"names {sha}, and {moved[0]} changed after it"


# ------------------------------------------------------------ checks


def real_machine_problems(
    body: str, changed: list[str], sha_check: Callable[[str], str | None]
) -> list[str]:
    code = [p for p in changed if runs_code(p)]
    if not code:
        return []
    lines = section(body, RMV_NEEDLE)
    where = f"the diff changes {code[0]}"
    if lines is None:
        return []  # a missing heading is the template check's finding
    if not lines:
        return [f"the section is empty, but {where}"]
    text = "\n".join(lines)
    na = NA_RE.match(lines[0])
    if na:
        why = na.group("why").strip().lower()
        if why.startswith(NA_REASONS):
            return []
        return [
            f"'N/A' but {where}. Run the real-machine loop and record Before and After, "
            f"or start the reason with one of: {', '.join(NA_REASONS)}"
        ]
    problems = []
    if NOT_RUN_RE.search(text) or SLOT_RE.search(text):
        problems.append(f"the section is a placeholder or a not-run note, but {where}")
    if not BEFORE_RE.search(text):
        problems.append("no 'Before (main <sha12>)' line")
    after = AFTER_RE.search(text)
    if not after:
        problems.append("no 'After (head <sha12>)' line")
    else:
        why = sha_check(after.group("sha"))
        if why:
            problems.append(f"After {why}; re-run it on this head with the same command")
    return problems


def screenshot_problems(
    body: str, changed: list[str], sha_check: Callable[[str], str | None]
) -> list[str]:
    lines = section(body, SHOTS_NEEDLE)
    if not lines:
        return []
    text = "\n".join(lines)
    problems = []
    if SHOTS_PLACEHOLDER_RE.search(text):
        problems.append("the section says frames are to follow; capture them before saving")
    if WAIVER in body or not any(watched_ui(p) for p in changed):
        return problems
    first = next((i for i, line in enumerate(lines) if FRAME_RE.search(line)), None)
    if first is None:
        return problems  # no frame at all is Screenshot Evidence's finding
    caption = HEAD_CAPTION_RE.search("\n".join(lines[: first + 1]))
    if not caption:
        problems.append("the first frame block has no 'head <sha12>' caption")
    else:
        why = sha_check(caption.group("sha"))
        if why:
            problems.append(f"the first frame block {why}; put this head's frames first")
    return problems


def rfc_problems(body: str, rfcs: dict[str, str]) -> list[str]:
    """``rfcs`` maps each RFC path the diff adds or edits to its text at head."""
    if any(DRAFT_LINE_RE.match(line.strip()) for line in visible_lines(body)):
        return []
    problems = []
    for path, text in sorted(rfcs.items()):
        m = STATUS_RE.search(text)
        status = m.group("status").lower() if m else ""
        if status in ("draft", "proposed"):
            problems.append(
                f"{path} says 'status: {status}'. If a maintainer accepted it, set "
                "'status: accepted' and link the sign-off; if it lands as a draft on "
                "purpose, add a body line 'RFC status: draft -- <why>'"
            )
    return problems


def rfc_summary_problems(rfcs: dict[str, str]) -> list[str]:
    """RFCs with no one-line ``summary:`` in the front matter, where a search looks."""
    problems = []
    for path, text in sorted(rfcs.items()):
        lines = text.splitlines()
        if lines[:1] == ["---"] and "---" in lines[1:]:
            summaries = [
                line for line in lines[1 : lines.index("---", 1)] if line.startswith("summary:")
            ]
            if (
                len(summaries) == 1
                and (match := SUMMARY_RE.fullmatch(summaries[0]))
                and match[1].strip()
            ):
                continue
        problems.append(
            f"{path} needs one 'summary:' line in its front matter. Say what it changes in "
            "one or two sentences, in double quotes, with the words people search for"
        )
    return problems


def enforced(created_at: str | None, enforce_from: str | None = None) -> bool:
    cutoff = enforce_from if enforce_from is not None else ENFORCE_FROM
    if not cutoff:
        return False
    start = date.fromisoformat(cutoff)
    if created_at:
        text = created_at.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        opened = datetime.fromisoformat(text).date()
    else:
        opened = datetime.now(timezone.utc).date()
    return opened >= start


def main() -> int:
    body = os.environ.get("PR_BODY", "")
    merge_base = os.environ.get("MERGE_BASE", "")
    head_ref = os.environ.get("HEAD_SHA", "")
    if not merge_base or not head_ref:
        print("pr_evidence_check: MERGE_BASE and HEAD_SHA are required", file=sys.stderr)
        return 2
    try:
        head = _commit(head_ref)
        if head is None:
            raise RuntimeError(f"cannot resolve HEAD_SHA {head_ref}")
        changed = changed_paths(merge_base, head)
        rfcs = {}
        for path in changed:
            if RFC_RE.match(path):
                shown = _git(["show", f"{head}:{path}"])
                if shown.returncode == 0:  # a deleted RFC has no status to read
                    rfcs[path] = shown.stdout
    except (RuntimeError, OSError) as exc:
        print(f"pr_evidence_check: {exc}", file=sys.stderr)
        return 2

    def code_sha(sha: str) -> str | None:
        return sha_problem(sha, head, runs_code)

    def ui_sha(sha: str) -> str | None:
        return sha_problem(sha, head, watched_ui)

    findings = [
        *(
            f"Real-machine verification: {p}"
            for p in real_machine_problems(body, changed, code_sha)
        ),
        *(f"Screenshots: {p}" for p in screenshot_problems(body, changed, ui_sha)),
        *(f"RFC status: {p}" for p in rfc_problems(body, rfcs)),
        *(f"RFC summary: {p}" for p in rfc_summary_problems(rfcs)),
    ]
    if not findings:
        print("PR evidence names this head.")
        return 0
    try:
        red = enforced(os.environ.get("PR_CREATED_AT"))
    except ValueError as exc:
        print(f"pr_evidence_check: bad date ({exc})", file=sys.stderr)
        return 2
    level = "error" if red else "warning"
    in_ci = os.environ.get("GITHUB_ACTIONS") == "true"
    for finding in findings:
        print(f"::{level}::{finding}" if in_ci else f"PR EVIDENCE ({level}): {finding}")
    if not red:
        print(f"PR evidence is advisory until {ENFORCE_FROM}: this does not fail the check.")
    return 1 if red else 0


if __name__ == "__main__":
    sys.exit(main())
