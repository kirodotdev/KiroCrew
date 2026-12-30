"""``permissions.kasSession``: the KAS modes and session settings an app's chats may ask for.

``{"modes": ["spec"], "settings": ["_specWorkflowTasks"]}`` lets the app's own chats be
created with ``kas_session`` naming those modes and settings keys
(``kas_session_request``). Each mode is the grant entry ``mode:<id>`` and each key
``setting:<key>`` of a staged, explicit-only family: the install prompt shows them and an
install approves them, an update that adds one holds it for the owner, and a stored set
written before this family existed approves none. A key Kiro Crew sets itself
(``kas_session_request.crew_owned_settings``) is a validation error.
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

#: The manifest key under ``permissions``, and the grant family in the approved file.
GRANT_FAMILY = "kasSession"
MAX_DECLARED = 32

_MODE_PREFIX = "mode:"
_SETTING_PREFIX = "setting:"


def mode_entry(mode: str) -> str:
    """The grant entry of the KAS mode *mode*."""
    return _MODE_PREFIX + mode


def setting_entry(key: str) -> str:
    """The grant entry of the KAS settings key *key*."""
    return _SETTING_PREFIX + key


def _strings(value: Any) -> list[str] | None:
    if not isinstance(value, list) or not all(isinstance(e, str) for e in value):
        return None
    return value


def declared(raw: Any) -> dict[str, list[str]]:
    """The valid modes and settings keys *raw* (``permissions.kasSession``) declares, once each.

    Anything malformed declares nothing for its part.
    """
    from kiro_crew.kas_session_request import valid_mode_id, valid_setting_key

    if not isinstance(raw, dict):
        return {"modes": [], "settings": []}
    modes = _strings(raw.get("modes", [])) or []
    keys = _strings(raw.get("settings", [])) or []
    return {
        "modes": list(dict.fromkeys(m for m in modes if valid_mode_id(m)))[:MAX_DECLARED],
        "settings": list(dict.fromkeys(k for k in keys if valid_setting_key(k)))[:MAX_DECLARED],
    }


def declared_entries(raw: Any) -> list[str]:
    """The grant entries *raw* (``permissions.kasSession``) declares."""
    parts = declared(raw)
    return [*map(mode_entry, parts["modes"]), *map(setting_entry, parts["settings"])]


def kas_session_errors(value: Any) -> list[str]:
    """Validation errors of ``permissions.kasSession``; empty when valid or absent."""
    from kiro_crew.kas_session_request import (
        crew_owned_settings,
        valid_mode_id,
        valid_setting_key,
    )

    if value is None:
        return []
    where = f"permissions.{GRANT_FAMILY}"
    if not isinstance(value, dict) or set(value) - {"modes", "settings"}:
        return [f"{where} must be an object with only modes and settings"]
    errors: list[str] = []
    for part in ("modes", "settings"):
        entries = _strings(value.get(part, []))
        if entries is None:
            errors.append(f"{where}.{part} must be an array of strings")
        elif len(entries) > MAX_DECLARED:
            errors.append(f"{where}.{part} may name at most {MAX_DECLARED} entries")
        elif len(set(entries)) != len(entries):
            errors.append(f"{where}.{part} repeats an entry")
    modes = _strings(value.get("modes", [])) or []
    errors.extend(
        f"{where}.modes: {m!r} is not a KAS mode id" for m in modes if not valid_mode_id(m)
    )
    for key in _strings(value.get("settings", [])) or []:
        if key in crew_owned_settings():
            errors.append(f"{where}.settings: {key!r} is set by Kiro Crew itself")
        elif not valid_setting_key(key):
            errors.append(f"{where}.settings: {key!r} is not a KAS setting name")
    return errors


def _permissions(manifest: Any) -> Any:
    if isinstance(manifest, dict):
        return manifest.get("permissions")
    return getattr(manifest, "permissions", None)


def _raw(permissions: Any) -> Any:
    if isinstance(permissions, dict):
        return permissions.get(GRANT_FAMILY)
    return getattr(permissions, GRANT_FAMILY, None)


def kas_session_grant_entries(permissions: Any) -> dict[str, list[str]]:
    """The :data:`GRANT_FAMILY` entries a manifest's ``permissions`` (parsed or raw) declare."""
    return {GRANT_FAMILY: declared_entries(_raw(permissions))}


def kas_session_grant_row(name: str, manifest: Any) -> dict[str, Any]:
    """The ``kasSessionGrant`` key of an app row, absent when nothing is declared.

    ``approved`` lists the declared entries the owner's approved set holds; ``staged`` the
    declared ones it does not, which the app's page offers for approval.
    """
    entries = declared_entries(_raw(_permissions(manifest)))
    if not entries:
        return {}
    from kiro_crew.apps.manager import staged_app_grants  # noqa: PLC0415

    held = set(staged_app_grants(name, GRANT_FAMILY, lambda: entries))
    return {
        "kasSessionGrant": {
            "approved": [e for e in entries if e in held],
            "staged": [e for e in entries if e not in held],
        }
    }


def approved_entries(app_name: str) -> frozenset[str]:
    """The entries *app_name*'s owner approved, from the live manifest. Blocking.

    Declared by the live manifest and held in the app's approved-grants file, both read
    now, while the app is enabled and trusted to execute. Fails closed: a disabled or
    untrusted app, or an unreadable manifest or grant file, approves nothing.
    """
    if not isinstance(app_name, str) or not app_name:
        return frozenset()
    try:
        from kiro_crew.apps.execution import third_party_ceiling_closed  # noqa: PLC0415
        from kiro_crew.apps.manager import (  # noqa: PLC0415
            get_app_manifest,
            is_app_enabled,
            staged_app_grants,
        )

        if not is_app_enabled(app_name):
            return frozenset()
        manifest = get_app_manifest(app_name)
        if manifest is None:
            return frozenset()
        entries = declared_entries(_raw(_permissions(manifest)))
        approved = frozenset(staged_app_grants(app_name, GRANT_FAMILY, lambda: entries))
        if approved and third_party_ceiling_closed(app_name) is not None:
            return frozenset()
        return approved
    except Exception:  # noqa: BLE001 - an unreadable grant is no grant
        logger.warning("app %s: the %s grant could not be read", app_name, GRANT_FAMILY)
        return frozenset()


def undeclared(app_name: str, needed: list[str]) -> list[str]:
    """The entries of *needed* that *app_name* holds no approval for. Blocking."""
    approved = approved_entries(app_name) if needed else frozenset()
    return [e for e in needed if e not in approved]


__all__ = [
    "GRANT_FAMILY",
    "MAX_DECLARED",
    "approved_entries",
    "declared",
    "declared_entries",
    "kas_session_errors",
    "kas_session_grant_entries",
    "kas_session_grant_row",
    "mode_entry",
    "setting_entry",
    "undeclared",
]
