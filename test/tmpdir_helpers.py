"""Base directory for fixtures that need a SHORT, low-entropy temp dir.

Three independent constraints push a handful of fixtures off ``tmp_path``:

- a filesystem path that ends up asserted in message metadata must not trip
  ``redact_credentials()``, and a macOS ``tmp_path`` carries high-entropy
  directory ids that do;
- an ``AF_UNIX`` ``sun_path`` is capped at 104 bytes on macOS, which a
  ``tmp_path`` under xdist exceeds;
- a ``#!`` line ends its interpreter at the first whitespace, which a ``tmp_path``
  under a ``TMPDIR`` holding a space contains (:func:`whitespace_free_dir`).

``/tmp`` satisfies all three on POSIX. On Windows it is not a path at all: it resolves
against the current drive as ``<drive>\\tmp``, and ``mkdtemp`` does not create its
``dir`` argument, so the call raises ``FileNotFoundError`` unless something
unrelated happened to create that directory first. That made the Windows shards
pass or fail on runner state rather than on the code under test.

Windows therefore uses the platform temp base, which meets the first two: it has no
random path component, and ``AF_UNIX`` is not in play there. It need not meet the
third. Windows starts a program by its extension, but product code still reads ``#!``
lines there (``kirocrew_launcher._bin_is_usable`` judges a shebang script on every
platform), and that base sits under the user's profile folder, whose name can hold a
space. :func:`whitespace_free_dir` checks the root it is given for that reason.
"""

from __future__ import annotations

import os
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from kiro_crew import platform_compat

#: ``prefix=`` for every ``mkdtemp`` that takes :func:`short_tmp_base`.
#:
#: A short-rooted dir sits outside the per-test root the conftest floor pins, so a hygiene
#: probe cannot tell one from a test leaking into the host unless its name says whose it is.
#: The stdlib default name is what an accidental bare ``mkdtemp()`` also produces, so a probe
#: that sanctions it is blind to exactly the leaks it exists to catch; a per-fixture name
#: instead forces the probe to carry a list of invented prefixes, which is wrong the moment a
#: fixture is added.
#:
#: One prefix for all of them means one anchored stem in ``probe_plugin`` and
#: ``host_snapshot``, and nothing to keep in sync. Keep a label after it
#: (``kc-tmp-pod-``) to say which fixture: the stem matches the leading component.
SHORT_TMP_PREFIX = "kc-tmp-"

#: Published by the rootdir conftest's ``_install_short_tmp_root`` (see that docstring).
_SHORT_TMP_ROOT_ENV = "KIROCREW_TEST_SHORT_TMP_ROOT"


def short_tmp_base() -> str | None:
    """``dir=`` for ``mkdtemp``: this run's own short root when there is one.

    :data:`SHORT_TMP_PREFIX` answers WHOSE a short-rooted directory is -- the suite's, not a
    leak. The run-owned root answers the two questions a prefix cannot: WHICH RUN, and who
    removes it. Dropped straight into the shared ``/tmp``, a correctly-prefixed directory is
    still owned by no run -- the temp-residue guard's allow-list and the probe's sanctioned
    stems recognise ``kc-pytest-<user>-<pid>-``, so nothing attributes it to a session or
    reports it unremoved -- and on a host whose ``/tmp`` is reaped mid-session it can vanish
    under a running test. The rootdir conftest mints one short root per run under the platform
    temp root, carrying that stem, and publishes it here; the prefix still names each fixture's
    directory INSIDE it, so both ratchets in ``test_tmpdir_helpers.py`` keep applying.

    Falls back to the old behaviour when the variable is absent, so this helper still works
    outside a pytest run and in a checkout whose conftest predates the root.

    ``None`` makes ``mkdtemp`` fall back to ``tempfile.gettempdir()``, which exists by
    construction.
    """
    root = os.environ.get(_SHORT_TMP_ROOT_ENV)
    if root and os.path.isdir(root):
        return root
    return None if platform_compat.IS_WINDOWS else "/tmp"


def _holds_whitespace(path: str) -> bool:
    return any(char.isspace() for char in path)


@contextmanager
def whitespace_free_dir(tmp_path: Path) -> Iterator[Path]:
    """A directory whose paths a ``#!`` line can name: *tmp_path* unless it holds whitespace.

    The kernel ends a ``#!`` interpreter at the first space or tab and passes the rest of
    the line as one argument, and so do the shebang readers the callers test. Under a
    ``TMPDIR`` whose path holds a space, an interpreter planted in ``tmp_path`` therefore
    names a file no kernel would run, and the reader under test judges the path cut at
    the space instead of the planted file.

    Yields *tmp_path* itself when its path holds no whitespace. Otherwise yields a
    directory under :func:`short_tmp_base`, which the rootdir conftest creates under
    ``/tmp`` on POSIX rather than under ``TMPDIR``, resolved the way pytest resolves
    ``tmp_path`` (``/tmp`` is a symlink on macOS), and removes it on exit. When only the
    root's own spelling is free of whitespace (a Windows 8.3 short name for a profile whose
    name holds a space), the directory keeps that spelling; when both are long spellings, it
    takes the root's 8.3 alias from ``GetShortPathNameW``. When none of them is free of
    whitespace, or the root does not exist, it yields *tmp_path* after all: a test that
    needs the move then fails on its own assertion, by name, instead of being skipped.
    """
    if not _holds_whitespace(str(tmp_path)):
        yield tmp_path
        return
    base = short_tmp_base() or tempfile.gettempdir()
    if not os.path.isdir(base):
        yield tmp_path
        return
    resolved = os.path.realpath(base)
    parent = base if _holds_whitespace(resolved) else resolved
    if _holds_whitespace(parent):
        # Both spellings are long ones: ask Windows for the root's 8.3 alias ("" off it).
        parent = platform_compat.short_path_name(parent) or parent
    if _holds_whitespace(parent):
        yield tmp_path
        return
    with tempfile.TemporaryDirectory(
        prefix=SHORT_TMP_PREFIX + "shebang-", dir=parent, ignore_cleanup_errors=True
    ) as path:
        yield Path(path)
