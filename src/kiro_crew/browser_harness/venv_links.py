"""Creating a venv on a data home that cannot hold symlinks (FAT, exFAT).

``python -m venv`` links the interpreter and copies it when the link is refused, but on
64-bit POSIX other than macOS it also links ``lib64`` to ``lib`` with no fallback, so it
fails there every time. It leaves a ``lib64`` that already exists alone, so an empty
directory of that name lets the same command finish. The venv stays where it always is,
under a sealed crew-home leaf: anywhere else a sandboxed process could rewrite the
interpreter the gateway runs. A platform library directory that is really ``lib64`` works
too, since ``site`` adds both.

Shared by the Browser Harness installer and the Strands environment job.
"""

from __future__ import annotations

import errno
import os
import stat
import sys
import tempfile
from pathlib import Path

#: What ``symlink()`` answers where the filesystem has no symlinks. Any other error
#: (a full disk, no write permission) is left for ``venv`` itself to report.
_NO_SYMLINK_ERRNOS = frozenset({errno.EPERM, errno.ENOSYS, errno.ENOTSUP, errno.EOPNOTSUPP})

#: ``venv --clear``, but with a plain ``lib64`` directory made after the clearing. Like
#: ``--clear``, it keeps the venv directory itself, which can be a mount point. A copied
#: interpreter can load ``libpython`` from ``../lib``, so that is copied before it runs.
_LINKLESS_VENV = """
import os, pathlib, shutil, sys, venv
root = sys.argv[-1]
os.makedirs(root, exist_ok=True)
venv.EnvBuilder().clear_directory(root)
os.mkdir(os.path.join(root, "lib64"))
os.mkdir(os.path.join(root, "lib"))
for shared in pathlib.Path(sys.base_prefix, "lib").glob("libpython*.so.*"):
    shutil.copyfile(shared, os.path.join(root, "lib", shared.name))
venv.main()
"""


def _venv_links_lib64() -> bool:
    """The condition under which the standard library's ``venv`` makes ``lib64`` a link."""
    return sys.maxsize > 2**32 and os.name == "posix" and sys.platform != "darwin"


def _refuses_symlinks(directory: Path) -> bool:
    """Whether *directory*'s filesystem has no symlinks, by trying to make one."""
    try:
        with tempfile.TemporaryDirectory(prefix=".link-probe-", dir=directory) as probe:
            os.symlink("lib", os.path.join(probe, "lib64"))
    except OSError as exc:
        return exc.errno in _NO_SYMLINK_ERRNOS
    return False


def fresh_venv_args(venv: Path) -> list[str]:
    """The interpreter arguments that make *venv* anew; more options, then *venv*, follow.

    ``-m venv --clear``, except where the ``lib64`` link would be refused. Nothing is
    deleted here: the child empties *venv*, under the caller's timeout and stop. A path
    holding ``os.pathsep`` keeps ``--clear``, as ``venv`` refuses it before emptying it.
    """
    directory = venv if venv.is_dir() else venv.parent
    if _venv_links_lib64() and os.pathsep not in str(venv) and _refuses_symlinks(directory):
        return ["-c", _LINKLESS_VENV]
    return ["-m", "venv", "--clear"]


def copied_python_base_missing(venv: Path) -> bool:
    """Whether a POSIX *venv* holds a COPY of an interpreter whose base Python is gone.

    A linked ``bin/python`` dangles when its base Python is removed; a copy stays a file
    but cannot start. ``pyvenv.cfg`` names the creating interpreter as ``executable``
    (links resolved; Python 3.10 writes none) and the base's folder as ``home``.
    Unreadable, or without ``home`` or ``version``: not missing.
    """
    try:
        # ``lstat``: a regular file here is a copy, and a link is not one.
        if not stat.S_ISREG(os.lstat(venv / "bin" / "python").st_mode):
            return False
        lines = (venv / "pyvenv.cfg").read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError):
        return False
    config = {key.strip(): value.strip() for key, _, value in (ln.partition("=") for ln in lines)}
    base = config.get("executable", "")
    # A gateway that is itself a copy is named here as its own ``bin/python``, which says
    # nothing about the base.
    is_gateway = os.path.isfile(Path(base).parent.parent / "pyvenv.cfg")
    home, version = config.get("home", ""), config.get("version", "")
    if not home or not version or (os.path.isfile(base) and not is_gateway):
        return False
    # ``home`` can still serve it: an upgrade in place moves the resolved path.
    return not os.path.isfile(os.path.join(home, "python" + version.rpartition(".")[0]))
