"""What an app card reads before it is shown, before its press and before its Undo.

One blocking :func:`snapshot` per app card kind (:mod:`kiro_crew.change_card_app_kinds`),
called off the event loop by ``change_cards_readers._sync_read_state``. The install card
reads the same registry row the install route acts on (``registry.get_registry_app``),
so the tools it lists are the ones the store discloses for that row, each with its grant
entry (``tool@sha256``). The press compares a fresh snapshot with the preview's, so a
tool whose entry changed in between refuses the step (``changed_since_preview``).

:func:`undo_changed` is the compare-and-set an Undo runs on: only the fields that say
the app is still what the card left (installed, version, source, on or off).
"""

from __future__ import annotations

from typing import Any

from kiro_crew import change_card_app_kinds as kinds

#: The manifest families an install card lists but its press does not approve:
#: they stay waiting on the app's page, which keeps its own approval.
_SESSION_APPROVAL = "sessionApproval"


def _fail(code: str, message: str) -> Exception:
    from kiro_crew.change_card_catalog_kinds import CardCatalogError

    return CardCatalogError(code, message)


def _registry_row(name: str) -> dict[str, Any] | None:
    """The row ``POST /api/apps/registry/install`` acts on for *name*, or ``None``."""
    from kiro_crew.apps import official_catalog, registry

    try:
        return registry.get_registry_app(name)
    except official_catalog.CatalogUnavailable:
        raise _fail(
            "registry_unavailable", "the app registry cannot be read right now; try again"
        ) from None


def _dict_at(holder: Any, key: str) -> dict[str, Any]:
    """``holder[key]`` when both are dicts, else an empty dict."""
    value = holder.get(key) if isinstance(holder, dict) else None
    return value if isinstance(value, dict) else {}


def disclosed_tools(row: dict[str, Any]) -> list[dict[str, str]]:
    """Each agent tool the row discloses: ``{name, description, entry}``, as listed."""
    block = _dict_at(_dict_at(row, "manifest"), "agentTools")
    out: list[dict[str, str]] = []
    for tool in block.get("tools") or []:
        if not isinstance(tool, dict):
            continue
        name, entry = tool.get("name"), tool.get("entry")
        if isinstance(name, str) and isinstance(entry, str) and name and entry:
            description = tool.get("description")
            out.append(
                {
                    "name": name,
                    "description": description if isinstance(description, str) else "",
                    "entry": entry,
                }
            )
    return out


def installed_tools(name: str) -> list[dict[str, str]]:
    """Each agent tool installed *name* exposes, as ``disclosed_tools`` lists a row's,
    each entry computed from its manifest as the enable route approves it. Blocking."""
    from kiro_crew.apps.agent_tool_grants import manifest_block, tool_entry
    from kiro_crew.apps.manager import get_app_manifest

    manifest = get_app_manifest(name)
    block = manifest_block(manifest) if manifest is not None else None
    if block is None or not block.route:
        return []
    return [
        {"name": t.name, "description": t.description or "", "entry": tool_entry(block.route, t)}
        for t in block.tools
    ]


def _update_row(name: str) -> dict[str, Any] | None:
    """The row ``POST /api/apps/<name>/update`` updates from: the registry the app was
    installed from, never another one listing the same name."""
    from kiro_crew.apps import registry as reg

    entry, refusal = reg._resolve_install_entry(name)
    if refusal:
        raise _fail("not_in_a_registry", refusal)
    return entry


def installed_grants(name: str, approved: dict[str, Any]) -> dict[str, Any]:
    """The ``permissions`` installed *name* declares and the grants it holds, *approved*.

    An uninstall's Undo reinstalls no more (``card_install_grants``): an entry that
    waited for the owner waits again. ``{}`` when the manifest cannot be read. Blocking.
    """
    from kiro_crew.apps.manager import get_app_manifest

    manifest = get_app_manifest(name)
    if manifest is None:
        return {}
    return {"permissions": manifest.permissions.to_dict(), "approved": approved}


def disclosed_grants(row: dict[str, Any]) -> dict[str, Any]:
    """The row's disclosed ``permissions``: each family it asks for, as the store shows it."""
    return dict(_dict_at(_dict_at(row, "manifest"), "permissions"))


def _row_view(row: dict[str, Any] | None) -> dict[str, Any]:
    """What a card reads of the registry *row*.

    ``registry.get_registry_app`` returns the row unstamped: the App Store's listing
    adds ``trustRepository`` for the browser, the row itself carries only its clone
    target. ``trust_repository`` is that target as the trust route and the update
    route's local-to-repository switch resolve it, the consent proof they compare.
    """
    from kiro_crew.apps.local_trust_switch import entry_repository
    from kiro_crew.apps.registry import _entry_git_url, _git_target_is_unsupported

    if row is None:
        return {"in_registry": False}
    return {
        "in_registry": True,
        "registry": str(row.get("_registry") or ""),
        # The official registry's rows (the catalog and the bundled seed) carry no
        # ``_registry``: the App Store reads no manifest of theirs before install.
        "official": not row.get("_registry"),
        "version": str(row.get("version") or ""),
        "tools": disclosed_tools(row),
        "grants": disclosed_grants(row),
        # A row without its manifest shows no tool or grant the install would approve.
        "lists_manifest": isinstance(row.get("manifest"), dict),
        "trust_repository": entry_repository(row),
        # A clone target the install path and the trust route both refuse.
        "clone_target_refused": _git_target_is_unsupported(_entry_git_url(row)),
    }


def _trust_needed(name: str, row: dict[str, Any]) -> tuple[bool, bool]:
    """``(needed, mismatch)``: whether installing *row* needs a trust grant first.

    ``mismatch`` is an app already trusted for another repository: that grant is
    revoked on the Security page first, as the install route says.
    """
    from kiro_crew.apps.execution import (
        repository_bound_grant_denied,
        third_party_execution_allowed,
        trusted_app_names,
        trusted_app_repository,
    )
    from kiro_crew.apps.registry_pipeline.git_targets import _entry_git_url

    if third_party_execution_allowed():
        return False, False
    if name not in trusted_app_names():
        return True, False
    if repository_bound_grant_denied(name, repository=_entry_git_url(row)) is None:
        return False, False
    return not trusted_app_repository(name), bool(trusted_app_repository(name))


def _held_grant(name: str) -> dict[str, Any]:
    """Whether *name* holds a trust grant of its own, the repository it is bound to, and
    whether every third-party app may run anyway."""
    from kiro_crew.apps.execution import (
        third_party_execution_allowed,
        trusted_app_names,
        trusted_app_repository,
    )

    return {
        "trusted": name in trusted_app_names(),
        "trust_repository": trusted_app_repository(name),
        "third_party_allowed": third_party_execution_allowed(),
    }


def _local_trust_only(name: str) -> bool:
    """Whether *name* is trusted for its local source only (an update must switch it)."""
    from kiro_crew.apps.execution import trusted_app_repository, trusted_local_app_names

    return name in trusted_local_app_names() and not trusted_app_repository(name)


def trust_target(name: str) -> dict[str, Any]:
    """The grant ``POST /api/security/trusted-apps/<name>`` makes, read as it reads it.

    ``repository`` is the consent proof that route compares (``""`` for a local app),
    so a trust card shows and sends it; ``known`` is ``False`` for a name the route
    refuses as neither installed nor in a registry. Blocking.
    """
    from kiro_crew.apps import official_catalog
    from kiro_crew.apps import registry as reg
    from kiro_crew.apps.manager import get_app

    installed = get_app(name)
    if installed is None:
        row = _registry_row(name)
        if row is None or _row_view(row)["clone_target_refused"]:
            return {"known": False, "repository": ""}
        return {"known": True, "repository": _row_view(row)["trust_repository"]}
    try:
        known, repository = reg.resolve_installed_trust_repository(installed)
    except official_catalog.CatalogUnavailable:
        raise _fail(
            "registry_unavailable", "the app registry cannot be read right now; try again"
        ) from None
    return {"known": known, "repository": repository}


def snapshot(kind: str, p: dict[str, Any], evidence: Any = ()) -> dict[str, Any]:
    """The gateway's read of the app card *kind* acts on. Blocking.

    With *evidence* it is the read after the Apply, or before its Undo: an install or
    an update then reads the installed record alone, which is all its Undo compares,
    so an unreachable registry refuses neither.
    """
    from kiro_crew.apps.manager import _credential_free_source_metadata as no_secret
    from kiro_crew.apps.manager import get_app
    from kiro_crew.apps.registry import is_registry_source
    from kiro_crew.dashboard.handlers import undo_identity_guard as undo_guard

    name = p["name"]
    info = get_app(name, grant_rows=False)
    snap: dict[str, Any] = {"installed": info is not None}
    if info is not None:
        approved = _dict_at(info, "approvedGrants")
        snap.update(
            version=str(info.get("version") or ""),
            enabled=bool(info.get("enabled")),
            # The card keeps its reads, so an old record's clone credentials stay out.
            source=no_secret(str(info.get("source") or "")),
            # Another install of the same name, made since, has another time.
            installed_at=str(info.get("installedAt") or ""),
            # What the route of a step that removes or switches it compares under
            # the app's lifecycle lock.
            fingerprint=undo_guard.app_fingerprint(info),
        )
        if kind in (kinds.KIND_APP_UNINSTALL, kinds.KIND_APP_ENABLE):
            # An enable's Undo takes back the tools its press approved, never these.
            snap["approved_tools"] = sorted(
                e for e in approved.get("agentTools") or [] if isinstance(e, str)
            )
    if evidence and kind in (kinds.KIND_APP_INSTALL, kinds.KIND_APP_UPDATE):
        return snap
    if kind == kinds.KIND_APP_INSTALL:
        row = _registry_row(name)
        snap["row"] = _row_view(row)
        if row is not None and info is None:
            needed, mismatch = _trust_needed(name, row)
            snap["trust_needed"], snap["trust_mismatch"] = needed, mismatch
    elif kind == kinds.KIND_APP_ENABLE and info is not None:
        # The press approves exactly the tools it lists.
        snap["tools"] = installed_tools(name)
    elif kind == kinds.KIND_APP_UPDATE and info is not None:
        snap["from_registry"] = is_registry_source(snap["source"])
        if snap["from_registry"]:
            snap["row"] = _row_view(_update_row(name))
            snap["local_trust_only"] = _local_trust_only(name)
    elif kind == kinds.KIND_APP_UNINSTALL:
        if info is not None:
            # The uninstall drops the app's own trust grant; its Undo makes it again.
            snap.update(_held_grant(name))
            snap["installed_repository"] = _installed_repository(info)
            snap["installed_registry"] = no_secret(str(info.get("sourceRegistry") or ""))
            snap["installed_grants"] = installed_grants(name, approved)
        # Read whether the app is installed or not: the Undo reinstalls the version
        # the registry still offers, and refuses once it offers another.
        source = snap.get("source", "")
        if info is None or is_registry_source(source):
            row = _registry_row(name)
            snap["row"] = {
                "in_registry": row is not None,
                "version": _row_view(row).get("version", ""),
                # The reinstall takes this row: a repository or a registry other than
                # the one the app came from is another app of the same name.
                "repository": _row_view(row).get("trust_repository", ""),
                "registry": _row_view(row).get("registry", ""),
            }
    return snap


def _installed_repository(info: dict[str, Any]) -> str:
    """The repository installed *info* came from, as the trust route binds it. Blocking."""
    from kiro_crew.apps import official_catalog
    from kiro_crew.apps import registry as reg

    try:
        return reg.resolve_installed_trust_repository(info)[1]
    except official_catalog.CatalogUnavailable:
        raise _fail(
            "registry_unavailable", "the app registry cannot be read right now; try again"
        ) from None


def undo_changed(kind: str, current: Any, after: Any) -> bool:
    """Whether the app an Undo would reverse differs from what the card left."""
    cur, then = current or {}, after or {}
    if kind == kinds.KIND_APP_INSTALL:
        keys: tuple[str, ...] = ("installed", "version", "source", "installed_at")
    elif kind == kinds.KIND_APP_UNINSTALL:
        return cur.get("installed") is not False or (cur.get("row") or {}) != (
            then.get("row") or {}
        )
    else:
        keys = ("installed", "enabled", "installed_at")
    return any(cur.get(k) != then.get(k) for k in keys)


def after_shows(kind: str, after: Any) -> bool:
    """Whether the read after an Apply shows what the card wrote."""
    a = after or {}
    if kind == kinds.KIND_APP_UNINSTALL:
        return a.get("installed") is False
    if kind == kinds.KIND_APP_ENABLE:
        return a.get("enabled") is True
    if kind == kinds.KIND_APP_DISABLE:
        return a.get("enabled") is False
    # An install, also one whose enable failed: its Undo compares only what installed.
    return a.get("installed") is True


#: App kinds whose Undo has a second step: each step is its own route's check. An
#: enable's second step only takes back tool approvals, which narrows.
MULTI_STEP_UNDO = frozenset({kinds.KIND_APP_UNINSTALL, kinds.KIND_APP_ENABLE})


__all__ = [
    "MULTI_STEP_UNDO",
    "after_shows",
    "disclosed_grants",
    "disclosed_tools",
    "installed_tools",
    "snapshot",
    "trust_target",
    "undo_changed",
]
