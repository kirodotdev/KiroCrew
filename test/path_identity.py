r"""Compare two paths the way Windows names them, for test fakes and asserts.

On Windows ``platform_compat.rmtree_force`` hands ``shutil.rmtree`` (and the
``os`` calls its error hook makes) the extended-length spelling of the tree,
``\\?\C:\...``, and ``Path.resolve()`` can return that spelling too. A fake that
checks ``Path(path) == tree`` never matches it, so the fake does nothing and the
test fails on Windows alone. :func:`same_path` folds the prefix on Windows and
then compares as ``Path`` does; on POSIX it is ``Path(a) == Path(b)``.
:func:`lists_worktree` asks the same of ``git worktree list --porcelain`` output.

    from path_identity import lists_worktree, same_path
"""

from __future__ import annotations

import os
from pathlib import Path

from kiro_crew.platform_compat import strip_extended_length_prefix

_WORKTREE_LINE = "worktree "


def _key(path: str | os.PathLike[str]) -> Path:
    text = os.fspath(path)
    # The path flavour, as ``rmtree_force`` decides it: on POSIX ``\\?\`` is an
    # ordinary name.
    return Path(strip_extended_length_prefix(text) if os.name == "nt" else text)


def same_path(a: str | os.PathLike[str], b: str | os.PathLike[str]) -> bool:
    r"""Whether *a* and *b* name the same path once Windows' ``\\?\`` is folded off.

    Equality is ``Path`` equality, so Windows case and repeated separators are
    ignored as they are there. The fold is lexical: no side is resolved, so a
    link still differs from its target.
    """
    return _key(a) == _key(b)


def lists_worktree(porcelain: str, path: str | os.PathLike[str]) -> bool:
    """Whether ``git worktree list --porcelain`` output *porcelain* names *path*.

    git prints ``C:/...`` on Windows, so ``str(path) in porcelain`` is false there
    for a listed worktree; each ``worktree`` line is compared with :func:`same_path`.
    git ends each line with ``\\n`` and prints the path unquoted, so only ``\\n``
    splits: ``splitlines`` would also cut a path at a character such as U+2028.
    """
    return any(
        same_path(line[len(_WORKTREE_LINE) :], path)
        for line in porcelain.split("\n")
        if line.startswith(_WORKTREE_LINE)
    )
