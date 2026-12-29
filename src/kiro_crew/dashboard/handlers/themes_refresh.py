"""Refreshing an installed pack from its recorded source, and removing a pack with its record.

``api_themes_refresh`` answers ``POST /api/themes/{slug}/refresh``: ``_do_refresh``
recovers what a cut-short promotion left, then runs the install again from the
server-side source record. ``_remove_pack_and_record`` is the Delete's removal
under the slug's lock, and ``_theme_delete_incomplete`` its answer when part of
the pack or its record stayed.

Served through :mod:`kiro_crew.dashboard.handlers.themes`, which callers and
tests import and patch; this module never imports it.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from aiohttp import web

from kiro_crew.dashboard import theme_sources
from kiro_crew.dashboard.handlers.themes_gates import (
    _may_see_install_locator,
    _theme_install_admission,
    _theme_write_refusal,
)
from kiro_crew.dashboard.handlers.themes_install import (
    _THEME_INSTALL_ERROR_CODES,
    _THEME_SOURCE_RECORD_STUCK,
    _do_install,
    _install_payload,
)
from kiro_crew.dashboard.handlers.themes_recovery import (
    _read_record_recovering,
    _settle_leftovers_locked,
    _theme_install_lock,
)
from kiro_crew.dashboard.theme_validate import _installed_theme_dir, _safe_theme_slug
from kiro_crew.executors import discovery_executor
from kiro_crew.platform_compat import rmtree_force

# What a refresh refusal says to a caller the theme list hides the recorded
# source from: the install's own message can quote the folder path or the URL.
_THEME_REFRESH_SOURCE_REFUSED = (
    "the theme's recorded source could not be installed again; a refresh by the owner shows why"
)


def _do_refresh(
    slug: str, show_locator: bool = False
) -> tuple[dict[str, Any] | None, str | None, int, str | None]:
    """Re-run the install of ``themes/<slug>/`` from its recorded source.

    Returns ``(payload, error, status, code)``. The locator comes ONLY from the
    server-side record, which only a successful install writes, and goes back
    through ``_do_install`` unchanged: the URL re-enters ``_clone_github`` and
    the path ``_resolve_local_source``, so every source check an install applies
    applies here, and a failure before the swap leaves the old pack and its old
    record in place.

    ``show_locator`` follows the theme list's rule (``_may_see_install_locator``).
    Without it the response names neither the recorded URL nor the path: the
    ``refresh`` block leaves them out, and an install refusal other than this
    module's fixed messages (a source check's text can quote the path, a clone
    failure the URL) is replaced by :data:`_THEME_REFRESH_SOURCE_REFUSED`, with
    its status and code kept.
    """
    # Recovery first: a promotion cut short between its two renames leaves the
    # pack only in its backup, and recovery puts it back at the slug.
    previous = _read_record_recovering(slug)
    if not _installed_theme_dir(slug).is_dir():
        return None, "no installed theme has this name", 404, "theme_not_found"
    if previous is None:
        return (
            None,
            "this theme was installed before its source was recorded; "
            "install it once more from its source to enable refresh",
            409,
            "theme_source_not_recorded",
        )
    if not theme_sources.is_refreshable(previous):
        return (
            None,
            "this theme was installed from an uploaded archive, which cannot be fetched again",
            409,
            "theme_source_not_refreshable",
        )
    stype = previous["type"]
    locator = {"url": previous["url"]} if stype == "github" else {"path": previous["path"]}
    theme, err, status = _do_install(stype, locator, expected_slug=slug, expected_record=previous)
    if err or theme is None:
        # An install refusal keeps its own code where it has one; the message
        # names the cause, except to a caller the list hides the locator from.
        code = _THEME_INSTALL_ERROR_CODES.get(err or "", "theme_refresh_failed")
        if not show_locator and (err or "") not in _THEME_INSTALL_ERROR_CODES:
            err = _THEME_REFRESH_SOURCE_REFUSED
        return None, err or "refresh failed", status, code
    current = theme.get("_source_record") or {}
    before, after = previous.get("commit"), current.get("commit")
    if before and after:
        changed = before != after
    else:
        changed = previous.get("content_sha256") != current.get("content_sha256")
    payload = _install_payload(theme)
    payload["refresh"] = {
        **(locator if show_locator else {}),
        "type": stype,
        "previous_commit": before,
        "commit": after,
        "changed": changed,
    }
    return payload, None, 200, None


async def api_themes_refresh(request: web.Request) -> web.Response:
    """POST /api/themes/{slug}/refresh — re-install a pack from its recorded source.

    Takes no body: a refresh fetches only what the pack's own install recorded,
    so it can never be used as a second install route with a caller-chosen
    source. Gated, admitted, audited and validated exactly as an install is.
    """
    denied = await _theme_write_refusal(request, "themes.refresh")
    if denied is not None:
        return denied
    # Admission reads the governance profile store, which can sit on a network
    # data home: it runs in the executor and the refresh waits for its decision.
    refused = await asyncio.get_running_loop().run_in_executor(
        discovery_executor(), _theme_install_admission, "api_themes_refresh"
    )
    if refused is not None:
        return refused
    slug = request.match_info.get("slug", "")
    safe_slug = _safe_theme_slug(slug)
    if safe_slug is None:
        return web.json_response(
            {"error": "invalid theme slug", "code": "invalid_theme_slug"}, status=400
        )
    if request.body_exists:
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
        if body not in ({}, None):
            return web.json_response(
                {
                    "error": "refresh takes no body; it fetches the source the theme "
                    "was installed from",
                    "code": "theme_refresh_body_not_accepted",
                },
                status=400,
            )
    show_locator = _may_see_install_locator(request)
    payload, err, status, code = await asyncio.get_running_loop().run_in_executor(
        discovery_executor(), _do_refresh, safe_slug, show_locator
    )
    if err or payload is None:
        return web.json_response(
            {"error": err or "refresh failed", "code": code or "theme_refresh_failed"},
            status=status,
        )
    return web.json_response(payload)


def _remove_pack_and_record(slug: str, pack: Path) -> str | None:
    """Delete an installed pack and its source record under the per-slug lock.

    ``None`` once both are gone; otherwise which part stayed: ``"pack"`` (a file
    another program holds open survives the delete), ``"record"`` (the folder
    is gone, but its record, set-aside record or promotion journal could not be
    removed; the recorded URL or folder path would stay on disk) or
    ``"pending"`` (what a cut-short promotion left could not be settled just now,
    and nothing was removed). The pack may already be gone, so a retried Delete
    clears a record an earlier one left.
    """
    with _theme_install_lock(slug):
        # A promotion cut short may have left the old pack in its backup: recovery
        # renames it back (or removes the backup of one that landed) so this
        # Delete removes it with the rest instead of leaving it where nothing
        # lists it. Until that is settled the slug stays as it is.
        if not _settle_leftovers_locked(slug):
            return "pending"
        if pack.is_dir() and not rmtree_force(pack):
            return "pack"
        if not theme_sources.remove_record(slug):
            return "record"
    return None


def _theme_delete_incomplete(part: str) -> web.Response:
    """What a Delete answers when *part* stayed: a 500 for ``"pack"`` or
    ``"record"``, and for ``"pending"`` the 503 an install answers when a cut-short
    promotion cannot be settled yet."""
    if part == "pending":
        return web.json_response(
            {"error": _THEME_SOURCE_RECORD_STUCK, "code": "theme_source_record_stuck"}, status=503
        )
    error = (
        "the theme folder could not be fully removed; "
        "close any program using its files and try again"
        if part == "pack"
        else "the theme was removed, but its source record could not be deleted from "
        "the theme records directory (themes/.sources); try Delete again, and if it "
        "keeps failing, the gateway log names the cause"
    )
    return web.json_response({"error": error, "code": "theme_delete_incomplete"}, status=500)
