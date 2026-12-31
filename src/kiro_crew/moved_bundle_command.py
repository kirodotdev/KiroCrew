"""Where a file of the desktop app's bundled runtime is after the app replaced it.

A universal macOS app updates onto its host's single-arch build, which renames
``backend-dist/kirocrew-backend-arm64`` to ``backend-dist/kirocrew-backend``. An MCP
server saved with the app's own ``python3.12`` then names a removed file.

``platform_compat.current_bundle_command`` is the entry point. It loads this module only
for a missing absolute path, so an MCP helper's start does not carry it. A gateway loads
it early (``late_imports``): an update can remove the files it runs from.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from kiro_crew.platform_compat_bundle import BUNDLED_BACKEND_DIST_DIRNAME
from kiro_crew.served_dist import SINGLE_ARCH_BACKEND_DIRNAME, UNIVERSAL_BACKEND_DIRNAMES


def moved_bundle_command(command: str) -> str:
    """The running runtime's copy of the missing absolute path *command*.

    Followed only when *command* sits in a runtime directory of THIS app's
    ``backend-dist`` and the running runtime holds an executable at the same relative
    path. Anything else comes back unchanged, so a missing command is still reported
    under the path that was saved. Reads the filesystem; never writes.
    """
    running = Path(sys.executable).resolve().parts
    if BUNDLED_BACKEND_DIST_DIRNAME not in running:
        return command
    at = running.index(BUNDLED_BACKEND_DIST_DIRNAME) + 1
    dist = Path(*running[:at])
    saved = Path(command)
    for parent in saved.parents:
        if parent.name == BUNDLED_BACKEND_DIST_DIRNAME:
            break
    else:
        return command
    payload, *inner = saved.relative_to(parent).parts
    if not inner or ".." in inner:
        return command
    if payload != SINGLE_ARCH_BACKEND_DIRNAME and payload not in UNIVERSAL_BACKEND_DIRNAMES:
        return command
    try:
        # By identity: a case-insensitive volume spells one directory several ways.
        if not os.path.samefile(parent, dist):
            return command
    except OSError:
        return command
    moved = dist.joinpath(running[at], *inner)
    return str(moved) if moved.is_file() and os.access(moved, os.X_OK) else command
