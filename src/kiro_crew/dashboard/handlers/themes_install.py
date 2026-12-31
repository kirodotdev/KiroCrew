"""Installing a theme pack from a local folder or a GitHub URL.

``_do_install`` resolves the source (``_resolve_local_source``,
``_clone_github``), validates and stages a copy, and swaps it in under the
slug's lock, writing the pack's source record; a refresh runs it again with the
recorded source. ``_install_payload`` is the success body both answer with.

Served through :mod:`kiro_crew.dashboard.handlers.themes`, which callers and
tests import and patch; this module never imports it.
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import tempfile
import urllib.parse
import uuid
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from kiro_crew.atomic_write import rename_with_retry, replace_with_retry
from kiro_crew.dashboard import theme_sources
from kiro_crew.dashboard.handlers.themes_recovery import (
    _dir_identity,
    _recover_stashed_record_locked,
    _settle_leftovers_locked,
    _theme_install_lock,
)
from kiro_crew.dashboard.theme_validate import (
    _THEME_CLONE_TIMEOUT_SEC,
    _THEME_FILE_CAPS,
    _THEME_GITHUB_HOSTS,
    _THEME_LEGACY_SLUG,
    _THEME_MANIFEST_NAME,
    _THEME_META_IGNORE,
    _THEME_TOTAL_BYTES_BY_LEVEL,
    _installed_theme_dir,
    _theme_identity_source,
    _theme_slug_ascii_part,
    _themes_dir,
    _validate_theme_dir,
)
from kiro_crew.hooks import (
    FileTooLargeError,
    is_unc_shape,
    safe_read_file_bytes_nolink,
    screen_windows_linked_ancestors,
    unc_probe_allowed,
)
from kiro_crew.live_temp_dir import live_temp_dir
from kiro_crew.pinned_fs import fd_real_path
from kiro_crew.platform_compat import IS_WINDOWS, is_link_or_junction, pin_directory, rmtree_force
from kiro_crew.sandbox import SandboxUnavailableError, run_limited, sandboxed_spawn_argv
from kiro_crew.security import is_sensitive_canonical_path, redact_and_truncate
from kiro_crew.subprocess_utf8 import UTF8_TEXT
from kiro_crew.user_json import loads_user_json

_THEME_GIT_SANDBOX_UNAVAILABLE = "theme install sandbox is unavailable on this server"
_THEME_REFRESH_SLUG_CHANGED = (
    "the source now holds a differently named theme; install it as a new theme instead"
)
_THEME_REFRESH_CONFLICT = "the theme was changed or removed while it was refreshing"
# A card press whose staged pack or destination differs from its preview.
_THEME_CHANGED_SINCE_PREVIEW = "theme changed since preview"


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
    _THEME_CHANGED_SINCE_PREVIEW: "changed_since_preview",
}
# Full SHA-1 or SHA-256 object name, lower-case hex, as `git rev-parse` prints it;
# the same shape a source record's `commit` must have to read.
_GIT_OBJECT_NAME_RE = theme_sources.GIT_COMMIT_RE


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
        argv, env, cleanup = sandboxed_spawn_argv(["git", "-C", str(clone), "rev-parse", "HEAD"])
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
    stype: Any,
    source: dict[str, Any],
    *,
    expect: dict[str, Any] | None = None,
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

    ``expect`` is a ``theme.install`` card's preview. When given, the STAGED,
    validated copy must still match its slug, level, name and emoji, and the
    destination, checked under its lock right before the swap, must still be
    the previewed slot in the previewed state (empty for install, occupied for
    update); otherwise 409. The agent controls the source folder, so only the
    staged copy and the locked slot can bind what the owner approved. Settings
    and a refresh pass no ``expect`` and behave as before.
    """
    source_fd = -1
    source_stat: os.stat_result | None = None
    live_temp_dir()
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
                    replace_with_retry(dest, old)
                if (
                    old.exists()
                    and source_stat is not None
                    and _tree_contains_directory(old, source_stat)
                ):
                    rename_with_retry(old, dest)
                    shutil.rmtree(stage, ignore_errors=True)
                    return False
                replace_with_retry(stage, dest)
                landed[0] = True
            except OSError:
                if not dest.exists() and old.exists():
                    rename_with_retry(old, dest)  # roll back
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

        _source_displaced = "source directory moved into the install destination during the install"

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
            with _theme_install_lock(_THEME_LEGACY_SLUG):
                # A promotion of `custom/` cut short between its renames leaves
                # it empty with the pack in its backup: the identity read below
                # would miss the pack and fork a twin. Settle that first, and
                # while it cannot be settled refuse rather than fork.
                if not _settle_leftovers_locked(_THEME_LEGACY_SLUG):
                    shutil.rmtree(stage, ignore_errors=True)
                    return None, _THEME_SOURCE_RECORD_STUCK, 503
                if _continues_legacy_pack(slug, identity, src):
                    refusal = _refresh_refusal(_THEME_LEGACY_SLUG)
                    if refusal is not None:
                        shutil.rmtree(stage, ignore_errors=True)
                        return None, refusal, 409
                    if not _approved(_THEME_LEGACY_SLUG):
                        shutil.rmtree(stage, ignore_errors=True)
                        return None, _THEME_CHANGED_SINCE_PREVIEW, 409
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
                if not _approved(slug):
                    shutil.rmtree(stage, ignore_errors=True)
                    return None, _THEME_CHANGED_SINCE_PREVIEW, 409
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
