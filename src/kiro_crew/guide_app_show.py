"""The ``app.show`` guide action: point at a control an installed app declared.

An app declares the controls on its own page that a guide may point at
(``contributes.guideTargets``, :mod:`kiro_crew.apps.manifest_guide_targets`). An
``app.show`` action names one of them by ``{app, target}``: the agent never sends a
route, a selector or markup, and the record carries only what the app's own
manifest says about that target. Its one step is a ``ui`` step: it points, and
nothing is clicked or saved.

Who may start one, and which other actions an app's own session may start, is
decided here too (:func:`check_app_session_actions`), so the gateway route and
its tests read one rule:

* an app's own session (its live slot carries the app's name, ``slot._app``) may
  start ``ui.show``, ``ui.find`` and ``app.show``, and ``app.show`` only for its
  own app; every other action is refused as ``app_scoped_caller``. ``app.show``
  itself is refused until the dashboard can walk it (:data:`APP_SHOW_AVAILABLE`);
* any other session may not start ``app.show`` yet (``app_session_only``): the
  dashboard cannot walk it until its page side exists.

The pure part takes the app's declared targets from the caller
(:func:`validate_app_show`), so this module reads no manifest itself;
:func:`declared_targets` is the gateway's reader.
"""

from __future__ import annotations

import re
from typing import Any, Callable, Iterable

from kiro_crew.apps.manifest_names import app_name_error
from kiro_crew.guide_catalog import ACTION_APP_SHOW, GuideCatalogError

#: The actions an app's own session may start. Each only points.
APP_SESSION_ACTIONS = frozenset({"ui.show", "ui.find", ACTION_APP_SHOW})

#: Whether the dashboard can walk an ``app.show`` guide. While it cannot, the
#: gateway validates one in full and then refuses it (``app_show_not_available``),
#: ``find_ui`` offers no guide for a target, and agents are not shown the action,
#: so nobody sees a card that cannot start.
#: shortcut: the dashboard's side of ``app.show`` (finding the target inside the
#: app's own root, the card naming the app) is not built; turn this on with it.
APP_SHOW_AVAILABLE = False

#: ``target id -> {"label", "page"}`` for one app, or ``None`` when the app is not
#: installed and enabled.
TargetLookup = Callable[[str], "dict[str, dict[str, str]] | None"]


class AppActionRefused(PermissionError):
    """A start an app's session, or a session that is not an app's, may not make."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def action_ids(raw: object) -> list[str]:
    """The registered action ids *raw* names, in order; anything else is skipped.

    The catalog refuses an unknown or malformed id itself; this only reads what
    a caller check needs before it.
    """
    from kiro_crew.guide_catalog import ACTIONS

    items = raw if isinstance(raw, list) else []
    return [
        i["id"]
        for i in items
        if isinstance(i, dict) and isinstance(i.get("id"), str) and i["id"] in ACTIONS
    ]


def check_app_session_actions(raw: object, caller_app: str) -> None:
    """Refuse an action the calling session may not start. Raises :class:`AppActionRefused`.

    Reads only the ids and ``app`` params of well-formed items; the catalog
    validates the rest and refuses anything malformed.
    """
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        action_id = item.get("id")
        if not isinstance(action_id, str):
            continue
        raw_params = item.get("params")
        params: dict[str, Any] = raw_params if isinstance(raw_params, dict) else {}
        if caller_app:
            if action_id not in APP_SESSION_ACTIONS:
                raise AppActionRefused(
                    "app_scoped_caller",
                    "an app's session may start only ui.show, ui.find and app.show guides",
                )
            if action_id == ACTION_APP_SHOW and params.get("app") != caller_app:
                raise AppActionRefused(
                    "foreign_app", "app.show: an app's session may point only at its own app"
                )
        elif action_id == ACTION_APP_SHOW:
            raise AppActionRefused(
                "app_session_only", "app.show: only the app's own session may start it"
            )


def validate_app_show(
    params: dict[str, Any],
    targets_for: TargetLookup | None,
    *,
    clean_label: Callable[[object], str],
    refuses_label: Callable[[str], bool],
    removes: Callable[[str], bool],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """``(clean params, derived record fields)`` for one ``app.show``.

    *clean_label*, *refuses_label* and *removes* are the catalog's own text and
    permission-word checks (``guide_catalog``), passed in so both actions that
    point at a control by name apply one rule. Raises
    ``guide_catalog.GuideCatalogError``.
    """
    extra = sorted(set(params) - {"app", "target"})
    if extra:
        raise GuideCatalogError("invalid_params", f"app.show: unknown param '{extra[0][:64]}'")
    app, target = params.get("app"), params.get("target")
    if not isinstance(app, str) or app_name_error(app):
        raise GuideCatalogError("invalid_params", "app.show: app must be an installed app's name")
    if not isinstance(target, str) or not target or len(target) > 64:
        raise GuideCatalogError("invalid_params", "app.show: target must be a declared id")
    targets = targets_for(app) if targets_for is not None else None
    if targets is None:
        raise GuideCatalogError("unknown_app", "app.show: no such enabled app")
    declared = targets.get(target)
    if declared is None:
        raise GuideCatalogError(
            "unknown_target", "app.show: the app's manifest declares no such target"
        )
    label = clean_label(declared.get("label"))
    if not label:
        raise GuideCatalogError("unknown_target", "app.show: the declared target has no label")
    if refuses_label(label):
        raise GuideCatalogError(
            "sensitive_label",
            "app.show: a control that widens what the agent may do is not pointed at; "
            "describe where it is in words",
        )
    derived: dict[str, Any] = {"label": label, "page": str(declared.get("page") or "")}
    if removes(label):
        derived["caution"] = True
    return {"app": app, "target": target}, derived


def declared_targets(app: str) -> dict[str, dict[str, str]] | None:
    """*app*'s declared guide targets, or ``None`` when it is not installed and enabled.

    Blocking IO (the manifest read); async callers run it in a worker thread.
    """
    from kiro_crew.apps.manager import get_app_manifest, is_app_enabled

    if app_name_error(app or "") or not is_app_enabled(app):
        return None
    manifest = get_app_manifest(app)
    if manifest is None or manifest.name != app:
        return None
    return {
        t.id: {"label": t.label, "page": t.page} for t in manifest.contributes.guideTargets.items
    }


def matching_targets(
    app: str, targets: dict[str, dict[str, str]], terms: Iterable[re.Pattern[str]]
) -> list[dict[str, Any]]:
    """``find_ui`` rows for *app*'s targets that every query term matches.

    A row names the target, its label and the page inside the app that shows
    it. It offers ``app.show`` as its ``guide_ref`` only once the dashboard can
    walk one (:data:`APP_SHOW_AVAILABLE`); until then the agent answers in
    words. Every term must match the label or the id, so a loose word never
    puts an app's control ahead of the dashboard's own.
    """
    pats = list(terms)
    if not pats:
        return []
    rows: list[dict[str, Any]] = []
    for target_id, t in sorted(targets.items()):
        label = str(t.get("label") or "")
        text = f"{label} {target_id.replace('.', ' ').replace('-', ' ').replace('_', ' ')}".lower()
        if not all(p.search(text) for p in pats):
            continue
        row: dict[str, Any] = {
            "id": f"app:{app}:{target_id}",
            "kind": "app_control",
            "label": label,
            "app": app,
            "page": str(t.get("page") or ""),
            "match": "tokens",
        }
        if APP_SHOW_AVAILABLE:
            row["guide_ref"] = {
                "action_id": ACTION_APP_SHOW,
                "params": {"app": app, "target": target_id},
            }
        rows.append(row)
    return rows
