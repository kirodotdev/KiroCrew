"""The change-card kinds that install, update, remove, turn on and turn off an app.

Five kinds, each acting through the App Store's own routes: ``app.install``,
``app.update``, ``app.uninstall``, ``app.enable`` and ``app.disable``. The catalog's
kind table and parameter check ask this module once (:func:`rows`, :func:`clean`);
the preview and the Undo are :mod:`kiro_crew.change_card_app_plans`, the
state read :mod:`kiro_crew.dashboard.app_card_readers`.

An app comes only from a registry the App Store lists: the install card names the
app as the store does and the gateway reads the row the install acts on. Pressing
the card is the owner's approval for exactly the agent tools it lists
(decision: "Pressing an app card approves exactly the tools it lists").

Pure and import-light: the catalog is imported lazily inside functions, as the
other kind modules do.
"""

from __future__ import annotations

import re
from typing import Any

KIND_APP_INSTALL = "app.install"
KIND_APP_UPDATE = "app.update"
KIND_APP_UNINSTALL = "app.uninstall"
KIND_APP_ENABLE = "app.enable"
KIND_APP_DISABLE = "app.disable"

#: Every app card kind.
KINDS = frozenset(
    {KIND_APP_INSTALL, KIND_APP_UPDATE, KIND_APP_UNINSTALL, KIND_APP_ENABLE, KIND_APP_DISABLE}
)

#: What the Undo of each kind does, as its button names it (``catalog.undo_label``). An
#: update has no Undo (the registry keeps no earlier version), so it has no name here.
UNDO_LABELS = {
    KIND_APP_INSTALL: "uninstall_app",
    KIND_APP_UNINSTALL: "reinstall_app",
    KIND_APP_ENABLE: "turn_off_app",
    KIND_APP_DISABLE: "turn_on_app",
}

#: An installed app's name, as the App Store's routes take it.
APP_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
#: A registry's id as the store's rows carry it (``_registry``).
_REGISTRY_MAX = 128

_NAME = {"type": "string", "description": "The app's name as the App Store lists it."}


def _schema(props: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": props,
        "required": required,
        "additionalProperties": False,
    }


def rows() -> tuple[tuple[str, str, dict[str, Any], tuple[str, ...]], ...]:
    """``(id, summary, params_schema, editable)`` for each kind, in the catalog's order."""
    return (
        (
            KIND_APP_INSTALL,
            "Install an app from the App Store and turn it on. The card lists every agent "
            "tool the app gives you; the press approves exactly those. Find the name with "
            "app_store_search. registry: the store's registry id, when the user named one.",
            _schema(
                {"name": _NAME, "registry": {"type": "string"}},
                ["name"],
            ),
            (),
        ),
        (
            KIND_APP_UPDATE,
            "Update an installed app to the version its registry offers now.",
            _schema({"name": _NAME}, ["name"]),
            (),
        ),
        (
            KIND_APP_UNINSTALL,
            "Uninstall an app. Its data folder is kept.",
            _schema({"name": _NAME}, ["name"]),
            (),
        ),
        (
            KIND_APP_ENABLE,
            "Turn an installed app on.",
            _schema({"name": _NAME}, ["name"]),
            (),
        ),
        (
            KIND_APP_DISABLE,
            "Turn an installed app off. Its tools and pages stop until it is turned on.",
            _schema({"name": _NAME}, ["name"]),
            (),
        ),
    )


def clean(kind: str, p: dict[str, Any]) -> dict[str, Any]:
    """Normalize the parameters of app card *kind*. Raises ``CardCatalogError``."""
    from kiro_crew.change_card_catalog_kinds import _clean_str, _only

    allowed = {"name", "registry"} if kind == KIND_APP_INSTALL else {"name"}
    _only(p, allowed)
    name = _clean_str(p, "name", max_len=64, pattern=APP_NAME_RE)
    out: dict[str, Any] = {"name": name}
    if kind == KIND_APP_INSTALL:
        registry = _clean_str(p, "registry", required=False, max_len=_REGISTRY_MAX)
        if registry:
            out["registry"] = registry
    return out


__all__ = [
    "APP_NAME_RE",
    "KINDS",
    "KIND_APP_DISABLE",
    "KIND_APP_ENABLE",
    "KIND_APP_INSTALL",
    "KIND_APP_UNINSTALL",
    "KIND_APP_UPDATE",
    "clean",
    "rows",
]
