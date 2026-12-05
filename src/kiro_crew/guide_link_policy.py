"""What a guide link may open: the gateway's half of rules B1-B4 of
``docs/request-for-change/rfc-guide-links.md``.

A guide link (``/go/setting/<id>``, ``/go/place/<id>``) can sit in text an
agent, a web page, a file or a channel message wrote, so it is held to a
narrower bar than an agent's own ``guide_start``:

* B1: only ``settings.show`` and ``ui.show``, and a ``ui.show`` only of a
  curated location (never an ``auto:`` id, whose plan the tab cannot check
  before it asks).
* B2: ``ui.show`` takes ``location_id`` alone, never ``pick``.
* B3: never a control of the agent's own ceiling: a setting
  :func:`guide_catalog.guidable_settings` leaves out, a trust-root location,
  or a plan whose gate step names such a setting.
* B4: never a removal: a location the index marks ``caution``, or a plan with
  a ``caution`` step.

The tab runs the same rules first (``website/src/guide/guideLinks.ts``); this
module is what holds when it does not. Pure functions over packaged data.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from kiro_crew import guide_catalog as catalog

KIND_SETTING = "setting"
KIND_PLACE = "place"

#: Prefix of every guide link path.
GO_PREFIX = "/go/"

#: Refusal codes. ``link_unknown``: the id is not in this build. ``link_refused``:
#: it is, and a link may not open it.
LINK_UNKNOWN = "link_unknown"
LINK_REFUSED = "link_refused"

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}$")


class GuideLinkError(Exception):
    """A link the gateway will not open, with its stable code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def link_action(kind: object, target: object) -> dict[str, Any]:
    """The one guide action a link of *kind* to *target* opens, or raise.

    The returned ``{"id", "params"}`` still goes through
    :func:`guide_catalog.validate_actions`; this only decides whether a LINK may
    ask for it.
    """
    if not isinstance(target, str) or not _ID_RE.match(target):
        raise GuideLinkError(LINK_UNKNOWN, "not a guide link id")
    if kind == KIND_SETTING:
        return _setting_action(target)
    if kind == KIND_PLACE:
        return _place_action(target)
    raise GuideLinkError(LINK_UNKNOWN, "unknown guide link kind")


def check_link_actions(actions: object) -> tuple[str, str]:
    """``(kind, id)`` of a body's ``actions`` when it is exactly one link action.

    The open route takes the same ``actions`` shape the agent's start takes, so
    this rebuilds the action from the link rules and refuses anything else:
    another action id (B1), another param (B2), or a target the rules refuse.
    """
    if not isinstance(actions, list) or len(actions) != 1 or not isinstance(actions[0], dict):
        raise GuideLinkError(LINK_REFUSED, "a guide link opens exactly one action")
    item = actions[0]
    if set(item) - {"id", "params"}:
        raise GuideLinkError(LINK_REFUSED, "a guide link action carries only id and params")
    params = item.get("params")
    if not isinstance(params, dict):
        raise GuideLinkError(LINK_REFUSED, "a guide link action needs params")
    if item.get("id") == catalog.ACTION_SETTINGS_SHOW and set(params) == {"setting_id"}:
        kind, target = KIND_SETTING, params["setting_id"]
    elif item.get("id") == catalog.ACTION_UI_SHOW and set(params) == {"location_id"}:
        kind, target = KIND_PLACE, params["location_id"]
    else:
        raise GuideLinkError(LINK_REFUSED, "a guide link may only show a setting or a place")
    expected = link_action(kind, target)
    if expected != {"id": item["id"], "params": params}:
        raise GuideLinkError(LINK_REFUSED, "not the action this link opens")
    return kind, str(target)


def fallback_route(kind: object, target: object) -> str | None:
    """The plain route a link opens when the guide cannot run, or ``None``.

    ``None`` for anything :func:`link_action` refuses, so the fallback never
    opens a place the rules keep a link from.
    """
    try:
        action = link_action(kind, target)
    except GuideLinkError:
        return None
    if action["id"] == catalog.ACTION_SETTINGS_SHOW:
        return catalog.guidable_settings()[action["params"]["setting_id"]]["route"]
    plan = catalog.ui_show_plans()[action["params"]["location_id"]]
    for placement in plan.get("placements") or []:
        route = placement.get("route")
        if isinstance(route, str) and route.startswith("/") and not route.startswith("//"):
            return route
    return None


def _setting_action(setting_id: str) -> dict[str, Any]:
    if setting_id not in _registry_ids():
        raise GuideLinkError(LINK_UNKNOWN, "no such setting in this build")
    if setting_id not in catalog.guidable_settings():
        raise GuideLinkError(LINK_REFUSED, "a link cannot open this setting")
    return {"id": catalog.ACTION_SETTINGS_SHOW, "params": {"setting_id": setting_id}}


def _place_action(location_id: str) -> dict[str, Any]:
    if location_id.startswith("auto:"):
        raise GuideLinkError(LINK_REFUSED, "a link opens only a curated place")
    plan = catalog.ui_show_plans().get(location_id)
    if plan is None:
        raise GuideLinkError(LINK_UNKNOWN, "no such place in this build")
    routes = [p.get("route") for p in plan.get("placements") or [] if isinstance(p, dict)]
    if catalog.is_trust_root(location_id, [r for r in routes if isinstance(r, str)]):
        raise GuideLinkError(LINK_REFUSED, "a link cannot open this place")
    if location_id in catalog.ui_find_cautions():
        raise GuideLinkError(LINK_REFUSED, "a link cannot point at a removal")
    guidable = catalog.guidable_settings()
    for placement in plan.get("placements") or []:
        for step in placement.get("steps") or []:
            if step.get("caution") is True:
                raise GuideLinkError(LINK_REFUSED, "a link cannot point at a removal")
            loc = step.get("location")
            if isinstance(loc, str) and (
                catalog.is_trust_root(loc) or loc in catalog.ui_find_cautions()
            ):
                raise GuideLinkError(LINK_REFUSED, "a link cannot open this place")
            setting = step.get("setting_id")
            if step.get("kind") == catalog.STEP_KIND_GATE and setting and setting not in guidable:
                raise GuideLinkError(LINK_REFUSED, "a link cannot open this place")
    return {"id": catalog.ACTION_UI_SHOW, "params": {"location_id": location_id}}


_REGISTRY_PATH = Path(__file__).resolve().parent / "docs" / "settings-registry.generated.json"
_registry_cache: dict[str, Any] = {}


def _registry_ids() -> frozenset[str]:
    """Every setting id this build ships, guidable or not (``link_unknown`` vs
    ``link_refused``). Re-read when the packaged file changes."""
    try:
        stamp = _REGISTRY_PATH.stat().st_mtime_ns
    except OSError:
        return frozenset()
    if _registry_cache.get("stamp") != stamp:
        try:
            entries = json.loads(_REGISTRY_PATH.read_text(encoding="utf-8"))["settings"]
        except (OSError, ValueError, KeyError, TypeError):
            return frozenset()
        ids = frozenset(
            e["id"] for e in entries if isinstance(e, dict) and isinstance(e.get("id"), str)
        )
        _registry_cache.clear()
        _registry_cache.update(stamp=stamp, ids=ids)
    ids_held: frozenset[str] = _registry_cache["ids"]
    return ids_held
