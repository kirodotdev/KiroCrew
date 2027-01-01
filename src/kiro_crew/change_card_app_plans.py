"""The preview, the apply plan and the Undo of each app card kind.

Every step is a route the App Store already calls (``apps/routes.py``), so a card
does nothing the store cannot. The install card's plan installs the row the preview
read, then turns the app on with ``grantsConsent.agentTools`` holding exactly the
tool entries the card listed: the enable route approves only entries the installed
manifest still declares, so a tool that changed after the preview stays waiting
(decision: "Pressing an app card approves exactly the tools it lists").
The install itself approves the other grants the row discloses, as the App Store's
install does, except the families only the owner approves on the app's page
(``apps.owner_approved_families``): the card lists the two apart.

An Undo is offered only where the reverse is a route call that restores the state:
an install is uninstalled (its data kept), an uninstall reinstalls the version the
registry still offers and turns the app back on with the tools it had, and on/off
flip back. An update has none: the registry offers its current version only.
"""

from __future__ import annotations

import json
from typing import Any

from kiro_crew import change_card_app_kinds as kinds

#: Undo reasons the app kinds give (``undo_unavailable_reason``).
UNDO_NO_EARLIER_VERSION = "registry_keeps_no_earlier_version"
UNDO_NOT_FROM_A_REGISTRY = "not_from_a_registry"
UNDO_OTHER_VERSION = "registry_offers_another_version"

#: The ``field`` of an agent tool's row, of a grant the install approves, and of a grant
#: left waiting for the app's page (``website/src/cards/AppToolsBody.tsx`` draws them).
TOOL_FIELD = "app_agent_tool"
INSTALL_GRANT_FIELD = "app_grant_install"
GRANT_FIELD = "app_grant"

#: The ``field`` of each other row an app card shows, which the dashboard labels in
#: the reader's language (``website/src/cards/CardChanges.tsx``).
STATE_FIELD = "app_state"
VERSION_FIELD = "app_version"
TRUST_FIELD = "app_trust"
DATA_FIELD = "app_data"
SWITCH_FIELD = "app_switch"

#: The codes a state, data or switch row carries as its value; the dashboard words them.
NOT_INSTALLED = "not_installed"
INSTALLED = "installed"
REMOVED = "removed"
KEPT = "kept"
ON = "on"
OFF = "off"


def _fail(code: str, message: str) -> Exception:
    from kiro_crew.change_card_catalog_kinds import CardCatalogError

    return CardCatalogError(code, message)


def _app_path(name: str, action: str) -> str:
    from kiro_crew.change_card_catalog_plans import _q

    return f"/api/apps/{_q(name)}/{action}"


def _grant_text(value: Any) -> str:
    """*value* as a grant row's text: a list as its entries joined by ", ", and an
    object as JSON, which the card reads to name what it opens (``chatLaunch``)."""
    if value is True:
        return "yes"
    if isinstance(value, list):
        return ", ".join(str(v) if not isinstance(v, (dict, list)) else "…" for v in value)
    if isinstance(value, dict):
        return json.dumps(value, sort_keys=True, ensure_ascii=False)
    return str(value)


def _enable_body(entries: list[str]) -> dict[str, Any]:
    """The enable body that approves exactly *entries* (none: a plain enable)."""
    return {"grantsConsent": {"agentTools": list(entries)}} if entries else {}


def tool_rows(tools: list[dict[str, str]]) -> list[dict[str, Any]]:
    """One row per agent tool: its name and what the app says it does."""
    from kiro_crew.change_card_catalog_plans import _display

    return [
        {"field": TOOL_FIELD, "label": t["name"], "after": _display(t.get("description", ""))}
        for t in tools
    ]


def asks_for_something(family: str, value: Any) -> bool:
    """Whether a manifest's *value* for permission *family* grants the app anything.

    ``false``, ``null``, an empty ``memory`` and an empty list or mapping ask for
    nothing. An empty ``mcpTools`` is the one empty value that does: it means every
    tool (``update_consent.widened_permissions``).
    """
    if family == "mcpTools" and isinstance(value, list):
        return True
    return value is not None and value is not False and value not in ("", [], {})


def grant_rows(grants: dict[str, Any]) -> list[dict[str, Any]]:
    """One row per other grant the app asks for: one the install approves, or one an
    install never approves, which waits for the owner on the app's page. A family the
    manifest names with a value that asks for nothing (:func:`asks_for_something`)
    has no row, since the card would list it as allowed."""
    from kiro_crew.apps.owner_approved_families import OWNER_APPROVED_FAMILIES
    from kiro_crew.change_card_catalog_plans import _display

    return [
        {
            "field": GRANT_FIELD if key in OWNER_APPROVED_FAMILIES else INSTALL_GRANT_FIELD,
            "label": key,
            "after": _display(_grant_text(value)),
        }
        for key, value in sorted(grants.items())
        if asks_for_something(key, value)
    ]


def without_unasked_grants(changes: Any, snap: Any) -> Any:
    """An install card's stored *changes* less the grant rows of families its snapshot's
    manifest asks nothing of: the rows a build that listed every family stored, as
    :func:`grant_rows` builds them now. *changes* unchanged when it is not a list."""
    if not isinstance(changes, list) or not isinstance(snap, dict):
        return changes
    row = snap.get("row")
    raw = row.get("grants") if isinstance(row, dict) else None
    grants: dict[str, Any] = raw if isinstance(raw, dict) else {}
    fields = (GRANT_FIELD, INSTALL_GRANT_FIELD)
    return [
        c
        for c in changes
        if not (
            isinstance(c, dict)
            and c.get("field") in fields
            and c.get("label") in grants
            and not asks_for_something(str(c["label"]), grants[c["label"]])
        )
    ]


def python_text_grants(changes: list[dict[str, Any]], snap: Any) -> list[dict[str, Any]]:
    """An install card's *changes* with each grant row of an object its snapshot's
    manifest asks for (``chatLaunch``) in Python's ``str`` of that object: the rows a
    build that wrote no JSON for an object stored."""
    from kiro_crew.change_card_catalog_plans import _display

    row = snap.get("row") if isinstance(snap, dict) else None
    raw = row.get("grants") if isinstance(row, dict) else None
    grants: dict[str, Any] = raw if isinstance(raw, dict) else {}
    fields = (GRANT_FIELD, INSTALL_GRANT_FIELD)
    return [
        (
            {**c, "after": _display(str(grants[str(c.get("label"))]))}
            if c.get("field") in fields and isinstance(grants.get(str(c.get("label"))), dict)
            else c
        )
        for c in changes
    ]


def trust_row(name: str, repository: str) -> dict[str, Any]:
    """The row naming the trust grant a press makes: its repository, or the app (local)."""
    from kiro_crew.change_card_catalog_plans import _display

    return {
        "field": TRUST_FIELD,
        "label": "Code from",
        "after": _display(repository or name),
    }


def legacy_trust_changes(changes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A trust card's *changes* as a build before :func:`trust_row` stored them: the
    repository labelled "Repository", with no field."""
    return [
        (
            {"label": "Repository", "after": row.get("after")}
            if row.get("field") == TRUST_FIELD
            else row
        )
        for row in changes
    ]


def _trust_step(name: str, repository: str) -> dict[str, Any]:
    """The Security page's trust grant for *name*, bound to *repository* (none: local)."""
    from kiro_crew.change_card_catalog_plans import _q, step

    body = {"repository": repository} if repository else None
    return step("POST", f"/api/security/trusted-apps/{_q(name)}", body)


def _install_preview(p: dict[str, Any], snap: dict[str, Any], out: dict[str, Any]) -> None:
    from kiro_crew.change_card_catalog_kinds import RISK_CODE_EXEC, RISK_WIDEN
    from kiro_crew.change_card_catalog_plans import step

    name = p["name"]
    row = snap.get("row") or {}
    if snap.get("installed"):
        raise _fail("already_installed", f"'{name}' is already installed")
    if not row.get("in_registry"):
        raise _fail("not_in_a_registry", f"'{name}' is not in any registry the App Store lists")
    if p.get("registry") and row.get("registry") != p["registry"]:
        raise _fail(
            "not_in_a_registry",
            f"the App Store installs '{name}' from another registry than '{p['registry']}'",
        )
    if row.get("clone_target_refused"):
        raise _fail(
            "unsupported_repository",
            f"'{name}' lists a repository address the App Store does not install from",
        )
    if row.get("official"):
        raise _fail(
            "official_app_not_covered",
            f"'{name}' is an official registry app, and change cards do not install those"
            " yet: the App Store reads only what the official catalog lists about it, not"
            " the app's own manifest, so the card cannot show what it allows. Tell the"
            " person to install it from its App Store page",
        )
    if not row.get("lists_manifest"):
        raise _fail(
            "manifest_not_listed",
            f"the registry lists no manifest for '{name}', so the card cannot show what"
            " it allows; install it from its App Store page",
        )
    grants = row.get("grants") or {}
    if grants.get("sessionApproval"):
        raise _fail(
            "asks_on_app_page",
            f"'{name}' asks to approve tool calls in your chats; install it from its App Store page",
        )
    if snap.get("trust_mismatch"):
        raise _fail(
            "trust_repository_mismatch",
            f"'{name}' is trusted for another repository; revoke that on the Security page first",
        )
    tools = row.get("tools") or []
    out["title"] = f"Install app {name}"
    out["changes"] = [
        {"field": STATE_FIELD, "label": "App", "before": NOT_INSTALLED, "after": INSTALLED}
    ]
    if row.get("version"):
        out["changes"].append({"field": VERSION_FIELD, "label": "Version", "after": row["version"]})
    out["changes"] += tool_rows(tools) + grant_rows(grants)
    plan: list[dict[str, Any]] = []
    out["risk"] = RISK_CODE_EXEC
    if snap.get("trust_needed"):
        repository = row.get("trust_repository") or ""
        out["changes"].append(trust_row(name, repository))
        out["risk"] = RISK_WIDEN
        plan.append(_trust_step(name, repository))
    # The install approves no permission beyond the ones this card lists.
    shown = {"permissions": grants}
    plan.append(step("POST", "/api/apps/registry/install", {"name": name, "shownGrants": shown}))
    plan.append(step("POST", _app_path(name, "enable"), _enable_body([t["entry"] for t in tools])))
    out["apply"] = plan


def _update_preview(p: dict[str, Any], snap: dict[str, Any], out: dict[str, Any]) -> None:
    from kiro_crew.change_card_catalog_kinds import RISK_CODE_EXEC, RISK_WIDEN
    from kiro_crew.change_card_catalog_plans import step

    name = p["name"]
    if not snap.get("installed"):
        raise _fail("not_found", f"no installed app '{name}'")
    if not snap.get("from_registry"):
        raise _fail("not_from_a_registry", f"'{name}' was not installed from a registry")
    row = snap.get("row") or {}
    if not row.get("in_registry"):
        raise _fail("not_in_a_registry", f"'{name}' is not in any registry the App Store lists")
    if row.get("version") and row.get("version") == snap.get("version"):
        raise _fail("no_change", f"'{name}' is already at version {row['version']}")
    out["title"] = f"Update app {name}"
    out["changes"] = [
        {
            "field": VERSION_FIELD,
            "label": "Version",
            "before": snap.get("version") or "",
            "after": row.get("version") or "",
        }
    ]
    # The press approves the tools it lists, so an app that is off, and stays off, lists
    # none: its turn-on card lists them.
    tools = (row.get("tools") or []) if snap.get("enabled") else []
    out["changes"] += tool_rows(tools)
    body: dict[str, Any] = {}
    out["risk"] = RISK_CODE_EXEC
    if snap.get("local_trust_only") and row.get("trust_repository"):
        # The app is trusted for its local folder only: the update moves that grant to
        # the repository it installs from, which widens what the grant covers.
        body["trustRepository"] = row["trust_repository"]
        out["changes"].append(trust_row(name, row["trust_repository"]))
        out["risk"] = RISK_WIDEN
    out["apply"] = [step("POST", _app_path(name, "update"), body)]
    if tools:
        # As the app's page approves a tool: the enable route with its entry.
        out["apply"].append(
            step("POST", _app_path(name, "enable"), _enable_body([t["entry"] for t in tools]))
        )
    out["undo_unavailable_reason"] = UNDO_NO_EARLIER_VERSION


def _uninstall_preview(p: dict[str, Any], snap: dict[str, Any], out: dict[str, Any]) -> None:
    from kiro_crew.change_card_catalog_kinds import RISK_TIGHTEN
    from kiro_crew.change_card_catalog_plans import step

    name = p["name"]
    if not snap.get("installed"):
        raise _fail("not_found", f"no installed app '{name}'")
    out["title"] = f"Uninstall app {name}"
    out["changes"] = [
        {"field": STATE_FIELD, "label": "App", "before": INSTALLED, "after": REMOVED},
        {"field": DATA_FIELD, "label": "Its data", "after": KEPT},
    ]
    out["risk"] = RISK_TIGHTEN
    # An empty body: the route keeps the app's data unless ``purge_data`` is true.
    out["apply"] = [step("POST", _app_path(name, "uninstall"), {})]
    reason = _uninstall_undo_refusal(snap)
    if reason:
        out["undo_unavailable_reason"] = reason


def _toggle_preview(
    kind: str, p: dict[str, Any], snap: dict[str, Any], out: dict[str, Any]
) -> None:
    from kiro_crew.change_card_catalog_kinds import RISK_CODE_EXEC, RISK_TIGHTEN
    from kiro_crew.change_card_catalog_plans import step

    name = p["name"]
    on = kind == kinds.KIND_APP_ENABLE
    if not snap.get("installed"):
        raise _fail("not_found", f"no installed app '{name}'")
    if bool(snap.get("enabled")) is on:
        raise _fail("no_change", f"'{name}' is already {'on' if on else 'off'}")
    out["title"] = f"Turn {'on' if on else 'off'} app {name}"
    out["changes"] = [
        {
            "field": SWITCH_FIELD,
            "label": name,
            "before": OFF if on else ON,
            "after": ON if on else OFF,
        }
    ]
    # Turning an app on starts its backend and lists its tools; off stops them. The
    # press approves exactly the tools the card lists.
    tools = (snap.get("tools") or []) if on else []
    out["changes"] += tool_rows(tools)
    out["risk"] = RISK_CODE_EXEC if on else RISK_TIGHTEN
    body = _enable_body([t["entry"] for t in tools])
    out["apply"] = [step("POST", _app_path(name, "enable" if on else "disable"), body)]


def trust_preview(p: dict[str, Any], snap: dict[str, Any], out: dict[str, Any]) -> None:
    """Fill *out* for ``trust.app``: the grant the trust route makes, bound as it binds it.

    The repository is the route's own (``app_card_readers.trust_target``), so a card
    for a registry app the agent named alone is still the grant its press makes; a
    repository the agent gave must be that one.
    """
    from kiro_crew.apps.registry import _grant_repository
    from kiro_crew.change_card_catalog_kinds import RISK_WIDEN

    name = p["name"]
    if snap.get("trusted"):
        raise _fail("no_change", f"'{name}' is already trusted")
    if snap.get("known") is False:
        raise _fail("not_found", f"app '{name}' is neither installed nor in a known registry")
    if "repository" not in snap:
        # Stored by a build whose snapshot named no repository: its press sends the
        # one the card's parameters name, as that build's did.
        repository = str(p.get("repository") or "")
    else:
        repository = str(snap.get("repository") or "")
        if p.get("repository") and _grant_repository(p["repository"]) != repository:
            raise _fail(
                "repository_mismatch",
                f"'{name}' runs code from {repository or 'its local folder'},"
                f" not {p['repository']}",
            )
    out["title"] = f"Trust app {name}"
    out["changes"] = [{"label": name, "before": "not trusted", "after": "trusted"}]
    if repository:
        # The press sends this repository as the one the person saw, so it is shown,
        # named as the install card names the code its trust covers.
        out["changes"].append(trust_row(name, repository))
    out["risk"] = RISK_WIDEN
    out["apply"] = [_trust_step(name, repository)]


def build_preview(kind: str, p: dict[str, Any], snap: dict[str, Any], out: dict[str, Any]) -> None:
    """Fill *out* (title, changes, risk, apply) for app card *kind*."""
    if kind == kinds.KIND_APP_INSTALL:
        _install_preview(p, snap, out)
    elif kind == kinds.KIND_APP_UPDATE:
        _update_preview(p, snap, out)
    elif kind == kinds.KIND_APP_UNINSTALL:
        _uninstall_preview(p, snap, out)
    else:
        _toggle_preview(kind, p, snap, out)


def _uninstall_undo_refusal(before: dict[str, Any]) -> str | None:
    from kiro_crew.apps.registry import is_registry_source

    if not is_registry_source(str(before.get("source") or "")):
        return UNDO_NOT_FROM_A_REGISTRY
    row = before.get("row") or {}
    if not row.get("in_registry") or row.get("version") != before.get("version"):
        return UNDO_OTHER_VERSION
    # The registry's row for this name is another repository's app, or another
    # registry's copy (another branch, say): not this one again.
    came_from, offered = before.get("installed_repository"), row.get("repository")
    if came_from and offered and came_from != offered:
        return UNDO_OTHER_VERSION
    # An empty id is the official catalog, which no named registry is.
    listed_by, offered_by = before.get("installed_registry"), row.get("registry")
    if (
        listed_by is not None
        and offered_by is not None
        and not _same_registry(listed_by, offered_by)
    ):
        return UNDO_OTHER_VERSION
    return None


def _same_registry(a: str, b: str) -> bool:
    """Whether two registry ids name one registry, as the update's pinned row reads them."""
    from kiro_crew.apps.registry import _same_git_target

    return a == b or _same_git_target(a, b)


def build_undo(
    kind: str, p: dict[str, Any], before: dict[str, Any], applied_steps: int
) -> tuple[list[dict[str, Any]] | None, str | None]:
    """``(plan, None)`` reversing what an app card applied, or ``(None, reason)``."""
    from kiro_crew.change_card_catalog_plans import step

    name = p["name"]
    if kind == kinds.KIND_APP_INSTALL:
        # The trust grant, when the card made one, is the first write; the install is next.
        if applied_steps <= (1 if before.get("trust_needed") else 0):
            return None, "nothing_applied"
        return [step("POST", _app_path(name, "uninstall"), {})], None
    if kind == kinds.KIND_APP_UNINSTALL:
        reason = _uninstall_undo_refusal(before)
        if reason:
            return None, reason
        plan = []
        repository = str(before.get("trust_repository") or "")
        if before.get("trusted") and repository and not before.get("third_party_allowed"):
            # The uninstall dropped the grant, and the reinstall is refused without it:
            # the same owner-only trust step an install card takes first.
            plan.append(_trust_step(name, repository))
        # The reinstall approves no permission the uninstalled app did not hold.
        shown = before.get("installed_grants") or {}
        plan.append(
            step("POST", "/api/apps/registry/install", {"name": name, "shownGrants": shown})
        )
        if before.get("enabled"):
            plan.append(
                step(
                    "POST",
                    _app_path(name, "enable"),
                    _enable_body(before.get("approved_tools") or []),
                )
            )
        return plan, None
    if kind == kinds.KIND_APP_ENABLE:
        plan = [step("POST", _app_path(name, "disable"), {})]
        # Turning the app off keeps its tool approvals: take back the ones this press gave.
        had = set(before.get("approved_tools") or [])
        gave = [t["entry"] for t in before.get("tools") or [] if t.get("entry") not in had]
        from kiro_crew.apps.routes import MAX_AGENT_TOOLS_REVOKE as most

        for start in range(0, len(gave), most):
            revoke = {"agentToolsRevoke": gave[start : start + most]}
            plan.append(step("POST", _app_path(name, "enable"), revoke))
        return plan, None
    if kind == kinds.KIND_APP_DISABLE:
        return [step("POST", _app_path(name, "enable"), {})], None
    return None, UNDO_NO_EARLIER_VERSION


__all__ = [
    "GRANT_FIELD",
    "INSTALL_GRANT_FIELD",
    "TOOL_FIELD",
    "UNDO_NOT_FROM_A_REGISTRY",
    "UNDO_NO_EARLIER_VERSION",
    "UNDO_OTHER_VERSION",
    "asks_for_something",
    "build_preview",
    "build_undo",
    "grant_rows",
    "legacy_trust_changes",
    "tool_rows",
    "trust_preview",
    "without_unasked_grants",
]
