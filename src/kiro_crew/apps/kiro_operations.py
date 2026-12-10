"""Kiro operations: the Kiro BFF operations an app may call as the signed-in person.

An app names them in ``permissions.kiroOperations``, a list of exact operation
names (``["GetWidget", "ListWidgets"]``). Each one is an entry of the
:data:`GRANT_FAMILY` family in the app's approved-grants set. An install never
approves it (``manager_records._OWNER_APPROVED_FAMILIES``): the trust prompt lists
the names, and the owner approves them on the app's page. An update that adds a name
holds it there too, and an update that drops one needs nothing. The family is
explicit-only, so a set stored before this host knew the key approves none.

:func:`app_kiro_operations` is the one reader the call path uses
(``apps/kiro_calls.py``), read fresh on every call so a disable, an uninstall or
an update that drops a name ends it at the next call. The decision is exact set
membership: a name is checked character by character when parsed, and never
matched against a pattern.

The readers are the shared ones of ``apps/owner_approved_grants.py``. Nothing here
names an app.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.apps.owner_approved_grants import (
    app_enabled,
    approved_and_staged,
    declared_entries,
    live_approved,
)

#: The manifest key under ``permissions``, and the grant family that stores it.
GRANT_FAMILY = "kiroOperations"
KIRO_OPERATION_GRANT_FAMILIES = (GRANT_FAMILY,)
#: Most names one manifest may declare.
MAX_KIRO_OPERATIONS = 64
#: Longest operation name.
MAX_OPERATION_NAME = 64

_UPPER = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZ")
_NAME_CHARS = _UPPER | frozenset("abcdefghijklmnopqrstuvwxyz0123456789")


def is_operation_name(value: Any) -> bool:
    """Whether *value* can name an operation: an upper-case ASCII letter, then letters or digits."""
    return (
        isinstance(value, str)
        and 0 < len(value) <= MAX_OPERATION_NAME
        and value[0] in _UPPER
        and all(ch in _NAME_CHARS for ch in value)
    )


def declared_operations(value: Any) -> list[str]:
    """The valid names of a raw ``permissions.kiroOperations`` value, each once, in order."""
    if not isinstance(value, list):
        return []
    return list(dict.fromkeys(e for e in value if is_operation_name(e)))[:MAX_KIRO_OPERATIONS]


def kiro_operation_errors(value: Any) -> list[str]:
    """Validation errors of ``permissions.kiroOperations``; empty when valid or absent."""
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(e, str) for e in value):
        return ["permissions.kiroOperations must be an array of strings"]
    errors: list[str] = []
    if len(value) > MAX_KIRO_OPERATIONS:
        errors.append(
            f"permissions.kiroOperations: {len(value)} entries exceeds the limit of "
            f"{MAX_KIRO_OPERATIONS}"
        )
    for entry in value:
        if not is_operation_name(entry):
            errors.append(
                "permissions.kiroOperations entry is not an operation name (an upper-case "
                f"letter, then up to {MAX_OPERATION_NAME - 1} letters or digits): {entry!r}"
            )
    if len(set(value)) != len(value):
        errors.append("permissions.kiroOperations repeats an entry")
    return errors


def _declared(permissions: Any) -> list[str]:
    """The names a manifest's ``permissions`` (parsed or a raw dict) declare."""
    if isinstance(permissions, dict):
        return declared_operations(permissions.get(GRANT_FAMILY))
    return declared_operations(getattr(permissions, GRANT_FAMILY, None))


def kiro_operation_grant_entries(permissions: Any) -> dict[str, list[str]]:
    """The :data:`GRANT_FAMILY` entries a manifest's ``permissions`` declare."""
    return {GRANT_FAMILY: _declared(permissions)}


def declared_kiro_operations(app: str) -> frozenset[str]:
    """The names *app*'s live manifest declares. Empty on any failure."""
    return declared_entries(app, _declared)


def kiro_app_enabled(app: str) -> bool:
    """Whether *app* is installed and enabled right now. False on any failure."""
    return app_enabled(app)


def app_kiro_operations(app: str) -> frozenset[str]:
    """The operations *app* may call right now. Blocking; fails closed.

    The names the live manifest declares that the owner's approved set holds,
    while the app is enabled and trusted to execute. Empty when the app is not
    installed, not enabled, not trusted, or anything is unreadable.
    """
    return live_approved(app, GRANT_FAMILY, _declared)


def kiro_operations_grant_row(name: str, manifest: Any) -> dict[str, Any]:
    """The ``kiroOperationsGrant`` key of an app row, absent when nothing is declared.

    ``approved`` lists the declared names the owner's approved set holds; ``staged``
    the declared ones it does not, which the detail page offers for approval.
    """
    pair = approved_and_staged(name, GRANT_FAMILY, manifest, _declared)
    if pair is None:
        return {}
    return {"kiroOperationsGrant": pair}


__all__ = [
    "GRANT_FAMILY",
    "KIRO_OPERATION_GRANT_FAMILIES",
    "MAX_KIRO_OPERATIONS",
    "MAX_OPERATION_NAME",
    "app_kiro_operations",
    "declared_kiro_operations",
    "declared_operations",
    "is_operation_name",
    "kiro_app_enabled",
    "kiro_operation_errors",
    "kiro_operation_grant_entries",
    "kiro_operations_grant_row",
]
