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
import errno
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
from kiro_crew.dashboard.conditional_get import conditional_response, weak_content_etag
from kiro_crew.dashboard.theme_install_snapshot import _staged_theme_identity
from kiro_crew.dashboard.theme_validate import (
    _THEME_ASSET_CSP,
    _THEME_ASSET_CT,
    _THEME_CLONE_TIMEOUT_SEC,
    _THEME_DEFAULT_EMOJI,
    _THEME_EMOJI_MAX_LEN,
    _THEME_ENTRIES_BY_LEVEL,
    _THEME_FILE_CAPS,
    _THEME_GITHUB_HOSTS,
    _THEME_LEGACY_SLUG,
    _THEME_MANIFEST_NAME,
    _THEME_META_IGNORE,
    _THEME_OVERLAY_CSP,
    _THEME_TOTAL_BYTES_BY_LEVEL,
    _classify_theme_file,
    _installed_theme_dir,
    _read_json_file,
    _resolve_theme_asset,
    _safe_theme_slug,
    _slugify_theme_name,
    _strip_to_allowed_vars,
    _theme_asset_descriptor,
    _theme_identity_source,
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
    redact_exfiltration_urls_then_credentials,
)
from kiro_crew.staging import IMPORT_STAGING_DIRNAME, staging_dir
from kiro_crew.subprocess_utf8 import UTF8_TEXT
from kiro_crew.user_json import loads_user_json

logger = logging.getLogger(__name__)

_THEME_GIT_SANDBOX_UNAVAILABLE = "theme install sandbox is unavailable on this server"
#: A ``theme.install`` card's press found a different pack than its preview staged.
_THEME_CHANGED_SINCE_PREVIEW = "this theme changed since the card was shown; preview it again"
_THEME_CARD_CROSS_DEVICE = (
    "this theme pack cannot be installed from a card because the themes directory is on "
    "another filesystem; install it from Settings → Display → Appearance → Install theme"
)
#: The source-pack identity keys a card preview records.
_PACK_ID = ("slug", "level", "digest")
_THEME_SOURCE_HOLDS_THEMES_DIR = "source directory must not contain the themes directory"
_THEME_SOURCE_HOLDS_STAGING_DIR = (
    "source directory must not contain the theme install staging directory"
)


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
    """Blocking enumeration of custom + installed themes (run off-loop)."""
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
    return result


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
            if target.exists() or _installed_theme_dir(slug).exists():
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
    except (ValueError, RuntimeError):  # malformed path or unknown ``~user``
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


def _copy_installed_theme(src: Path, dst: Path) -> None:
    """Copy the theme tree from ``src`` into a private ``dst`` snapshot via a
    per-file, symlink-rejecting, byte-bounded loop, overwriting same-name files.

    TOCTOU hardening: the source dir is
    user-controlled and stays writable throughout, so NOTHING read from it can
    be trusted against an earlier walk. First: ``shutil.copytree(...,
    symlinks=False)`` FOLLOWS links, so a file swapped for a symlink between
    validate and copy would get its *target's* bytes copied — we screen every
    entry before classifying it, pin each directory before listing it, and read
    each file through ``safe_read_file_bytes_nolink`` (open with ``O_NOFOLLOW`` +
    fd-path containment inside ``src``) so a swapped symlink is rejected, never
    dereferenced. Second: even a regular-file→regular-file swap could promote
    unvalidated content, and an unbounded ``read_bytes`` on a swapped huge file
    could exhaust worker memory. So (a) this copy enforces a hard cumulative
    byte ceiling (the max tier total, checked per file BEFORE and AFTER each
    read), and (b) the caller validates the *copied snapshot* in ``dst`` — which
    no attacker can touch — and promotes only that. The validator's largest
    entry ceiling is enforced for the entire source tree before the destination
    is created. Raises ``ValueError`` on the first unsafe, over-budget or
    past-the-ceiling entry.
    """
    byte_budget = max(_THEME_TOTAL_BYTES_BY_LEVEL.values())
    entry_budget = max(_THEME_ENTRIES_BY_LEVEL.values())
    copied = 0
    entries = 0
    files: list[tuple[str, str]] = []
    pins: list[int] = []
    src_root: str | None = None

    def _reserve_entry(rel: str) -> None:
        nonlocal entries
        entries += 1
        if entries > entry_budget:
            raise ValueError(
                f"theme exceeds the maximum entry count ({entry_budget}) at: {rel}"
            )

    try:
        # Preflight the complete tree before creating the destination. Empty source
        # directories still count toward the ceiling, but only directories needed
        # as parents of copied files belong in the validated snapshot. ``scandir``
        # streams each listing so the entry ceiling bounds what is read and retained.
        # That same ceiling bounds the directory descriptors held until return.
        pending = [os.fspath(src)]
        while pending:
            dirpath = pending.pop()
            try:
                pin = pin_directory(dirpath)
                pins.append(pin)
                if src_root is None:
                    src_root = fd_real_path(pin) or str(Path(dirpath).resolve())
                with os.scandir(dirpath) as listing:
                    for entry in listing:
                        if entry.name.lower() in _THEME_META_IGNORE:
                            continue
                        rel = os.path.relpath(entry.path, src)
                        _reserve_entry(rel)
                        if is_link_or_junction(entry.path):
                            raise ValueError(f"refusing to install symlink: {rel}")
                        if entry.is_dir(follow_symlinks=False):
                            pending.append(entry.path)
                        else:
                            files.append((entry.path, rel))
            except OSError:
                raise ValueError("theme source directory is not readable") from None

        if src_root is None:
            raise ValueError("theme source directory is not readable")
        dst.mkdir(parents=True, exist_ok=True)
        for spath, rel in files:
            st = os.lstat(spath)
            if not stat.S_ISREG(st.st_mode):
                raise ValueError(f"refusing to install non-regular file: {rel}")
            # Pre-read bound: reject before allocating for an oversized file.
            if copied + st.st_size > byte_budget:
                raise ValueError(
                    f"theme exceeds the maximum install size ({byte_budget} bytes) at: {rel}"
                )
            data = safe_read_file_bytes_nolink(
                spath, within_root=src_root, canonical_gate=True
            )
            if data is None:
                raise ValueError(f"refusing to install unreadable/unsafe file: {rel}")
            # Post-read bound: the file may have been swapped for a bigger
            # regular file between lstat and read — re-check actual bytes.
            copied += len(data)
            if copied > byte_budget:
                raise ValueError(
                    f"theme exceeds the maximum install size ({byte_budget} bytes) at: {rel}"
                )
            target = dst / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
    finally:
        for pin in reversed(pins):
            try:
                os.close(pin)
            except OSError:
                pass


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
    base = _installed_theme_dir(safe)
    return safe_read_file_bytes_nolink(str(target), within_root=str(base))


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


def _source_staging_containment_error(
    source: Path, *, uses_import_staging: bool
) -> str | None:
    """Refuse a source that contains the staging area this install uses."""
    if _path_is_at_or_under(_themes_dir(), source):
        return _THEME_SOURCE_HOLDS_THEMES_DIR
    if uses_import_staging and _path_is_at_or_under(
        staging_dir(IMPORT_STAGING_DIRNAME), source
    ):
        return _THEME_SOURCE_HOLDS_STAGING_DIR
    return None


def _source_containment_error(
    source: Path, destination: Path, *, uses_import_staging: bool
) -> str | None:
    """Refuse a source staging would copy into itself or promotion would delete."""
    staging_error = _source_staging_containment_error(
        source, uses_import_staging=uses_import_staging
    )
    if staging_error is not None:
        return staging_error
    if source.resolve() == destination.resolve():
        return "source is already the installed theme directory"
    if _path_is_at_or_under(source, destination):
        return (
            f"source directory is inside the install destination '{destination.name}'"
            " — installing would delete the source"
        )
    return None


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
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    return _theme_identity_source(data) or None


def _legacy_slug_candidate(summary: dict[str, Any]) -> bool:
    """Whether a validated pack could keep ``themes/custom``: its identity filters to nothing.

    The first test of :func:`_effective_theme_destination`, which reads nothing from
    disk, so ``_do_install`` takes the legacy lock only for a pack it can match.
    """
    identity = summary.get("identity")
    return (
        summary.get("slug") != _THEME_LEGACY_SLUG
        and isinstance(identity, str)
        and not _theme_slug_ascii_part(identity)
    )


def _effective_theme_destination(summary: dict[str, Any], source: Path) -> str:
    """Resolve the slug a validated pack installs under.

    A pre-hash legacy pack keeps ``themes/custom`` while that directory still
    identifies the same pack, no editor record owns the name, and replacing it
    would not delete the source. The card preview and ``_do_install`` both
    decide here; ``_do_install`` calls it under
    ``_theme_install_lock(_THEME_LEGACY_SLUG)``.
    """
    slug = _safe_theme_slug(str(summary.get("slug") or ""))
    if slug is None:
        raise ValueError("invalid theme slug")
    if _legacy_slug_candidate(summary):
        legacy_dest = _installed_theme_dir(_THEME_LEGACY_SLUG)
        if (
            # The installed pack is this pack (total read; see helper).
            _installed_theme_identity(_THEME_LEGACY_SLUG) == summary["identity"]
            # An editor-created `custom.json` owns the slug — never
            # clobber it, and never leave a record plus a dir.
            and not (_themes_dir() / f"{_THEME_LEGACY_SLUG}.json").exists()
            # Promotion displaces `legacy_dest` and then rmtree's the
            # displaced tree, so a source AT or UNDER it would be
            # deleted along with any sibling content. Fork instead.
            and not _path_is_at_or_under(source, legacy_dest)
        ):
            return _THEME_LEGACY_SLUG
    return slug


def _destination_occupied(slug: str) -> bool:
    """Whether an installed pack occupies ``themes/<slug>/``."""
    return os.path.lexists(_installed_theme_dir(slug))


def _preview_theme_destination(
    summary: dict[str, Any], source: Path
) -> tuple[str | None, str, int]:
    """Resolve the destination and checks a local-folder card should show.

    Preview takes no install lock and binds no destination bytes. The press
    decides through the same destination and containment helpers under its
    install locks, and re-runs the editor-record check under its slug lock.
    """
    slug = _safe_theme_slug(str(summary.get("slug") or ""))
    if slug is None:
        return None, "invalid theme slug", 400
    themes = _themes_dir()

    # Screen every name destination resolution may probe before any helper can
    # resolve, stat or read through it. ``custom.json`` participates in legacy
    # continuity when ``custom`` identifies this pack, so it is screened too.
    screened = (
        _installed_theme_dir(slug),
        themes / f"{slug}.json",
        _installed_theme_dir(_THEME_LEGACY_SLUG),
        themes / f"{_THEME_LEGACY_SLUG}.json",
    )
    for candidate in screened:
        if is_link_or_junction(candidate):
            return (
                None,
                f"theme destination '{candidate.name}' must not be a symlink or junction",
                409,
            )

    slug = _effective_theme_destination(summary, source)
    destination = _installed_theme_dir(slug)
    editor_record = themes / f"{slug}.json"
    for candidate in (destination, editor_record):
        if candidate not in screened and is_link_or_junction(candidate):
            return (
                None,
                f"theme destination '{candidate.name}' must not be a symlink or junction",
                409,
            )
    if _destination_occupied(slug):
        return (
            None,
            f"'{slug}' is already installed; update it from Settings → Themes",
            409,
        )
    if os.path.lexists(editor_record):
        return None, f"a custom theme named '{slug}' already exists", 409
    error = _source_containment_error(
        source, destination, uses_import_staging=True
    )
    if error is not None:
        return None, error, 400
    return slug, "", 200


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
    expect: dict[str, Any] | None = None,
) -> tuple[dict[str, Any] | None, str | None, int]:
    """Blocking theme-install worker — fetch → staged copy → validate the
    snapshot → promote. Runs OFF the
    event loop (discovery pool): ``_clone_github`` (subprocess), ``_validate_theme_dir``
    (os.walk + read_bytes) and ``_copy_installed_theme`` (copytree) are all
    synchronous filesystem/process work.

    A card press (``expect is not None``) keeps its validated snapshot under the
    sandbox-hidden import staging root and compares its slug, level and digest
    with the preview before promotion. Settings and ZIP installs stage beside
    their destination under ``themes/``, matching the existing update path.

    Returns ``(theme, error, status)``: on success ``theme`` is the descriptor
    dict and ``error`` is ``None``; on failure ``error`` is the message and
    ``status`` the HTTP code. Manages its own temp dir lifecycle.
    """
    source_fd = -1
    source_stat: os.stat_result | None = None
    tmp_root = Path(tempfile.mkdtemp(prefix="theme-install-"))
    protected_root: Path | None = None
    stage: Path | None = None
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
        # Settings and ZIP stage under ``themes`` exactly as on main. A card
        # stages under the sandbox-hidden import root so its source snapshot is
        # private from the agent that proposed it. Only that card path needs the
        # extra import-staging containment refusal.
        uses_import_staging = expect is not None
        containment_error = _source_staging_containment_error(
            src, uses_import_staging=uses_import_staging
        )
        if containment_error is not None:
            return None, containment_error, 400

        token = uuid.uuid4().hex[:12]
        if uses_import_staging:
            protected_root = Path(
                tempfile.mkdtemp(
                    prefix="theme-install-", dir=staging_dir(IMPORT_STAGING_DIRNAME)
                )
            )
            stage = protected_root / "pack"
        else:
            stage = _themes_dir() / f".install-staging-{token}"
        staged_snapshot = stage
        try:
            _copy_installed_theme(src, staged_snapshot)
            # installing=True: only the install path refuses a pack for pinning
            # the UI font, so a pack installed before that rule keeps loading on
            # the read path (see _validate_overrides_css).
            summary, err = _validate_theme_dir(staged_snapshot, installing=True)
            changed = (
                expect is not None
                and summary is not None
                and _staged_theme_identity(staged_snapshot, summary)
                != {key: expect.get(key) for key in _PACK_ID}
            )
        except ValueError as exc:
            return None, str(exc), 400
        if err or summary is None:
            return None, err or "invalid theme", 400
        if changed:
            return None, _THEME_CHANGED_SINCE_PREVIEW, 409

        slug = summary["slug"]

        def _swap_onto(target_slug: str) -> bool:
            """Move the staged snapshot onto ``themes/<target_slug>/``.

            The caller MUST hold ``_theme_install_lock(target_slug)`` — this is
            the mutation the lock exists to serialize.

            Returns ``True`` on success. Returns ``False`` when the pinned
            source directory is found INSIDE the displaced tree: promotion
            displaces the destination and deletes the displaced tree, so a
            source that moved under the destination while the install ran
            would be destroyed by that delete. On ``False`` the destination is
            restored; the caller refuses the install, and its cleanup removes
            the staging snapshot.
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
                    return False
                staged_snapshot.replace(dest)
            except OSError:
                if not dest.exists() and old.exists():
                    old.rename(dest)  # roll back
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
        #
        # The rule itself is `_effective_theme_destination`, the one the card
        # preview shows; `_legacy_slug_candidate` is its first test.
        promoted = False
        if _legacy_slug_candidate(summary):
            with _theme_install_lock(_THEME_LEGACY_SLUG):
                destination = _effective_theme_destination(summary, src)
                if destination != slug:
                    # A card is bound to the preview's derived slug. Legacy
                    # continuity changing it to ``custom`` is stale even when
                    # that name happens to be free at press time.
                    if expect is not None:
                        return None, _THEME_CHANGED_SINCE_PREVIEW, 409
                    if not _swap_onto(destination):
                        return None, _source_displaced, 400
                    stage = None
                    slug = destination
                    promoted = True

        if not promoted:
            # Kept for a clear message: staging first makes the copy out of dest
            # safe anyway, but re-installing the installed dir onto itself is a
            # user error worth naming. This is a source-path check, not a
            # registry-state race, so it stays outside the lock.
            #
            # Promotion displaces dest to a `.old` dir and rmtree()s it. When
            # dest is an ANCESTOR of the source, that displaced tree carries
            # the source (and any unrelated siblings) with it, so the rmtree
            # silently destroys them while still returning 200. There is no
            # second slug to fall back to here, so refuse rather than fork the
            # install elsewhere. This check needs the validated slug, so it
            # cannot run before staging.
            dest_path = _installed_theme_dir(slug)
            containment_error = _source_containment_error(
                src,
                dest_path,
                uses_import_staging=expect is not None,
            )
            if containment_error is not None:
                return None, containment_error, 400
            with _theme_install_lock(slug):
                if expect is not None and slug != expect.get("destination_slug"):
                    return None, _THEME_CHANGED_SINCE_PREVIEW, 409
                # Collision check INSIDE the lock, immediately before promotion: an
                # editor-created custom record with the same slug is a hard collision
                # (don't clobber the user's editor theme). Doing it here (not before
                # the lock) closes the race where a concurrent create writes
                # <slug>.json between an outside-the-lock check and the promote,
                # leaving BOTH a .json record and a <slug>/ dir (duplicate slug).
                # Cards use lexists so a linked record is refused without probing it;
                # Settings retains main's exists-and-replace update path.
                editor_record = _themes_dir() / f"{slug}.json"
                editor_occupied = (
                    os.path.lexists(editor_record)
                    if expect is not None
                    else editor_record.exists()
                )
                if editor_occupied:
                    return None, f"a custom theme named '{slug}' already exists", 409
                if expect is not None:
                    try:
                        os.rename(
                            staged_snapshot, dest_path
                        )  # rename-ok: a card must never replace an existing pack
                    except OSError as exc:
                        if os.path.lexists(dest_path):
                            return None, _THEME_CHANGED_SINCE_PREVIEW, 409
                        if exc.errno == errno.EXDEV:
                            return None, _THEME_CARD_CROSS_DEVICE, 409
                        raise
                    stage = None
                elif not _swap_onto(slug):
                    return None, _source_displaced, 400
                else:
                    stage = None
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
        if stage is not None:
            rmtree_force(stage)
        if protected_root is not None:
            rmtree_force(protected_root)


def _audit_theme_install_governance(
    outcome: str, decision: object, reason: str = ""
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

        sel().log_governance_decision(
            session_key="",
            tool_name="api_themes_install",
            scope="capabilities.theme_install",
            outcome=outcome,
            rule=getattr(decision, "rule", ""),
            layer=getattr(decision, "layer", ""),
            reason=reason or getattr(decision, "reason", ""),
        )
    except Exception:
        # SEL writes to a file, but an audit failure must never wedge install.
        pass


def _theme_install_admission() -> web.Response | None:
    """The governance refusal for a theme install, or ``None`` when permitted."""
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
        _audit_theme_install_governance("allowed" if _permitted else "denied", _gd)
        if not _permitted:
            return web.json_response(
                {"error": getattr(_gd, "reason", "theme installation disabled by policy")},
                status=403,
            )
    except Exception:
        _audit_theme_install_governance(
            "denied", None, reason="governance unavailable (fail-closed)"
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
            # The card hook's own code for a stale preview: the card offers a refresh.
            payload["code"] = "changed_since_preview"
        elif err == _THEME_CARD_CROSS_DEVICE:
            payload["code"] = "theme_install_cross_device"
        elif code:
            payload["code"] = code
        return web.json_response(payload, status=status)
    return web.json_response({"ok": True, "slug": theme["slug"], "theme": theme})


async def api_themes_install(request: web.Request) -> web.Response:
    """POST /api/themes/install — install a Level-0 theme directory.

    Body: ``{"source": {"type": "local", "path": "..."}}`` or
    ``{"source": {"type": "github", "url": "https://github.com/..."}}``.
    GitHub remains a Settings-only source; a ``theme.install`` card carries only
    the local form. Fetch/move -> validate (data + structure) -> register as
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
    # The pack a card's preview staged, which its press must still find; else ``None``.
    expect = _card_previewed_pack(request)

    # Offload the blocking fetch/validate/copy to the discovery pool so the
    # coroutine never runs subprocess/os.walk/copytree on the event loop —
    # same off-loop discipline as api_agents_installed. Only request parsing
    # and response construction stay on the loop.
    theme, err, status = await asyncio.get_running_loop().run_in_executor(
        discovery_executor(), _do_install, stype, source, expect
    )
    if expect is not None and err:
        err = redact_exfiltration_urls_then_credentials(err)
    return _install_response(theme, err, status)


def _card_previewed_pack(request: web.Request) -> dict[str, Any] | None:
    """The pack a ``theme.install`` card previewed, when its press sent *request*.

    ``None`` for an install no card sent (the dashboard's own Install Theme):
    nothing binds it. For a step ``change_card_middleware`` admitted, the card's
    private preview context carries the source slug, level and digest. Fails
    closed: an unreadable card, or a context missing that identity, matches no
    install.
    """
    from kiro_crew.dashboard.handlers.change_cards import (
        HEADER_CARD_ID,
        CardError,
        card_store_for,
        is_admitted_card_step,
    )

    if not is_admitted_card_step(request):
        return None
    try:
        rec = card_store_for(request.app["state"]).get(request.headers.get(HEADER_CARD_ID))
    except CardError:
        return {}
    context = rec.get("context")
    return context if isinstance(context, dict) else {}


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
        theme, err, status = _do_install("local", {"path": str(root)})
        return theme, err, status, None
    finally:
        rmtree_force(tmp_root)


def _stage_theme_source(
    source: dict[str, Any], tmp_root: Path
) -> tuple[Path | None, str | None, Path | None]:
    """Copy a local card source into a temporary preview stage."""
    src, err = _resolve_local_source(source.get("path", ""))
    if err is not None or src is None:
        return None, err or "invalid source", None
    containment_error = _source_staging_containment_error(
        src, uses_import_staging=True
    )
    if containment_error is not None:
        return None, containment_error, None
    stage = tmp_root / "source"
    try:
        _copy_installed_theme(src, stage)
    except ValueError as exc:
        return None, str(exc), None
    return stage, None, src


# The Level-2 file categories a theme card names, by what each one does.
_LEVEL2_CONTENTS = {
    "overlay": "html",
    "topbar": "html",
    "persona": "persona",
    "audio_manifest": "audio",
    "audio": "audio",
    "audio_ambient": "audio",
}


def _tree_file_stats(root: Path) -> tuple[int, int, list[str]]:
    """``(files, bytes, level2)`` of the regular files under *root* (no links).

    ``level2`` lists the Level-2 contents the tree really ships (``audio``,
    ``html`` for overlay or top-bar HTML, ``persona``): a pack may declare
    Level 2 and carry none of them.
    """
    files = 0
    total = 0
    level2: set[str] = set()
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if not is_link_or_junction(Path(dirpath) / d)]
        for name in filenames:
            entry = Path(dirpath) / name
            try:
                if is_link_or_junction(entry) or not entry.is_file():
                    continue
                total += entry.stat().st_size
                files += 1
            except OSError:
                continue
            category, _level = _classify_theme_file(entry.relative_to(root).as_posix().lower())
            if category in _LEVEL2_CONTENTS:
                level2.add(_LEVEL2_CONTENTS[category])
    return files, total, sorted(level2)


def preview_theme_install(source: Any) -> dict[str, Any]:
    """Validate a new local-folder card source without installing it.

    The preview records the source snapshot's slug, level and digest plus the
    destination and card rows derived from the validated stage. An occupied
    destination is an update, which remains a Settings-only install.
    """
    tmp_root = Path(
        tempfile.mkdtemp(
            prefix="theme-preview-", dir=staging_dir(IMPORT_STAGING_DIRNAME)
        )
    )
    try:
        src = source if isinstance(source, dict) else {}
        if src.get("type") != "local":
            return {"error": "source.type must be 'local'"}
        stage, err, source_root = _stage_theme_source(src, tmp_root)
        if err is not None or stage is None or source_root is None:
            return {"error": err or "invalid source"}
        summary, verr = _validate_theme_dir(stage, installing=True)
        if verr is not None or summary is None:
            return {"error": verr or "invalid theme"}
        destination_slug, refusal, _status = _preview_theme_destination(
            summary, source_root
        )
        if destination_slug is None:
            return {"error": refusal}
        files, total, level2 = _tree_file_stats(stage)
        identity = _staged_theme_identity(stage, summary)
        return {
            "name": summary["name"],
            "slug": identity["slug"],
            "emoji": summary["emoji"],
            "level": identity["level"],
            "variables": {
                "dark": len(summary["dark"]),
                "light": len(summary["light"]),
            },
            "files": files,
            "bytes": total,
            "level2": level2,
            "digest": identity["digest"],
            "destination_slug": destination_slug,
        }
    except ValueError as exc:
        return {"error": str(exc)}
    except OSError:
        return {"error": "theme source is not accessible"}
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

    # One stat pass for the whole handler: ``exists()``/``is_dir()`` are
    # SMB-backed on a UNC data home and can block for as long as the network
    # takes, so they never run on the event loop — the same off-loop
    # discipline as the asset routes' ``_resolve_theme_asset``. Both stats
    # ride a single executor hop because every method branch consumes the
    # pair as one logical check; the DELETE-dir branch re-checks under the
    # per-slug install lock off-loop.
    def _stat_targets() -> tuple[bool, bool]:
        return target.exists(), dir_target.is_dir()

    loop = asyncio.get_running_loop()
    target_exists, dir_is_dir = await loop.run_in_executor(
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
            # ``err`` can name the on-disk theme directory; keep it server-side
            # and send the client a generic message (rendered verbatim in the UI).
            logger.warning("invalid installed theme: %s", err)
            return web.json_response(
                {"error": "invalid installed theme", "code": "invalid_installed_theme"},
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
        return web.json_response(
            {
                "slug": safe_slug,
                "name": summary["name"],
                "emoji": summary["emoji"],
                "level": summary["level"],
                "source": "installed",
                "dark": summary["dark"],
                "light": summary["light"],
                "assets": assets,
            }
        )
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
