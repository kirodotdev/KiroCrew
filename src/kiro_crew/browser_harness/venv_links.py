"""Making a venv on a data home that cannot hold symlinks (FAT, exFAT).

``python -m venv`` copies the interpreter when a link to it is refused, but on 64-bit
POSIX other than macOS it also links ``lib64`` to ``lib`` with no fallback, so it fails
there every time. It leaves a ``lib64`` that already exists alone, so a plain directory
of that name lets the same ``venv`` finish. The venv stays at its own sealed path.

A copied interpreter from a shared build can load ``libpython`` through its run path
``$ORIGIN/../lib``, which is the venv's own ``lib``, so that one library (the build's
``INSTSONAME``, from beside the base interpreter) is copied there, and copied again by
the in-place repair.

Used by the Browser Harness installer and the Strands environment job.
"""

from __future__ import annotations

import os
import stat
import sys
import tempfile
from pathlib import Path

from kiro_crew.owner_only_files import _is_link_unsupported

#: ``venv --clear``, with a plain ``lib64`` directory made after the clearing (with
#: ``--upgrade``, ``venv --upgrade`` with nothing cleared), and a shared build's own
#: ``libpython`` copied into ``lib`` before ``venv`` runs the new interpreter, staged
#: beside it and renamed over the old copy, so a process that has it loaded keeps
#: its own (a copy written in place would truncate it under that process). Like
#: ``--clear`` it keeps the venv directory itself. The venv path is the last argument.
_LINKLESS_VENV = """
import os, shutil, sys, sysconfig, venv
root = os.path.abspath(sys.argv[-1])
if "--upgrade" not in sys.argv:
    os.makedirs(root, exist_ok=True)
    venv.EnvBuilder().clear_directory(root)
    os.mkdir(os.path.join(root, "lib64"))
name = sysconfig.get_config_var("INSTSONAME") if sysconfig.get_config_var("Py_ENABLE_SHARED") else ""
base = os.path.dirname(os.path.dirname(os.path.realpath(sys._base_executable)))
shared = os.path.join(base, "lib", name or "")
if name and os.path.isfile(shared):
    lib = os.path.join(root, "lib")
    os.makedirs(lib, exist_ok=True)
    staged = os.path.join(lib, "." + name + ".tmp")
    shutil.copyfile(shared, staged)
    os.replace(staged, os.path.join(lib, name))
venv.main()
"""


def _venv_links_lib64() -> bool:
    """The condition under which the standard library's ``venv`` links ``lib64``."""
    return sys.maxsize > 2**32 and os.name == "posix" and sys.platform != "darwin"


def refuses_symlinks(directory: Path) -> bool:
    """Whether *directory*'s filesystem has no symlinks, by trying one in a temp folder.

    Only a refusal that names the missing feature counts; any other error (no write
    access, a full disk) is left for ``venv`` itself to report.
    """
    try:
        with tempfile.TemporaryDirectory(prefix=".link-probe-", dir=directory) as probe:
            os.symlink("lib", os.path.join(probe, "lib64"))
    except OSError as exc:
        return _is_link_unsupported(exc)
    return False


def fresh_venv_args(venv: Path) -> list[str]:
    """The interpreter arguments that make *venv* anew; options, then *venv*, follow.

    ``-m venv --clear``, except where the ``lib64`` link would be refused. Nothing is
    deleted here: the child empties *venv*, under the caller's timeout and stop. A path
    holding ``os.pathsep`` keeps ``--clear``: ``venv`` refuses it before emptying it,
    and the linkless child would empty it first.
    """
    if not _venv_links_lib64() or os.pathsep in os.path.abspath(venv):
        return ["-m", "venv", "--clear"]
    directory = venv
    while not directory.is_dir() and directory.parent != directory:
        directory = directory.parent
    if refuses_symlinks(directory):
        return ["-c", _LINKLESS_VENV]
    return ["-m", "venv", "--clear"]


def upgrade_venv_args(venv: Path) -> list[str]:
    """The interpreter arguments that repair *venv* in place; options, then *venv*, follow.

    ``-m venv --upgrade``, or for a venv of copies the linkless child with ``--upgrade``,
    so the copied ``libpython`` is refreshed with the interpreter. Read before the old
    copies are unlinked. A venv whose ``bin/python`` is already gone (a repair that
    failed part-way) is judged by its filesystem, so every retry refreshes it too.
    """
    if copied_interpreter(venv) or (
        _venv_links_lib64() and venv.is_dir() and refuses_symlinks(venv)
    ):
        return ["-c", _LINKLESS_VENV, "--upgrade"]
    return ["-m", "venv", "--upgrade"]


def copied_interpreter(venv: Path) -> bool:
    """Whether POSIX *venv*'s ``bin/python`` is a copy, not a link (a file read)."""
    try:
        return stat.S_ISREG(os.lstat(venv / "bin" / "python").st_mode)
    except OSError:
        return False


def copied_base_missing(venv: Path) -> bool:
    """Whether POSIX *venv* holds a copied interpreter whose base Python is gone.

    A linked ``bin/python`` dangles when its base is removed; a copy stays a file but
    cannot find its standard library. ``pyvenv.cfg`` names the resolved base as
    ``executable``, and the folder it was started from as ``home`` with its
    ``version``. The base is present when ``executable`` is a base interpreter that is
    a file, or when ``home`` holds a file (or a link that resolves) named
    ``python<major>.<minor>``; another minor in the same folder cannot run this venv's
    packages. An ``executable`` inside another venv (a gateway made with ``--copies``)
    stays a file after its base is removed, so it says nothing. Unreadable, or without
    ``home`` or ``version``: not missing.
    """
    if not copied_interpreter(venv):
        return False
    try:
        text = (venv / "pyvenv.cfg").read_text(encoding="utf-8")
    except (OSError, ValueError):
        return False
    config: dict[str, str] = {}
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep:
            config[key.strip()] = value.strip()
    home, minor = config.get("home", ""), ".".join(config.get("version", "").split(".")[:2])
    if not home or minor.count(".") != 1:
        return False
    executable = config.get("executable", "")
    try:
        base = Path(executable) if executable else None
        in_a_venv = base is not None and (base.parent.parent / "pyvenv.cfg").exists()
        if base is not None and not in_a_venv and base.is_file():
            return False
        return not (Path(home) / f"python{minor}").is_file()
    except (OSError, ValueError):
        return False
