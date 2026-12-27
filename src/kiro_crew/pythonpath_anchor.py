"""Make this process's ``PYTHONPATH`` name the same folders from any directory.

A source checkout run as ``PYTHONPATH=src`` with no installed copy starts children that
must import ``kiro_crew`` too, and several start in another directory: the restarted
gateway and the detached restart in the home directory, an app backend in the app's
folder. There ``src`` names nothing and the child exits ``No module named kiro_crew``.
Both CLI entry points call :func:`anchor_pythonpath` before anything changes directory
or spawns, so every descendant inherits absolute entries and no spawn site has to
remember to.

Stdlib only: the console entry point runs this before dependencies are known to exist.
"""

from __future__ import annotations

import os


def anchor_pythonpath() -> None:
    """Join each relative ``PYTHONPATH`` entry to the working directory, in ``os.environ``.

    An empty entry, which means the working directory, becomes that directory. Left
    alone when there is no ``PYTHONPATH`` or the working directory cannot be read.
    """
    raw = os.environ.get("PYTHONPATH")
    if not raw:
        return
    try:
        root = os.getcwd()
    except OSError:
        return
    os.environ["PYTHONPATH"] = os.pathsep.join(
        entry if os.path.isabs(entry) else os.path.join(root, entry) if entry else root
        for entry in raw.split(os.pathsep)
    )
