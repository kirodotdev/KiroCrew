"""Whether this host can run git, asked before a registry install or update starts.

Every registry row is fetched with git: the manifest prefetch, the clone and the
in-place update all spawn it. On a host without git each of those spawns would
fail deep in the checkout, and the user would read git's own failure (``git init
failed``) or a refusal that blames a healthy checkout, after an update has
stopped the app's backend. Asking once, up front, gives one plain sentence and a
``git_unavailable`` code instead, and leaves the app untouched.

The question is the same resolver every registry git spawn uses
(``trusted_git_bin``): an absolute git from fixed system directories and, on
Windows, Git for Windows' install folders. A git reachable only through ``PATH``
is not one the pipeline would run, so it does not count.
"""

from __future__ import annotations

import shutil
import sys
from typing import Any

from kiro_crew.platform_compat_trust import trusted_git_bin

GIT_UNAVAILABLE_CODE = "git_unavailable"

GIT_UNAVAILABLE_ERROR = (
    "Installing or updating an App Store app needs git, which is not installed "
    "on this machine. Install git and retry."
)

GIT_UNTRUSTED_ERROR = (
    "Installing or updating an App Store app needs a git in a system folder "
    "(such as /usr/bin, or Git for Windows in Program Files). The git on this "
    "machine is somewhere else, so it is not used. Install git there and retry."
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


def git_on_path() -> bool:
    """Whether the git every registry spawn runs exists on this host.

    The pipeline runs :func:`~kiro_crew.platform_compat_trust.trusted_git_bin`, an
    absolute git from fixed system directories (plus Git for Windows' install
    folders), never whatever ``PATH`` names. Asking that same resolver keeps the
    preflight from passing on a git the spawn then refuses.
    """
    return trusted_git_bin() is not None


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
        "error": GIT_UNTRUSTED_ERROR if shutil.which("git") else GIT_UNAVAILABLE_ERROR,
        "downloadUrl": git_download_url(),
    }
