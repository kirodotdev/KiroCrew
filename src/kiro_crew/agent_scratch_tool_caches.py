"""Tool caches the scratch quarantine drops: a tool refills them on demand.

``agent_scratch`` keeps a dead tree that holds a repository in its quarantine,
minus what tools rebuild. Beside the names it knows and native build output
(:mod:`agent_scratch_build_output`), these caches go too:

* npm's content cache: a ``_cacache`` holding a real ``content-v2`` or
  ``index-v5`` (it sits in ``~/.npm`` or any ``npm-cache``);
* Node's compile cache, by its name alone, ``node-compile-cache``;
* any directory holding a ``CACHEDIR.TAG`` file that starts with the
  cache-directory tagging convention's signature, as cargo, pip, ccache and
  others write it, unless it is also a venv (a regular ``pyvenv.cfg``): a venv
  stays judged by the repositories below it.

Directories are read with ``lstat``, so a link or junction never makes a
match. The tag is the one file ever opened: a regular file of at least the
signature's size, opened without following a link and without blocking, and
only the signature's bytes are read.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

from kiro_crew.agent_scratch_build_output import is_plain_dir, native_build_output

_NPM_CACHE = "_cacache"
_NPM_CACHE_ENTRIES = ("content-v2", "index-v5")
_NODE_COMPILE_CACHE = "node-compile-cache"
_CACHEDIR_TAG = "CACHEDIR.TAG"
_CACHEDIR_SIGNATURE = b"Signature: 8a477f597d28d172789f06886806bc55"
_VENV_MARKER = "pyvenv.cfg"
_TAG_OPEN_FLAGS = (
    os.O_RDONLY
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_NONBLOCK", 0)
    | getattr(os, "O_BINARY", 0)
)


def rebuilt_output(path: Path) -> bool:
    """Whether the plain directory *path* is native build output or a tool cache."""
    return native_build_output(path) or tool_cache(path)


def tool_cache(path: Path) -> bool:
    """Whether the plain directory *path* is a tool cache (see the module docstring)."""
    if path.name == _NODE_COMPILE_CACHE:
        return True
    if path.name == _NPM_CACHE and any(is_plain_dir(path / n) for n in _NPM_CACHE_ENTRIES):
        return True
    # A venv is judged by the repositories below it, so a tag never wins over it.
    return not _is_regular_file(path / _VENV_MARKER) and _has_cachedir_tag(path)


def _is_regular_file(path: Path) -> bool:
    """A regular file, read with ``lstat``: a link named like one is not."""
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


def _has_cachedir_tag(path: Path) -> bool:
    """Whether *path* holds a regular ``CACHEDIR.TAG`` that starts with the signature."""
    tag = path / _CACHEDIR_TAG
    try:
        before = os.lstat(tag)
    except OSError:
        return False
    if not stat.S_ISREG(before.st_mode) or before.st_size < len(_CACHEDIR_SIGNATURE):
        return False
    try:
        fd = os.open(tag, _TAG_OPEN_FLAGS)
    except OSError:
        return False
    try:
        info = os.fstat(fd)
        # The file opened must be the one judged: a swap between the two is refused.
        if not stat.S_ISREG(info.st_mode) or info.st_ino != before.st_ino:
            return False
        return os.read(fd, len(_CACHEDIR_SIGNATURE)) == _CACHEDIR_SIGNATURE
    except OSError:
        return False
    finally:
        os.close(fd)
