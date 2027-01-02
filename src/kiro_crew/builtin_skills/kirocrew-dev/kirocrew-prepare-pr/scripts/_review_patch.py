"""The diff a local review lane reads, written by the program that writes CI's.

Every review workflow builds its patch with the target branch tip's own
``.github/scripts/review_diff.py``, which leaves one line in place of the body of a
deleted file, a media file or a catalog hunk that only removes keys. This runs the same
copy of that program, never the checkout's: the reviewed change may edit that one. A tip
without the program gets git's own patch, as in CI.

The program starts ``git`` by its bare name and trusts the machine's settings, which CI
controls and a person's machine does not. So its ``subprocess`` is ``_VettedGit`` here.
"""

from __future__ import annotations

import os
import subprocess
import sys
import types
from typing import Any, Callable

_Run = Callable[..., "tuple[int, str, str]"]

BUILDER = ".github/scripts/review_diff.py"

#: Git's defaults for the settings that change a patch and that ``git_output``, which
#: serves every parsed git call, leaves alone. Some of them can hide a text change.
_PATCH_CONFIG = (
    "core.abbrev=auto",
    "core.attributesFile=/dev/null",
    "core.bigFileThreshold=512m",
    "core.ignoreCase=false",
    "diff.default.binary=auto",
    "diff.orderFile=/dev/null",
    "diff.submodule=short",
)


class _VettedGit:
    """What the builder uses of ``subprocess``, with git found on PATH's absolute entries
    and the settings that change a patch pinned to git's defaults."""

    PIPE = subprocess.PIPE
    DEVNULL = subprocess.DEVNULL

    def __init__(self, tools: Any) -> None:
        self._tools = tools

    def run(self, argv: "list[str]", **options: Any) -> "subprocess.CompletedProcess[bytes]":
        # ``~0`` is the same commit, and ``resolve`` refuses a ``^`` to a ``git.cmd``.
        words = [word.replace("^{commit}", "~0") for word in argv[1:]]
        # ``git_output`` reads the subcommand from the first word.
        lead = [words.pop(0)] if words and words[0].startswith("--attr-source=") else []
        pinned = self._tools.git_output(["git", *words])
        lead += [part for setting in _PATCH_CONFIG for part in ("-c", setting)]
        vetted, refused = self._tools.resolve(["git", *lead, *pinned[1:]])
        if refused:
            print(refused[2], file=sys.stderr)
            return subprocess.CompletedProcess(argv, refused[0], b"")
        options["env"] = {
            **self._tools.git_output_env(os.environ),
            "GIT_ATTR_NOSYSTEM": "1",
            "GIT_NO_REPLACE_OBJECTS": "1",
        }
        return subprocess.run(vetted, **options)


def review_diff(
    run: _Run, tools: Any, worktree: str, merge_base: str, head_sha: str, base_ref: str = ""
) -> "tuple[int, bytes, str]":
    """``(rc, patch, error)`` for ``<merge_base>..<head_sha>``, the patch as git's bytes.

    The builder and the attributes come from the tip of ``base_ref``, the target branch;
    from the merge base when it is unset or does not resolve.
    """
    span = "{}..{}".format(merge_base, head_sha)
    base_sha = merge_base
    if base_ref:
        rc, tip, _ = run(["git", "rev-parse", "--verify", "-q", base_ref], cwd=worktree)
        base_sha = tip.strip() if rc == 0 and tip.strip() else merge_base
    git = _VettedGit(tools)

    def read(*args: str) -> "tuple[int, bytes, str]":
        done = git.run(["git", *args], cwd=worktree, capture_output=True)
        return done.returncode, done.stdout, (done.stderr or b"").decode("utf-8", "replace")

    rc, listed, errtext = read("ls-tree", "-z", "--name-only", base_sha, "--", BUILDER)
    if rc != 0:
        return rc, b"", errtext
    if not listed:
        drawn = read("--attr-source=" + base_sha, "diff", "--no-color", span)
        return drawn if drawn[0] == 0 else read("diff", "--no-color", span, "--text")
    rc, source, errtext = read("show", "{}:{}".format(base_sha, BUILDER))
    if rc != 0:
        return rc, b"", errtext
    builder = types.ModuleType("review_diff")
    try:
        # nosemgrep: python.lang.security.audit.exec-detected.exec-detected -- the target branch tip's own file, as CI runs it
        exec(compile(source, BUILDER, "exec"), builder.__dict__)
        setattr(builder, "subprocess", git)
        return 0, builder.build(span, base_sha, cwd=worktree), ""
    except Exception as exc:  # another version's program: any failure is a failed patch
        return 1, b"", "{} at {}: {!r}".format(BUILDER, base_sha[:12], exc)
