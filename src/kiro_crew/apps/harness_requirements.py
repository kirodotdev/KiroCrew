"""``permissions.harnessRequirements``: the harness guarantees an app's runs may require.

An app that lists a guarantee here may pass it to ``ctx.spawn.run(require=[...])``, and
that run starts only on a harness route that holds it (``kiro_crew.required_harness``).
The family is staged and explicit-only, like ``kiroOperations``: an install approves
nothing in it and an update that adds a name holds that name, both until the owner
approves it; a stored set written before this family existed approves nothing in it; and
the grant goes with the installed app, so a later app of the same name starts with none.

A name that is not a ``HarnessGuarantee`` value stays in the manifest on disk and grants
nothing; it is not a load error, so a manifest written for a newer host still installs.
Design: ``docs/request-for-change/rfc-app-run-tool-enforcement.md``, section 3.
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

#: The manifest key under ``permissions``, and the grant family in the approved file.
GRANT_KEY = "harnessRequirements"

#: What the install and update screen says for a declared guarantee.
INSTALL_WORDS = (
    "may ask that its background agents run only where they are held to their tool "
    "list; such a run may use a harness other than your default"
)


def known_requirements() -> tuple[str, ...]:
    """Every guarantee name this host knows, in the enum's order."""
    from kiro_crew.agent_sdk.harness_guarantees import HarnessGuarantee  # noqa: PLC0415

    return tuple(g.value for g in HarnessGuarantee)


def declared_requirements(raw: Any) -> list[str]:
    """The known guarantee names *raw* (``permissions.harnessRequirements``) lists, once each.

    Anything but a list of strings declares nothing. An unknown name is dropped here
    and kept on disk.
    """
    if not isinstance(raw, list) or not all(isinstance(e, str) for e in raw):
        return []
    named = set(raw)
    return [name for name in known_requirements() if name in named]


def harness_requirements_errors(value: Any) -> list[str]:
    """Validation errors of ``permissions.harnessRequirements``; empty when valid or absent.

    Only the shape is checked: an unknown name is not an error (see the module text).
    """
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(e, str) and e for e in value):
        return [f"permissions.{GRANT_KEY} must be an array of non-empty strings"]
    if len(set(value)) != len(value):
        return [f"permissions.{GRANT_KEY} repeats an entry"]
    return []


def harness_requirements_grant_entries(permissions: Any) -> dict[str, list[str]]:
    """The :data:`GRANT_KEY` entries a manifest's ``permissions`` (parsed or raw) declare."""
    if isinstance(permissions, dict):
        raw = permissions.get(GRANT_KEY)
    else:
        raw = getattr(permissions, GRANT_KEY, None)
    return {GRANT_KEY: declared_requirements(raw)}


def harness_requirements_grant_row(name: str, manifest: Any) -> dict[str, Any]:
    """The ``harnessRequirementsGrant`` key of an app row, absent when nothing is declared.

    ``approved`` lists the declared names the owner's approved set holds; ``staged`` the
    declared ones it does not, which an update holds for the owner.
    """
    permissions = (
        manifest.get("permissions")
        if isinstance(manifest, dict)
        else getattr(manifest, "permissions", None)
    )
    declared = harness_requirements_grant_entries(permissions)[GRANT_KEY]
    if not declared:
        return {}
    from kiro_crew.apps.manager import staged_app_grants  # noqa: PLC0415

    held = set(staged_app_grants(name, GRANT_KEY, lambda: declared))
    return {
        "harnessRequirementsGrant": {
            "approved": [e for e in declared if e in held],
            "staged": [e for e in declared if e not in held],
        }
    }


def approved_requirements(app_name: str) -> frozenset[str]:
    """The guarantee names *app_name*'s owner approved, from the live manifest. Blocking.

    Declared by the live manifest and held in the app's approved-grants file, both read
    now, while the app is enabled and trusted to execute (as ``kiro_operations`` reads
    its grant). Fails closed: a disabled or untrusted app, or an unreadable manifest or
    grant file, approves nothing.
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
        declared = harness_requirements_grant_entries(getattr(manifest, "permissions", None))[
            GRANT_KEY
        ]
        approved = frozenset(staged_app_grants(app_name, GRANT_KEY, lambda: declared))
        if approved and third_party_ceiling_closed(app_name) is not None:
            return frozenset()
        return approved
    except Exception:  # noqa: BLE001 - an unreadable grant is no grant
        logger.warning("app %s: the %s grant could not be read", app_name, GRANT_KEY)
        return frozenset()


__all__ = [
    "GRANT_KEY",
    "INSTALL_WORDS",
    "approved_requirements",
    "declared_requirements",
    "harness_requirements_errors",
    "harness_requirements_grant_entries",
    "harness_requirements_grant_row",
    "known_requirements",
]
