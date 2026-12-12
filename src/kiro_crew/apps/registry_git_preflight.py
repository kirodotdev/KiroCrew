"""Whether this host can run git, asked before a registry install or update starts.

Every registry row is fetched with git: the manifest prefetch, the clone and the
in-place update all spawn it. On a host without git each of those spawns would
fail deep in the checkout, and the user would read git's own failure (``git init
failed``) or a refusal that blames a healthy checkout, after an update has
stopped the app's backend. Asking once, up front, gives one plain sentence and a
``git_unavailable`` code instead, and leaves the app untouched.

The question is the same ``shutil.which("git")`` lookup the former built-in
adoption asks before it chooses between a git fetch and the pin archive, over
the same ``PATH`` every registry git spawn inherits.

On Windows that ``PATH`` is the one the gateway started with, and installing
Git for Windows only changes the PATH stored for new processes. So a miss there
also looks in Git for Windows' fixed install folders, and a hit is put at the front of
this process's ``PATH``: the refusal's Retry then finds the git the user just
installed, and every later spawn resolves the same one.
"""

from __future__ import annotations

import logging
import os
import shutil
import sys
from typing import Any

from kiro_crew.platform_compat_trust import trusted_git_bin
from kiro_crew.program_resolution import (
    VIA_NOT_FOUND,
    home_collapsed,
    path_via,
    resolution_record,
)

logger = logging.getLogger(__name__)

GIT_UNAVAILABLE_CODE = "git_unavailable"

GIT_UNAVAILABLE_ERROR = (
    "Installing or updating an App Store app needs git, which is not installed "
    "on this machine. Install git and retry."
)

_GIT_DOWNLOAD_PAGE = "https://git-scm.com/downloads/"


def git_download_url(platform: str | None = None) -> str:
    """git's official download page for the gateway host's OS.

    The gateway host is the machine that needs git, which is not always the
    machine the browser runs on, so the page is chosen here, not by the client.
    """
    platform = sys.platform if platform is None else platform
    if platform.startswith("win"):
        return _GIT_DOWNLOAD_PAGE + "win"
    if platform == "darwin":
        return _GIT_DOWNLOAD_PAGE + "mac"
    return _GIT_DOWNLOAD_PAGE + "linux"


def git_on_path(platform: str | None = None) -> bool:
    """Whether ``git`` resolves on this process's ``PATH``, after the Windows lookup.

    On Windows a miss asks :func:`~kiro_crew.platform_compat_trust.trusted_git_bin`,
    the one Git for Windows resolver, and puts the folder of its hit at the
    front of ``PATH``. Each answer logs which git that is, and where it came from
    (:mod:`kiro_crew.program_resolution`).
    """
    found = shutil.which("git")
    if found is not None:
        via = path_via("git", found, os.environ.get("PATH", ""))
        logger.info("registry git %s", resolution_record("git", found, via))
        return True
    if (sys.platform if platform is None else platform) != "win32":
        logger.info("registry git %s", resolution_record("git", None, VIA_NOT_FOUND))
        return False
    git = trusted_git_bin()
    if git is None:
        logger.info("registry git %s", resolution_record("git", None, VIA_NOT_FOUND))
        return False
    os.environ["PATH"] = os.path.dirname(git) + os.pathsep + os.environ.get("PATH", "")
    # Read back from PATH, not from ``git``: CodeQL's name heuristic takes any
    # trusted_* answer for a secret. Git for Windows installs ``git.exe`` there.
    folder = os.environ["PATH"].split(os.pathsep, 1)[0]
    found = shutil.which("git", path=folder) or os.path.join(folder, "git.exe")
    logger.info(
        "registry git %s; added %s to the front of PATH",
        resolution_record("git", found, "trusted_git_bin"),
        home_collapsed(folder),
    )
    return True


def git_unavailable_refusal(name: str) -> dict[str, Any] | None:
    """The refusal for a registry install or update of *name* when git is missing.

    ``None`` when ``git`` resolves (:func:`git_on_path`). Otherwise the result dict both
    ``install_from_registry`` and the update route return, with the human
    sentence in ``error`` (the install banner renders it), the machine slug
    in ``code``, and git's download page for this host in ``downloadUrl`` (the
    banner links it beside an in-place Retry).
    """
    if git_on_path():
        return None
    return {
        "ok": False,
        "name": name,
        "code": GIT_UNAVAILABLE_CODE,
        "error": GIT_UNAVAILABLE_ERROR,
        "downloadUrl": git_download_url(),
    }
