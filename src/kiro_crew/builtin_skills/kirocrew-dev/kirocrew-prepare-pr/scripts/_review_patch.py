"""The diff a local review lane reads, with the attributes each review workflow reads.

Every review workflow renders its patch with the attributes of the target branch
tip (``pull_request.base.sha``): through that commit's
``.github/scripts/review_diff.py``, or ``git --attr-source=<base> diff`` (with
``--text --no-textconv --no-ext-diff`` on a git too old for that option). A plain
``git diff`` in the work tree reads the head's ``.gitattributes``, which the
reviewed change may edit, so it is not used. The base builder is not started
here: every git it would run goes through the caller's vetted runner instead, so
its deletion and media stubs are not mirrored (a known gap in
``references/local-review.md``).
"""

from __future__ import annotations

from typing import Callable

_Run = Callable[..., "tuple[int, str, str]"]


def review_diff(
    run: _Run, worktree: str, merge_base: str, head_sha: str, base_ref: str = ""
) -> tuple[int, str, str]:
    """``(rc, patch, stderr)`` for ``<merge_base>..<head_sha>``.

    The attributes come from the tip of ``base_ref``, the target branch; the merge
    base when it is unset or does not resolve.
    """
    span = "{}..{}".format(merge_base, head_sha)
    base_sha = merge_base
    if base_ref:
        rc, tip, _ = run(["git", "rev-parse", "--verify", "-q", base_ref], cwd=worktree)
        base_sha = tip.strip() if rc == 0 and tip.strip() else merge_base
    git_diff = ["git", "--attr-source=" + base_sha, "diff", "--no-color", span]
    rc, out, errtext = run(git_diff, cwd=worktree)
    if rc == 0:
        return rc, out, errtext
    text_diff = ["git", "diff", "--no-color", span, "--text", "--no-textconv", "--no-ext-diff"]
    return run(text_diff, cwd=worktree)
