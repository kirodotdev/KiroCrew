"""The preview, the apply plan and the Undo of each skill and plugin-import card kind.

Each step is a route the dashboard already calls: the Skills page's install
(``POST /api/skills/-/discover/install``) and delete (``DELETE /api/skills/{name}``),
and for a plugin ``POST /api/apps/import-plugin``, the Security page's app trust and
the App Store's enable. A skill install carries the digest of the bundle the card
listed, so the route installs exactly those files. A plugin's import carries the
digest of the app the card listed and the chat folder it came from; the route
checks both again and installs the app turned off, and the enable step turns it on.

Undo: an installed skill is deleted, and an imported app uninstalled (its data
kept); each is refused when the skill or the app changed since the Apply. A removed
skill has none: its files are not kept.
"""

from __future__ import annotations

from typing import Any

from kiro_crew import change_card_skill_kinds as kinds
from kiro_crew.change_card_app_plans import INSTALLED, REMOVED

INSTALL_ROUTE = "/api/skills/-/discover/install"
IMPORT_ROUTE = "/api/apps/import-plugin"
#: The route pattern the skill delete is registered under, as the card hook keys it.
SKILL_DELETE_ROUTE = "/api/skills/{name}"

#: Undo reasons these kinds give (``undo_unavailable_reason``).
UNDO_FILES_NOT_KEPT = "skill_files_not_kept"

#: The most file rows a card lists; the rest are counted.
_FILES_SHOWN = 50

#: The ``field`` of each row a skill or plugin card shows, which the dashboard labels
#: in the reader's language (``website/src/cards/CardChanges.tsx``). A file row is
#: drawn by ``website/src/cards/SkillFilesBody.tsx``, and the name row titles the card.
NAME_FIELD = "skill_name"
#: The folder a removal deletes: the skill's key, which no other skill shares.
SKILL_FOLDER_FIELD = "skill_folder"
STATE_FIELD = "skill_state"
FROM_FIELD = "skill_from"
DESCRIPTION_FIELD = "description"
FILE_FIELD = "skill_file"
MORE_FILES_FIELD = "skill_more_files"
FOLDER_FIELD = "plugin_folder"
APP_NAME_FIELD = "app_name"
PLUGIN_SKILL_FIELD = "plugin_skill"
SERVER_FIELD = "plugin_server"
NOT_IMPORTED_FIELD = "plugin_not_imported"

#: The codes a file row carries as its value; the dashboard words them.
FILE_ADDED = "added"
FILE_ADDED_RUNS_CODE = "added_runs_code"


def _fail(code: str, message: str) -> Exception:
    from kiro_crew.change_card_catalog_kinds import CardCatalogError

    return CardCatalogError(code, message)


def skill_path(key: str) -> str:
    """``/api/skills/<key>`` with each segment of *key* quoted, as the Skills page sends it."""
    import urllib.parse

    return f"/api/skills/{urllib.parse.quote(key, safe='/')}"


def _app_path(name: str, action: str) -> str:
    from kiro_crew.change_card_catalog_plans import _q

    return f"/api/apps/{_q(name)}/{action}"


def _install_preview(p: dict[str, Any], snap: dict[str, Any], out: dict[str, Any]) -> None:
    from kiro_crew.change_card_catalog_kinds import RISK_CODE_EXEC, RISK_NORMAL
    from kiro_crew.change_card_catalog_plans import _display, step

    key = str(snap.get("key") or "")
    if snap.get("installed"):
        raise _fail("already_installed", f"a skill '{key}' is already installed")
    files = [str(f) for f in snap.get("files") or []]
    code = set(snap.get("code_files") or [])
    name = _display(str(snap.get("skill_name") or key))
    registry = str(snap.get("registry_name") or p["provider"])
    out["title"] = f"Install skill {name}"
    out["changes"] = [{"field": NAME_FIELD, "label": "Skill", "after": name}]
    if snap.get("description"):
        out["changes"].append(
            {
                "field": DESCRIPTION_FIELD,
                "label": "Description",
                "after": _display(snap["description"]),
            }
        )
    out["changes"].append(
        {"field": FROM_FIELD, "label": "Source", "after": _display(f"{registry}: {p['skill_id']}")}
    )
    # Every file is new on an install; a script is also code the agent may run. Each
    # script is listed, past the cap too, so none runs unnamed.
    shown = [f for i, f in enumerate(files) if i < _FILES_SHOWN or f in code]
    out["changes"] += [
        {
            "field": FILE_FIELD,
            "label": _display(f),
            "after": FILE_ADDED_RUNS_CODE if f in code else FILE_ADDED,
        }
        for f in shown
    ]
    if len(files) > len(shown):
        out["changes"].append(
            {
                "field": MORE_FILES_FIELD,
                "label": "More files",
                "after": str(len(files) - len(shown)),
            }
        )
    # A script the skill carries is code the agent may run.
    out["risk"] = RISK_CODE_EXEC if code else RISK_NORMAL
    body: dict[str, Any] = {"provider": p["provider"], "skill_id": p["skill_id"]}
    if p.get("name"):
        body["name"] = p["name"]
    body.update(bundle_sha256=str(snap.get("bundle_sha256") or ""), overwrite=False)
    out["apply"] = [step("POST", INSTALL_ROUTE, body)]


def _remove_preview(p: dict[str, Any], snap: dict[str, Any], out: dict[str, Any]) -> None:
    from kiro_crew.change_card_catalog_kinds import RISK_TIGHTEN
    from kiro_crew.change_card_catalog_plans import step

    name = p["name"]
    same_name = [k for k in snap.get("same_name") or [] if isinstance(k, str)]
    if same_name:
        raise _fail(
            "ambiguous_name",
            f"'{name}' names more than one skill ({', '.join(same_name)}); name the one "
            "you mean by a key no other skill is named, or remove it on the Skills page",
        )
    # The key the reader resolved *name* to; a key names itself.
    key = str(snap.get("key") or name)
    if snap.get("read_only"):
        raise _fail("read_only_skill", f"'{name}' is managed on disk; remove it there")
    if not snap.get("installed"):
        raise _fail("not_found", f"no installed skill '{name}'")
    out["title"] = f"Remove skill {name}"
    out["changes"] = [
        {"field": STATE_FIELD, "label": "Skill", "before": INSTALLED, "after": REMOVED},
        {"field": SKILL_FOLDER_FIELD, "label": "Folder", "after": key},
    ]
    out["risk"] = RISK_TIGHTEN
    out["apply"] = [step("DELETE", skill_path(key))]
    out["undo_unavailable_reason"] = UNDO_FILES_NOT_KEPT


def _import_preview(p: dict[str, Any], snap: dict[str, Any], out: dict[str, Any]) -> None:
    from kiro_crew.change_card_app_plans import trust_row
    from kiro_crew.change_card_catalog_kinds import RISK_CODE_EXEC, RISK_NORMAL, RISK_WIDEN
    from kiro_crew.change_card_catalog_plans import _display, _q, step

    name = str(snap.get("app_name") or "")
    if snap.get("installed"):
        raise _fail("already_installed", f"an app '{name}' is already installed")
    servers = [s for s in snap.get("mcp_servers") or [] if isinstance(s, dict)]
    out["title"] = f"Import plugin {name} as an app"
    out["changes"] = [
        {
            "field": FOLDER_FIELD,
            "label": "Folder",
            "after": _display(str(snap.get("source") or "")),
        },
        {"field": APP_NAME_FIELD, "label": "App", "after": name},
    ]
    out["changes"] += [
        {"field": PLUGIN_SKILL_FIELD, "label": "Skill", "after": _display(s)}
        for s in snap.get("skills") or []
    ]
    out["changes"] += [
        {
            "field": SERVER_FIELD,
            "label": "MCP server",
            "after": _display(f"{s.get('name', '')}: {s.get('command', '')}"),
        }
        for s in servers
    ]
    out["changes"] += [
        {
            "field": NOT_IMPORTED_FIELD,
            "label": "Not imported",
            "after": _display(f"{u.get('kind', '')}: {u.get('reason', '')}"),
        }
        for u in snap.get("unmapped") or []
        if isinstance(u, dict)
    ]
    # Each MCP server is a command the app launches once it is on.
    out["risk"] = RISK_CODE_EXEC if servers else RISK_NORMAL
    body: dict[str, Any] = {
        "source_path": snap.get("source"),
        "name": name,
        kinds.PARAM_WORKSPACE: p.get(kinds.PARAM_WORKSPACE),
        "expected_digest": snap.get("digest"),
    }
    plan = [step("POST", IMPORT_ROUTE, body)]
    if snap.get("trust_needed"):
        # The app's own trust grant, which the Security page lists and revokes.
        out["changes"].append(trust_row(name, ""))
        out["risk"] = RISK_WIDEN
        plan.append(step("POST", f"/api/security/trusted-apps/{_q(name)}", {}))
    plan.append(step("POST", _app_path(name, "enable"), {}))
    out["apply"] = plan


def build_preview(kind: str, p: dict[str, Any], snap: dict[str, Any], out: dict[str, Any]) -> None:
    """Fill *out* (title, changes, risk, apply) for card *kind*."""
    if kind == kinds.KIND_SKILL_INSTALL:
        _install_preview(p, snap, out)
    elif kind == kinds.KIND_SKILL_REMOVE:
        _remove_preview(p, snap, out)
    else:
        _import_preview(p, snap, out)


def build_undo(
    kind: str,
    p: dict[str, Any],
    before: dict[str, Any],
    evidence: list[dict[str, Any]],
    applied_steps: int,
) -> tuple[list[dict[str, Any]] | None, str | None]:
    """``(plan, None)`` reversing what card *kind* applied, or ``(None, reason)``."""
    from kiro_crew.change_card_catalog_plans import step

    if kind == kinds.KIND_SKILL_REMOVE:
        return None, UNDO_FILES_NOT_KEPT
    if applied_steps < 1:
        return None, "nothing_applied"
    made = evidence[0] if evidence else {}
    if kind == kinds.KIND_SKILL_INSTALL:
        key = made.get("key") or before.get("key")
        if not isinstance(key, str) or not key:
            return None, "nothing_applied"
        return [step("DELETE", skill_path(key))], None
    name = made.get("name") or before.get("app_name")
    if not isinstance(name, str) or not name:
        return None, "nothing_applied"
    return [step("POST", _app_path(name, "uninstall"), {})], None


__all__ = [
    "IMPORT_ROUTE",
    "INSTALL_ROUTE",
    "SKILL_DELETE_ROUTE",
    "UNDO_FILES_NOT_KEPT",
    "build_preview",
    "build_undo",
    "skill_path",
]
