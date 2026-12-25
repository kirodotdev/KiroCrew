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

An install for the current user only goes under ``%LOCALAPPDATA%\\Programs\\Git``.
That folder is user-writable, so ``trusted_git_bin`` never answers with it and it is
never put on ``PATH``, where a lookup of any other program would search it too. The
registry's git spawns run that ``git.exe`` by its absolute path (:func:`per_user_git`).
"""

from __future__ import annotations

import logging
import os
import shutil
import sys
from typing import Any

from kiro_crew import env_node_windows
from kiro_crew.platform_compat_trust import trusted_git_bin
from kiro_crew.program_resolution import VIA_NOT_FOUND, path_via, resolution_record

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


def per_user_git(platform: str | None = None) -> str | None:
    """The absolute ``git.exe`` of a Git for Windows installed for the current user only.

    ``None`` off Windows. For the registry's git spawns, after their own lookup misses.
    """
    if (sys.platform if platform is None else platform) != "win32":
        return None
    local = env_node_windows.roots(os.path.expanduser("~"), None)["localappdata"]
    git = os.path.join(local, "Programs", "Git", "cmd", "git.exe")
    return git if os.path.isfile(git) else None


def git_on_path(platform: str | None = None) -> bool:
    """Whether the registry has a ``git`` to run: on ``PATH``, or by the Windows lookup.

    On Windows a miss asks :func:`~kiro_crew.platform_compat_trust.trusted_git_bin`,
    the one trusted Git for Windows resolver, and puts the folder of its hit at the
    front of ``PATH``; when that misses too, it asks :func:`per_user_git` and leaves
    ``PATH`` alone. Each answer logs which git that is, and where it came from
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
        own = per_user_git(platform)
        via = "per_user_install" if own else VIA_NOT_FOUND
        logger.info("registry git %s", resolution_record("git", own, via))
        return own is not None
    os.environ["PATH"] = os.path.dirname(git) + os.pathsep + os.environ.get("PATH", "")
    # No path value: CodeQL reads any trusted_* answer as a secret. The next
    # call finds this git on PATH and logs its file.
    logger.info(
        "registry git resolved program: command=git via=trusted_git_bin; "
        "its folder was added to the front of PATH"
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
