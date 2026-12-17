#!/usr/bin/env python3
"""Does this run need Backend Lint & Type Check? Decided inside the job, not by `changes`.

`ci.yml`'s ``backend-lint`` starts with the run, beside ``changes`` (Detect changed
surface) rather than after it, because it is the last thing the heavy jobs wait on
and ``changes`` takes about 90 s. So the job answers its own scope question as its
first step, and every later step reads the answer. ``false`` ends the job green with
no lint step run, which is what ``lint-gate`` accepts from a lint job that did not
need to run.

The answer is ``false`` only on a pull request without ``ci-full-run``, and only for a
diff of one of the two kinds ``changes`` skips the lint for:

* **frontend-only:** every changed path is under ``website/`` or the ignored evidence
  tree ``temp-screenshots/``, and at least one is under ``website/``. That is the
  ``only_frontend`` rule of ``changes``' three buckets (``frontend``, ``meta`` and the
  catch-all ``backend``); ``test/test_backend_lint_scope.py`` holds these prefixes
  to that filter's patterns.
* **docs-only:** ``.github/scripts/docs_only.py``'s own ``classify``, the one rule
  every docs-only consumer asks.

Anything else is ``true``: a push, a merge group, a dispatch, a ``ci-full-run`` label,
a checkout that is not a two-parent merge commit, an empty or unreadable diff. Every
doubt runs the lint, so a slip here can only cost runner time, never a lint verdict.

The diff is the merge commit's change against its first parent: ``git diff
--no-renames --name-only HEAD^1 HEAD``. The job's depth-2 checkout always holds both
commits, so no fetch is needed. ``HEAD^1`` is the base branch commit the merge ref was
computed on, which its own push run linted; so when this diff touches nothing the
lint reads, the merge's lint verdict is that commit's. ``changes`` diffs from the
event's ``base.sha`` instead, which can be older than ``HEAD^1``; this list is then
the narrower one, and a base-branch commit that landed in between is not this pull
request's to lint again.

Usage: ``backend_lint_scope.py``, with ``EVENT_NAME`` and ``FULL_RUN`` in the
environment. It appends ``lint=true`` or ``lint=false`` to ``$GITHUB_OUTPUT`` and
prints the reason to the log. The reason names changed paths, so it never goes into
the output file, where a path could not forge a line but has no reader either.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

#: ``changes``' ``frontend`` bucket.
FRONTEND_PREFIX = "website/"
#: Evidence media every bucket ignores (``changes``' ``!temp-screenshots/**``).
IGNORED_PREFIX = "temp-screenshots/"


def _docs_only() -> Any:
    """The sibling ``docs_only.py``, reused rather than copied, loaded without bytecode."""
    path = Path(__file__).resolve().with_name("docs_only.py")
    spec = importlib.util.spec_from_file_location("docs_only", str(path))
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    keep = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = keep
    return module


#: Config that changes what git prints. The same set as ``scripts/git_names.SAFE_CONFIG``
#: (a test keeps the copies equal). A copy, so the job's first step loads nothing
#: from outside ``.github/scripts``.
GIT_OUTPUT_CONFIG = (
    "color.ui=never",
    "color.diff=never",
    "color.grep=never",
    "core.quotePath=true",
    "diff.noprefix=false",
    "diff.srcPrefix=a/",
    "diff.dstPrefix=b/",
    "diff.mnemonicPrefix=false",
    "diff.relative=false",
    "diff.context=3",
    "diff.ignoreSubmodules=none",
    "diff.interHunkContext=0",
    "diff.renames=true",
    "diff.renameLimit=1000",
    "diff.suppressBlankEmpty=false",
    "i18n.logOutputEncoding=UTF-8",
    "log.follow=false",
    "log.showSignature=false",
    "status.renames=true",
    "status.renameLimit=1000",
)
_PINNED = tuple(part for setting in GIT_OUTPUT_CONFIG for part in ("-c", setting))
#: Variables that point git at another repository, index or object store, as a hook
#: or launcher exports them for its own checkout; git here reads the one it runs in.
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


def changed_paths(cwd: str | None = None, env: Mapping[str, str] | None = None) -> list[str] | None:
    """What the merge commit at HEAD changes against its first parent, or None.

    Git runs in *cwd* with *env* (the process's own when None), less any variable
    that relocates the repository or traces into the stdout read.
    """
    child_env = {
        k: v
        for k, v in (os.environ if env is None else env).items()
        if k not in _RELOCATION_VARS and not k.startswith("GIT_TRACE")
    }
    try:
        for parent in ("HEAD^1", "HEAD^2"):
            known = subprocess.run(
                ["git", *_PINNED, "rev-parse", "--verify", "--quiet", f"{parent}^{{commit}}"],
                capture_output=True,
                timeout=30,
                check=False,
                cwd=cwd,
                env=child_env,
            )
            if known.returncode != 0:
                print(
                    f"{parent} is not in this checkout: HEAD is not a merge commit.",
                    file=sys.stderr,
                )
                return None
        # `-z` prints each name verbatim: line output C-quotes a name holding a quote,
        # a backslash, a control character or a non-ASCII byte. Bytes, decoded here:
        # text mode turns a CR inside a name into a newline.
        out = subprocess.run(
            ["git", *_PINNED, "diff", "--no-ext-diff", "--no-textconv", "--no-renames"]
            + ["--ignore-submodules=none", "--name-only", "-z", "HEAD^1", "HEAD"],
            capture_output=True,
            timeout=60,
            check=True,
            cwd=cwd,
            env=child_env,
        ).stdout.decode("utf-8")
    except subprocess.CalledProcessError as exc:
        reason = (exc.stderr or b"").decode("utf-8", "replace").strip()
        print(f"git diff failed: {reason}", file=sys.stderr)
        return None
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"git could not be run: {exc}", file=sys.stderr)
        return None
    return [name for name in out.split("\0") if name]


def frontend_only(paths: list[str]) -> bool:
    """``changes``' ``only_frontend``: website changed, and nothing outside it but evidence."""
    return any(p.startswith(FRONTEND_PREFIX) for p in paths) and all(
        p.startswith((FRONTEND_PREFIX, IGNORED_PREFIX)) for p in paths
    )


def decide(event_name: str, full_run: bool, paths: list[str] | None) -> tuple[bool, str]:
    """``(lint, reason)`` for one run."""
    if event_name != "pull_request":
        return True, f"a {event_name or 'unknown'} run always lints"
    if full_run:
        return True, "ci-full-run is set"
    if not paths:
        return True, "the diff is empty or could not be read"
    if frontend_only(paths):
        return False, "frontend-only diff"
    is_docs, why = _docs_only().classify(paths)
    if is_docs:
        return False, "docs-only diff"
    return True, why or "the diff can change a backend lint verdict"


def run(environ: Mapping[str, str], cwd: str | None = None) -> int:
    """The step: read the event from *environ*, diff in *cwd*, write ``lint=``."""
    event_name = environ.get("EVENT_NAME", "")
    full_run = environ.get("FULL_RUN", "") == "true"
    wants_diff = event_name == "pull_request" and not full_run
    paths = changed_paths(cwd, environ) if wants_diff else None
    lint, reason = decide(event_name, full_run, paths)
    target = environ.get("GITHUB_OUTPUT")
    if target:
        with open(target, "a", encoding="utf-8") as handle:
            handle.write(f"lint={'true' if lint else 'false'}\n")
    print(f"Backend Lint {'runs' if lint else 'is not needed'}: {reason}.")
    return 0


def main() -> int:
    return run(os.environ)


if __name__ == "__main__":
    sys.exit(main())
