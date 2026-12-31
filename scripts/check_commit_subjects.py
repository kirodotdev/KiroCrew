#!/usr/bin/env python3
"""check_commit_subjects.py -- PR Hygiene's commit-subject check, before the push.

CI's ``Check commit subjects`` step (``pr-hygiene.yml``) judges every commit since the
merge base and the PR title. A subject that breaks the rule costs a push to repair,
because a commit message is fixed by an amend. This runs the same check here.

Like CI it runs the BASE TIP's copy of ``.github/scripts/commit_subject_check.py``, so a
branch that edits the checker is held to the rule its pull request will be judged by.
The PR title is the head commit's subject, which is what a one-commit pull request uses.

Usage:  MERGE_BASE=<sha> python3 scripts/check_commit_subjects.py
        without MERGE_BASE, the merge base with origin/main; GITHUB_BASE_REF names
        another target branch, as in CI
Exit:   0 pass | 1 a subject breaks the rule | 2 git could not say, or no checker
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CHECKER = ".github/scripts/commit_subject_check.py"
BASE_TIP = "refs/remotes/origin/" + (os.environ.get("GITHUB_BASE_REF") or "main")


def _git(*args: str) -> str:
    done = subprocess.run(
        # A repository that signs commits prints a verification line per commit in a log.
        ["git", "-c", "log.showSignature=false", *args],
        cwd=ROOT,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
    )
    if done.returncode != 0:
        raise OSError("git {}: {}".format(args[0], done.stderr.strip()))
    return done.stdout


def _checker_source() -> str:
    if _git("ls-tree", "--name-only", BASE_TIP, "--", CHECKER).strip():
        return _git("show", "{}:{}".format(BASE_TIP, CHECKER))
    return (ROOT / CHECKER).read_text(encoding="utf-8")


def main() -> int:
    try:
        base = os.environ.get("MERGE_BASE") or _git("merge-base", "HEAD", BASE_TIP).strip()
        log = _git("log", "--no-merges", "--format=%H %s", base + "..HEAD")
        title = _git("log", "-1", "--format=%s").strip()
        source = _checker_source()
    except OSError as exc:
        print("check_commit_subjects: {}".format(exc), file=sys.stderr)
        return 2
    if not log.strip():
        print("No commit since the merge base; nothing to check.")
        return 0
    with tempfile.TemporaryDirectory() as tmp:
        checker, log_file = Path(tmp) / "commit_subject_check.py", Path(tmp) / "log"
        checker.write_text(source, encoding="utf-8")
        log_file.write_text(log, encoding="utf-8")
        return subprocess.run(
            [sys.executable, str(checker), str(log_file)],
            env={**os.environ, "PR_TITLE": title, "PYTHONIOENCODING": "utf-8"},
        ).returncode


if __name__ == "__main__":
    sys.exit(main())
