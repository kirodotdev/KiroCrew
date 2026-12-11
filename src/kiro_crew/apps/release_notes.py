"""What the host's app release-notes dialog shows, and the field an app row carries.

``contributes.releaseNotes`` (``manifest_release_notes``) names an app's changelog;
``release_notes_read`` reads it and ``release_notes_state`` records what the owner
has seen. This module joins the three for ``release_notes_routes`` and for the app
rows ``manager_lookup`` builds.

Which apps are listed:

- only installed, enabled apps that declare the point and are not muted. A disabled
  app's file is not read; its entry is kept for when it is enabled again;
- an app whose file does not read (missing, refused, unreadable) shows nothing and is
  not pending: its first readable file is its first sight;
- an app with no ``baselined`` entry is named in ``baselinePending`` and shows
  nothing. The dashboard posts its baseline after the fetch, so this read never
  writes and a prefetch or a probe cannot baseline an app by accident;
- of the rest, the first :data:`~release_notes_parse.MAX_APPS_PER_DIALOG` by install
  name that have unseen sections. An app shows its
  :data:`~release_notes_parse.MAX_SHOWN_SECTIONS` newest unseen sections and lists
  every other unseen key in ``omittedKeys``, so closing the dialog acknowledges them
  without showing them.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from kiro_crew.apps.release_notes_parse import (
    MAX_APPS_PER_DIALOG,
    MAX_SHOWN_SECTIONS,
    Section,
    cap_display_name,
    section_hash,
)

if TYPE_CHECKING:
    from kiro_crew.apps.manifest import AppManifest


def declared_file(manifest: AppManifest | None) -> str:
    """The app's release-notes file, or ``""`` when it declares none."""
    if manifest is None:
        return ""
    notes = manifest.contributes.releaseNotes
    return notes.file if notes.declared else ""


def _glyph(manifest: AppManifest) -> str:
    """The first page's ``icon`` name, as written; the dashboard keeps it only when
    it is in the host's own glyph set. Never ``iconUrl``, an image the app controls."""
    pages = manifest.ui.pages
    return pages[0].icon if pages and isinstance(pages[0].icon, str) else ""


def _part(
    name: str, manifest: AppManifest, introduced: bool, unseen: list[Section]
) -> dict[str, Any]:
    return {
        "name": name,
        "displayName": cap_display_name(manifest.displayName or name),
        "glyph": _glyph(manifest),
        "hasPage": bool(manifest.ui.entry and manifest.ui.pages),
        "introduced": introduced,
        "sections": [s.to_dict() for s in unseen[:MAX_SHOWN_SECTIONS]],
        "omittedKeys": [s.key for s in unseen[MAX_SHOWN_SECTIONS:]],
    }


def unseen_listing() -> dict[str, Any]:
    """The body of ``GET /api/release-notes/apps``. Reads only. Blocking."""
    from kiro_crew.apps import release_notes_state  # noqa: PLC0415
    from kiro_crew.apps.manager import (  # noqa: PLC0415
        _recorded_app_names,
        apps_dir,
        get_app_manifest,
        is_app_enabled,
    )
    from kiro_crew.apps.release_notes_read import read_sections  # noqa: PLC0415

    state = release_notes_state.read_all()
    parts: list[dict[str, Any]] = []
    pending: list[str] = []
    for name in sorted(_recorded_app_names(apps_dir())):
        entry = state.get(name)
        if entry is not None and entry.muted:
            continue
        if not is_app_enabled(name):
            continue
        manifest = get_app_manifest(name)
        rel_file = declared_file(manifest)
        if manifest is None or not rel_file:
            continue
        sections = read_sections(name, rel_file)
        if sections is None:
            continue
        if entry is None or not entry.baselined:
            pending.append(name)
            continue
        if len(parts) >= MAX_APPS_PER_DIALOG:
            continue
        unseen = [s for s in sections if section_hash(s.key) not in entry.seen]
        if unseen:
            parts.append(_part(name, manifest, entry.introduced, unseen))
    return {"apps": parts, "baselinePending": pending}


def release_notes_row(name: str, manifest: AppManifest | None) -> dict[str, Any]:
    """``{"releaseNotes": {"declared": True}}`` for an app that declares the point.

    Only the declaration, never the owner's switch: an app's token reads its own row
    (``_app_owns_path``), and an app must not learn that its notes were turned off.
    The switch's state is served by the owner-only ``GET /api/release-notes/apps/{name}``.
    """
    return {"releaseNotes": {"declared": True}} if declared_file(manifest) else {}


def registry_release_notes_row(manifest: dict[str, Any]) -> dict[str, Any]:
    """``{"releaseNotes": {"declared": True}}`` for a registry listing that declares
    the point, read from its untrusted ``app.json`` the way an install parses it."""
    from kiro_crew.apps.manifest_release_notes import ReleaseNotesConfig  # noqa: PLC0415

    contributes = manifest.get("contributes")
    if not isinstance(contributes, dict):
        return {}
    if not ReleaseNotesConfig.from_value(contributes.get("releaseNotes")).declared:
        return {}
    return {"releaseNotes": {"declared": True}}


__all__ = [
    "declared_file",
    "registry_release_notes_row",
    "release_notes_row",
    "unseen_listing",
]
