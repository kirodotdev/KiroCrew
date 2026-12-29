"""The git config pinned on each git call whose output the package parses.

Its own module so a reader of git output (the file panel, the project tree, the
update check, ``git diff --no-index``) imports it without the update seam.
"""

from __future__ import annotations

#: Config that changes what git prints, pinned on each git call whose output is
#: parsed. The same set as ``scripts/git_names.SAFE_CONFIG`` (a test keeps the copies
#: equal); this package cannot import the repository's scripts.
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
_PATCH_COMMANDS = frozenset({"diff", "log", "show", "diff-tree", "diff-index", "diff-files"})


def git_output_args(*args: str) -> list[str]:
    """``-c`` for each ``GIT_OUTPUT_CONFIG`` entry, then *args*, with no external diff
    or text converter when *args* is a patch subcommand."""
    words = list(args)
    if words and words[0] in _PATCH_COMMANDS:
        words[1:1] = ["--no-ext-diff", "--no-textconv"]
    return [part for setting in GIT_OUTPUT_CONFIG for part in ("-c", setting)] + words
