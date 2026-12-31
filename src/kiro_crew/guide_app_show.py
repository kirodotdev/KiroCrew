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
  own app (``foreign_app``); every other action is refused as
  ``app_scoped_caller``;
* the person's own dashboard session may start ``app.show`` for any installed,
  enabled app, checked against that app's own declared targets.

The pure part takes the app's declared targets from the caller
(:func:`validate_app_show`), so this module reads no manifest itself;
:func:`declared_targets` and :func:`enabled_app_targets` are the gateway's
readers.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Callable, Iterable

from kiro_crew.apps.manifest_names import app_name_error
from kiro_crew.guide_catalog import ACTION_APP_SHOW, GuideCatalogError

#: The actions an app's own session may start. Each only points.
APP_SESSION_ACTIONS = frozenset({"ui.show", "ui.find", ACTION_APP_SHOW})

#: The most declared targets the person's session is told about in one answer
#: (``enabled_app_targets``): a few apps' worth, so one search stays small.
MAX_OWNER_APP_TARGETS = 200

#: ``target id -> {"label", "page"}`` for one app, or ``None`` when the app is not
#: installed and enabled.
TargetLookup = Callable[[str], "dict[str, dict[str, str]] | None"]


class AppActionRefused(PermissionError):
    """A start an app's session, or a session that is not an app's, may not make."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def check_app_session_actions(raw: object, caller_app: str) -> None:
    """Refuse an action an app's session may not start. Raises :class:`AppActionRefused`.

    Reads only the ids and ``app`` params of well-formed items; the catalog
    validates the rest and refuses anything malformed. A session that is not an
    app's is not limited here.
    """
    if not caller_app:
        return
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        action_id = item.get("id")
        if not isinstance(action_id, str):
            continue
        raw_params = item.get("params")
        params: dict[str, Any] = raw_params if isinstance(raw_params, dict) else {}
        if action_id not in APP_SESSION_ACTIONS:
            raise AppActionRefused(
                "app_scoped_caller",
                "an app's session may start only ui.show, ui.find and app.show guides",
            )
        if action_id == ACTION_APP_SHOW and params.get("app") != caller_app:
            raise AppActionRefused(
                "foreign_app", "app.show: an app's session may point only at its own app"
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
    from kiro_crew.apps.manager import (
        InstalledRecordShapeError,
        get_app_manifest,
        is_app_enabled,
    )

    if app_name_error(app or ""):
        return None
    try:
        if not is_app_enabled(app):
            return None
    except InstalledRecordShapeError as exc:
        logging.getLogger(__name__).warning(
            "Skipping app %s guide targets: %s", app, type(exc).__name__
        )
        return None
    manifest = get_app_manifest(app)
    if manifest is None or manifest.name != app:
        return None
    return {
        t.id: {"label": t.label, "page": t.page} for t in manifest.contributes.guideTargets.items
    }


def enabled_app_targets() -> tuple[list[dict[str, str]], bool]:
    """Every enabled app's declared targets as ``[{"app", "id", "label", "page"}]``.

    For the person's own session, so ``find_ui`` can offer ``app.show`` for any
    app. At most
    :data:`MAX_OWNER_APP_TARGETS` rows, apps in name order; the second value
    says the rows stopped at that cap, so a search can say it saw only some.
    Blocking IO (one manifest read per app); async callers run it in a worker
    thread.
    """
    from kiro_crew.apps.manager import _recorded_app_names, apps_dir

    rows: list[dict[str, str]] = []
    for app in _recorded_app_names(apps_dir()):
        for target_id, t in sorted((declared_targets(app) or {}).items()):
            if len(rows) >= MAX_OWNER_APP_TARGETS:
                return rows, True
            rows.append({"app": app, "id": target_id, **t})
    return rows, False


def _startable(app: str, target_id: str, targets: dict[str, dict[str, str]]) -> bool:
    """Whether the catalog would start ``app.show`` for this target (its label checks)."""
    from kiro_crew.guide_catalog import validate_actions

    try:
        validate_actions(
            [{"id": ACTION_APP_SHOW, "params": {"app": app, "target": target_id}}],
            app_targets=lambda name: targets if name == app else None,
        )
    except GuideCatalogError:
        return False
    return True


def matching_targets(
    app: str,
    targets: dict[str, dict[str, str]],
    terms: Iterable[re.Pattern[str]],
) -> list[dict[str, Any]]:
    """``find_ui`` rows for *app*'s targets that every query term matches.

    A row names the target, its label and the page inside the app that shows
    it. It offers ``app.show`` as its ``guide_ref`` when the catalog would start
    it (:func:`_startable`); otherwise the agent answers in words. Every term
    must match the label or the id, so a loose word never puts an app's control
    ahead of the dashboard's own.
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
        if _startable(app, target_id, targets):
            row["guide_ref"] = {
                "action_id": ACTION_APP_SHOW,
                "params": {"app": app, "target": target_id},
            }
        rows.append(row)
    return rows
