"""Sensitive-path checks: the gate every gateway file surface asks first.

Each answers from the gateway's own sensitive-location list (credential homes, the
governance ceiling under the data home, any ``KIROCREW_HOME`` re-anchoring), with
its symlink and case-fold hardening. A ``True`` from the read gates means refuse: never
read, write, stage or sweep the path; a ``True`` from :func:`is_sensitive_write_path`
means never write it.
"""

from __future__ import annotations

from kiro_crew import constants, security

#: Credential directory names (``.ssh``, ``.aws`` and the like) refused as a path
#: COMPONENT at any depth of a folder the person picks (seam level 17). Wider than
#: :func:`is_sensitive_path`, which anchors these under the home directory; use it
#: on top of that check, never instead of it. Bound from the gateway's own
#: ``security.DENIED_ROOT_PARTS``, a ``frozenset``, so a name the gateway adds
#: later reaches the app with the wheel.
DENIED_ROOT_PARTS: frozenset[str] = security.DENIED_ROOT_PARTS

#: The lowercase stems Windows reserves as device names (``con``, ``prn``, ``aux``,
#: ``nul``, ``com1``-``com9``, ``lpt1``-``lpt9``) in any directory and with any
#: extension, so a file or folder named after one cannot be created there (seam level
#: 21). Lowercase a name's stem before testing it. Bound from the gateway's own
#: ``constants.WINDOWS_DEVICE_STEMS``, the one set every identifier the gateway turns
#: into a path component is refused against.
WINDOWS_DEVICE_STEMS: frozenset[str] = constants.WINDOWS_DEVICE_STEMS


def is_sensitive_path(path: str) -> bool:
    """Whether *path* lies inside a location the gateway refuses to read or write.

    The decision is ``kiro_crew.security.is_sensitive_path``'s; a check that could
    not be completed answers ``True`` there, so a caller that only holds this
    boolean refuses fail-closed.
    """
    return bool(security.is_sensitive_path(path))


def is_sensitive_write_path(path: str) -> bool:
    """Whether *path* must not be written, though it may be readable (seam level 60).

    The decision is ``kiro_crew.security.is_sensitive_write_path``'s, the gate the
    agent's file-edit tool asks: everything :func:`is_sensitive_path` refuses, plus
    the runtime config files that stay readable but are never written by tooling
    (the data home's ``config.json`` and the other write-protected rows). Ask it
    before you create or overwrite a file whose path came from outside your app. A
    ``True`` means refuse the write.
    """
    return bool(security.is_sensitive_write_path(path))


def contains_sensitive_path(directory: str) -> bool:
    """Whether a sensitive location lies UNDER *directory*.

    The reverse direction of :func:`is_sensitive_path`, for a bulk operation
    rooted at *directory* (a ``git add -A``, an archive, a recursive copy): a root
    that is an ancestor of a credential store would sweep it in even though the
    root itself is not sensitive.
    """
    return bool(security.path_contains_sensitive(directory))
