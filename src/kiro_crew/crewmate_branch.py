"""A crewmate branch's prefix, and the name cleaning a branch and a worktree folder share.

A leaf of :mod:`kiro_crew.crewmate_worktree`, which re-exports the public names:
config load reads ``agent.member_branch_prefix`` through :func:`coerce_branch_prefix`
in every process, and the worktree module is far larger than these few lines.
"""

from __future__ import annotations

import hashlib
import logging
import re

# The worktree module's logger: a bad prefix is reported under the name it always had.
logger = logging.getLogger("kiro_crew.crewmate_worktree")

#: Every crewmate branch starts with this unless ``agent.member_branch_prefix`` names another.
BRANCH_PREFIX = "crew/"

_NAME_STRIP_RE = re.compile(r"[^A-Za-z0-9._-]+")
_DOTS_RE = re.compile(r"\.{2,}")
#: Longest name segment kept as it is; a longer one is cut and keeps a digest of the whole.
_NAME_MAX = 40


def _name(text: str) -> str:
    """*text* as one safe path segment and legal git ref component, distinct per name.

    A name already safe and short is kept as it is. One the cleaning changed
    (``app+tools``, ``app.lock``, ``app..tools``) or cut keeps an 8-character
    digest of the whole, so two names never share a segment.
    """
    clean = _DOTS_RE.sub("-", _NAME_STRIP_RE.sub("-", text)).strip("-.")
    while clean.lower().endswith(".lock"):
        clean = clean[: -len(".lock")].rstrip("-.")
    clean = clean or "repo"
    if clean == text and len(clean) <= _NAME_MAX:
        return clean
    digest = hashlib.sha256(text.encode("utf-8", "surrogateescape")).hexdigest()[:8]
    return f"{clean[: _NAME_MAX - 9].rstrip('-.') or 'repo'}-{digest}"


def coerce_branch_prefix(value: object) -> str:
    """``agent.member_branch_prefix`` ending in ``/``; :data:`BRANCH_PREFIX` when unset or unusable.

    Every ``/``-separated part (one trailing ``/`` allowed) must be one :func:`_name`
    keeps as it is, so the branch is always a legal git name. Anything else is the
    default, with a warning.
    """
    if not isinstance(value, str) or not value:
        return BRANCH_PREFIX
    parts = value.removesuffix("/").split(sep="/")
    if all(_name(part) == part for part in parts):
        return "/".join(parts) + "/"
    # Once per disk read of the config files: ``load()`` runs this on every call.
    # Imported here (circular import): the config loader imports this module.
    from kiro_crew.config.sections_agent_fields import _warn_agent_field_once

    _warn_agent_field_once(
        "agent.member_branch_prefix %r is not a legal branch prefix; using %r",
        value,
        BRANCH_PREFIX,
        log=logger.warning,
    )
    return BRANCH_PREFIX
