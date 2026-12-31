"""Theme-pack HTTP handlers — install / list / detail / delete / asset serving.

REST endpoints for the installable theme-pack subsystem. The validation and
parsing core lives in :mod:`kiro_crew.dashboard.theme_validate`; this module
imports from it and never the other way around.

Endpoints
---------
- ``GET    /api/themes``                       list custom + installed themes
- ``POST   /api/themes``                       create an editor custom theme
- ``POST   /api/themes/install``               install a pack (local / GitHub)
- ``POST   /api/themes/{slug}/refresh``        re-install a pack from its recorded source
- ``GET    /api/themes/{slug}``                installed-pack detail (+ level)
- ``PUT    /api/themes/{slug}``                update an editor custom theme
- ``DELETE /api/themes/{slug}``                remove an installed pack
- ``GET    /api/theme/{slug}/assets/{path}``   static asset (nosniff + CSP)
- ``GET    /api/theme/{slug}/overlay/{id}``    sandboxed overlay HTML
- ``GET    /api/theme/{slug}/topbar/{mode}``   sandboxed topbar HTML
"""

from __future__ import annotations

import asyncio
import functools
import importlib as _importlib
import json
import logging
import os
import re
import sys as _sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from aiohttp import web

from kiro_crew import _facade_mirror
from kiro_crew.atomic_write import atomic_write, read_bytes_with_retry
from kiro_crew.dashboard import theme_sources
from kiro_crew.dashboard.conditional_get import conditional_response, weak_content_etag
from kiro_crew.dashboard.handlers.themes_card import _card_press_record, theme_card_proposer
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
from kiro_crew.dashboard.handlers.themes_refresh import (
    _remove_pack_and_record,
    _theme_delete_incomplete,
)
from kiro_crew.dashboard.theme_validate import (
    _OFFICIAL_THEME_SLUGS,
    _OFFICIAL_THEMES_DIR,
    _THEME_ASSET_CSP,
    _THEME_ASSET_CT,
    _THEME_DEFAULT_EMOJI,
    _THEME_EMOJI_MAX_LEN,
    _THEME_FILE_CAPS,
    _THEME_MANIFEST_NAME,
    _THEME_OVERLAY_CSP,
    _installed_theme_dir,
    _read_json_file,
    _resolve_theme_asset,
    _safe_theme_slug,
    _slugify_theme_name,
    _strip_to_allowed_vars,
    _theme_asset_descriptor,
    _theme_pack_dir,
    _themes_dir,
    _validate_theme_data,
    _validate_theme_dir,
)
from kiro_crew.dashboard.theme_zip import THEME_ZIP_MAX_UPLOAD_BYTES, extract_theme_zip
from kiro_crew.executors import discovery_executor
from kiro_crew.hooks import safe_read_file_bytes_nolink
from kiro_crew.live_temp_dir import live_temp_dir
from kiro_crew.platform_compat import is_link_or_junction, rmtree_force
from kiro_crew.security import redact_local_paths
from kiro_crew.skills_discovery import _recorded_bytes_match
from kiro_crew.user_json import loads_user_json

logger = logging.getLogger("kiro_crew.dashboard.handlers.themes")


def _read_listed_theme(path: Path, slug: str) -> Any:
    """Parse one theme file for the list, or ``None`` to skip it.

    On Windows a read that lands while a save or reinstall replaces the file
    fails with ``PermissionError`` (a sharing violation). That is a valid theme
    mid-write, not a corrupt one, so the read retries through
    :func:`read_bytes_with_retry` (the list already runs off-loop). A file still
    locked after that budget is skipped with a WARNING naming the slug. A
    missing, undecodable or unparseable file keeps the silent skip.
    """
    try:
        return loads_user_json(read_bytes_with_retry(path).decode("utf-8"))
    except RecursionError:
        # Nesting past the decoder's limit: unreadable like any malformed file,
        # never a failure of the whole list.
        return None
    except PermissionError:
        logger.warning("theme %r left out of the list: %s could not be read", slug, path.name)
        return None
    except (json.JSONDecodeError, UnicodeDecodeError, OSError):
        return None


def _created_key(theme: dict[str, Any]) -> str:
    """Sort key for the list: ``created_at`` when it is a non-empty string, else last.

    The value is read as written from a file a person can edit, so a number, a
    ``null``, a list or an object must sort like a missing stamp, not raise.
    """
    created = theme.get("created_at")
    return created if isinstance(created, str) and created else "9999"


def _list_themes_sync(show_locator: bool = False) -> list[dict[str, Any]]:
    """Blocking enumeration of official, custom and installed themes (run off-loop).

    Official packs come first. One the person has their own theme for, under the
    same slug, is left out, since the slug then names theirs.

    ``show_locator`` adds an installed pack's recorded GitHub URL or local path
    to its ``install_source``; without it only the source ``type`` is listed.
    """
    themes_path = _themes_dir()
    result: list[dict[str, Any]] = []
    if themes_path.is_dir():
        for f in themes_path.glob("*.json"):
            data = _read_listed_theme(f, f.stem)
            # Valid JSON that is not an object (a list, a number) is skipped
            # like a corrupt file, so one bad file never fails the whole list.
            if not isinstance(data, dict):
                continue
            result.append(
                {
                    "slug": f.stem,
                    "name": data.get("name", f.stem),
                    "emoji": data.get("emoji", "🎨"),
                    "created_at": data.get("created_at", ""),
                }
            )
        # What crashed promotions left, from one listing of `.sources/`. A slug
        # whose directory is missing may have its old pack in the swap's backup:
        # recovery renames it back before the directories are listed.
        leftovers = theme_sources.promotion_leftovers()
        for orphan in sorted(leftovers):
            if not os.path.lexists(_installed_theme_dir(orphan)):
                _read_record_recovering(orphan, leftovers)
        # Installed themes are directories (<slug>/) carrying a theme.json.
        # Dot-prefixed dirs are transient install staging/backup snapshots
        # (.install-staging-*, .<slug>.old-*) — never valid slugs, never listed.
        for d in sorted(
            p
            for p in themes_path.iterdir()
            if p.is_dir() and not is_link_or_junction(p) and not p.name.startswith(".")
        ):
            mpath = d / "theme.json"
            if not mpath.is_file():
                continue
            m = _read_listed_theme(mpath, d.name)
            if not isinstance(m, dict):
                continue
            # Where it was installed from (None for a pack installed before
            # sources were recorded): drives the Refresh button.
            record = _read_record_recovering(d.name, leftovers)
            result.append(
                {
                    "slug": d.name,
                    "name": m.get("name", d.name),
                    "emoji": m.get("emoji", _THEME_DEFAULT_EMOJI),
                    "created_at": m.get("created_at", ""),
                    "source": "installed",
                    "level": m.get("level", 0),
                    "refreshable": theme_sources.is_refreshable(record),
                    "install_source": theme_sources.public_source(
                        record, with_locator=show_locator
                    ),
                }
            )
    # Sort by created_at (oldest first), falling back to name
    result.sort(key=_created_key)
    own_slugs = {row["slug"] for row in result}
    official: list[dict[str, Any]] = []
    for slug in _OFFICIAL_THEME_SLUGS:
        m = _read_listed_theme(_OFFICIAL_THEMES_DIR / slug / _THEME_MANIFEST_NAME, slug)
        if slug in own_slugs or not isinstance(m, dict):
            continue
        official.append(
            {
                "slug": slug,
                "name": m.get("name", slug),
                "emoji": m.get("emoji", _THEME_DEFAULT_EMOJI),
                "created_at": "",
                "source": "installed",
                "level": m.get("level", 0),
                "official": True,
                # Shipped with Kiro Crew, so nothing recorded where it came from:
                # the same two fields every other installed row carries.
                "refreshable": False,
                "install_source": None,
            }
        )
    return official + result


async def api_themes(request: web.Request) -> web.Response:
    """GET /api/themes — list all custom themes, sorted by creation date."""
    show_locator = _may_see_install_locator(request)
    result = await asyncio.get_running_loop().run_in_executor(
        discovery_executor(), _list_themes_sync, show_locator
    )
    return web.json_response({"themes": result})


async def api_themes_create(request: web.Request) -> web.Response:
    """POST /api/themes — create a new custom theme."""
    denied = await _theme_write_refusal(request, "themes.create")
    if denied is not None:
        return denied
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)

    err = _validate_theme_data(body)
    if err:
        return web.json_response({"error": err}, status=400)

    name = body["name"].strip()
    slug = _slugify_theme_name(name)
    emoji = (
        body.get("emoji", _THEME_DEFAULT_EMOJI).strip()[:_THEME_EMOJI_MAX_LEN]
        or _THEME_DEFAULT_EMOJI
    )

    # No NEW filesystem call on the loop: ``_themes_dir()`` returns the
    # ``config_dir()`` memo resolved at boot, and the mkdir, the collision
    # stats, and the write all happen inside ``_create_locked`` on a worker
    # thread. On a UNC/SMB-backed data home a single on-loop stat or mkdir
    # can block the whole gateway.
    themes_path = _themes_dir()
    target = themes_path / f"{slug}.json"

    theme_data = {
        "name": name,
        "slug": slug,
        "emoji": emoji,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "dark": _strip_to_allowed_vars(body.get("dark", {})),
        "light": _strip_to_allowed_vars(body.get("light", {})),
    }

    # Serialize the collision check + write per slug so two concurrent POSTs
    # can't both pass the existence check and race into the same file (TOCTOU):
    # the authoritative check happens INSIDE the lock, and the write is atomic.
    # The same per-slug lock is shared with the installer, and we reject BOTH an
    # existing <slug>.json AND an installed <slug>/ dir — otherwise a create that
    # lands right after an install would leave two same-slug themes (a .json
    # record and a dir), the duplicate-slug corruption the installer guards too.
    # An install cut short between its renames leaves the slug empty with its pack
    # in a backup, so that is settled first, and a slug it cannot settle yet stays
    # reserved for it.
    def _create_locked() -> str:
        with _theme_install_lock(slug):
            themes_path.mkdir(parents=True, exist_ok=True)
            if not _settle_leftovers_locked(slug):
                return "pending"
            if (
                target.exists()
                or _installed_theme_dir(slug).exists()
                or slug in _OFFICIAL_THEME_SLUGS
            ):
                return "taken"
            _atomic_write_theme_json(
                target, json.dumps(theme_data, indent=2) + "\n"
            )
            return "created"

    created = await asyncio.get_running_loop().run_in_executor(
        discovery_executor(), _create_locked
    )
    if created == "pending":
        return web.json_response(
            {"error": _THEME_SOURCE_RECORD_STUCK, "code": "theme_source_record_stuck"}, status=503
        )
    if created == "taken":
        return web.json_response({"error": f"theme '{slug}' already exists"}, status=409)
    return web.json_response({"ok": True, "slug": slug, "theme": theme_data})


def _atomic_write_theme_json(target: Path, text: str) -> None:
    """Write a theme JSON file atomically (temp file in the same dir + os.replace).

    A plain ``write_text`` truncates-then-writes, so two concurrent same-slug
    writers can interleave into a torn/half-written file. Writing to a unique
    temp file and ``os.replace``-ing it into place makes the swap atomic — a
    reader ever sees either the old or the new complete file, never a partial
    one. Callers MUST hold ``_theme_install_lock(slug)`` so the exists-check and
    this write are one critical section (closes the create/update TOCTOU).

    Delegates to :func:`kiro_crew.atomic_write.atomic_write`: an
    ``mkstemp``-plus-rename shape including the ``except BaseException`` temp
    cleanup, so a Ctrl-C mid-write leaves no scratch file, plus the Windows
    sharing-violation rename retry. ``fsync`` stays off.

    ``mode=0o600`` is what this site publishes: ``mkstemp`` creates its file
    owner-only and the rename carries that through. Passing it explicitly is
    required, because ``atomic_write`` without a *mode* applies the umask default
    instead and would widen the file to ``0o644``.
    """
    atomic_write(target, text, mode=0o600)


def _read_theme_bytes_nolink(slug: str, target: Path) -> bytes | None:
    """TOCTOU-safe read of a resolved theme asset for the serving routes.

    ``_resolve_theme_asset`` CHECKS the path, but a plain ``read_bytes`` OPENS
    it later — a file swapped for a symlink in that window would be followed,
    exfiltrating arbitrary readable files through the authenticated asset
    endpoint. Read through the hooks chokepoint instead: ``O_NOFOLLOW`` open +
    fd-path containment inside the theme dir, so the inode opened is a regular
    file inside the pack or the read returns ``None`` (route responds 404).
    """
    safe = _safe_theme_slug(slug)
    if safe is None:  # invalid slug — fail closed (route responds 404)
        return None
    base = _theme_pack_dir(safe)
    # An installer such as uv hard-links package files, and the read refuses a hard
    # link. An official pack's file is admitted when its bytes are the ones the
    # installed package recorded.
    official = base.parent == _OFFICIAL_THEMES_DIR
    return safe_read_file_bytes_nolink(
        str(target),
        within_root=str(base),
        admit_hardlinked=_recorded_bytes_match if official else None,
    )


def _install_response(
    theme: dict[str, Any] | None, err: str | None, status: int, code: str | None = None
) -> web.Response:
    if err or theme is None:
        payload = {"error": err or "install failed"}
        mapped = _THEME_INSTALL_ERROR_CODES.get(err or "")
        if mapped:
            payload["code"] = mapped
        elif code:
            payload["code"] = code
        return web.json_response(payload, status=status)
    return web.json_response(_install_payload(theme))


async def api_themes_install(request: web.Request) -> web.Response:
    """POST /api/themes/install — install a Level-0 theme directory.

    Body: ``{"source": {"type": "local", "path": "..."}}`` or
    ``{"source": {"type": "github", "url": "https://github.com/..."}}``.
    Fetch/move -> validate (data + structure) -> register as
    ``_themes_dir()/<slug>/``.
    """
    denied = await _theme_write_refusal(request, "themes.install")
    if denied is not None:
        return denied
    # A card press is admitted for the session that proposed the card, so the
    # profile bound to it is asked again; a Settings install asks the policy only.
    card = _card_press_record(request)
    key: str | None = None
    agents: tuple[str, ...] = ()
    if card is not None:
        # The agents the preview recorded and the ones the chat runs as now: a
        # switch between preview and press cannot drop the proposer's profile.
        key, recorded = theme_card_proposer(card)
        if key:
            from kiro_crew.dashboard.handlers.messaging import _caller_agents

            live = _caller_agents(request.app["state"], key)
            agents = tuple(dict.fromkeys((*recorded, *live)))
    # The agents are read on the loop, where the slots change; admission reads the
    # profile store (a directory scan) for each one, so it runs in a worker thread.
    refused = await asyncio.to_thread(_theme_install_admission, session_key=key, agents=agents)
    if refused is not None:
        return refused

    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
    source = body.get("source") if isinstance(body, dict) else None
    if not isinstance(source, dict):
        return web.json_response({"error": "missing 'source' object"}, status=400)
    stype = source.get("type")
    # A card press binds its preview inside the install: against the staged copy
    # and the locked destination, not a separate read of the source folder.
    previewed = None
    if card is not None:
        context = card.get("context")
        previewed = context if isinstance(context, dict) else {}

    # Offload the blocking fetch/validate/copy to the discovery pool so the
    # coroutine never runs subprocess/os.walk/copytree on the event loop —
    # same off-loop discipline as api_agents_installed. Only request parsing
    # and response construction stay on the loop.
    loop = asyncio.get_running_loop()
    if previewed is None:  # a Settings install keeps main's exact two-argument call
        work = loop.run_in_executor(discovery_executor(), _do_install, stype, source)
    else:
        work = loop.run_in_executor(
            discovery_executor(), functools.partial(_do_install, stype, source, expect=previewed)
        )
    theme, err, status = await work
    return _install_response(theme, err, status)


def _do_install_zip(
    data: bytes,
) -> tuple[dict[str, Any] | None, str | None, int, str | None]:
    """Unpack an uploaded archive privately, then run the local install on it.

    The fourth element is the error ``code`` for an archive the unpacker refused.
    """
    live_temp_dir()
    tmp_root = Path(tempfile.mkdtemp(prefix="theme-zip-"))
    try:
        unpacked = tmp_root / "pack"
        unpacked.mkdir()
        try:
            root = extract_theme_zip(data, unpacked)
        except ValueError as exc:
            return None, str(exc), 400, "theme_zip_invalid"
        # The unpacked folder is deleted below, so the record names no locator:
        # a zip upload has nothing a refresh could fetch again.
        theme, err, status = _do_install("local", {"path": str(root)}, record_type="zip")
        return theme, err, status, None
    finally:
        rmtree_force(tmp_root)


async def api_themes_install_zip(request: web.Request) -> web.Response:
    """POST /api/themes/install-zip — install a theme from an uploaded ``.zip``.

    The body is the archive itself (``Content-Type: application/zip``). This is
    the install path for a browser that is not on the gateway host, which the
    folder-path source cannot serve. The archive is unpacked into a private
    temporary directory and installed through the same stage -> validate ->
    promote pipeline as a local folder.
    """
    denied = await _theme_write_refusal(request, "themes.install_zip")
    if denied is not None:
        return denied
    refused = _theme_install_admission()
    if refused is not None:
        return refused
    from kiro_crew.dashboard.handlers._shared import read_capped_body

    data = await read_capped_body(request, THEME_ZIP_MAX_UPLOAD_BYTES)
    if data is None:
        return web.json_response(
            {"error": "the theme archive is too large", "code": "theme_zip_too_large"},
            status=413,
        )
    if not data:
        return web.json_response(
            {"error": "no theme archive was uploaded", "code": "theme_zip_empty"}, status=400
        )
    theme, err, status, code = await asyncio.get_running_loop().run_in_executor(
        discovery_executor(), _do_install_zip, data
    )
    return _install_response(theme, err, status, code)


async def api_theme_detail(request: web.Request) -> web.Response:
    """GET/PUT/DELETE /api/themes/{slug} — get, update, or delete a custom theme."""
    if request.method not in ("GET", "HEAD"):
        denied = await _theme_write_refusal(request, f"themes.{request.method.lower()}")
        if denied is not None:
            return denied
    slug = request.match_info["slug"]
    # Sanitize slug to prevent path traversal
    safe_slug = re.sub(r"[^a-z0-9\-]", "", slug)
    if not safe_slug or safe_slug != slug:
        return web.json_response({"error": "invalid theme slug"}, status=400)

    target = _themes_dir() / f"{safe_slug}.json"
    dir_target = _installed_theme_dir(safe_slug)
    reading = request.method in ("GET", "HEAD")

    # One stat pass for the whole handler: ``exists()``/``is_dir()`` are
    # SMB-backed on a UNC data home and can block for as long as the network
    # takes, so they never run on the event loop — the same off-loop
    # discipline as the asset routes' ``_resolve_theme_asset``. Both stats
    # ride a single executor hop because every method branch consumes the
    # pair as one logical check; the DELETE-dir branch re-checks under the
    # per-slug install lock off-loop.
    def _stat_targets() -> tuple[bool, bool, Path]:
        pack = _theme_pack_dir(safe_slug) if reading else dir_target
        return target.exists(), pack.is_dir(), pack

    loop = asyncio.get_running_loop()
    target_exists, dir_is_dir, dir_target = await loop.run_in_executor(
        discovery_executor(), _stat_targets
    )

    if request.method == "DELETE":
        if target_exists:
            # ``missing_ok``: the stat rode an earlier hop, so a concurrent
            # delete can win the race; deleting an already-gone file is the
            # outcome the caller asked for, not a 500.
            await loop.run_in_executor(
                discovery_executor(), lambda: target.unlink(missing_ok=True)
            )
            return web.json_response({"ok": True})
        if dir_is_dir:
            # Recursive delete of a many-file theme dir is blocking; run off-loop.
            # Acquire the per-slug install lock (same key _do_install stages/swaps
            # under) so we never rmtree mid-reinstall and race its stage→rename;
            # re-check is_dir() under the lock in case a reinstall just replaced it.
            # ``rmtree_force`` answers whether the folder is gone: a file another
            # process holds open (a Windows lock) can survive it, and a partly
            # removed pack reports an error instead of a false success that
            # later lists as an invalid installed theme.
            # The pack's source record goes in the same critical section, so a
            # refresh cannot read a record whose pack is already gone.
            removed = await loop.run_in_executor(
                discovery_executor(), _remove_pack_and_record, safe_slug, dir_target
            )
            if removed is not None:
                return _theme_delete_incomplete(removed)
            return web.json_response({"ok": True})
        # The pack is gone but its source record stayed: a Delete whose record
        # removal failed earlier. A retried Delete clears it under the same lock.
        if await loop.run_in_executor(
            discovery_executor(), theme_sources.has_record_files, safe_slug
        ):
            removed = await loop.run_in_executor(
                discovery_executor(), _remove_pack_and_record, safe_slug, dir_target
            )
            if removed is not None:
                return _theme_delete_incomplete(removed)
            return web.json_response({"ok": True})
        if safe_slug in _OFFICIAL_THEME_SLUGS:
            return web.json_response(
                {
                    "error": "this theme comes with Kiro Crew and cannot be deleted",
                    "code": "theme_official_read_only",
                },
                status=400,
            )
        return web.json_response({"error": "not found"}, status=404)

    if request.method == "PUT":
        if dir_is_dir and not target_exists:
            return web.json_response(
                {"error": "installed themes are read-only; reinstall to update"},
                status=400,
            )
        if not target_exists:
            return web.json_response({"error": "not found"}, status=404)
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
        err = _validate_theme_data(body)
        if err:
            return web.json_response({"error": err}, status=400)
        name = body["name"].strip()
        emoji = (
            body.get("emoji", _THEME_DEFAULT_EMOJI).strip()[:_THEME_EMOJI_MAX_LEN]
            or _THEME_DEFAULT_EMOJI
        )

        # Preserve created_at from the existing file, then write — all under the
        # per-slug lock so a concurrent create/update can't torn-write the file
        # (same TOCTOU class as create). The read + atomic write are one section.
        def _update_locked() -> dict:
            with _theme_install_lock(safe_slug):
                try:
                    existing = loads_user_json(target.read_text("utf-8"))
                except (json.JSONDecodeError, UnicodeDecodeError, OSError, RecursionError):
                    existing = {}
                if not isinstance(existing, dict):
                    existing = {}
                td = {
                    "name": name,
                    "slug": safe_slug,
                    "emoji": emoji,
                    "created_at": existing.get(
                        "created_at", datetime.now(timezone.utc).isoformat()
                    ),
                    "dark": _strip_to_allowed_vars(body.get("dark", {})),
                    "light": _strip_to_allowed_vars(body.get("light", {})),
                }
                _atomic_write_theme_json(target, json.dumps(td, indent=2) + "\n")
                return td

        theme_data = await loop.run_in_executor(
            discovery_executor(), _update_locked
        )
        return web.json_response({"ok": True, "theme": theme_data})

    # GET — file reads and the validation walk are blocking; run off-loop.
    if target_exists:
        try:
            raw = await loop.run_in_executor(
                discovery_executor(), target.read_text, "utf-8"
            )
            data = loads_user_json(raw)
        except (json.JSONDecodeError, UnicodeDecodeError, OSError, RecursionError):
            return web.json_response({"error": "failed to read theme"}, status=500)
        return web.json_response(data)
    if dir_is_dir:
        summary, err = await loop.run_in_executor(
            discovery_executor(), _validate_theme_dir, dir_target
        )
        if err or summary is None:
            # ``err`` can name the on-disk theme directory, so ``error`` stays generic
            # and ``reason`` carries the finding with the path taken out.
            logger.warning("invalid installed theme: %s", err)
            reason, _ = redact_local_paths(err or "")
            return web.json_response(
                {
                    "error": "invalid installed theme",
                    "code": "invalid_installed_theme",
                    "reason": reason,
                },
                status=500,
            )
        manifest, _m_err = await loop.run_in_executor(
            discovery_executor(),
            _read_json_file,
            dir_target / _THEME_MANIFEST_NAME,
            _THEME_FILE_CAPS["manifest"],
        )
        if not isinstance(manifest, dict):
            manifest = {}
        # Descriptor build walks the pack (globs, JSON/audio/persona reads) —
        # blocking filesystem work, so run it off-loop like its neighbours.
        assets = await loop.run_in_executor(
            discovery_executor(),
            _theme_asset_descriptor,
            dir_target,
            manifest,
            summary["level"],
        )
        detail = {
            "slug": safe_slug,
            "name": summary["name"],
            "emoji": summary["emoji"],
            "level": summary["level"],
            "source": "installed",
            "dark": summary["dark"],
            "light": summary["light"],
            "assets": assets,
        }
        # Opt-in only: an absent or unknown value keeps the fixed tile hues.
        if manifest.get("settingsTiles") == "palette":
            detail["settingsTiles"] = "palette"
        return web.json_response(detail)
    return web.json_response({"error": "not found"}, status=404)


# ── Installed-theme asset serving (fonts / images / audio / overlay HTML) ──
#
# Static assets are served with a strict Content-Type + ``nosniff``; overlay and
# topbar HTML get a locked-down CSP (they run in sandboxed iframes, §8.2). All
# routes resolve the requested path *within* the theme directory (no traversal),
# and all three routes answer through ``_theme_asset_response`` so the
# validator / 304 contract is the same for every byte a pack serves.


async def api_theme_asset(request: web.Request) -> web.Response:
    """GET /api/theme/{slug}/assets/{path} — serve a static theme asset."""
    # Offloaded, not called inline: `_resolve_theme_asset` does `resolve()` /
    # `is_file()`, which are SMB-backed on a UNC data home (roaming profile),
    # so running it on the loop stalls the whole gateway per request. Rides the
    # same executor the read below already uses.
    target, err = await asyncio.get_running_loop().run_in_executor(
        discovery_executor(),
        _resolve_theme_asset,
        request.match_info["slug"],
        request.match_info.get("path", ""),
    )
    if err or target is None:
        return web.json_response(
            {"error": err or "not found"},
            status=400 if err and "invalid" in err else 404,
        )
    ct = _THEME_ASSET_CT.get(target.suffix.lower())
    if ct is None:
        return web.json_response({"error": "unsupported asset type"}, status=400)
    body = await asyncio.get_running_loop().run_in_executor(
        discovery_executor(), _read_theme_bytes_nolink, request.match_info["slug"], target
    )
    if body is None:
        return web.json_response({"error": "not found"}, status=404)
    return _theme_asset_response(request, body, ct)


# Fonts, overrides.css and branding images are fetched on EVERY dashboard load;
# without a validator the browser re-downloads each full body every time. The
# validator is a digest of the bytes just read, so a reinstall under the same
# slug (the pack directory is replaced in place) changes it and a stale cached
# copy is never revalidated as fresh. ``must-revalidate`` + ``max-age=0`` keeps
# the browser asking; a matching ``If-None-Match`` turns the answer into a
# header-only 304.
_THEME_ASSET_CACHE_CONTROL = "private, max-age=0, must-revalidate"


def _theme_asset_response(
    request: web.Request,
    body: bytes,
    content_type: str,
    *,
    csp: str = _THEME_ASSET_CSP,
    charset: str | None = None,
) -> web.Response:
    """200 with the body, or 304 when the client already holds these bytes.

    Both answers carry the same ETag / Cache-Control and the same ``nosniff``
    + CSP headers, so a 304 never relaxes what the 200 promised. Overlay and
    topbar HTML pass their sandbox CSP via ``csp``.
    """
    return conditional_response(
        request,
        body,
        content_type,
        etag=weak_content_etag(body),
        cache_control=_THEME_ASSET_CACHE_CONTROL,
        extra_headers={"Content-Security-Policy": csp},
        charset=charset,
    )


async def api_theme_overlay(request: web.Request) -> web.Response:
    """GET /api/theme/{slug}/overlay/{id} — serve overlay HTML (id = file stem)."""
    oid = request.match_info["id"].lower()
    if not oid or _safe_theme_slug(oid) != oid:
        return web.json_response({"error": "invalid overlay id"}, status=400)
    # Offloaded, not called inline: `_resolve_theme_asset` does `resolve()` /
    # `is_file()`, which are SMB-backed on a UNC data home (roaming profile),
    # so running it on the loop stalls the whole gateway per request. Rides the
    # same executor the read below already uses.
    target, err = await asyncio.get_running_loop().run_in_executor(
        discovery_executor(),
        _resolve_theme_asset,
        request.match_info["slug"],
        f"overlays/{oid}.html",
    )
    if err or target is None:
        return web.json_response(
            {"error": err or "not found"},
            status=400 if err and "invalid" in err else 404,
        )
    raw = await asyncio.get_running_loop().run_in_executor(
        discovery_executor(), _read_theme_bytes_nolink, request.match_info["slug"], target
    )
    if raw is None:
        return web.json_response({"error": "not found"}, status=404)
    return _theme_asset_response(
        request, raw, "text/html", csp=_THEME_OVERLAY_CSP, charset="utf-8"
    )


async def api_theme_topbar(request: web.Request) -> web.Response:
    """GET /api/theme/{slug}/topbar/{mode} — serve topbar HTML (mode dark|light)."""
    mode = request.match_info["mode"]
    if mode not in ("dark", "light"):
        return web.json_response({"error": "mode must be dark or light"}, status=400)
    # Offloaded, not called inline: `_resolve_theme_asset` does `resolve()` /
    # `is_file()`, which are SMB-backed on a UNC data home (roaming profile),
    # so running it on the loop stalls the whole gateway per request. Rides the
    # same executor the read below already uses.
    target, err = await asyncio.get_running_loop().run_in_executor(
        discovery_executor(),
        _resolve_theme_asset,
        request.match_info["slug"],
        f"topbar/{mode}.html",
    )
    if err or target is None:
        return web.json_response(
            {"error": err or "not found"},
            status=400 if err and "invalid" in err else 404,
        )
    raw = await asyncio.get_running_loop().run_in_executor(
        discovery_executor(), _read_theme_bytes_nolink, request.match_info["slug"], target
    )
    if raw is None:
        return web.json_response({"error": "not found"}, status=404)
    return _theme_asset_response(
        request, raw, "text/html", csp=_THEME_OVERLAY_CSP, charset="utf-8"
    )


if TYPE_CHECKING:  # every owner-defined name in _EXPORTS, for type checkers and IDEs
    from kiro_crew.dashboard.handlers.themes_card import (  # noqa: F401
        _THEME_EDITOR_SLUG_TAKEN,
        _THEME_OFFICIAL_SLUG_TAKEN,
        _read_theme_card_manifest,
        preview_theme_install,
        theme_card_read_allowed,
    )
    from kiro_crew.dashboard.handlers.themes_gates import (  # noqa: F401
        _audit_theme_install_governance,
    )
    from kiro_crew.dashboard.handlers.themes_install import (  # noqa: F401
        _GIT_OBJECT_NAME_RE,
        _THEME_CHANGED_SINCE_PREVIEW,
        _THEME_GIT_SANDBOX_UNAVAILABLE,
        _THEME_REFRESH_CONFLICT,
        _THEME_REFRESH_SLUG_CHANGED,
        _clone_github,
        _continues_legacy_pack,
        _copy_installed_theme,
        _installed_theme_identity,
        _installed_theme_revision,
        _path_is_at_or_under,
        _resolve_clone_commit,
        _resolve_local_source,
        _tree_contains_directory,
    )
    from kiro_crew.dashboard.handlers.themes_recovery import (  # noqa: F401
        _THEME_INSTALL_LOCKS,
        _THEME_INSTALL_LOCKS_GUARD,
        _dir_identity,
        _recover_stashed_record_locked,
        _same_dir,
    )
    from kiro_crew.dashboard.handlers.themes_refresh import (  # noqa: F401
        _THEME_REFRESH_SOURCE_REFUSED,
        _do_refresh,
        api_themes_refresh,
    )


if TYPE_CHECKING:  # names it serves from outside the family, from their homes
    from kiro_crew.atomic_write import (  # noqa: F401
        rename_with_retry,
        replace_with_retry,
    )
    from kiro_crew.dashboard.theme_validate import (  # noqa: F401
        _THEME_CLONE_TIMEOUT_SEC,
        _THEME_FORMAT_VERSION,
        _THEME_GITHUB_HOSTS,
        _THEME_LEGACY_SLUG,
        _THEME_MAX_LEVEL,
        _THEME_META_IGNORE,
        _THEME_NAME_MAX_LEN,
        _THEME_TOTAL_BYTES_BY_LEVEL,
        _theme_identity_source,
        _theme_slug_ascii_part,
    )
    from kiro_crew.hooks import (  # noqa: F401
        FileTooLargeError,
        is_unc_shape,
        screen_windows_linked_ancestors,
        unc_probe_allowed,
    )
    from kiro_crew.pinned_fs import (  # noqa: F401
        fd_real_path,
    )
    from kiro_crew.platform_compat import (  # noqa: F401
        IS_WINDOWS,
        birth_time,
        lstat_is_name_surrogate,
        pin_directory,
    )
    from kiro_crew.sandbox import (  # noqa: F401
        SandboxUnavailableError,
        run_limited,
        sandboxed_spawn_argv,
    )
    from kiro_crew.security import (  # noqa: F401
        is_sensitive_canonical_path,
        redact_and_truncate,
    )
    from kiro_crew.subprocess_utf8 import (  # noqa: F401
        UTF8_TEXT,
    )


# This module is the facade of the theme-pack HTTP handlers: every name is reached
# through it as ``kiro_crew.dashboard.handlers.themes.<name>``. A read is served by the
# owner that binds the name, and a write -- ``monkeypatch.setattr``, ``mock.patch`` --
# reaches every owner holding it (:mod:`kiro_crew._facade_mirror`). Owners never import
# this module. The list, the editor create and edit, the install routes, Delete and the
# asset, overlay and topbar serving stay here. New work goes to the owner of its
# responsibility:
#
#   ``themes_gates`` -- the owner write gate, the source-visibility rule, install admission
#   ``themes_recovery`` -- the per-slug lock and recovery of a cut-short promotion
#   ``themes_install`` -- installing a pack from a local folder or a GitHub URL
#   ``themes_card`` -- what a ``theme.install`` change card previews, and its proposer
#   ``themes_refresh`` -- the refresh route, and removing a pack with its record
#: Owner modules, lowest layer first: the first holder of a name answers its reads.
_OWNERS = (
    "kiro_crew.dashboard.handlers.themes_gates",
    "kiro_crew.dashboard.handlers.themes_recovery",
    "kiro_crew.dashboard.handlers.themes_install",
    "kiro_crew.dashboard.handlers.themes_card",
    "kiro_crew.dashboard.handlers.themes_refresh",
)
for _owner in _OWNERS:
    _importlib.import_module(_owner)
#: Name the facade serves but does not bind -> the owner that answers a read of it.
_EXPORTS: dict[str, str] = {}
_EXPORTS.update(_facade_mirror.install(_sys.modules[__name__], _OWNERS, excluded=()).served)
_sys.modules[__name__].__class__ = _facade_mirror.MirroredModule
#: What a star import binds: every public name of the unsplit module's namespace.
__all__ = sorted(n for n in set(globals()) | set(_EXPORTS) if not n.startswith("_"))
