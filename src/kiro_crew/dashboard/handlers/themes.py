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
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import tempfile
import threading
import urllib.parse
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from aiohttp import web

from kiro_crew.atomic_write import atomic_write, read_bytes_with_retry
from kiro_crew.dashboard import theme_sources
from kiro_crew.dashboard.conditional_get import conditional_response, weak_content_etag
from kiro_crew.dashboard.theme_validate import (
    _OFFICIAL_THEME_SLUGS,
    _OFFICIAL_THEMES_DIR,
    _THEME_ASSET_CSP,
    _THEME_ASSET_CT,
    _THEME_CLONE_TIMEOUT_SEC,
    _THEME_DEFAULT_EMOJI,
    _THEME_EMOJI_MAX_LEN,
    _THEME_FILE_CAPS,
    _THEME_GITHUB_HOSTS,
    _THEME_LEGACY_SLUG,
    _THEME_MANIFEST_NAME,
    _THEME_META_IGNORE,
    _THEME_OVERLAY_CSP,
    _THEME_TOTAL_BYTES_BY_LEVEL,
    _installed_theme_dir,
    _read_json_file,
    _resolve_theme_asset,
    _safe_theme_slug,
    _slugify_theme_name,
    _strip_to_allowed_vars,
    _theme_asset_descriptor,
    _theme_identity_source,
    _theme_pack_dir,
    _theme_slug_ascii_part,
    _themes_dir,
    _validate_theme_data,
    _validate_theme_dir,
)
from kiro_crew.dashboard.theme_zip import THEME_ZIP_MAX_UPLOAD_BYTES, extract_theme_zip
from kiro_crew.executors import discovery_executor
from kiro_crew.hooks import (
    FileTooLargeError,
    is_unc_shape,
    safe_read_file_bytes_nolink,
    screen_windows_linked_ancestors,
    unc_probe_allowed,
)
from kiro_crew.pinned_fs import fd_real_path
from kiro_crew.platform_compat import (
    IS_WINDOWS,
    birth_time,
    is_link_or_junction,
    lstat_is_name_surrogate,
    pin_directory,
    rmtree_force,
)
from kiro_crew.sandbox import (
    SandboxUnavailableError,
    run_limited,
    sandboxed_spawn_argv,
)
from kiro_crew.security import (
    is_sensitive_canonical_path,
    redact_and_truncate,
    redact_local_paths,
)
from kiro_crew.skills_discovery import _recorded_bytes_match
from kiro_crew.subprocess_utf8 import UTF8_TEXT
from kiro_crew.user_json import loads_user_json

logger = logging.getLogger(__name__)

_THEME_GIT_SANDBOX_UNAVAILABLE = "theme install sandbox is unavailable on this server"
_THEME_REFRESH_SLUG_CHANGED = (
    "the source now holds a differently named theme; install it as a new theme instead"
)
_THEME_REFRESH_CONFLICT = "the theme was changed or removed while it was refreshing"
# What a refresh refusal says to a caller the theme list hides the recorded
# source from: the install's own message can quote the folder path or the URL.
_THEME_REFRESH_SOURCE_REFUSED = (
    "the theme's recorded source could not be installed again; "
    "a refresh by the owner shows why"
)
_THEME_SOURCE_RECORD_STUCK = (
    "the theme records directory (themes/.sources) could not be opened, or the "
    "theme's old record in it moved aside; nothing was changed. Try again; if it keeps "
    "failing, the gateway log names the directory and the cause"
)
# An install/refresh error message -> its machine-readable code.
_THEME_INSTALL_ERROR_CODES = {
    _THEME_GIT_SANDBOX_UNAVAILABLE: "theme_install_sandbox_unavailable",
    _THEME_REFRESH_SLUG_CHANGED: "theme_refresh_slug_changed",
    _THEME_REFRESH_CONFLICT: "theme_refresh_conflict",
    _THEME_SOURCE_RECORD_STUCK: "theme_source_record_stuck",
}
# Full SHA-1 or SHA-256 object name, lower-case hex, as `git rev-parse` prints it;
# the same shape a source record's `commit` must have to read.
_GIT_OBJECT_NAME_RE = theme_sources.GIT_COMMIT_RE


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


async def _theme_write_refusal(request: web.Request, operation: str) -> web.Response | None:
    """The owner gate for a theme write: the owner or a teammate, never another session.

    Reads and asset serving stay open, since every dashboard renders a theme.
    Imported in the body: ``_shared`` reaches back into sibling handler modules.
    """
    from kiro_crew.dashboard.handlers._shared import require_owner_for_dashboard_caller

    return await require_owner_for_dashboard_caller(request, operation)


def _may_see_install_locator(request: web.Request) -> bool:
    """Whether the theme list may show where a pack was installed from.

    The recorded local path names a folder on the owner's machine, so only a
    dashboard session the theme write gate admits (the owner or a teammate, the
    callers that can press Refresh) sees it. Any other dashboard session, and an
    app token or internal caller, gets the source type alone. A predicate, not
    the gate itself: a non-owner read is not a refusal and writes no denial row.
    It fails closed: a request it cannot evaluate gets the type alone. A request
    the pane relay forwarded presents the owner's session for a capability
    holder, so like ``owner_view_for_request`` it never gets the owner's view.
    """
    from kiro_crew.dashboard.handlers.source_providers import is_owner_dashboard_request
    from kiro_crew.dashboard.instance_pane_marker import relayed_by_pane

    try:
        if relayed_by_pane(request):
            return False
        return bool(is_owner_dashboard_request(request))
    except Exception:
        # No dashboard state to name an owner by (or an unexpected shape): not an
        # owner request, the same fail direction as ``owner_view_for_request``.
        return False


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
    def _create_locked() -> bool:
        with _theme_install_lock(slug):
            themes_path.mkdir(parents=True, exist_ok=True)
            if (
                target.exists()
                or _installed_theme_dir(slug).exists()
                or slug in _OFFICIAL_THEME_SLUGS
            ):
                return False
            _atomic_write_theme_json(
                target, json.dumps(theme_data, indent=2) + "\n"
            )
            return True

    created = await asyncio.get_running_loop().run_in_executor(
        discovery_executor(), _create_locked
    )
    if not created:
        return web.json_response({"error": f"theme '{slug}' already exists"}, status=409)
    return web.json_response({"ok": True, "slug": slug, "theme": theme_data})


def _resolve_local_source(path_str: str) -> tuple[Path | None, str | None]:
    """Resolve a user-supplied local folder path to an existing directory."""
    if not isinstance(path_str, str) or not path_str.strip():
        return None, "local 'path' is required"
    try:
        p = Path(path_str).expanduser()
    except (RuntimeError, ValueError):  # an unknown ``~user``, a NUL byte, a lone surrogate
        return None, f"not a directory: {path_str}"
    # EVERY filesystem call below is too late for these two, so both are screened
    # first. `expanduser` only reads the environment and touches nothing.
    #
    # UNC: a UNC path names a HOST, so `is_dir()` on user-supplied
    # `\\attacker\share` makes Windows open an SMB connection and authenticate,
    # handing this gateway's credentials to a host the caller picked. The check is
    # purely lexical (`normpath`/`normcase`) and never touches the network itself
    # -- the same chokepoint acp/prompt_blocks.py applies to attachment paths.
    # `unc_probe_allowed` keeps the one legitimate case working: a roaming profile
    # whose home directory is itself a UNC share. Both the raw text and the
    # expanded form are screened, since expansion is what actually gets stat-ed.
    if IS_WINDOWS:
        for candidate in (path_str, str(p)):
            if is_unc_shape(candidate) and not unc_probe_allowed(candidate):
                return None, "local path is not an allowed location"
        # A LINKED ANCESTOR defeats the lexical screen above, because the path
        # being probed is not itself UNC-shaped -- only the link's target is.
        # This has to run before EVERY check below, including the leaf one:
        # `is_link_or_junction` is an `lstat`, and while an lstat does not
        # follow the FINAL component it still resolves every ancestor, so the
        # leaf probe would itself traverse the junction and make the SMB
        # connection this screen exists to prevent. Windows-only on purpose:
        # the harm here is that the PROBE is the attack, which is a UNC
        # property. On POSIX, stat-ing through a symlink is harmless and the
        # real guard is the sensitive-path gate on the RESOLVED path below -- so
        # gating this keeps macOS installs from `/tmp` and `/var` (symlinks to
        # `/private/*`) working, which an unconditional walk would refuse.
        # The shared screen rewrites a local linked prefix to its vetted target
        # and refuses UNC, device, drive-relative and `..`-climbing targets;
        # every check below runs on the REWRITTEN path, never through the link.
        # The reply matches the leaf case on purpose: which ancestor is a link
        # is filesystem layout, and the caller supplied a path to guess at it.
        screened = screen_windows_linked_ancestors(p)
        if screened is None:
            return None, "local path must not be a symlink"
        p = screened
    # Root junction: `Path.is_symlink()` is False for a Windows junction, so a
    # junction as the pack ROOT would pass an islink-only check and be resolved
    # through -- the same predicate gap the copy walk closes for subdirectories.
    if is_link_or_junction(p):
        return None, "local path must not be a symlink"
    if not p.is_dir():
        return None, f"not a directory: {path_str}"
    resolved = p.resolve()
    # The source folder is user/agent-influenced (CodeQL "uncontrolled data in
    # path expression", agents.py). Block credential / trust-root locations at
    # the source so a theme install can never read them — defense-in-depth on
    # top of the downstream allowlist, which already drops non-theme files.
    # The canonical gate, as this runs on the discovery pool on a path it just
    # resolved: a resolver stall cooldown cannot refuse a healthy folder.
    if is_sensitive_canonical_path(str(resolved)):
        return None, "local path is not an allowed location"
    return resolved, None


def _clone_github(url: str, dest: Path) -> str | None:
    """Shallow-clone an https github.com repo into ``dest``. Error or None.

    https-only + host allowlist, argv (never shell) so the URL can't inject a
    command, and a bounded timeout.
    """
    if not isinstance(url, str) or not url.strip():
        return "github 'url' is required"
    parsed = urllib.parse.urlparse(url)
    # Reject credential-bearing / decorated URLs outright: userinfo could leak
    # via git error output, and query/fragment have no meaning for a repo URL.
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        return "github URL must not contain credentials, query, or fragment"
    if parsed.scheme != "https" or (parsed.hostname or "").lower() not in _THEME_GITHUB_HOSTS:
        return "only https github.com URLs are allowed"
    # The URL is agent/user-influenced and git clone runs arbitrary remote
    # content, so route through the sandbox chokepoint (OS filesystem isolation
    # + credential-scrubbed env) and apply the fork-bomb/resource ceiling via
    # run_limited — same discipline as git_coord._git.
    try:
        argv, env, cleanup = sandboxed_spawn_argv(
            ["git", "clone", "--depth", "1", "--quiet", "--", url, str(dest)]
        )
    except SandboxUnavailableError:
        # Translate the typed sandbox refusal at this boundary. In particular,
        # Windows has no process-sandbox backend, but local theme installs and
        # every descriptor-contained read route remain supported there.
        return _THEME_GIT_SANDBOX_UNAVAILABLE
    try:
        proc = run_limited(
            argv,
            capture_output=True,
            timeout=_THEME_CLONE_TIMEOUT_SEC,
            env=env,
            **UTF8_TEXT,
        )
    except FileNotFoundError:
        return "git is not available on the server"
    except subprocess.TimeoutExpired:
        return "git clone timed out"
    finally:
        if cleanup:
            Path(cleanup).unlink(missing_ok=True)
    if proc.returncode != 0:
        # Redact the FULL text before the bound: a credential straddling the
        # slice would otherwise be cut into fragments no redaction regex can
        # match.
        _red = redact_and_truncate(proc.stderr.strip(), 200)
        return f"git clone failed: {_red}"
    return None


def _resolve_clone_commit(clone: Path) -> str | None:
    """The commit a fresh clone checked out, or ``None`` when it cannot be read.

    Asks git (``rev-parse HEAD``) through the same sandbox chokepoint and
    resource ceiling as the clone, rather than parsing ``.git/`` files, which a
    reftable repository does not have. Never fails the install: the commit only
    lets a later refresh report what changed.
    """
    try:
        argv, env, cleanup = sandboxed_spawn_argv(
            ["git", "-C", str(clone), "rev-parse", "HEAD"]
        )
    except SandboxUnavailableError:
        return None
    try:
        proc = run_limited(
            argv,
            capture_output=True,
            timeout=_THEME_CLONE_TIMEOUT_SEC,
            env=env,
            **UTF8_TEXT,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    finally:
        if cleanup:
            Path(cleanup).unlink(missing_ok=True)
    if proc.returncode != 0:
        return None
    sha = (proc.stdout or "").strip()
    return sha if _GIT_OBJECT_NAME_RE.fullmatch(sha) else None


def _copy_installed_theme(src: Path, dst: Path) -> None:
    """Copy the theme tree from ``src`` into a private ``dst`` snapshot via a
    per-file, symlink-rejecting, byte-bounded loop, overwriting same-name files.

    TOCTOU hardening: the source dir is
    user-controlled and stays writable throughout, so NOTHING read from it can
    be trusted against an earlier walk. First: ``shutil.copytree(...,
    symlinks=False)`` FOLLOWS links, so a file swapped for a symlink between
    validate and copy would get its *target's* bytes copied — we walk without
    following directory links, refuse any non-regular entry, and read each
    file through ``safe_read_file_bytes_nolink`` (open with ``O_NOFOLLOW`` +
    fd-path containment inside ``src``) so a swapped symlink is rejected,
    never dereferenced. Second: even a regular-file→regular-file swap could
    promote unvalidated content, and an unbounded ``read_bytes`` on a swapped
    huge file could exhaust worker memory. So (a) this copy enforces a hard
    cumulative byte ceiling (the max tier total, checked per file BEFORE and
    AFTER each read), and (b) the caller validates the *copied snapshot* in
    ``dst`` — which no attacker can touch — and promotes only that. Raises
    ``ValueError`` on the first unsafe or over-budget entry.
    """
    src_root = str(src.resolve())
    budget = max(_THEME_TOTAL_BYTES_BY_LEVEL.values())
    copied = 0
    dst.mkdir(parents=True, exist_ok=True)
    for dirpath, dirnames, filenames in os.walk(src, followlinks=False):
        # A subdirectory that is itself a link must never be descended.
        # `is_link_or_junction`, not `os.path.islink`: islink() is False for a
        # Windows JUNCTION, and `os.walk` reports a junction as an ordinary
        # directory, so an islink-only guard descends it. A pack carrying a
        # junction back to its own root would then recurse until a path-length
        # OSError escapes as a 500 -- reachable wherever local install is
        # enabled on Windows.
        for d in dirnames:
            if is_link_or_junction(os.path.join(dirpath, d)):
                raise ValueError(
                    "refusing to install symlinked directory: "
                    f"{os.path.relpath(os.path.join(dirpath, d), src)}"
                )
        # Prune meta/VCS directories in-place (matches the old _ignore set).
        dirnames[:] = [d for d in dirnames if d.lower() not in _THEME_META_IGNORE]
        for name in filenames:
            if name.lower() in _THEME_META_IGNORE:
                continue
            spath = os.path.join(dirpath, name)
            rel = os.path.relpath(spath, src)
            st = os.lstat(spath)
            if not stat.S_ISREG(st.st_mode):
                raise ValueError(f"refusing to install non-regular file: {rel}")
            # Pre-read bound: reject before allocating for an oversized file.
            if copied + st.st_size > budget:
                raise ValueError(
                    f"theme exceeds the maximum install size ({budget} bytes) at: {rel}"
                )
            data = safe_read_file_bytes_nolink(spath, within_root=src_root, canonical_gate=True)
            if data is None:
                raise ValueError(f"refusing to install unreadable/unsafe file: {rel}")
            # Post-read bound: the file may have been swapped for a bigger
            # regular file between lstat and read — re-check actual bytes.
            copied += len(data)
            if copied > budget:
                raise ValueError(
                    f"theme exceeds the maximum install size ({budget} bytes) at: {rel}"
                )
            target = dst / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)


# Concurrent installs of the SAME slug must not clobber each other's staging
# or backup trees (_do_install runs in executor threads, so these are
# threading locks, not asyncio locks). Unique per-attempt dir names plus a
# per-slug lock around the stage+swap make re-install safe under races.
_THEME_INSTALL_LOCKS: dict[str, threading.Lock] = {}
_THEME_INSTALL_LOCKS_GUARD = threading.Lock()


def _theme_install_lock(slug: str) -> threading.Lock:
    with _THEME_INSTALL_LOCKS_GUARD:
        return _THEME_INSTALL_LOCKS.setdefault(slug, threading.Lock())


def _dir_identity(path: Path) -> tuple[str, list[int] | None]:
    """What *path* itself holds, for the promotion journal and its recovery.

    ``("dir", [st_dev, st_ino, birth])`` for a directory of its own: on Windows
    the volume serial and the file id ``os.stat`` reports, and ``birth`` its
    creation time in microseconds (:func:`platform_compat.birth_time`, ``statx``
    on Linux), which a rename keeps and a new directory that reuses a freed inode
    number does not share; ``[st_dev, st_ino]`` alone when no creation time could
    be read. ``("dir", None)`` for a directory whose ``st_ino`` is 0, which names
    nothing; ``("other", None)`` for a link, a Windows junction or anything not a
    directory; ``("missing", None)``; ``("error", None)`` when it could not be
    read, which proves nothing. No link is followed.
    """
    try:
        info = os.stat(path, follow_symlinks=False)
    except FileNotFoundError:
        return "missing", None
    except OSError:
        return "error", None
    if not stat.S_ISDIR(info.st_mode) or lstat_is_name_surrogate(info):
        return "other", None
    if info.st_ino == 0:
        return "dir", None
    born = birth_time(info, path=str(path))
    if born is None:
        return "dir", [info.st_dev, info.st_ino]
    return "dir", [info.st_dev, info.st_ino, round(born * 1_000_000)]


def _same_dir(seen: list[int] | None, recorded: list[int] | None) -> str:
    """Whether identity *seen* is the directory *recorded*: ``"yes"``, ``"no"`` or
    ``"unknown"``.

    Device and inode decide; the creation time is compared only when both sides
    have one. The journal's *recorded* identity is fixed for its life, so only this
    read can be the transient one: *seen* without a creation time the journal has
    (a failed ``statx``) is ``"unknown"``, to try again; a journal written without
    one is compared by device and inode alone, all it could know. No identity on
    either side is ``"unknown"`` too.
    """
    if seen is None or recorded is None:
        return "unknown"
    if seen[:2] != recorded[:2]:
        return "no"
    if len(seen) != len(recorded):
        return "unknown" if len(seen) < len(recorded) else "yes"
    return "yes" if seen == recorded else "no"


def _recover_stashed_record_locked(slug: str) -> str:
    """Resolve what a promotion of *slug* left behind (the caller holds its lock).

    ``"restored"``, ``"discarded"``, ``"none"`` or ``"inconclusive"``. The
    promotion journal names the backup the old pack was renamed to and the old
    pack directory's identity:

    - nothing is at the slug and the journal's backup is a directory: the swap
      stopped between its two renames, so the backup is renamed back by its name
      (only the swap's own ``.<slug>.old-<12 hex>`` can be named), whatever its
      identity, and the theme is listed again;
    - the directory at the slug has the journal's identity: the set-aside record
      is renamed back;
    - another directory is at the slug: a new pack landed, so the set-aside
      record is removed, and so is the backup when it has the identity (the
      displaced old pack, which the swap would have deleted).

    Identity decides only the record. A journal with no identity, an unproven
    journal, or none at all, proves no directory, so the set-aside record is
    removed and the pack stays unrecorded, never mis-recorded.
    ``"inconclusive"``, with every file left for a later attempt: something could
    not be read or moved just now, an identity read gave less than the journal
    holds, or something other than a directory stands at the slug while the
    backup is still there.
    """
    journal_state, journal = theme_sources.read_swap_journal(slug)
    if journal_state == "unreadable":
        return "inconclusive"
    dest = _installed_theme_dir(slug)
    dest_state, dest_id = _dir_identity(dest)
    if dest_state == "error":
        return "inconclusive"
    original = False
    if journal is not None:
        want = journal["identity"]
        backup = _themes_dir() / journal["backup"]
        backup_state, backup_id = _dir_identity(backup)
        if backup_state == "error":
            return "inconclusive"
        if dest_state == "missing" and backup_state == "dir":
            try:
                backup.rename(dest)
            except OSError as exc:
                logger.warning("could not put back theme %r from %s: %s", slug, backup, exc)
                return "inconclusive"
            dest_state, dest_id, backup_state = "dir", backup_id, "missing"
        if dest_state == "other" and backup_state == "dir":
            return "inconclusive"
        match = _same_dir(dest_id, want) if dest_state == "dir" else "no"
        if match == "unknown" and want is not None:
            return "inconclusive"
        if match == "no" and dest_state == "dir" and backup_state == "dir" and backup_id:
            # Both are directories only once a promotion has landed, so the
            # backup is its displaced old pack: the swap deletes it, and so does
            # recovery, bound to the identity just read.
            rmtree_force(backup, expect=(backup_id[0], backup_id[1]))
        original = match == "yes"
    outcome = theme_sources.settle_stashed_record(slug, restore=original)
    if outcome == "inconclusive":
        return outcome
    if journal_state != "none" and not theme_sources.remove_swap_journal(slug):
        return "inconclusive"
    return outcome


def _read_record_recovering(slug: str, leftovers: set[str] | None = None) -> dict[str, Any] | None:
    """:func:`theme_sources.read_record`, first resolving what a crash left for *slug*.

    For the list and refresh, which do not hold the per-slug lock. Recovery runs
    only when a set-aside record or a promotion journal exists (*leftovers*, one
    listing of ``.sources/`` the list takes once, or a check of this slug), and
    takes the lock without waiting: if a promotion holds it, those files are its
    own, not a crash's, so this reads the record as it stands and leaves them.
    """
    has = slug in leftovers if leftovers is not None else theme_sources.has_promotion_leftovers(slug)
    if not has:
        return theme_sources.read_record(slug)
    lock = _theme_install_lock(slug)
    if not lock.acquire(blocking=False):
        return theme_sources.read_record(slug)
    try:
        _recover_stashed_record_locked(slug)
    finally:
        lock.release()
    return theme_sources.read_record(slug)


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


def _path_is_at_or_under(path: Path, ancestor: Path) -> bool:
    """True when *path* IS *ancestor* or lies underneath it (resolved).

    Lexical comparison is the fast path. On a miss, fall back to filesystem
    identity: ``Path.resolve()`` preserves the caller's spelling while
    ``PosixPath`` comparison is case-sensitive, so on a case-insensitive
    filesystem (default macOS APFS) ``themes/LCARS/sub`` would lexically miss
    ``themes/lcars`` even though they are the same directory on disk.
    ``samestat`` compares inode identity, immune to spelling. A nonexistent
    ancestor keeps the lexical answer (every ``stat`` raises → False).
    """
    resolved, root = path.resolve(), ancestor.resolve()
    if resolved == root or root in resolved.parents:
        return True
    try:
        root_stat = root.stat()
    except OSError:
        return False
    for candidate in (resolved, *resolved.parents):
        try:
            if os.path.samestat(candidate.stat(), root_stat):
                return True
        except OSError:
            continue
    return False


def _installed_theme_identity(slug: str) -> str | None:
    """Identity of the pack installed at ``themes/<slug>/``, or ``None``.

    TOTAL by construction — every way the read can fail means "no identity",
    never an exception and never a wrong match. A missing directory, a missing
    or unreadable manifest, a manifest refused by the read chokepoint (symlink,
    hardlink, escaping the theme dir), an OVERSIZED manifest, non-UTF-8 bytes,
    malformed JSON, a non-object document and an identity-less one all return
    ``None``, so the caller simply declines continuity and derives its own slug.

    The oversize case is why ``FileTooLargeError`` is caught rather than left to
    propagate: ``safe_read_file_bytes_nolink`` defaults to
    ``allow_truncate=False`` and RAISES past a caller that has no business
    turning a fringe on-disk state into an HTTP 500. Install itself caps the
    manifest at ``_THEME_FILE_CAPS["manifest"]`` and rejects a bigger one with
    400, so an oversized installed manifest cannot have come from install; a
    truncated read would also be a DIFFERENT document, which must never be
    allowed to satisfy an identity comparison.

    Reads through ``safe_read_file_bytes_nolink`` (not ``_read_json_file``,
    which is a plain ``read_bytes``) because this path decides whether an
    existing directory may be OVERWRITTEN: the bytes that answer that question
    must come from a regular file actually inside the theme dir, not from
    whatever a swapped-in symlink points at.
    """
    base = _installed_theme_dir(slug)
    try:
        raw = safe_read_file_bytes_nolink(
            str(base / _THEME_MANIFEST_NAME),
            within_root=str(base),
            max_bytes=_THEME_FILE_CAPS["manifest"],
        )
    except (FileTooLargeError, OSError, ValueError):
        return None
    if raw is None:
        return None
    try:
        data = loads_user_json(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    if not isinstance(data, dict):
        return None
    return _theme_identity_source(data) or None


def _tree_contains_directory(root: Path, expected_stat: os.stat_result) -> bool:
    """Return whether *root* contains a directory matching *expected_stat*."""
    for dirpath, dirnames, _filenames in os.walk(root):
        base = Path(dirpath)
        for candidate in (base, *(base / name for name in dirnames)):
            try:
                if os.path.samestat(candidate.stat(), expected_stat):
                    return True
            except OSError:
                continue
    return False


def _do_install(
    stype: Any,
    source: dict[str, Any],
    *,
    record_type: str | None = None,
    expected_slug: str | None = None,
    expected_record: dict[str, Any] | None = None,
) -> tuple[dict[str, Any] | None, str | None, int]:
    """Blocking theme-install worker — fetch → staged copy → validate the
    snapshot → promote → record the source. Runs OFF the
    event loop (discovery pool): ``_clone_github`` (subprocess), ``_validate_theme_dir``
    (os.walk + read_bytes) and ``_copy_installed_theme`` (copytree) are all
    synchronous filesystem/process work.

    Returns ``(theme, error, status)``: on success ``theme`` is the descriptor
    dict and ``error`` is ``None``; on failure ``error`` is the message and
    ``status`` the HTTP code. Manages its own temp dir lifecycle.

    Every successful promotion writes ``themes/.sources/<slug>.json`` under the
    same per-slug lock (``theme_sources``). ``record_type="zip"`` records an
    upload without its locator, which is a temporary directory. On success the
    descriptor carries two private keys the response layer strips:
    ``_source_record`` (what was recorded) and ``_source_recorded`` (whether the
    write succeeded).

    A refresh passes ``expected_slug`` and ``expected_record`` (the record it
    read). Both are checked inside the lock, immediately before the swap: a
    pack whose upstream now derives another slug is refused rather than forked
    into a twin, and a pack deleted or re-installed since the record was read is
    refused rather than resurrected.
    """
    source_fd = -1
    source_stat: os.stat_result | None = None
    tmp_root = Path(tempfile.mkdtemp(prefix="theme-install-"))
    try:
        commit: str | None = None
        if stype == "local":
            src, err = _resolve_local_source(source.get("path", ""))
        elif stype == "github":
            src = tmp_root / "clone"
            err = _clone_github(source.get("url", ""), src)
            if not err:
                commit = _resolve_clone_commit(src)
        else:
            return None, "source.type must be 'local' or 'github'", 400
        if err or src is None:
            status = 503 if err == _THEME_GIT_SANDBOX_UNAVAILABLE else 400
            return None, err or "invalid source", status

        # ── Stage-first (TOCTOU class fix) ──
        # The source dir stays writable by its owner throughout, so a
        # validate-then-copy order can promote content that was swapped in
        # AFTER validation (regular-file→regular-file swaps pass the symlink
        # checks). Instead: copy the source into a PRIVATE staging snapshot
        # first (bounded, symlink-safe), then validate THAT snapshot — which
        # nothing else can touch — and promote only the validated bytes.
        _themes_dir().mkdir(parents=True, exist_ok=True)
        if stype == "local":
            try:
                source_fd = pin_directory(src)
                source_stat = os.fstat(source_fd)
            except OSError:
                return None, "source directory is not accessible", 400
            # The held handle blocks the rename the race needs on Windows; on
            # POSIX its fstat identity stays authoritative regardless of
            # pathname games.
            #
            # Walk the source by the kernel's spelling of the pinned directory,
            # not the caller's. ``realpath`` follows links but keeps the case
            # the caller typed, and on a case-insensitive filesystem (macOS
            # APFS, Windows NTFS) that spelling can differ from the on-disk
            # name. The staging read below checks each opened file's real path
            # against the name it was opened by, so a source given as
            # ``themes/LCARS/pack`` for a directory stored as ``themes/lcars/pack``
            # is refused as unsafe before any later guard can name the real
            # problem. The descriptor's own path is the one spelling every
            # later comparison agrees on; when the kernel cannot report it,
            # the caller's spelling stands and the read-side check still
            # decides.
            pinned_real = fd_real_path(source_fd)
            if pinned_real is not None:
                src = Path(pinned_real)
        # Staging lives INSIDE _themes_dir(), so a source that equals or
        # contains it would make os.walk recursively copy the staging dir's
        # own output (unbounded nesting → ENAMETOOLONG → residue). Reject by
        # containment before creating the snapshot -- judged on the spelling
        # the walk below uses, after the pin, and by inode identity as well as
        # by resolved path, so a case-variant spelling of the themes directory
        # on a case-insensitive filesystem is caught too.
        if _path_is_at_or_under(_themes_dir(), src):
            return None, "source directory must not contain the themes directory", 400
        token = uuid.uuid4().hex[:12]
        stage = _themes_dir() / f".install-staging-{token}"
        try:
            _copy_installed_theme(src, stage)
            # installing=True: only the install path refuses a pack for pinning
            # the UI font, so a pack installed before that rule keeps loading on
            # the read path (see _validate_overrides_css).
            summary, err = _validate_theme_dir(stage, installing=True)
            content_sha = (
                theme_sources.snapshot_digest(stage) if summary is not None and not err else ""
            )
        except ValueError as ve:
            shutil.rmtree(stage, ignore_errors=True)
            return None, str(ve), 400
        except BaseException:
            # Any unexpected failure (OSError etc.) must not leave a staging
            # snapshot behind — residue accumulates across retries.
            shutil.rmtree(stage, ignore_errors=True)
            raise
        if err or summary is None:
            shutil.rmtree(stage, ignore_errors=True)
            return None, err or "invalid theme", 400

        slug = summary["slug"]
        identity = summary["identity"]

        def _swap_onto(target_slug: str, landed: list[bool]) -> bool:
            """Move the staged snapshot onto ``themes/<target_slug>/``.

            The caller MUST hold ``_theme_install_lock(target_slug)`` — this is
            the mutation the lock exists to serialize.

            Returns ``True`` on success. Returns ``False`` when the pinned
            source directory is found INSIDE the displaced tree: promotion
            displaces the destination and deletes the displaced tree, so a
            source that moved under the destination while the install ran
            would be destroyed by that delete. On ``False`` the destination is
            restored and the staging snapshot is removed; the caller refuses
            the install.

            ``landed[0]`` is set the moment the new pack is at the slug, so a
            caller that sees an exception can tell "the old pack is still here"
            from "the new pack is here and only the clean-up failed".
            """
            dest = _installed_theme_dir(target_slug)
            # The name the promotion journal records, so recovery finds it.
            old = dest.with_name(theme_sources.backup_name(target_slug, token))
            try:
                if dest.exists():
                    dest.replace(old)
                if (
                    old.exists()
                    and source_stat is not None
                    and _tree_contains_directory(old, source_stat)
                ):
                    old.rename(dest)
                    shutil.rmtree(stage, ignore_errors=True)
                    return False
                stage.replace(dest)
                landed[0] = True
            except OSError:
                if not dest.exists() and old.exists():
                    old.rename(dest)  # roll back
                shutil.rmtree(stage, ignore_errors=True)
                raise
            # The new pack is at the slug, so the old record set aside before the
            # swap names a source it did not come from: remove it now rather than
            # after the displaced pack is deleted and the new record written.
            # Recovery would remove it too (the new directory has another identity
            # than the journal's); this keeps it off the disk sooner. Best effort
            # (it logs and never raises OSError), and outside the rollback handler
            # above; `_record_source` and `_put_back` remove it again if it survives.
            theme_sources.discard_stashed_record(target_slug)
            shutil.rmtree(old, ignore_errors=True)
            return True

        _source_displaced = (
            "source directory moved into the install destination during the install"
        )

        def _promote(target_slug: str) -> tuple[str | None, int]:
            """Swap the stage onto *target_slug*, keeping the record true to the pack.

            The caller MUST hold ``_theme_install_lock(target_slug)``. Before the
            swap it writes the promotion journal (the backup name and the old pack
            directory's identity) and then sets the old record aside on disk
            (``<slug>.json.prior``); if either cannot be done the install is
            refused, 503. A record write that fails after the swap then leaves no
            live record rather than one naming a source this pack did not come
            from, and a crash at any step leaves the journal and the set-aside
            record for :func:`_recover_stashed_record_locked`. When the swap fails
            (a refused swap, or an exception such as a Windows sharing violation
            on a rename, which is re-raised), the same recovery decides by
            identity: the old directory back at the slug gets its record back;
            once the new pack has landed the old record is never put back
            (``_swap_onto`` removes it right after the landing rename, and
            ``_record_source`` removes it again if it survived), so the new pack is
            unrecorded, never recorded with the source it replaced.
            ``(None, 200)`` once swapped.
            """
            # What an earlier crash left: resolve it against the directory at the
            # slug now, before this promotion writes its own journal. When that
            # cannot be settled yet, nothing here may overwrite it.
            if _recover_stashed_record_locked(target_slug) == "inconclusive":
                shutil.rmtree(stage, ignore_errors=True)
                return _THEME_SOURCE_RECORD_STUCK, 503
            dest_state, dest_id = _dir_identity(_installed_theme_dir(target_slug))
            if dest_state == "error":
                shutil.rmtree(stage, ignore_errors=True)
                return _THEME_SOURCE_RECORD_STUCK, 503
            journaled = dest_state != "missing"
            if journaled and not theme_sources.write_swap_journal(
                target_slug, theme_sources.backup_name(target_slug, token), dest_id
            ):
                shutil.rmtree(stage, ignore_errors=True)
                return _THEME_SOURCE_RECORD_STUCK, 503
            if not theme_sources.stash_record_before_swap(target_slug):
                if journaled:
                    theme_sources.remove_swap_journal(target_slug)
                shutil.rmtree(stage, ignore_errors=True)
                return _THEME_SOURCE_RECORD_STUCK, 503
            landed = [False]

            def _put_back() -> None:
                # Before landing, a directory at the slug is the old pack: this
                # process holds the lock and moved it back itself, so its record
                # goes back now, whatever identity the filesystem reports after
                # the renames. Then the journal is resolved as a crash's would be
                # (the old pack still in the backup is renamed back first; after
                # landing, the record is removed).
                if not landed[0] and _dir_identity(_installed_theme_dir(target_slug))[0] == "dir":
                    theme_sources.settle_stashed_record(target_slug, restore=True)
                _recover_stashed_record_locked(target_slug)

            try:
                swapped = _swap_onto(target_slug, landed)
            except BaseException:
                _put_back()
                raise
            if not swapped:
                _put_back()
                return _source_displaced, 400
            return None, 200

        def _refresh_refusal(target_slug: str) -> str | None:
            """Why a refresh must not promote onto *target_slug*, or ``None``.

            The caller MUST hold ``_theme_install_lock(target_slug)``: the
            directory and its record are read in the same critical section that
            the swap and the record write run in.
            """
            if expected_slug is not None and target_slug != expected_slug:
                return _THEME_REFRESH_SLUG_CHANGED
            if expected_record is not None and (
                not _installed_theme_dir(target_slug).is_dir()
                or theme_sources.read_record(target_slug) != expected_record
            ):
                return _THEME_REFRESH_CONFLICT
            return None

        recorded_type = record_type or stype
        source_record: dict[str, Any] = {}

        def _record_source(target_slug: str) -> bool:
            """Record where *target_slug* now comes from (lock held, swap done)."""
            source_record.update(
                theme_sources.build_record(
                    target_slug,
                    recorded_type,
                    url=source.get("url", "") if recorded_type == "github" else None,
                    path=str(src) if recorded_type == "local" else None,
                    commit=commit,
                    content_sha256=content_sha,
                    installed_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                )
            )
            recorded = theme_sources.write_record(target_slug, source_record)
            # Backstop: `_swap_onto` already removed the set-aside old record right
            # after the landing rename. If that removal failed, it names the source
            # this pack replaced, whether or not the new record could be written.
            theme_sources.discard_stashed_record(target_slug)
            # The promotion is complete. A journal left by a failed removal is
            # resolved by the next recovery: the new pack has another identity.
            theme_sources.remove_swap_journal(target_slug)
            return recorded

        # ── Legacy-pack continuity ──
        # An installed pack whose name filters to nothing sits at the CONSTANT
        # slug `custom` rather than at a hashed one. A reinstall of it derives
        # `custom-<hash>`, which would fork a twin beside the original. Keep
        # addressing the original instead — but only after confirming the
        # directory still holds THIS pack.
        #
        # The lock this runs under is `_theme_install_lock(_THEME_LEGACY_SLUG)`,
        # NOT the derived slug's lock, and that distinction is the whole fix.
        # `_theme_install_lock` is keyed by slug and each key guards exactly one
        # directory; every writer of `themes/custom/` takes this same key — this
        # promotion, the DELETE-dir branch's rmtree, and the create route's
        # exists-check-plus-write. Holding it makes the identity read and the
        # directory replacement ONE critical section, so the answer to "does
        # `custom/` still hold my pack?" cannot go stale before the swap acts on
        # it. Resolving identity under the DERIVED slug's lock would read as
        # "inside the promotion lock" and serialize nothing: no writer of
        # `themes/custom/` holds that key, so a concurrent install could swap the
        # directory between the read and the swap and this install would delete a
        # theme it never identified, returning 200.
        #
        # Every obstruction here means "no continuity", never an error: falling
        # through to the derived slug is exactly the behaviour that shipped
        # without continuity, so a blocked legacy target costs a forked twin
        # rather than a failed install.
        promoted = False
        recorded = False
        if slug != _THEME_LEGACY_SLUG and not _theme_slug_ascii_part(identity):
            legacy_dest = _installed_theme_dir(_THEME_LEGACY_SLUG)
            with _theme_install_lock(_THEME_LEGACY_SLUG):
                if (
                    # The installed pack is this pack (total read; see helper).
                    _installed_theme_identity(_THEME_LEGACY_SLUG) == identity
                    # An editor-created `custom.json` owns the slug — never
                    # clobber it, and never leave a record plus a dir.
                    and not (_themes_dir() / f"{_THEME_LEGACY_SLUG}.json").exists()
                    # Promotion displaces `legacy_dest` and then rmtree's the
                    # displaced tree, so a source AT or UNDER it would be
                    # deleted along with any sibling content. Fork instead.
                    and not _path_is_at_or_under(src, legacy_dest)
                ):
                    refusal = _refresh_refusal(_THEME_LEGACY_SLUG)
                    if refusal is not None:
                        shutil.rmtree(stage, ignore_errors=True)
                        return None, refusal, 409
                    err_promote, status_promote = _promote(_THEME_LEGACY_SLUG)
                    if err_promote is not None:
                        return None, err_promote, status_promote
                    slug = _THEME_LEGACY_SLUG
                    promoted = True
                    recorded = _record_source(slug)

        if not promoted:
            dest = _installed_theme_dir(slug)
            # Kept for a clear message: staging first makes the copy out of dest
            # safe anyway, but re-installing the installed dir onto itself is a
            # user error worth naming. This is a source-path check, not a
            # registry-state race, so it stays outside the lock.
            if src.resolve() == dest.resolve():
                shutil.rmtree(stage, ignore_errors=True)
                return None, "source is already the installed theme directory", 400
            # Promotion displaces dest to a `.old` dir and rmtree()s it. When
            # dest is an ANCESTOR of the source, that displaced tree carries
            # the source (and any unrelated siblings) with it, so the rmtree
            # silently destroys them while still returning 200. There is no
            # second slug to fall back to here, so refuse rather than fork the
            # install elsewhere. This check needs the validated slug, so it
            # cannot run before staging; like the neighbouring guards it must
            # not leak the snapshot.
            if _path_is_at_or_under(src, dest):
                shutil.rmtree(stage, ignore_errors=True)
                return (
                    None,
                    f"source directory is inside the install destination '{dest.name}'"
                    " — installing would delete the source",
                    400,
                )
            with _theme_install_lock(slug):
                # A refresh asks first whether this is still the pack it started
                # from: an upstream renamed onto an editor theme's slug is a
                # rename, and removing that editor theme would not make Refresh
                # follow it.
                refusal = _refresh_refusal(slug)
                if refusal is not None:
                    shutil.rmtree(stage, ignore_errors=True)
                    return None, refusal, 409
                # Collision check INSIDE the lock, immediately before promotion: an
                # editor-created custom record with the same slug is a hard collision
                # (don't clobber the user's editor theme). Doing it here (not before
                # the lock) closes the race where a concurrent create writes
                # <slug>.json between an outside-the-lock check and the promote,
                # leaving BOTH a .json record and a <slug>/ dir (duplicate slug). An
                # existing installed <slug>/ dir IS overwritten — that's the update path.
                if (_themes_dir() / f"{slug}.json").exists():
                    shutil.rmtree(stage, ignore_errors=True)
                    return None, f"a custom theme named '{slug}' already exists", 409
                err_promote, status_promote = _promote(slug)
                if err_promote is not None:
                    return None, err_promote, status_promote
                recorded = _record_source(slug)
        return (
            {
                "slug": slug,
                "name": summary["name"],
                "emoji": summary["emoji"],
                "level": summary["level"],
                "source": stype,
                "_source_record": dict(source_record),
                "_source_recorded": recorded,
            },
            None,
            200,
        )
    finally:
        if source_fd >= 0:
            os.close(source_fd)
        rmtree_force(tmp_root)


def _audit_theme_install_governance(
    outcome: str,
    decision: object,
    reason: str = "",
    tool_name: str = "api_themes_install",
) -> None:
    """Best-effort SEL audit of the theme-install admission decision.

    Writes to the JSONL SEL file (never stdout) and NEVER raises. A theme
    install ingests third-party content (local move / server-side git clone) and
    serves sandboxed JS into the dashboard, so BOTH outcomes belong in the
    security audit trail: the ``allowed`` case records that external content was
    admitted, the ``denied`` case records the policy block (and the
    governance-unavailable fail-closed). Mirrors mcp_core._audit_governance_deny,
    extended to also record the permitted admission (an install is a rare,
    high-consequence mutation, unlike a routine per-call tool gate).
    ``tool_name`` tells a fresh install (``api_themes_install``) from a refresh
    (``api_themes_refresh``); both are decided under the same scope.
    """
    try:
        from kiro_crew.sel import sel

        sel().log_governance_decision(
            session_key="",
            tool_name=tool_name,
            scope="capabilities.theme_install",
            outcome=outcome,
            rule=getattr(decision, "rule", ""),
            layer=getattr(decision, "layer", ""),
            reason=reason or getattr(decision, "reason", ""),
        )
    except Exception:
        # SEL writes to a file, but an audit failure must never wedge install.
        pass


def _theme_install_admission(tool_name: str = "api_themes_install") -> web.Response | None:
    """The governance refusal for a theme install, or ``None`` when permitted.

    A refresh fetches third-party content exactly as an install does, so it is
    admitted here too, under the same scope; only the audit row's ``tool_name``
    differs.
    """
    # Governance admission gate: installing a pack ingests third-party content
    # (local move or server-side git clone) and serves sandboxed JS into the
    # dashboard, so an enterprise POLICY must be able to ban it wholesale
    # (capabilities.theme_install SCOPE_CATALOG row, default-allow standalone).
    # fail_closed=True: this is an admission chokepoint for external content, so
    # a governance-evaluation error DENIES rather than silently ingesting; the
    # DENY is produced inside governance_permits (it swallows its own errors).
    try:
        from kiro_crew.platform.governance_profiles import governance_permits

        _gd = governance_permits(
            "capabilities.theme_install", "", log_warning=False, fail_closed=True
        )
        _permitted = getattr(_gd, "permitted", False)
        _audit_theme_install_governance(
            "allowed" if _permitted else "denied", _gd, tool_name=tool_name
        )
        if not _permitted:
            return web.json_response(
                {"error": getattr(_gd, "reason", "theme installation disabled by policy")},
                status=403,
            )
    except Exception:
        _audit_theme_install_governance(
            "denied", None, reason="governance unavailable (fail-closed)", tool_name=tool_name
        )
        return web.json_response(
            {"error": "theme installation blocked (governance unavailable)"}, status=403
        )
    return None


def _install_payload(theme: dict[str, Any]) -> dict[str, Any]:
    """The success body: the public descriptor, plus a flag when no record landed."""
    public = {k: v for k, v in theme.items() if not k.startswith("_")}
    payload: dict[str, Any] = {"ok": True, "slug": public["slug"], "theme": public}
    if theme.get("_source_recorded") is False:
        # The pack is installed, but its source is not recorded: any older
        # record (it named the previous source) was cleared before the swap, so
        # Refresh is not offered until the next install writes one.
        payload["source_recorded"] = False
    return payload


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
    refused = _theme_install_admission()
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

    # Offload the blocking fetch/validate/copy to the discovery pool so the
    # coroutine never runs subprocess/os.walk/copytree on the event loop —
    # same off-loop discipline as api_agents_installed. Only request parsing
    # and response construction stay on the loop.
    theme, err, status = await asyncio.get_running_loop().run_in_executor(
        discovery_executor(), _do_install, stype, source
    )
    return _install_response(theme, err, status)


def _do_install_zip(
    data: bytes,
) -> tuple[dict[str, Any] | None, str | None, int, str | None]:
    """Unpack an uploaded archive privately, then run the local install on it.

    The fourth element is the error ``code`` for an archive the unpacker refused.
    """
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
    theme, err, status = _do_install(
        stype, locator, expected_slug=slug, expected_record=previous
    )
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
    another program holds open survives the delete) or ``"record"`` (the folder
    is gone, but its record, set-aside record or promotion journal could not be
    removed; the recorded URL or folder path would stay on disk). The pack may
    already be gone, so a retried Delete clears a record an earlier one left.
    """
    with _theme_install_lock(slug):
        # A promotion cut short may have left the old pack in its backup: recovery
        # renames it back (or removes the backup of one that landed) so this
        # Delete removes it with the rest instead of leaving it where nothing
        # lists it.
        if theme_sources.has_promotion_leftovers(slug):
            _recover_stashed_record_locked(slug)
        if pack.is_dir() and not rmtree_force(pack):
            return "pack"
        if not theme_sources.remove_record(slug):
            return "record"
    return None


def _theme_delete_incomplete(part: str) -> web.Response:
    """The 500 a Delete answers when *part* (``"pack"`` or ``"record"``) stayed."""
    error = (
        "the theme folder could not be fully removed; "
        "close any program using its files and try again"
        if part == "pack"
        else "the theme was removed, but its source record could not be deleted from "
        "the theme records directory (themes/.sources); try Delete again, and if it "
        "keeps failing, the gateway log names the cause"
    )
    return web.json_response({"error": error, "code": "theme_delete_incomplete"}, status=500)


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
