"""The change-card kinds that install and remove a skill, and import a plugin as an app.

Three kinds, each acting through a route the dashboard already has or one this
family adds: ``skill.install`` (the Skills page's Add Skill install),
``skill.remove`` (its delete) and ``plugin.import`` (``POST /api/apps/import-plugin``,
which converts a Claude Code or Codex plugin folder into an app and installs it
turned off). The catalog's kind table and parameter check ask this module once
(:func:`rows`, :func:`clean`); the preview and the Undo are
:mod:`kiro_crew.change_card_skill_plans`, the state read
:mod:`kiro_crew.dashboard.skill_card_readers`.

A plugin comes only from the asking chat's own folder: the gateway sets
``workspace`` from that chat (:data:`GATEWAY_FIELDS`), never the agent, and the
import route refuses a folder outside it or one reached through a link.

Pure and import-light: the catalog is imported lazily inside functions, as the
other kind modules do.
"""

from __future__ import annotations

import re
from typing import Any

KIND_SKILL_INSTALL = "skill.install"
KIND_SKILL_REMOVE = "skill.remove"
KIND_PLUGIN_IMPORT = "plugin.import"

#: Every kind of this family.
KINDS = frozenset({KIND_SKILL_INSTALL, KIND_SKILL_REMOVE, KIND_PLUGIN_IMPORT})

#: What the Undo of each kind does, as its button names it (``catalog.undo_label``): an
#: imported plugin is an app, so its Undo uninstalls it. A removal has no Undo (the
#: skill's files are not kept), so it has no name here.
UNDO_LABELS = {KIND_SKILL_INSTALL: "remove_skill", KIND_PLUGIN_IMPORT: "uninstall_app"}

#: The asking chat's folder a ``plugin.import`` card imports from, set by the gateway.
PARAM_WORKSPACE = "workspace"
#: The fields of a card the gateway sets; a caller that names one is refused.
GATEWAY_FIELDS = (PARAM_WORKSPACE,)

#: A skill registry's name as the Skills page's providers carry it.
PROVIDER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
#: A skill's key as the Skills page lists it: ``/``-joined segments, none of them a dot run.
SKILL_KEY_RE = re.compile(r"^(?!.*(?:^|/)\.{1,2}(?:/|$))[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)*$")
_SKILL_ID_MAX = 512
_SKILL_KEY_MAX = 256
_PATH_MAX = 4096
_NAME_MAX = 64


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
            KIND_SKILL_INSTALL,
            "Install a skill from a skill registry, as the Skills page's Add Skill does; "
            "it is in your skills from the next turn. Find it with skill_discover and pass "
            "that row's provider and id. The card lists the skill's files. name: a folder "
            "name for it, only when the user asked for one.",
            _schema(
                {
                    "provider": {"type": "string"},
                    "skill_id": {"type": "string"},
                    "name": {"type": "string"},
                },
                ["provider", "skill_id"],
            ),
            (),
        ),
        (
            KIND_SKILL_REMOVE,
            "Remove an installed skill, by its name as the Skills page lists it or by its "
            "key. Its files are deleted.",
            _schema({"name": {"type": "string"}}, ["name"]),
            (),
        ),
        (
            KIND_PLUGIN_IMPORT,
            "Import a Claude Code or Codex plugin folder as an app and turn it on. "
            "source_path: the plugin's folder, inside this chat's folder (absolute, or "
            "relative to it). The card lists the skills and MCP servers it brings. name: "
            "the app's name, only when the user asked for one.",
            _schema(
                {"source_path": {"type": "string"}, "name": {"type": "string"}},
                ["source_path"],
            ),
            (),
        ),
    )


def clean(kind: str, p: dict[str, Any]) -> dict[str, Any]:
    """Normalize the parameters of card *kind*. Raises ``CardCatalogError``."""
    from kiro_crew.change_card_catalog_kinds import _clean_str, _only

    if kind == KIND_SKILL_INSTALL:
        _only(p, {"provider", "skill_id", "name"})
        out: dict[str, Any] = {
            "provider": _clean_str(p, "provider", max_len=64, pattern=PROVIDER_RE),
            "skill_id": _clean_str(p, "skill_id", max_len=_SKILL_ID_MAX),
        }
        name = _clean_str(p, "name", required=False, max_len=_NAME_MAX)
        if name:
            out["name"] = name
        return out
    if kind == KIND_SKILL_REMOVE:
        _only(p, {"name"})
        return {"name": _clean_str(p, "name", max_len=_SKILL_KEY_MAX, pattern=SKILL_KEY_RE)}
    _only(p, {"source_path", "name", PARAM_WORKSPACE})
    out = {"source_path": _clean_str(p, "source_path", max_len=_PATH_MAX)}
    name = _clean_str(p, "name", required=False, max_len=_NAME_MAX)
    if name:
        out["name"] = name
    workspace = _clean_str(p, PARAM_WORKSPACE, required=False, max_len=_PATH_MAX)
    if workspace:
        out[PARAM_WORKSPACE] = workspace
    return out


__all__ = [
    "GATEWAY_FIELDS",
    "KINDS",
    "KIND_PLUGIN_IMPORT",
    "KIND_SKILL_INSTALL",
    "KIND_SKILL_REMOVE",
    "PARAM_WORKSPACE",
    "PROVIDER_RE",
    "SKILL_KEY_RE",
    "clean",
    "rows",
]
