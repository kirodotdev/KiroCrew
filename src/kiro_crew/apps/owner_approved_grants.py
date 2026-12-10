"""Readers shared by the owner-approved, explicit-only grant families that name exact entries.

``permissions.kiroOperations`` (``apps/kiro_operations.py``) and
``permissions.connectionCalls`` (``apps/connection_call_grants.py``) are both a
list of exact entries the owner approves on the app's page, read fresh on every
call. Each family supplies one function, *declared_of*, that maps a manifest's
``permissions`` (parsed or a raw dict) to its valid entries in manifest order;
everything else is the same and lives here:

* :func:`app_enabled`: the app is installed and enabled right now;
* :func:`declared_entries`: what the live manifest declares;
* :func:`live_approved`: what the app may use right now: declared by the live
  manifest, held by the owner's approved set, while the app is enabled and
  ``execution.third_party_ceiling_closed`` admits it;
* :func:`approved_and_staged`: the ``approved`` / ``staged`` pair an app row carries.

Every reader fails closed: an unreadable record, manifest or grant set grants
nothing. Nothing here names an app or a family.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)

#: ``permissions`` (parsed or a raw dict) -> the family's valid entries, in order.
DeclaredOf = Callable[[Any], list[str]]


def manifest_permissions(manifest: Any) -> Any:
    """The ``permissions`` of a parsed manifest or a raw manifest dict."""
    if isinstance(manifest, dict):
        return manifest.get("permissions")
    return getattr(manifest, "permissions", None)


def approved_of(app: str, family: str, declared: list[str]) -> list[str]:
    """The *declared* entries of *family* in *app*'s approved-grants set, read fresh."""
    if not declared:
        return []
    # Deferred: the facade's family imports ``point_grants``, which imports the callers.
    from kiro_crew.apps.manager import staged_app_grants  # noqa: PLC0415

    approved = set(staged_app_grants(app, family, lambda: declared))
    return [entry for entry in declared if entry in approved]


def app_enabled(app: str) -> bool:
    """Whether *app* is installed and enabled right now. False on any failure."""
    if not isinstance(app, str) or not app:
        return False
    try:
        from kiro_crew.apps.manager import is_app_enabled  # noqa: PLC0415

        return bool(is_app_enabled(app))
    except Exception:  # noqa: BLE001 - an unreadable record is not enabled
        logger.warning("could not read whether an app is enabled", exc_info=True)
        return False


def declared_entries(app: str, declared_of: DeclaredOf) -> frozenset[str]:
    """The entries *app*'s live manifest declares. Empty on any failure."""
    if not isinstance(app, str) or not app:
        return frozenset()
    try:
        from kiro_crew.apps.manager import get_app_manifest  # noqa: PLC0415

        manifest = get_app_manifest(app)
        if manifest is None:
            return frozenset()
        return frozenset(declared_of(manifest.permissions))
    except Exception:  # noqa: BLE001 - an unreadable manifest declares nothing
        logger.warning("could not read the grant entries an app declares", exc_info=True)
        return frozenset()


def live_approved(app: str, family: str, declared_of: DeclaredOf) -> frozenset[str]:
    """The *family* entries *app* may use right now. Blocking; fails closed.

    The entries the live manifest declares that the owner's approved set holds,
    while the app is enabled and trusted to execute. Empty when the app is not
    installed, not enabled, not trusted, or anything is unreadable.
    """
    if not isinstance(app, str) or not app:
        return frozenset()
    try:
        from kiro_crew.apps.execution import third_party_ceiling_closed  # noqa: PLC0415
        from kiro_crew.apps.manager import get_app_manifest, is_app_enabled  # noqa: PLC0415

        if not is_app_enabled(app):
            return frozenset()
        manifest = get_app_manifest(app)
        if manifest is None:
            return frozenset()
        approved = frozenset(approved_of(app, family, declared_of(manifest.permissions)))
        if approved and third_party_ceiling_closed(app) is not None:
            return frozenset()
        return approved
    except Exception:  # noqa: BLE001 - an unreadable grant grants nothing
        logger.warning("could not resolve the %s grant of an app", family, exc_info=True)
        return frozenset()


def approved_and_staged(
    app: str, family: str, manifest: Any, declared_of: DeclaredOf
) -> dict[str, list[str]] | None:
    """``{"approved": [...], "staged": [...]}`` for an app row, or ``None`` when nothing is declared.

    ``approved`` lists the declared entries the owner's approved set holds; ``staged``
    the declared ones it does not, which the detail page offers for approval. Each
    family's own row builder wraps it under its one ``...Grant`` key.
    """
    declared = declared_of(manifest_permissions(manifest))
    if not declared:
        return None
    approved = approved_of(app, family, declared)
    return {"approved": approved, "staged": [e for e in declared if e not in approved]}


__all__ = [
    "DeclaredOf",
    "app_enabled",
    "approved_and_staged",
    "approved_of",
    "declared_entries",
    "live_approved",
    "manifest_permissions",
]
