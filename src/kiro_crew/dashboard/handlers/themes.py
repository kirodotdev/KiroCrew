"""Theme-pack HTTP handlers — install / list / detail / delete / asset serving.

REST endpoints for the installable theme-pack subsystem. The validation and
parsing core lives in :mod:`kiro_crew.dashboard.theme_validate`; this module
imports from it and never the other way around.

Endpoints
---------
- ``GET    /api/themes``                       list custom + installed themes
- ``POST   /api/themes``                       create an editor custom theme
- ``POST   /api/themes/install``               install a pack (local / GitHub)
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
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from aiohttp import web

from kiro_crew.atomic_write import atomic_write, read_bytes_with_retry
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
    _THEME_FORMAT_VERSION,
    _THEME_GITHUB_HOSTS,
    _THEME_LEGACY_SLUG,
    _THEME_MANIFEST_NAME,
    _THEME_MAX_LEVEL,
    _THEME_META_IGNORE,
    _THEME_NAME_MAX_LEN,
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
from kiro_crew.live_temp_dir import live_temp_dir
from kiro_crew.pinned_fs import fd_real_path
from kiro_crew.platform_compat import (
    IS_WINDOWS,
    is_link_or_junction,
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
# A card press whose staged pack or destination differs from its preview.
_THEME_CHANGED_SINCE_PREVIEW = "theme changed since preview"
#: A card preview's refusal when an editor theme (``themes/<slug>.json``) holds the slot.
_THEME_EDITOR_SLUG_TAKEN = "an editor theme already uses this pack's name"
_THEME_OFFICIAL_SLUG_TAKEN = "a theme that comes with Kiro Crew already uses this pack's name"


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


def _list_themes_sync() -> list[dict[str, Any]]:
    """Blocking enumeration of official, custom and installed themes (run off-loop).

    Official packs come first. One the person has their own theme for, under the
    same slug, is left out, since the slug then names theirs.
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
            result.append(
                {
                    "slug": d.name,
                    "name": m.get("name", d.name),
                    "emoji": m.get("emoji", _THEME_DEFAULT_EMOJI),
                    "created_at": m.get("created_at", ""),
                    "source": "installed",
                    "level": m.get("level", 0),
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


async def api_themes(request: web.Request) -> web.Response:
    """GET /api/themes — list all custom themes, sorted by creation date."""
    result = await asyncio.get_running_loop().run_in_executor(
        discovery_executor(), _list_themes_sync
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
    try:
        is_dir = p.is_dir()
    except OSError:  # Python 3.12's is_dir() re-raises EACCES, e.g. `/root/pack`
        is_dir = False
    if not is_dir:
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


def _read_theme_card_manifest(
    source: Any, read_allowed: Callable[[str], bool]
) -> tuple[dict[str, Any] | None, str | None]:
    """Read the manifest facts a ``theme.install`` card may preview.

    This intentionally reads only ``theme.json`` through the existing pinned,
    no-link, size-capped chokepoint. Settings validates the complete pack at
    press time through :func:`_do_install`. *read_allowed* is the proposer's
    ``filesystem.read`` (:func:`theme_card_read_allowed`), asked of the resolved
    path before the open and of the opened file; a refusal reads as a bad manifest.
    """
    candidate = source if isinstance(source, dict) else {}
    if candidate.get("type") != "local":
        return None, "source.type must be 'local'"
    root, error = _resolve_local_source(candidate.get("path", ""))
    if error is not None or root is None:
        return None, error or "invalid source"
    # The press refuses a source that holds the themes directory (_do_install).
    if _path_is_at_or_under(_themes_dir(), root):
        return None, "source directory must not contain the themes directory"
    manifest_path = str(root / _THEME_MANIFEST_NAME)
    if not read_allowed(manifest_path):
        return None, "invalid theme manifest"
    # The no-link reader resolves the name before its open, so a manifest linked
    # to a file inside the pack would read here; the press's copy walk lstat()s
    # every entry and refuses it, so refuse it the same way before reading.
    try:
        if not stat.S_ISREG(os.lstat(manifest_path).st_mode):
            return None, "invalid theme manifest"
    except OSError:
        return None, "invalid theme manifest"
    try:
        raw = safe_read_file_bytes_nolink(
            manifest_path,
            within_root=str(root),
            max_bytes=_THEME_FILE_CAPS["manifest"],
            # The gate the Settings copy uses, so a stalled resolver refuses neither.
            canonical_gate=True,
            opened_path_allowed=read_allowed,
        )
    except (FileTooLargeError, OSError, ValueError):
        return None, "invalid theme manifest"
    if raw is None:
        return None, "invalid theme manifest"
    try:
        manifest = loads_user_json(raw.decode("utf-8"))
    except (RecursionError, UnicodeDecodeError, ValueError):
        return None, "invalid theme manifest"
    if not isinstance(manifest, dict):
        return None, "invalid theme manifest"

    fmt = manifest.get("formatVersion")
    if not isinstance(fmt, int) or isinstance(fmt, bool) or not (1 <= fmt <= _THEME_FORMAT_VERSION):
        return None, "invalid theme manifest"
    level = manifest.get("level", 0)
    if (
        not isinstance(level, int)
        or isinstance(level, bool)
        or not (0 <= level <= _THEME_MAX_LEVEL)
    ):
        return None, "invalid theme manifest"
    name = manifest.get("name", "")
    if not isinstance(name, str) or not name.strip():
        return None, "invalid theme manifest"
    emoji = manifest.get("emoji", _THEME_DEFAULT_EMOJI)
    if not isinstance(emoji, str):
        return None, "invalid theme manifest"
    try:
        # The card stores both as UTF-8; JSON accepts an escaped lone surrogate
        # that cannot be encoded, so refuse it here rather than at the store.
        name.encode("utf-8")
        emoji.encode("utf-8")
    except UnicodeEncodeError:
        return None, "invalid theme manifest"

    identity = _theme_identity_source(manifest)
    slug = _slugify_theme_name(identity)
    # The same destination rule the install applies, so the card names the slot
    # the press will write and labels install vs update from that slot. The rule
    # compares the installed legacy pack's manifest: the proposer's read check is
    # asked of it too, and a refusal refuses the preview instead of reading as
    # "a different pack" (which would say whether the two match).
    refused: list[str] = []

    def legacy_read_allowed(path: str) -> bool:
        if read_allowed(path):
            return True
        refused.append(path)
        return False

    continues = _continues_legacy_pack(slug, identity, root, legacy_read_allowed)
    if refused:
        return None, "invalid theme manifest"
    destination = _THEME_LEGACY_SLUG if continues else slug
    # The press refuses a source at or under the slot it would replace.
    if _path_is_at_or_under(root, _installed_theme_dir(destination)):
        return None, "source directory is inside the install destination"
    if (_themes_dir() / f"{destination}.json").exists():
        # The press refuses this slot under its lock, so a card for it could never apply.
        return None, _THEME_EDITOR_SLUG_TAKEN
    if destination in _OFFICIAL_THEME_SLUGS:
        # A pack here would replace a theme that ships with Kiro Crew, which this
        # card does not offer. shortcut: Settings still can; label it there if asked.
        return None, _THEME_OFFICIAL_SLUG_TAKEN
    try:
        installed = _installed_theme_revision(destination)
    except OSError:
        return None, "invalid theme manifest"
    return (
        {
            "name": name.strip()[:_THEME_NAME_MAX_LEN] or "pack",
            "slug": slug,
            "destination_slug": destination,
            "emoji": emoji.strip()[:_THEME_EMOJI_MAX_LEN] or _THEME_DEFAULT_EMOJI,
            "level": level,
            # Preview reads the manifest only. Settings checks both palettes at
            # press time, so the card says that instead of claiming a count.
            "variables": {"dark": None, "light": None},
            "action": "update" if installed is not None else "install",
            # Which install the card was shown, checked again under the slot's lock.
            "installed": installed,
        },
        None,
    )


def preview_theme_install(source: Any, read_allowed: Callable[[str], bool]) -> dict[str, Any]:
    """Return manifest-only facts for a local ``theme.install`` proposal."""
    context, error = _read_theme_card_manifest(source, read_allowed)
    return context if context is not None else {"error": error or "invalid theme"}


def theme_card_read_allowed(
    session_key: str, agents: tuple[str, ...] = ()
) -> Callable[[str], bool]:
    """Whether a theme card's proposer may read a path, asked the way admission asks.

    The session's ``filesystem.read`` first, then each of *agents* a ``task``
    profile names, under that profile: it can refuse, never permit. Each answer
    is audited as the card preview. Fail-closed.
    """
    from kiro_crew.dashboard.handlers.governance_reads import read_permitted
    from kiro_crew.platform.governance_profiles import resolve_task_bound_profile

    def allowed(path: str) -> bool:
        if not read_permitted(session_key, "", "", path, audit_tool="theme_install_preview"):
            return False
        try:
            bound = [agent for agent in agents if resolve_task_bound_profile(agent) is not None]
        except Exception:  # noqa: BLE001 - unevaluable denies
            return False
        return all(
            read_permitted(session_key, agent, "", path, audit_tool="theme_install_preview")
            for agent in bound
        )

    return allowed


def theme_card_proposer(record: dict[str, Any]) -> tuple[str, tuple[str, ...]]:
    """A theme card's proposing session and agents, ``("", ())`` when it records neither.

    The preview stores the agents it asked as ``context["proposer_agents"]``. A card
    without that record (an earlier build's) has no known proposer, so it is refused.
    """
    context = record.get("context")
    agents = context.get("proposer_agents") if isinstance(context, dict) else None
    key = record.get("session_key")
    if not (isinstance(key, str) and key and isinstance(agents, list)):
        return "", ()
    if not all(isinstance(agent, str) and agent for agent in agents):
        return "", ()
    return key, tuple(agents)


def _card_press_record(request: web.Request) -> dict[str, Any] | None:
    """The stored card of an admitted theme-card press, ``{}`` if unreadable, else ``None``."""
    from kiro_crew.dashboard.handlers.change_cards import (
        HEADER_CARD_ID,
        CardError,
        card_store_for,
        is_admitted_card_step,
    )

    if not is_admitted_card_step(request):
        return None
    try:
        return card_store_for(request.app["state"]).get(request.headers.get(HEADER_CARD_ID))
    except CardError:
        return {}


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


def _installed_theme_revision(slug: str) -> str | None:
    """Which install sits at ``themes/<slug>/``, or ``None`` for an empty slot.

    Every install moves a freshly made stage into place (``_swap_onto``), so each
    one gives the slot a new directory inode and mtime. A card records this at
    preview and its press compares a fresh read under the slot's lock. The read
    follows no link. ``FileNotFoundError`` means empty; any other ``OSError``
    propagates to the caller.
    """
    try:
        st = os.lstat(_installed_theme_dir(slug))
    except FileNotFoundError:
        return None
    # shortcut: a filesystem without stable inodes or nanosecond mtimes (FAT, some SMB
    # mounts) could miss a reinstall; bind a whole-pack digest if themes live on one.
    return f"{st.st_dev}:{st.st_ino}:{st.st_mtime_ns}"


def _installed_theme_identity(
    slug: str, read_allowed: Callable[[str], bool] | None = None
) -> str | None:
    """Identity of the pack installed at ``themes/<slug>/``, or ``None``.

    *read_allowed* is a theme card proposer's read check (the preview passes it;
    the install does not): asked of the manifest path before the open and of the
    opened file, and a refusal reads as no identity.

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
    manifest = str(base / _THEME_MANIFEST_NAME)
    if read_allowed is not None and not read_allowed(manifest):
        return None
    try:
        raw = safe_read_file_bytes_nolink(
            manifest,
            within_root=str(base),
            max_bytes=_THEME_FILE_CAPS["manifest"],
            opened_path_allowed=read_allowed,
        )
    except (FileTooLargeError, OSError, ValueError):
        return None
    if raw is None:
        return None
    try:
        data = loads_user_json(raw.decode("utf-8"))
    except (RecursionError, UnicodeDecodeError, ValueError):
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


def _continues_legacy_pack(
    slug: str, identity: Any, src: Path, read_allowed: Callable[[str], bool] | None = None
) -> bool:
    """True when installing ``identity`` from ``src`` keeps addressing ``custom``.

    An installed pack whose name filters to nothing sits at the constant slug
    ``custom``; a reinstall of it would otherwise derive ``custom-<hash>``. The
    install calls this under ``_theme_install_lock(_THEME_LEGACY_SLUG)``; the
    card preview calls it too, so both name the same destination, and passes the
    proposer's *read_allowed* for the installed manifest it compares.
    """
    return (
        slug != _THEME_LEGACY_SLUG
        and not _theme_slug_ascii_part(identity)
        # No legacy slot, nothing to compare: ask no read of a manifest that is not there.
        and os.path.lexists(_installed_theme_dir(_THEME_LEGACY_SLUG))
        # The installed pack is this pack (total read; see helper).
        and _installed_theme_identity(_THEME_LEGACY_SLUG, read_allowed) == identity
        # An editor-created `custom.json` owns the slug — never clobber it, and
        # never leave a record plus a dir.
        and not (_themes_dir() / f"{_THEME_LEGACY_SLUG}.json").exists()
        # Promotion displaces the legacy dir and then rmtree's the displaced
        # tree, so a source AT or UNDER it would be deleted along with any
        # sibling content. Fork instead.
        and not _path_is_at_or_under(src, _installed_theme_dir(_THEME_LEGACY_SLUG))
    )


def _do_install(
    stype: Any, source: dict[str, Any], expect: dict[str, Any] | None = None
) -> tuple[dict[str, Any] | None, str | None, int]:
    """Blocking theme-install worker — fetch → staged copy → validate the
    snapshot → promote. Runs OFF the
    event loop (discovery pool): ``_clone_github`` (subprocess), ``_validate_theme_dir``
    (os.walk + read_bytes) and ``_copy_installed_theme`` (copytree) are all
    synchronous filesystem/process work.

    Returns ``(theme, error, status)``: on success ``theme`` is the descriptor
    dict and ``error`` is ``None``; on failure ``error`` is the message and
    ``status`` the HTTP code. Manages its own temp dir lifecycle.

    ``expect`` is a ``theme.install`` card's preview. When given, the STAGED,
    validated copy must still match its slug, level, name and emoji, and the
    destination, checked under its lock right before the swap, must still be
    the previewed slot in the previewed state (empty for install, occupied for
    update); otherwise 409. The agent controls the source folder, so only the
    staged copy and the locked slot can bind what the owner approved. Settings
    passes no ``expect`` and behaves as before.
    """
    source_fd = -1
    source_stat: os.stat_result | None = None
    live_temp_dir()
    tmp_root = Path(tempfile.mkdtemp(prefix="theme-install-"))
    try:
        if stype == "local":
            src, err = _resolve_local_source(source.get("path", ""))
        elif stype == "github":
            src = tmp_root / "clone"
            err = _clone_github(source.get("url", ""), src)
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
        if expect is not None and any(
            summary.get(field) != expect.get(field) for field in ("slug", "level", "name", "emoji")
        ):
            shutil.rmtree(stage, ignore_errors=True)
            return None, _THEME_CHANGED_SINCE_PREVIEW, 409

        slug = summary["slug"]
        identity = summary["identity"]

        def _approved(target_slug: str) -> bool:
            """Whether a card press may promote onto ``target_slug`` now.

            The caller MUST hold ``_theme_install_lock(target_slug)``, so the
            revision read here still holds when ``_swap_onto`` acts: the slot
            must hold the install the card was shown (none for an Install card).
            """
            if expect is None:
                return True
            try:
                current = _installed_theme_revision(target_slug)
            except OSError:
                return False
            return target_slug == expect.get("destination_slug") and current == expect.get(
                "installed"
            )

        def _swap_onto(target_slug: str) -> bool:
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
            """
            dest = _installed_theme_dir(target_slug)
            old = dest.with_name(f".{target_slug}.old-{token}")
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
            except OSError:
                if not dest.exists() and old.exists():
                    old.rename(dest)  # roll back
                shutil.rmtree(stage, ignore_errors=True)
                raise
            shutil.rmtree(old, ignore_errors=True)
            return True

        _source_displaced = (
            "source directory moved into the install destination during the install"
        )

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
        if slug != _THEME_LEGACY_SLUG and not _theme_slug_ascii_part(identity):
            with _theme_install_lock(_THEME_LEGACY_SLUG):
                if _continues_legacy_pack(slug, identity, src):
                    if not _approved(_THEME_LEGACY_SLUG):
                        shutil.rmtree(stage, ignore_errors=True)
                        return None, _THEME_CHANGED_SINCE_PREVIEW, 409
                    if not _swap_onto(_THEME_LEGACY_SLUG):
                        return None, _source_displaced, 400
                    slug = _THEME_LEGACY_SLUG
                    promoted = True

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
                if not _approved(slug):
                    shutil.rmtree(stage, ignore_errors=True)
                    return None, _THEME_CHANGED_SINCE_PREVIEW, 409
                if not _swap_onto(slug):
                    return None, _source_displaced, 400
        return (
            {
                "slug": slug,
                "name": summary["name"],
                "emoji": summary["emoji"],
                "level": summary["level"],
                "source": stype,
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
    operation: str = "api_themes_install",
    session_key: str = "",
    agent: str = "",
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
    """
    try:
        from kiro_crew.sel import sel

        # ``agent`` only on a row an agent's own profile answered; the rest keep
        # the logger's default.
        named: dict[str, Any] = {"agent": agent} if agent else {}
        sel().log_governance_decision(
            session_key=session_key,
            **named,
            tool_name=operation,
            scope="capabilities.theme_install",
            outcome=outcome,
            rule=getattr(decision, "rule", ""),
            layer=getattr(decision, "layer", ""),
            reason=reason or getattr(decision, "reason", ""),
        )
    except Exception:
        # SEL writes to a file, but an audit failure must never wedge install.
        pass


def _theme_install_admission(
    operation: str = "api_themes_install",
    *,
    session_key: str | None = None,
    agents: tuple[str, ...] = (),
) -> web.Response | None:
    """The governance refusal for a theme install, or ``None`` when permitted.

    *operation* names the audit record: the install routes keep the default, and
    a ``theme.install`` card's preview passes ``theme_install_preview``.

    *session_key* is a card's proposing session, at its preview and its press, so
    the profile bound to that session is asked too, and *agents* are the agents
    that session's chat runs as, each asked under its own ``task`` profile. ``None``
    is a Settings install, which the owner asks for directly: the policy alone
    decides it. An empty key on a card would match no profile, so it is refused
    unasked.
    """
    if session_key is not None and not session_key:
        reason = "card has no proposing session (fail-closed)"
        _audit_theme_install_governance("denied", None, reason=reason, operation=operation)
        return web.json_response(
            {
                "error": "theme installation blocked (card has no proposing session)",
                "code": "theme_install_no_proposer",
            },
            status=403,
        )
    key = session_key or ""
    # Governance admission gate: installing a pack ingests third-party content
    # (local move or server-side git clone) and serves sandboxed JS into the
    # dashboard, so an enterprise POLICY must be able to ban it wholesale
    # (capabilities.theme_install SCOPE_CATALOG row, default-allow standalone).
    # fail_closed=True: this is an admission chokepoint for external content, so
    # a governance-evaluation error DENIES rather than silently ingesting; the
    # DENY is produced inside governance_permits (it swallows its own errors).
    try:
        from kiro_crew.platform.governance_profiles import (
            governance_permits,
            resolve_task_bound_profile,
        )

        _gd = governance_permits(
            "capabilities.theme_install",
            "",
            session_key=key,
            log_warning=False,
            fail_closed=True,
        )
        _permitted = getattr(_gd, "permitted", False)
        _audit_theme_install_governance(
            "allowed" if _permitted else "denied", _gd, operation=operation, session_key=key
        )
        # Each agent the proposing chat runs as that a ``task`` profile names is
        # asked under that profile too (``agents_deny_browse``'s rule): it can
        # refuse, never permit what the session's answer refused.
        for agent in agents if _permitted else ():
            if resolve_task_bound_profile(agent) is None:
                continue
            _gd = governance_permits(
                "capabilities.theme_install",
                "",
                session_key=key,
                agent=agent,
                log_warning=False,
                fail_closed=True,
            )
            _permitted = getattr(_gd, "permitted", False)
            _audit_theme_install_governance(
                "allowed" if _permitted else "denied",
                _gd,
                operation=operation,
                session_key=key,
                agent=agent,
            )
            if not _permitted:
                break
        if not _permitted:
            return web.json_response(
                {"error": getattr(_gd, "reason", "theme installation disabled by policy")},
                status=403,
            )
    except Exception:
        _audit_theme_install_governance(
            "denied",
            None,
            reason="governance unavailable (fail-closed)",
            operation=operation,
            session_key=key,
        )
        return web.json_response(
            {"error": "theme installation blocked (governance unavailable)"}, status=403
        )
    return None


def _install_response(
    theme: dict[str, Any] | None, err: str | None, status: int, code: str | None = None
) -> web.Response:
    if err or theme is None:
        payload = {"error": err or "install failed"}
        if err == _THEME_GIT_SANDBOX_UNAVAILABLE:
            payload["code"] = "theme_install_sandbox_unavailable"
        elif err == _THEME_CHANGED_SINCE_PREVIEW:
            payload["code"] = "changed_since_preview"
        elif code:
            payload["code"] = code
        return web.json_response(payload, status=status)
    return web.json_response({"ok": True, "slug": theme["slug"], "theme": theme})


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
        work = loop.run_in_executor(discovery_executor(), _do_install, stype, source, previewed)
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
        theme, err, status = _do_install("local", {"path": str(root)})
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
            def _locked_remove() -> bool:
                with _theme_install_lock(safe_slug):
                    if not dir_target.is_dir():
                        return True
                    return rmtree_force(dir_target)

            removed = await loop.run_in_executor(discovery_executor(), _locked_remove)
            if not removed:
                return web.json_response(
                    {
                        "error": "the theme folder could not be fully removed; "
                        "close any program using its files and try again",
                        "code": "theme_delete_incomplete",
                    },
                    status=500,
                )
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
                except (json.JSONDecodeError, UnicodeDecodeError, OSError):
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
        except (json.JSONDecodeError, UnicodeDecodeError, OSError):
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
