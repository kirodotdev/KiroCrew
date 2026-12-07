r"""Compare two paths the way Windows names them, for test fakes and asserts.

On Windows ``platform_compat.rmtree_force`` hands ``shutil.rmtree`` (and the
``os`` calls its error hook makes) the extended-length spelling of the tree,
``\\?\C:\...``, and ``Path.resolve()`` can return that spelling too. A fake that
checks ``Path(path) == tree`` never matches it, so the fake does nothing and the
test fails on Windows alone. :func:`same_path` folds the prefix and the case
before it compares, and is plain equality of the two spellings on POSIX.

    from path_identity import same_path
"""

from __future__ import annotations

import os

from kiro_crew.platform_compat import strip_extended_length_prefix


def _key(path: str | os.PathLike[str]) -> str:
    return os.path.normcase(strip_extended_length_prefix(os.fspath(path)))


def same_path(a: str | os.PathLike[str], b: str | os.PathLike[str]) -> bool:
    r"""Whether *a* and *b* name the same path, ignoring ``\\?\`` and Windows case.

    The fold is lexical: no side is resolved, so a link still differs from its
    target.
    """
    return _key(a) == _key(b)
