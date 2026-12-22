"""Explain a local_review.py parity failure caused by running another release's copy.

local_review.py re-exports ``stale_copy_hint`` and ``_read_text``, which stay its import
path. ``host`` is local_review.py's globals read at call time, so a test that
patches ``local_review.run`` or ``local_review.__file__`` reaches this code too.
"""

import os
import posixpath
from typing import Any, Optional


def read_text(path: str) -> Optional[str]:
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            return handle.read()
    except OSError:
        return None


def stale_copy_hint(
    host: Any, worktree: str, base_sha: str, base_ref: str, extra: Any = ()
) -> Optional[list[str]]:
    """Explain a parity failure caused by running an out-of-date copy of this script.

    The workflows are read from the base commit, but the script that parses
    them is whichever copy the caller ran - usually the installed skill. When
    the base changes a workflow and the extractor together, an install from
    before that commit fails parity against a base its own extractor already
    handles. Returns the lines that say so and name the commands that run the
    base commit's copy - creating the empty private directory those commands
    check the base out into - or None, creating nothing, when the running copy matches the base commit's
    copy (the extractor really is behind its workflows), when the base has no
    copy at ``SKILL_REPO_DIR`` (another repository), or when the running copy
    IS the checkout's copy (the branch under review is changing the extractor).
    """
    relpath = posixpath.join(*host._SCRIPT_PARTS)
    # cat-file, not show: `git show <rev>:<path>` also stats the argument as a
    # filename, which fails with "Filename too long" on Windows for a deep
    # worktree, and that error would read as "no copy at the base". One read, so
    # one process: a batch reader would start as many.
    rc, base_text, _ = host.run(
        ["git", "cat-file", "blob", "{}:{}".format(base_sha, relpath)], cwd=worktree
    )
    if rc != 0 or not base_text:
        return None
    running = os.path.abspath(host.__file__)
    running_text = read_text(running)
    if running_text is None or running_text == base_text:
        return None
    checkout_copy = os.path.join(worktree, *host._SCRIPT_PARTS)
    if os.path.exists(checkout_copy) and os.path.samefile(running, checkout_copy):
        return None
    forwarded, dropped = host._quoting.forwardable(list(extra), base_text)
    note = (
        ["The base copy takes no {}, so its briefs run without it.".format(" or ".join(dropped))]
        if dropped
        else []
    )
    commands = host._quoting.base_copy_commands(
        worktree,
        base_sha,
        host._SCRIPT_PARTS[-1],
        ["--worktree", worktree, "--base", base_ref, *forwarded],
    )
    return (
        [
            "The local_review.py running here ({}) is not the base commit's copy "
            "({} at {}). The workflows come from the base commit, so a copy from "
            "another release can fail parity on a shape the base's own copy "
            "handles.".format(running, relpath, base_sha[:12]),
            "Run the base commit's copy instead:",
        ]
        + host._shell_lines(commands, windows=os.name == "nt")
        + note
        + [
            "If the installed skill is older than the base, update Kiro Crew to bring "
            "it up to date. Do not fall back to the hand-written charters for this "
            "failure.",
        ]
    )
