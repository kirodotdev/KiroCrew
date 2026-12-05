"""Registry of package logger roots governed by ``agent.log_level``.

Kiro Crew keeps the root logger at ``WARNING`` so third-party dependencies stay
quiet while raising ``kiro_crew`` to the user's configured level. Loaded edition
companions and installed apps run under their own package names (e.g. an edition
companion package or ``_kirocrew_app_<name>`` / an app's real import package)
and call ``logging.getLogger(__name__)``; without applying ``agent.log_level`` to
those package roots too, their ``INFO``/``DEBUG`` diagnostics are dropped.

This module owns the thread-safe active-package registry and level setter so
startup logging setup, runtime ``apply_log_level`` updates, companion boot, and
in-process app module loading stay synchronized without circular imports.
"""

from __future__ import annotations

import logging
import threading
from typing import Iterable

_LOCK = threading.RLock()
_OWNERS: dict[str, set[str]] = {}
_ACTIVE_LEVEL: int | None = None

_IGNORED_ROOTS = frozenset({"", "kiro_crew", "builtins"})


def _normalize_root(package: str) -> str:
    root = (package or "").strip().split(".", 1)[0]
    if root in _IGNORED_ROOTS:
        return ""
    return root


def _effective_active_level() -> int | None:
    if _ACTIVE_LEVEL is not None:
        return _ACTIVE_LEVEL
    kc_level = logging.getLogger("kiro_crew").level
    return kc_level if kc_level != logging.NOTSET else None


def register_log_package(package: str, *, owner: str = "global") -> str:
    """Register *package*'s root logger under *owner* and apply active level."""
    root = _normalize_root(package)
    if not root:
        return ""
    with _LOCK:
        _OWNERS.setdefault(root, set()).add(owner)
        level = _effective_active_level()
    if level is not None:
        logging.getLogger(root).setLevel(level)
    return root


def register_log_packages(packages: Iterable[str], *, owner: str = "global") -> None:
    """Register each package root in *packages* under *owner*."""
    for pkg in packages:
        register_log_package(pkg, owner=owner)


def unregister_log_owner(owner: str) -> None:
    """Drop *owner* and clear logger levels for roots with no remaining owners."""
    reset_roots: list[str] = []
    with _LOCK:
        for root in list(_OWNERS):
            owners = _OWNERS[root]
            owners.discard(owner)
            if not owners:
                del _OWNERS[root]
                reset_roots.append(root)
    for root in reset_roots:
        logging.getLogger(root).setLevel(logging.NOTSET)


def managed_log_packages() -> tuple[str, ...]:
    """Return sorted active extension/app logger root names."""
    with _LOCK:
        return tuple(sorted(_OWNERS))


def set_managed_log_level(level: int) -> None:
    """Apply *level* to ``kiro_crew`` and every registered edition/app package."""
    global _ACTIVE_LEVEL
    with _LOCK:
        _ACTIVE_LEVEL = level
        roots = tuple(_OWNERS)
    logging.getLogger("kiro_crew").setLevel(level)
    for root in roots:
        logging.getLogger(root).setLevel(level)


def reset_managed_log_packages(*, clear_levels: bool = True) -> None:
    """Reset the registry (for test isolation)."""
    global _ACTIVE_LEVEL
    with _LOCK:
        roots = tuple(_OWNERS)
        _OWNERS.clear()
        _ACTIVE_LEVEL = None
    if clear_levels:
        for root in roots:
            logging.getLogger(root).setLevel(logging.NOTSET)
