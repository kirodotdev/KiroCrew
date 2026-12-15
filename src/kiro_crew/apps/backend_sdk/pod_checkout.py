"""The build checks ``pod up`` makes, for a checkout the caller names (seam level 100).

``pod up`` boots a Kiro Crew checkout only when its venv and its dashboard bundle were
built from the checkout's current inputs. :func:`pod_checkout_has_venv` and
:func:`pod_checkout_has_dist` answer those two questions for any checkout the caller
names, a worktree no pod runs from included. They are ``kiro_crew.pod.provision.has_venv``
and ``kiro_crew.pod.provision.has_dist``, looked up at call time, so each answer is the
one ``pod up``, ``pod status --json`` (its ``build``) and ``pod ls --json`` (its
``provisioned``) compute, and a later fix to either check reaches the caller with the
wheel.

These two checkout reads are not a pod API. They take no pod name, unit, token or
mutex, and they start, stop or read no pod. Each reads files in the checkout and in its
git directory, and runs git from the fixed system folders (``trusted_git_bin``) under
the gateway's hardened git environment, in the calling process, at that process's own
confinement. Both block on git, so call them off the event loop. Neither writes a
Security Event Log row.
"""

from __future__ import annotations

import os
from pathlib import Path

__all__ = ["pod_checkout_has_dist", "pod_checkout_has_venv"]


def _checked_checkout(checkout: object) -> Path:
    """*checkout* as a ``Path``: a ``str`` or ``os.PathLike[str]``, not empty, with no NUL."""
    if not isinstance(checkout, (str, os.PathLike)):
        raise TypeError(f"checkout must be a str or a path, not {type(checkout).__name__}")
    path = os.fspath(checkout)
    if not isinstance(path, str):
        raise TypeError("checkout must be a str or os.PathLike[str] path")
    if not path or "\x00" in path:
        raise ValueError("checkout must be a non-empty path with no NUL")
    return Path(path)


def pod_checkout_has_venv(checkout: str | os.PathLike[str], *, require_stamp: bool = True) -> bool:
    """Whether *checkout*'s venv is built as ``pod up`` requires it (level 100).

    ``kiro_crew.pod.provision.has_venv``, looked up at call time. ``True`` when the
    venv's ``kirocrew`` program is present and executable and, with *require_stamp* (the
    default), was built from the ``pyproject.toml`` and ``setup.cfg`` at the checkout's
    ``HEAD``. When either side of that comparison cannot be read (not a git checkout, no
    trusted git, an input not tracked at ``HEAD``) the answer is the presence check
    alone. ``require_stamp=False`` asks the presence check alone, for a checkout whose
    venv another build made, which provisioning never stamps.

    *checkout* is a ``str`` or a path, and *require_stamp* a ``bool``; any other value
    raises ``TypeError``, and an empty path or one holding NUL raises ``ValueError``,
    before anything is read. An ``OSError`` the check lets out reaches the caller. It
    runs up to three git commands, each bounded at 10 seconds, so call it off the event
    loop.
    """
    path = _checked_checkout(checkout)
    if type(require_stamp) is not bool:
        raise TypeError("require_stamp must be a bool")
    from kiro_crew.pod import provision

    return provision.has_venv(path, require_stamp=require_stamp)


def pod_checkout_has_dist(checkout: str | os.PathLike[str]) -> bool:
    """Whether *checkout*'s dashboard bundle is built as ``pod up`` requires it (level 100).

    ``kiro_crew.pod.provision.has_dist``, looked up at call time. ``True`` when the
    checkout's ``src/kiro_crew/static/dist`` is a directory whose build record names the
    ``website/`` tree at the checkout's ``HEAD``. When either side cannot be read (no
    build record, no trusted git, not a git checkout) the answer is the presence check
    alone.

    *checkout* is a ``str`` or a path; any other value raises ``TypeError``, and an empty
    path or one holding NUL raises ``ValueError``, before anything is read. An
    ``OSError`` the check lets out reaches the caller. It runs one git command, bounded
    at 10 seconds, so call it off the event loop.
    """
    path = _checked_checkout(checkout)
    from kiro_crew.pod import provision

    return provision.has_dist(path)
