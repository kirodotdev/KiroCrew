"""The ``owner.grant`` and ``owner.revoke`` cards: a standing grant, made or ended.

The agent proposes one when the owner asks in words ("let <app> attach machines matching
``*.lab.example`` without asking", "stop letting <app> detach without asking"). The press
is the owner's own: a grant is made only by the press on its card
(``POST /api/owner-actions/grants`` runs only as that card's step), and a revoke card runs
``POST /api/owner-actions/grants/revoke``, which the app's settings page calls too.

A grant names one app and one kind of :data:`kiro_crew.owner_actions.grants.GRANTABLE`,
with its scope, its days (30 by default, 90 at most) and, optionally, how many times it may
be used. The card's line is core's; nothing the agent writes words it but the scope it
names. No Undo: a grant is ended by a revoke card or on the settings page.
"""

from __future__ import annotations

from typing import Any, Mapping

KIND_GRANT = "owner.grant"
KIND_REVOKE = "owner.revoke"
GRANT_ROUTE = "/api/owner-actions/grants"
REVOKE_ROUTE = "/api/owner-actions/grants/revoke"

_APP_RE_TEXT = r"^[a-z0-9][a-z0-9._-]{0,63}\Z"


def grant_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "app": {"type": "string"},
            "kind": {"type": "string", "enum": sorted(_grantable())},
            "scope": {"type": "object"},
            "days": {"type": "integer", "minimum": 1, "maximum": 90},
            "uses": {"type": "integer", "minimum": 1, "maximum": 1000},
        },
        "required": ["app", "kind", "scope"],
        "additionalProperties": False,
    }


def revoke_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "app": {"type": "string"},
            "kind": {"type": "string", "enum": sorted(_grantable())},
        },
        "required": ["app", "kind"],
        "additionalProperties": False,
    }


def _grantable() -> tuple[str, ...]:
    from kiro_crew.owner_actions.grants import GRANTABLE

    return tuple(GRANTABLE)


def _app(p: Mapping[str, Any]) -> str:
    import re

    from kiro_crew.change_card_catalog_kinds import _fail

    app = p.get("app")
    if not isinstance(app, str) or not re.match(_APP_RE_TEXT, app):
        raise _fail("invalid_param", "'app' must name an installed app")
    return app


def clean_grant(p: dict[str, Any]) -> dict[str, Any]:
    """Normalize a grant card's parameters. Raises ``CardCatalogError``."""
    from kiro_crew.change_card_catalog_kinds import _fail, _only
    from kiro_crew.owner_actions.grants import GrantError, clean_scope, clean_terms

    _only(p, {"app", "kind", "scope", "days", "uses"})
    app = _app(p)
    try:
        scope = clean_scope(str(p.get("kind")), p.get("scope"))
        days, uses = clean_terms(p.get("days"), p.get("uses"))
    except GrantError as exc:
        raise _fail("invalid_param", exc.error) from None
    out: dict[str, Any] = {"app": app, "kind": p["kind"], "scope": scope, "days": days}
    if uses is not None:
        out["uses"] = uses
    return out


def clean_revoke(p: dict[str, Any]) -> dict[str, Any]:
    from kiro_crew.change_card_catalog_kinds import _fail, _only

    _only(p, {"app", "kind"})
    app = _app(p)
    if p.get("kind") not in _grantable():
        raise _fail("invalid_param", "'kind' must be a kind a grant can cover")
    return {"app": app, "kind": p["kind"]}


def snapshot(p: Mapping[str, Any]) -> dict[str, Any]:
    """The app's name the owner knows, and its grants of that kind now. Blocking.

    Read from the saved grants file: the gateway saves it after every change.
    """
    from pathlib import Path

    from kiro_crew.apps.manager import get_app_manifest
    from kiro_crew.config.loader import config_dir
    from kiro_crew.owner_actions import grants

    manifest = get_app_manifest(str(p["app"]))
    label = str(getattr(manifest, "displayName", "") or "") if manifest else ""
    store = grants.GrantStore(Path(config_dir()) / grants.STORE_NAME)
    live = [
        grants.public(g)
        for g in store.live()
        if g.get("app") == p["app"] and g.get("kind") == p["kind"]
    ]
    return {
        "installed": manifest is not None,
        "label": label or str(p["app"]),
        "grants": live,
        "machines": _matching_machines(p),
    }


#: The most matching machines a grant card names; the rest is a count.
_MACHINES_SHOWN = 20


def _matching_machines(p: Mapping[str, Any]) -> list[str] | None:
    """The attached machines the destination glob of grant *p* matches now; ``None`` for a
    grant with no destination, or when the records cannot be read. A detach grant covers
    only the hosts of the app it is for. Blocking."""
    from kiro_crew.apps.hosts_attach import attached_jobs
    from kiro_crew.cloud.launch_job import LaunchJobStore
    from kiro_crew.owner_actions.grants import destination_matches
    from kiro_crew.owner_actions.request_kinds import shown

    scope = p.get("scope")
    scope = scope if isinstance(scope, Mapping) else {}
    glob = str(scope.get("destination") or "")
    if not glob:
        return None
    app = str(scope.get("for_app") or p["app"]) if p.get("kind") == "host.detach" else ""
    try:
        jobs = attached_jobs(LaunchJobStore().list(), app)
    except Exception:  # noqa: BLE001 - an unread list names no machine, and refuses nothing
        return None
    return sorted(
        {shown(j.label or j.profile) for j in jobs if destination_matches(glob, j.profile)}
    )


def _what(kind: str, scope: Mapping[str, Any]) -> str:
    """The grant's words. The destination and ``for_app`` are shown whole, never clipped:
    ``clean_scope`` already refused whitespace and non-printable characters, and the card
    authorizes exactly what it shows."""
    target = f" for {scope['for_app']}" if scope.get("for_app") else ""
    destination = str(scope.get("destination") or "")
    if kind == "host.attach":
        return f"attach machines matching {destination}{target}"
    if kind == "host.detach":
        words = f"detach machines matching {destination}{target}"
        return words + (", deleting their host-pods folder" if scope.get("clean") else "")
    if kind == "pod_sign_in.set_mode":
        return "switch pods to " + " or ".join(str(m) for m in scope.get("modes") or ())
    return kind


#: What a revoke card says the app stops doing, by kind, in the grant rows' nouns.
_STOPS = {
    "host.attach": "attach machines",
    "host.detach": "detach machines",
    "pod_sign_in.set_mode": "switch how pods sign in",
}


def build_grant_preview(p: dict[str, Any], snap: dict[str, Any], out: dict[str, Any]) -> None:
    from kiro_crew.change_card_catalog_kinds import RISK_WIDEN, _fail
    from kiro_crew.change_card_catalog_plans import _display, step

    if not snap.get("installed"):
        raise _fail("not_found", f"no app '{p['app']}' is installed")
    terms = f"for {p['days']} days" + (f", at most {p['uses']} times" if p.get("uses") else "")
    out["title"] = _display(
        f"Let {snap['label']} {_what(p['kind'], p['scope'])} without asking you, {terms}"
    )
    out["changes"] = [
        {"label": "App", "after": _display(str(snap["label"]))},
        {"label": "Without asking", "after": _display(_what(p["kind"], p["scope"]))},
        {"label": "Lasts", "after": terms},
    ]
    machines = snap.get("machines")
    if machines is not None:
        more = len(machines) - _MACHINES_SHOWN
        names = [*machines[:_MACHINES_SHOWN], *([f"and {more} more"] if more > 0 else [])]
        out["changes"].append(
            {
                "label": "Attached machines that match now",
                "after": _display(", ".join(names) or "none"),
            }
        )
    out["risk"] = RISK_WIDEN
    body: dict[str, Any] = {
        "app": p["app"],
        "kind": p["kind"],
        "scope": p["scope"],
        "days": p["days"],
    }
    if p.get("uses"):
        body["uses"] = p["uses"]
    out["apply"] = [step("POST", GRANT_ROUTE, body)]


def build_revoke_preview(p: dict[str, Any], snap: dict[str, Any], out: dict[str, Any]) -> None:
    from kiro_crew.change_card_catalog_kinds import RISK_TIGHTEN, _fail
    from kiro_crew.change_card_catalog_plans import _display, step

    live = snap.get("grants") or []
    if not live:
        raise _fail("no_change", f"'{p['app']}' holds no grant for {p['kind']}")
    stops = _STOPS.get(str(p["kind"]), str(p["kind"]))
    out["title"] = _display(f"Stop letting {snap['label']} {stops} without asking you")
    out["changes"] = [
        {"label": "Stops", "after": _display(_what(p["kind"], g.get("scope") or {}))} for g in live
    ]
    out["risk"] = RISK_TIGHTEN
    out["apply"] = [step("POST", REVOKE_ROUTE, {"app": p["app"], "kind": p["kind"]})]


__all__ = [
    "GRANT_ROUTE",
    "KIND_GRANT",
    "KIND_REVOKE",
    "REVOKE_ROUTE",
    "build_grant_preview",
    "build_revoke_preview",
    "clean_grant",
    "clean_revoke",
    "grant_schema",
    "revoke_schema",
    "snapshot",
]
