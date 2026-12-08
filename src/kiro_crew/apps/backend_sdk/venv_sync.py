"""Pull and build: the gateway's own reads for syncing a checkout (seam level 55).

An app that pulls a Kiro Crew checkout and rebuilds it (fetch, merge, then a
dependency install into that checkout's venv and a frontend build) asks the same
questions the gateway's own update paths ask before they touch a venv: which
console scripts a reinstall could not replace, where the venv imports the package
from, whether that venv serves the checkout at all, and whether this gateway is an
edition build whose dashboard a stock rebuild must not replace. Each answer here is
``kiro_crew.dep_sync``'s or ``kiro_crew.frontend``'s own function, looked up at
call time, so a check tightened later reaches the app with the wheel and nothing is
a copy.

Nothing here installs, builds or stages. :func:`dep_sync_module_path` names the
file the gateway imported the dependency sync from, so the app copies it before its
merge and runs the copy by path in its own sandboxed spawn, as the gateway's
``dep_sync`` contract asks of every caller; the module imports the standard library
only, so the copy needs no package context.
"""

from __future__ import annotations

from pathlib import Path

from kiro_crew import dep_sync

__all__ = [
    "dep_sync_module_path",
    "edition_configured",
    "installed_package_origin",
    "locked_console_scripts",
    "venv_not_mapped_to",
]


def locked_console_scripts(target_py: Path) -> list[str]:
    """The venv's ``kirocrew`` console scripts a reinstall cannot replace right now.

    ``kiro_crew.dep_sync.locked_console_scripts``, looked up at call time: on Windows,
    each ``kirocrew*.exe`` beside *target_py* that refuses a non-destructive ``r+b``
    open because a running process holds its image; ``[]`` on every other platform.
    A non-empty answer means ``pip install -e .`` would fail part way and leave the
    venv unable to import the package, so the caller syncs dependencies alone. It
    opens files: call it off the event loop.
    """
    return dep_sync.locked_console_scripts(target_py)


def installed_package_origin(target_py: Path) -> str | None:
    """Where *target_py*'s venv imports this project's package from, or ``None``.

    ``kiro_crew.dep_sync.installed_package_origin``, looked up at call time. It RUNS
    *target_py* once, isolated (``-I -X utf8``, in the interpreter's own directory),
    with a fixed probe that asks ``importlib.util.find_spec`` and imports nothing of
    the package, in the caller's own process: a spawned backend's probe runs inside
    that backend's sandbox. ``None`` when the package cannot be located or the
    interpreter cannot be run; read it as "cannot be shown to serve the checkout" and
    refuse. It also creates and removes one probe file in each of the venv's
    ``site-packages`` to learn whether this process can write them, which
    ``venv_not_mapped_to`` then answers. It blocks on a child: call it off the event
    loop.
    """
    return dep_sync.installed_package_origin(target_py)


def venv_not_mapped_to(origin: str | None, repo: Path) -> str | None:
    """Why the venv whose package resolves to *origin* cannot be shown to serve *repo*.

    ``kiro_crew.dep_sync.venv_not_mapped_to``, looked up at call time: ``None`` only
    when *origin* lies inside *repo* (both resolved and case-folded as the platform
    compares paths), and a sentence otherwise, *origin* ``None`` included. A
    dependency install into a venv that answers a sentence would change a runtime
    another checkout is served by, so the caller refuses the sync and shows it. A
    sentence is also the answer when this process could not write ``<repo>/.venv``'s
    ``site-packages`` at the last ``installed_package_origin`` probe of it (the sandbox
    keeps the gateway's own venv read-only to sandboxed children), so a sync that asks
    both before its fetch refuses then rather than failing at pip after the merge. It
    reads that answer from memory and writes nothing.
    """
    return dep_sync.venv_not_mapped_to(origin, repo)


def dep_sync_module_path() -> str:
    """The file the gateway imported ``kiro_crew.dep_sync`` from, as a path string.

    The dependency-only sync the gateway runs in place of ``pip install -e .`` when a
    console script is locked. Copy it to a fresh private folder BEFORE the merge, so
    the copy is the revision this process already parsed, and run the copy by path
    with the target venv's arguments (``<python> <copy> <repo> <target-python>``) in
    the app's own sandboxed spawn. It imports the standard library only, so the copy
    runs without the package around it; its exit status is ``0`` on success and
    non-zero on a refusal or a failed install. Reading the name opens nothing.
    """
    return dep_sync.__file__


def edition_configured() -> bool:
    """Whether this gateway runs an edition's dashboard rather than the stock one.

    ``kiro_crew.frontend.edition_configured``, looked up at call time: ``True`` when
    ``KIROCREW_EDITION_DIR`` is set, which the gateway passes to a spawned backend.
    A rebuild the app drives cannot recompose an edition, so on ``True`` it skips the
    frontend build and its staging rather than replace the edition's dashboard with a
    stock one. It reads the environment and nothing else.
    """
    from kiro_crew import frontend

    return frontend.edition_configured()
