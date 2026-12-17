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
   - hold a ``Before (main|base <sha>)`` line and an ``After (head <sha>)`` line whose
     sha is this head, or a commit after which only files that run nothing changed
     (tests, docs, CI), or the same change before a rebase (equal ``git patch-id``).

2. Screenshots. ``## Screenshots / video`` never holds "to follow", "TBD",
   "pending" or "coming soon". When the diff changes a watched frontend path (the
   set PR Policy's Screenshot Evidence watches) and the section has a frame, the
   text above its first frame names ``head <sha>`` by the same rule as After, with
   "changed" meaning a watched frontend path.

3. RFC status. Each ``docs/request-for-change/rfc-*.md`` the diff adds or edits
   whose front matter says ``status: draft`` or ``proposed`` needs a body line
   ``RFC status: draft -- <why it lands as a draft>``; otherwise the author sets
   ``status: accepted`` with a link to the maintainer's sign-off. ``docs/decisions/``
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
# A not-run note opens a line or a label's value, so run output that merely holds
# "pending" ("-> 3 pending approvals") is not one.
NOT_RUN_RE = re.compile(
    r"(?:^|:)[ \t`*_]*(?:not (?:yet )?run|pending|planned|tbd|to follow|will (?:be )?(?:run|added))\b",
    re.I | re.M,
)
SLOT_RE = re.compile(
    r"<(?:sha12|command|ec2|my computer|your computer|failing output|passing output)", re.I
)
SHOTS_PLACEHOLDER_RE = re.compile(
    r"\b(?:to follow|tbd|coming soon)\b|^[ \t`*_]*pending\b", re.I | re.M
)
BEFORE_RE = re.compile(r"\bBefore \((?:main|base) [0-9a-f]{7,40}\)", re.I)
AFTER_RE = re.compile(r"\bAfter \(head (?P<sha>[0-9a-f]{7,40})\)", re.I)
HEAD_CAPTION_RE = re.compile(r"\bhead `?(?P<sha>[0-9a-f]{7,40})\b", re.I)
FRAME_RE = re.compile(r"!\[[^\]]*\]\([^)]+\)|<img[\s>]|<video[\s>]|user-attachments/assets/", re.I)
WAIVER = "<!-- no-visual-delta -->"
RFC_RE = re.compile(r"^docs/request-for-change/rfc-[^/]+\.md$")
STATUS_RE = re.compile(r"^status:[ \t]*(?P<status>[A-Za-z-]+)", re.M)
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


def watched_ui(path: str) -> bool:
    """The frontend paths PR Policy's Screenshot Evidence step watches."""
    if not path.startswith("website/src/") or _is_test(path) or path.endswith(".d.ts"):
        return False
    return path.endswith(".css") or path.startswith(
        ("website/src/components/", "website/src/pages/", "website/src/apps/")
    )


# ------------------------------------------------------------ git


def _git(args: list[str], stdin: str | None = None) -> subprocess.CompletedProcess:
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in _RELOCATION_VARS and not k.startswith("GIT_TRACE")
    }
    env["GIT_TERMINAL_PROMPT"] = "0"
    return subprocess.run(
        ["git", *GIT_PINNED, *args],
        capture_output=True,
        input=stdin,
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


def _patch_id(a: str, b: str, paths: list[str]) -> str:
    diff = _git(["diff", a, b, "--", *paths]).stdout if paths else ""
    return _git(["patch-id", "--stable"], stdin=diff).stdout.split(" ")[0]


def sha_problem(sha: str, head: str, merge_base: str, counts: Callable[[str], bool]) -> str | None:
    """Why ``sha`` is not this head's evidence, or None.

    ``sha`` passes when it is ``head``; when only paths ``counts`` rejects changed
    between it and ``head``; or, for a commit that is not an ancestor (a rebase),
    when its own change to the counted paths has the same patch id as this head's.
    """
    if head.startswith(sha.lower()):
        return None
    full = _commit(sha)
    if full is None:
        return f"names {sha}, which is not in this branch's history"
    if _git(["merge-base", "--is-ancestor", full, head]).returncode == 0:
        moved = [p for p in changed_paths(full, head) if counts(p)]
        if not moved:
            return None
        return f"names {sha}, and {moved[0]} changed after it"
    old_base = _git(["merge-base", full, merge_base]).stdout.strip()
    if old_base:
        paths = sorted(
            {
                p
                for p in changed_paths(old_base, full) + changed_paths(merge_base, head)
                if counts(p)
            }
        )
        if _patch_id(old_base, full, paths) == _patch_id(merge_base, head, paths):
            return None
    return f"names {sha}, an older head whose change differs from this one"


# ------------------------------------------------------------ checks


def real_machine_problems(
    body: str, changed: list[str], sha_check: Callable[[str], str | None]
) -> list[str]:
    code = [p for p in changed if runs_code(p)]
    if not code:
        return []
    lines = section(body, RMV_NEEDLE)
    if not lines:
        return []  # a missing or empty section is the template check's finding
    text = "\n".join(lines)
    where = f"the diff changes {code[0]}"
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
        return sha_problem(sha, head, merge_base, runs_code)

    def ui_sha(sha: str) -> str | None:
        return sha_problem(sha, head, merge_base, watched_ui)

    findings = [
        *(
            f"Real-machine verification: {p}"
            for p in real_machine_problems(body, changed, code_sha)
        ),
        *(f"Screenshots: {p}" for p in screenshot_problems(body, changed, ui_sha)),
        *(f"RFC status: {p}" for p in rfc_problems(body, rfcs)),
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
