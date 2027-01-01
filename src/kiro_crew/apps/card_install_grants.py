"""A change card's app install approves no permission its card did not list.

A registry row can carry only part of an app's manifest, so an ``app.install`` card
lists the ``permissions`` the row discloses (``app_card_readers.disclosed_grants``)
and its install step sends them back as ``shownGrants: {"permissions": ...}``. An
uninstall's Undo also sends ``approved``, the grants the uninstalled app held. The
writer that registers the app (``install_app``, ``register_external_app``) reads
the manifest itself and compares that one. It refuses a manifest whose
``permissions`` ask for more (``changed_since_preview``) before its first write, so
the person sees a fresh card. Of the grants it approves, it keeps only those the
card showed: the others (``ui.frameSources``, a point the app contributes, an entry
the uninstalled app held pending) wait for the owner on the app's page. The App
Store sends no ``shownGrants``, and its install is unchanged.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.apps.manifest_sections import Permissions
from kiro_crew.apps.point_grants import grant_source
from kiro_crew.apps.update_consent import widened_permissions

#: The code of the refusal: the one every card step answers when its preview is stale.
CODE = "changed_since_preview"


def shown_grants(body: dict[str, Any]) -> dict[str, Any] | None:
    """The ``shownGrants`` a request sends, ``None`` when it sends none.

    Anything but an object lists nothing, so every permission counts as not shown.
    """
    if "shownGrants" not in body:
        return None
    shown = body["shownGrants"]
    return shown if isinstance(shown, dict) else {}


def _listed(name: str, shown: dict[str, Any]) -> Permissions:
    # Read as the install reads a manifest, so an entry the parse drops counts on
    # neither side.
    raw = shown.get("permissions")
    return Permissions.from_dict(raw if isinstance(raw, dict) else {}, name)


def refusal(name: str, shown: dict[str, Any] | None, permissions: Permissions) -> str | None:
    """The error refusing an install whose parsed *permissions* ask for more than *shown*.

    ``None`` for *shown* compares nothing: the request came from no card.
    """
    if shown is None:
        return None
    beyond = widened_permissions(_listed(name, shown), permissions)
    if not beyond:
        return None
    return f"the app changed since the card listed it: it asks for {', '.join(beyond)}"


def within_shown(
    name: str, shown: dict[str, Any] | None, approved: dict[str, list[str]]
) -> dict[str, list[str]]:
    """*approved*, what an install approves of each grant family, less what *shown* lacks.

    The ceiling is *shown*'s ``approved`` when it sends one, else the grants its
    ``permissions`` declare. ``None`` for *shown* keeps *approved* as it is.
    """
    if shown is None:
        return approved
    held = shown.get("approved")
    if isinstance(held, dict):
        ceiling: dict[str, Any] = held
    else:
        ceiling = grant_source({"permissions": _listed(name, shown).to_dict()}) or {}
    kept: dict[str, list[str]] = {}
    for family, entries in approved.items():
        listed = ceiling.get(family)
        # An entry that is not a string approves nothing, so a malformed request fails
        # nothing either.
        allowed = {e for e in listed if isinstance(e, str)} if isinstance(listed, list) else set()
        kept[family] = [entry for entry in entries if entry in allowed]
    return kept
