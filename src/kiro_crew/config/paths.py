"""Pure filesystem path primitives for KiroCrew configuration.

This is a **leaf module**: it depends only on the standard library
(``os``, ``sys``, ``pathlib``, ``logging``) and imports nothing from
``kiro_crew`` at import time. The one exception is a lazy, in-function import
of :mod:`kiro_crew.atomic_write` inside ``_write_recovery_breadcrumb`` (that
helper itself imports this module lazily, so there is no cycle). Modules that
only need to locate ``~/.kirocrew/`` should import
from here directly::

    from kiro_crew.config.paths import config_dir

so they don't transitively pull in the full config loader (DTOs, schema
validation, the process-global cache, and the lazily-imported provider
factory) the way ``from kiro_crew.config.loader import config_dir`` does.

Only the genuinely pure primitives live here. The *dir-derived* helpers
(``config_path``, ``config_local_path``, ``workspace_root``, ``workspace_dir_for``,
``outbox_dir``, ``env_path``, …) remain in :mod:`kiro_crew.config.loader` so that
their ``config_dir()`` lookups resolve in the loader namespace — preserving the
``patch("kiro_crew.config.loader.config_dir", ...)`` test seam used across the
suite.

All names here are also re-exported from ``kiro_crew.config.loader`` for
backward compatibility, so existing callers continue to work unchanged.
"""

from __future__ import annotations

import errno
import logging
import os
import re
import stat
import sys
import tempfile
import threading
import unicodedata
from collections.abc import Callable, Mapping
from pathlib import Path

logger = logging.getLogger(__name__)

# The data root nests under kiro-cli's own home ``~/.kiro/`` so all Kiro-family
# apps share one base for a user to secure; ``config_dir()`` defaults to
# ``~/.kiro/crew``. ``CONFIG_DIR_NAME`` stays a POSIX-style relative literal so
# string checks (e.g. the security keystone) can match it uniformly.
KIRO_BASE_DIR_NAME = ".kiro"
CONFIG_DIR_LEAF = "crew"
CONFIG_DIR_NAME = f"{KIRO_BASE_DIR_NAME}/{CONFIG_DIR_LEAF}"  # ".kiro/crew"

# The pre-move top-level home (``~/.kirocrew``). One constant so the security
# keystone, autonudge, seed and other legacy-path readers share it.
LEGACY_CONFIG_DIR_NAME = ".kirocrew"

# Recovery-pointer breadcrumb at ``~/.kirocrew.breadcrumb``, deliberately OUTSIDE
# ``~/.kiro/``: an uninstaller that wipes ``~/.kiro/`` would take the data home
# with it, and this non-secret pointer survives to say where the data was. Not a
# backup. Written on the default path only; a ``KIROCREW_HOME`` override is the
# user's own location and has no ``~/.kiro/`` wipe risk.
RECOVERY_BREADCRUMB_NAME = ".kirocrew.breadcrumb"

OUTBOX_DIR_NAME = "outbox"

#: The data-home leaf an ACP process with no caller work directory starts in. Kept
#: empty and apart from ``workspace``: kiro-cli holds handles per directory under its
#: cwd, so starting in a large tree costs a long-lived runtime gigabytes.
KEYLESS_WORK_DIR_NAME = "bg-runtime"

# Cross-platform workspace root for LLM working directories.
# Override: KIROCREW_WORKSPACE env var or <config_dir>/workspace_dir
# macOS: /Volumes/workplace/kirocrew-workspace (fallback ~/workplace)
# Linux: ~/workplace/kirocrew-workspace
_WORKSPACE_DIR_NAME = "kirocrew-workspace"

# Once-per-process cache of the RESOLVED default data home so config_dir()
# resolves it once and every later call returns the same directory with no extra
# filesystem probing. ``None`` means "not yet resolved this process".
_resolved_home: Path | None = None

# Memo for ``config_dir()``: ``(raw KIROCREW_HOME, the home the entry was built
# from, result)``. ``config_dir()`` is hot, and an uncached call does a
# ``Path.resolve()``, a ``mkdir`` and, on the default path, a breadcrumb
# read/write. Keying on the RAW env value honours an override the moment it
# changes (tests, pods and worktrees repoint ``KIROCREW_HOME``); keying on the
# resolved home by identity means clearing ``_resolved_home`` invalidates this
# memo too. In a real process both keys are stable after the first call, so the
# breadcrumb write happens once per process.
_config_dir_memo: tuple[str | None, Path | None, Path] | None = None

#: The mode :func:`config_dir` creates the data home with. ``0o700`` on POSIX.
#: Windows keeps the default: CPython maps a ``0o700`` ``mkdir`` there to a
#: protected DACL (SYSTEM, Administrators, OWNER RIGHTS), which would replace
#: the user-SID grant ``ensure_data_home`` applies through
#: ``restrict_dir_to_owner``. Same test as ``platform_compat.IS_WINDOWS``, which
#: this module does not import at load.
_HOME_CREATE_MODE = 0o777 if sys.platform == "win32" else 0o700


def _default_home() -> Path:
    """Resolve the default (non-override) data root: ``~/.kiro/crew``."""
    return Path.home() / KIRO_BASE_DIR_NAME / CONFIG_DIR_LEAF


def _legacy_home() -> Path:
    """Resolve the pre-move top-level home: ``~/.kirocrew``."""
    return Path.home() / LEGACY_CONFIG_DIR_NAME


def legacy_home() -> Path:
    """Public alias for the pre-move top-level home (``~/.kirocrew``).

    Exported so modules that legitimately need to recognise a legacy-rooted
    path — e.g. ``autonudge.repair_sentinel_path`` re-homing a persisted
    kill-switch path — can do so without reaching into the private
    ``_legacy_home``.
    """
    return _legacy_home()


def _resolve_default_home() -> Path:
    """Resolve the default data root (``~/.kiro/crew``), caching it for the process.

    The resolved home is memoized in :data:`_resolved_home` so every later
    ``config_dir()`` / ``data_home()`` call returns the same directory without
    re-probing the filesystem. ``None`` in the cache means "not yet resolved this
    process".
    """
    global _resolved_home
    if _resolved_home is None:
        _resolved_home = _default_home()
    return _resolved_home


def _write_recovery_breadcrumb(data_home: Path) -> None:
    """Drop a recovery-pointer breadcrumb at ``~/.kirocrew.breadcrumb`` (best effort).

    Lives OUTSIDE ``~/.kiro/`` so it survives a ``~/.kiro/``-wide uninstaller wipe
    and records where the data home is (see ``RECOVERY_BREADCRUMB_NAME``). Written
    once (skipped if already present and already points at *data_home*), never
    raises, never blocks startup, and contains NO secrets — only the path. Only
    called on the default (non-override) resolution path.
    """
    try:
        crumb = Path.home() / RECOVERY_BREADCRUMB_NAME
        content = (
            "KiroCrew data-home location pointer (safe to delete).\n"
            "\n"
            "KiroCrew stores its data (config, credentials, history, DBs) at:\n"
            f"    {data_home}\n"
            "\n"
            "This pointer lives outside ~/.kiro/ on purpose: if a Kiro-family\n"
            "uninstaller ever removes ~/.kiro/, this file survives so you can find\n"
            "any surviving data or know where it had been. It is NOT a backup.\n"
        )
        # Idempotent: only (re)write when absent or the recorded path changed, so
        # we don't churn the file on every process start. Read through a
        # no-follow descriptor and confirm it is a regular file, so a planted
        # symlink or FIFO can neither redirect the read nor hang or bloat
        # startup (``read_text`` would follow it). Where O_NOFOLLOW does not
        # exist (Windows), skip the read entirely - an open there would follow
        # a symlink (e.g. to an unreachable UNC path, stalling startup) - and
        # fall through to the atomic rewrite.
        no_follow = getattr(os, "O_NOFOLLOW", 0)
        if no_follow:
            try:
                read_flags = os.O_RDONLY | no_follow | getattr(os, "O_NONBLOCK", 0)
                crumb_fd = os.open(crumb, read_flags)
                try:
                    if stat.S_ISREG(os.fstat(crumb_fd).st_mode):
                        existing = os.read(crumb_fd, 65536).decode("utf-8", errors="replace")
                        if str(data_home) in existing:
                            return
                finally:
                    os.close(crumb_fd)
            except OSError:
                pass

        # Write via the repo's mandated atomic-write helper: unique temp file,
        # fchmod on the descriptor (never a path-based chmod), rename with the
        # Windows sharing-violation retry, cleanup on failure. The rename
        # replaces whatever directory entry sits at the breadcrumb path without
        # following it, so a planted symlink is consumed - never written
        # through - and its target is untouched. Imported lazily: this module
        # stays an import-time leaf (see module docstring).
        from kiro_crew.atomic_write import atomic_write

        atomic_write(crumb, content, mode=0o600)
    except OSError:  # pragma: no cover - defensive: a breadcrumb is best-effort
        logger.debug("could not write recovery breadcrumb", exc_info=True)


# System directory trees no resolved home may live under, matched on the first
# two path components.
_UNSAFE_HOME_PREFIXES = frozenset(
    {
        ("/", "usr"),
        ("/", "System"),
        ("/", "etc"),
    }
)

# macOS resolves ``/etc`` to ``/private/etc``, so an override spelled ``/etc``
# reaches the guard already resolved and would otherwise miss the check above.
# A THREE-component prefix, so the whole ``/private/etc`` tree is refused, the
# same as ``/etc/anything`` on Linux. Not all of ``/private``: macOS temp dirs
# resolve under ``/private/var/folders/...``, which tests, pods and worktree
# previews use as a data home.
_UNSAFE_RESOLVED_PREFIXES = frozenset(
    {
        ("/", "private", "etc"),
    }
)


def _is_unsafe_home(p: Path) -> bool:
    """Whether *p* is too dangerous to use as a resolved home directory.

    ``p == p.parent`` is the portable "is a root" test: a filesystem root or
    Windows drive root is its own parent (``/`` -> ``/``, ``C:\\`` -> ``C:\\``),
    so this refuses a bare "/" on every OS (not just POSIX).

    Both POSIX system-directory checks are PREFIX matches, so a system directory
    and everything under it are refused together, on Linux and macOS alike. Callers
    pass an already-``resolve()``d path, so on macOS ``KIRO_HOME=/etc`` arrives
    as ``/private/etc``; see ``_UNSAFE_RESOLVED_PREFIXES`` for why only that
    subtree of ``/private`` is refused. On Windows a system folder ITSELF is
    refused too (:func:`_is_windows_system_folder`), never a folder inside one.

    Shared by :func:`_valid_override_home` (``KIROCREW_HOME``), :func:`kiro_home`
    (``KIRO_HOME``) and :func:`kiro_oauth_cache_home` (``KIROCREW_OS_HOME``) so the
    overrides refuse the same targets.
    """
    if p == p.parent:
        return True
    if p.parts[:2] in _UNSAFE_HOME_PREFIXES:
        return True
    if p.parts[:3] in _UNSAFE_RESOLVED_PREFIXES:
        return True
    return sys.platform == "win32" and _is_windows_system_folder(p)


def _windows_system_root() -> str:
    """``%SystemRoot%`` (else ``%WINDIR%``), defaulting to ``C:\\Windows``."""
    return os.environ.get("SystemRoot") or os.environ.get("WINDIR") or "C:\\Windows"


def _windows_system_dirs() -> list[Path]:
    """The Windows system directories no relocated home or scratch root may be.

    Read from the environment with the standard defaults as fallback: ``%SystemRoot%`` /
    ``%WINDIR%`` (``C:\\Windows``), ``%ProgramData%`` (``C:\\ProgramData``), ``%ProgramFiles%``
    (``C:\\Program Files``) and ``%ProgramFiles(x86)%`` (``C:\\Program Files (x86)``). These are
    owned by ``SYSTEM`` / ``Administrators`` / ``TrustedInstaller``, so the owner trust check
    would accept one under an elevated gateway and the owner-only lock would then REWRITE its
    ACL -- stripping ordinary users' access to shared application data. This is the Windows
    arm of the "never adopt a system directory" rule: the scratch override refuses each of them
    and everything under them (:func:`_is_windows_system_dir`), while the data-home overrides
    refuse each folder itself (:func:`_is_windows_system_folder`).
    """
    raw = [
        _windows_system_root(),
        os.environ.get("ProgramData") or "C:\\ProgramData",
        os.environ.get("ProgramFiles") or "C:\\Program Files",
        os.environ.get("ProgramFiles(x86)") or "C:\\Program Files (x86)",
    ]
    dirs: list[Path] = []
    for value in raw:
        if not value:
            continue
        try:
            dirs.append(Path(value))
        except Exception:  # pragma: no cover - defensive; a malformed env value is skipped
            continue
    return dirs


def _windows_path_parts(
    value: "str | os.PathLike[str]", *, resolve: bool = True
) -> list[str] | None:
    """*value*'s ``\\``-delimited components, lowered, for comparing Windows paths.

    Case-insensitive (Windows paths are case-insensitive, so a lowercase
    ``c:\\programdata`` must match ``C:\\ProgramData``): the text is run through
    :func:`os.path.normcase` AND lowered, since ``normcase`` only lowercases on Windows and
    the predicates are exercised by tests that pin ``sys.platform`` on a POSIX runner.
    ``resolve=False`` keeps the spelling as given. Returns ``None`` when *value* cannot be
    read.
    """
    try:
        path = Path(os.fspath(value)).expanduser()
        if resolve:
            path = path.resolve()
        text = os.path.normcase(str(path)).lower().replace("/", "\\")
        # Strip the Windows extended-length namespace prefix before splitting. On real
        # Windows ``resolve()`` can keep a ``\\?\`` (or ``\\?\unc\``) prefix, which would
        # otherwise leave ``?`` as the leading component so ``\\?\c:\programdata\...`` never
        # matches the protected ``c:\programdata`` list and its ACL rewrite is not refused.
        # Normalising both sides the same way keeps the comparison exact.
        if text.startswith("\\\\?\\unc\\"):
            text = "\\\\" + text[len("\\\\?\\unc\\") :]
        elif text.startswith("\\\\?\\"):
            text = text[len("\\\\?\\") :]
        text = text.rstrip("\\")
    except Exception:  # pragma: no cover - defensive
        return None
    return [part for part in text.split("\\") if part]


def _is_windows_system_dir(p: Path) -> bool:
    """Whether *p* equals, or sits inside, any Windows system directory.

    Prefix match on the components :func:`_windows_path_parts` gives, so everything under a
    system directory is refused with it.

    *p* arrives already ``resolve()``-d (the validator resolves the override once). The
    system directories are resolved the SAME way before comparing, so on a POSIX runner --
    where ``Path('C:\\ProgramData').resolve()`` prepends the cwd and keeps the backslashes in
    one component -- both sides carry the identical cwd prefix and the suffix match still
    holds, while on real Windows ``resolve()`` is a no-op on an absolute ``C:\\`` path and the
    comparison is exact. Returns ``False`` when *p* cannot be compared.
    """
    target = _windows_path_parts(p)
    if target is None:
        return False
    for system_dir in _windows_system_dirs():
        base = _windows_path_parts(system_dir)
        if base and target[: len(base)] == base:
            return True
    return False


def _is_windows_system_folder(p: Path) -> bool:
    """Whether *p* IS a Windows system folder: one :func:`_windows_system_dirs` lists, or
    ``%SystemRoot%\\System32``.

    Exact, unlike :func:`_is_windows_system_dir`: a folder inside one stays a valid data home
    (``C:\\ProgramData\\<app>``, or the SYSTEM account's own profile and temp folder, which
    sit under ``%SystemRoot%``), since refusing it would move an existing home to another one.
    Lexical: *p* arrives resolved, and the listed folders are compared as the environment
    spells them, since :func:`kiro_home` asks on every call.
    """
    target = _windows_path_parts(p, resolve=False)
    if not target:
        return False
    folders = [*_windows_system_dirs(), Path(_windows_system_root()) / "System32"]
    return any(_windows_path_parts(folder, resolve=False) == target for folder in folders)


#: Process-lifetime pin for :func:`_valid_override_home`: ``(raw KIROCREW_HOME,
#: validated result)``. ``data_home()`` asks for the override on every call, and a
#: fresh ``realpath`` each time costs tens of microseconds -- one ``Path.resolve``
#: per row on a listing route. Keyed on the raw env string like
#: ``_scratch_root_override_pin``: a CHANGED value is resolved and validated afresh,
#: while a repoint of the SAME string's symlink target is frozen out, so every
#: caller in the process agrees on one home. A relative or ``~`` value is likewise
#: anchored to the cwd and ``HOME`` of the first call. ``None`` means "not yet
#: computed"; tests reset it with ``_resolved_home``.
_override_home_pin: tuple[str, Path | None] | None = None

#: The data homes :func:`run_with_data_home` pinned, by thread ident.
_pinned_homes: dict[int, Path] = {}


def run_with_data_home(home: Path, target: Callable[..., object], *args: object) -> None:
    """Call ``target(*args)`` with the data home resolved to *home* on this thread.

    The entry of a worker thread whose dispatcher resolved the home while its own
    ``KIROCREW_HOME`` was in force: until *target* returns, :func:`config_dir`,
    :func:`data_home` and :func:`peek_data_home` answer *home* on this thread
    without reading the variable, which a test can clear in between
    (``patch.dict``'s exit, an empty pin). Other threads are unaffected.
    """
    ident = threading.get_ident()
    _pinned_homes[ident] = home
    try:
        target(*args)
    finally:
        del _pinned_homes[ident]


def _valid_override_home() -> Path | None:
    """Return the resolved ``KIROCREW_HOME`` override iff it is set AND valid.

    A filesystem/drive root (``/`` on POSIX, ``C:\\`` on Windows), a known
    POSIX system directory (``/usr``, ``/System``, ``/etc``) or a Windows system
    folder itself (``C:\\Windows``, ``C:\\ProgramData``, ...) is refused —
    ``config_dir()`` ignores it and falls back to the default home. Shared by
    ``config_dir()`` and ``data_home()`` so both agree on when an override is
    actually selected. Resolved once per distinct raw value; see
    :data:`_override_home_pin`.
    """
    global _override_home_pin
    override = os.environ.get("KIROCREW_HOME")
    if not override:
        return None
    pin = _override_home_pin
    if pin is not None and pin[0] == override:
        return pin[1]
    resolved = Path(override).expanduser().resolve()
    p = None if _is_unsafe_home(resolved) else resolved
    _override_home_pin = (override, p)
    return p


#: Environment override pointing the managed scratch root at an explicit
#: directory, INDEPENDENT of ``KIROCREW_HOME``. The scratch tree is bulky,
#: disposable per-process data (staged self-update installers, clones, build
#: logs) that on Windows otherwise fills the system drive, so an operator may
#: want it on a data drive without relocating the whole data home.
SCRATCH_ROOT_ENV = "KIROCREW_SCRATCH_ROOT"

#: Process-lifetime pin for the validated, resolved scratch-root override. The override
#: is validated and ``realpath``-resolved exactly ONCE, on the first ``scratch_root()``
#: call, and every later allocation, sweep and sandbox-plan reads this pinned value
#: instead of re-reading the environment or re-resolving the path. That closes a
#: time-of-check/time-of-use hole: if the override named a writable symlink alias, an
#: agent could repoint it between calls so allocation and the sandbox mask resolved to
#: different roots, exposing one session's scratch to another. The pin is keyed on the
#: raw env string so a legitimately CHANGED variable (a different relocation) is honoured
#: -- only a repoint of the SAME string's target is frozen out. ``_UNSET`` means "not yet
#: computed"; ``None`` means "computed, no valid override" (fall back to the default).
_UNSET: object = object()
_scratch_root_override_pin: object = _UNSET


def valid_scratch_root_override() -> Path | None:
    """The validated, resolved ``KIROCREW_SCRATCH_ROOT`` override, pinned per process.

    Validates and ``realpath``-resolves the override exactly ONCE (via
    :func:`_validate_scratch_root_override`) and PINS the result for the process
    lifetime, keyed on the raw env string. Every later ``scratch_root()`` call --
    allocation, sweep, sandbox plan -- reads the pinned value instead of re-reading the
    environment or re-resolving the path. That is the time-of-use half of the symlink
    defence: even if the override named a symlink alias (already refused outright by
    :func:`_validate_scratch_root_override`), nothing re-resolves it later, so an alias
    repointed after the first call cannot make allocation and the sandbox mask diverge.

    A legitimately CHANGED variable is still honoured: the pin is keyed on the raw string,
    so setting ``KIROCREW_SCRATCH_ROOT`` to a different directory recomputes; only a
    repoint of the SAME string's target is frozen out, which is exactly the attack. Tests
    reset the pin through the ``config.paths`` cache-reset fixture, like ``_resolved_home``.
    """
    return _resolve_scratch_root_override()


def scratch_root_override_path_hint() -> Path | None:
    """Read the pinned override, or its unvalidated spelling, without filesystem I/O.

    Path gates must not allocate or validate scratch while checking a file. Before
    allocation pins the override, the gate resolves this hint through its own bounded
    resolver; a hint is never authorization to allocate at that path.
    """
    raw = os.environ.get(SCRATCH_ROOT_ENV) or ""
    pin = _scratch_root_override_pin
    if isinstance(pin, tuple) and pin[0] == raw:
        return pin[1]
    return Path(raw) if raw else None


def pinned_scratch_root_override() -> tuple[bool, Path | None]:
    """``(known, override)``: whether this process already knows the scratch root
    ``scratch_root()`` uses, and the validated override (``None``: unset or refused).

    No filesystem I/O, for a path gate that must answer within its resolver budget:
    validating an override on a share that does not answer would hold the check. A set
    override that allocation has not validated yet is not known.
    """
    raw = os.environ.get(SCRATCH_ROOT_ENV) or ""
    pin = _scratch_root_override_pin
    if not raw:
        return True, None
    if isinstance(pin, tuple) and pin[0] == raw:
        return True, pin[1]
    return False, None


def _resolve_scratch_root_override() -> Path | None:
    """Validate the override once and pin ``(raw, resolved)`` for the process.

    See :func:`valid_scratch_root_override` for why it resolves once and freezes. The
    refusal reason is not pinned (no caller reads it back) but is logged once, so an
    operator can tell why the override was dropped.
    """
    global _scratch_root_override_pin
    raw = os.environ.get(SCRATCH_ROOT_ENV) or ""
    pin = _scratch_root_override_pin
    if pin is not _UNSET and isinstance(pin, tuple) and pin[0] == raw:
        return pin[1]
    resolved, reason = _validate_scratch_root_override()
    _scratch_root_override_pin = (raw, resolved)
    # Warn here, at compute time, so a refused value warns once per distinct raw string
    # even though ``scratch_root()`` runs on every allocation, sweep and log-cap pass.
    if raw and resolved is None and reason is not None:
        logger.warning("%s=%s is %s, ignoring", SCRATCH_ROOT_ENV, raw, reason)
    return resolved


def scratch_root_owner_refusal(root: Path) -> str | None:
    """Return a refusal reason if *root*'s OWNER is not safe to adopt, else ``None``.

    This is the PRE-ADOPT, owner-only half of the two-step adoption the relocated root goes
    through (:func:`agent_scratch.allocate_scratch`): decide the owner here, apply the
    owner-only lock, then run the writer check (:func:`scratch_root_writer_refusal`) AFTER
    the lock. The writer check must NOT run here: a fresh directory on a secondary NTFS
    drive inherits ``Authenticated Users: Modify``, which the writer check refuses, and only
    the lock removes that ACE. Checking before the lock would refuse the documented
    ``D:\\kirocrew-scratch`` case and silently keep scratch on ``C:``.

    ``None`` means the owner is safe to adopt: the current user, OR ``BUILTIN\\Administrators``
    (``S-1-5-32-544``) when the volume is LOCAL -- a root an elevated session created on this
    host. This is the same owner-trust rule the workflow allocator applies
    (:func:`workflow_memory._allocator_owner`), so the two cannot drift. The same
    Administrators SID on a UNC/mapped share belongs to the FILE SERVER, so a share root
    owned by it is refused. Everything else is refused by owner:

    * ``"volume has no access control (FAT/exFAT)"`` -- the descriptor is unreadable or
      carries a NULL DACL. Such a volume cannot be owner-locked by
      :func:`platform_compat.restrict_dir_to_owner` either, so adopting it would leave
      scratch world-writable; it stays refused regardless.
    * ``"not owned by current user"`` -- any other owner (a different ordinary account,
      ``NT AUTHORITY\\SYSTEM``, ``TrustedInstaller``), an Administrators-owned root on a
      non-local volume (a UNC/mapped share), or a SID that cannot be read. Fail-closed: an
      owner that cannot be verified is never trusted.

    Shared by the validator (:func:`_validate_scratch_root_override`), which refuses an
    EXISTING relocated override up front, and the allocation re-check, which runs it AFTER
    its own ``mkdir`` (the validator may have accepted a not-yet-created root -- its result is
    cached -- so another local user could have created the directory in the window before
    allocation). Windows-only in effect; callers guard on ``win32`` (the override is refused
    on every other platform), so a POSIX call reads as a refusal and is never reached on the
    real path. Lazy, in-function imports keep this module an import-time leaf.
    """
    from kiro_crew import platform_compat, windows_acl

    try:
        security = windows_acl.describe(root)
    except windows_acl.AclUnavailable:
        return "volume has no access control (FAT/exFAT)"
    except Exception:
        return "not owned by current user"
    owner_sid = security.owner_sid

    current_sid = platform_compat.current_user_sid()
    # An elevated session's new directory is owned by Administrators, not the user's SID,
    # so a strict ``owner == me`` compare would refuse a root this host just created.
    if windows_acl.owner_is_trusted_allocator(
        owner_sid, security.volume_is_local, current_sid or ""
    ):
        return None
    # Fail-closed: any other owner, or one that cannot be read, is never trusted.
    return "not owned by current user"


def scratch_root_writer_refusal(root: Path) -> str | None:
    """Return a refusal reason if a foreign writer can still replace *root*, else ``None``.

    The POST-LOCK half of the adoption: run AFTER
    :func:`platform_compat.restrict_dir_to_owner` has rewritten *root*'s ACL to owner-only.
    It is the SAME vetted writer check the source-tarball relocation uses
    (:func:`kiro_crew.github_runner.check_provider_path_component_windows` with
    ``strict=False, trust_owner_rights=True``) -- but the owner question it also answers is
    already settled by :func:`scratch_root_owner_refusal`, so what matters here is its writer
    verdict: once the lock is applied, the inherited ``Authenticated Users: Modify`` ACE that
    a secondary-drive directory starts with is gone, so the documented ``D:\\kirocrew-scratch``
    case passes. If a foreign writer somehow survives the lock, this refuses fail-closed with
    ``"a foreign writer can replace it"`` and allocation falls back to the guarded default.

    The check runs over *root* AND its RESOLVED ANCESTOR CHAIN, not the leaf alone: locking
    the scratch leaf owner-only protects nothing above it, so a parent a foreign principal can
    rename aside (a nested override under an operator-created directory that still carries an
    inherited ``Authenticated Users: Modify`` ACE) is a swap vector. The volume-root node is
    exempt, since a drive root cannot be renamed.
    """
    from kiro_crew import github_runner, platform_compat

    me_sid = platform_compat.current_user_sid()
    if not me_sid:
        return "not owned by current user"
    resolved = root.resolve()
    # The leaf first, then each resolved ancestor up to the drive root. E.g. another local
    # user who can replace ``D:\shared`` could rename it aside under ``D:\shared\scratch``
    # and recreate the path, redirecting later scratch I/O into storage they control. A
    # component that is its own anchor (``D:\``) is a volume root and cannot be renamed, so
    # a DELETE grant on it is no swap vector (the source-tarball staging walk agrees).
    components = [resolved, *github_runner.path_parents(resolved)]
    for component in components:
        try:
            github_runner.check_provider_path_component_windows(
                component,
                label=f"'{component}'",
                me_sid=me_sid,
                strict=False,
                trust_owner_rights=True,
                volume_root=component == Path(component.anchor),
            )
        except Exception:
            return "a foreign writer can replace it"
    return None


def demote_scratch_root_override(reason: str) -> None:
    """Drop the pinned scratch-root override so :func:`scratch_root` returns the default.

    The override is validated and pinned on the FIRST ``scratch_root()`` call. The
    validator caches an ACCEPT for a root that does not exist yet (the boot sweep calls
    ``scratch_root()`` before any ``mkdir``), so the owner cannot be checked then.
    :func:`agent_scratch.allocate_scratch` therefore re-runs the owner decision AFTER its
    own ``mkdir`` via :func:`scratch_root_owner_refusal`, and when the created directory
    reads as foreign it falls allocation back to ``config_dir()/scratch``. That re-check is
    the ONLY place the refusal can be made, so the pin must learn it here; otherwise the
    sweep, the log cap and the shared-window join keep using the refused directory while
    allocations land in the default -- a split root.

    Rewrites the pin to ``(raw, None)`` for the CURRENT raw env string, so a later CHANGED
    ``KIROCREW_SCRATCH_ROOT`` misses this pin and is validated afresh. *reason* (from
    :func:`scratch_root_owner_refusal` or the lock/writer refusal) is logged, not stored.
    :mod:`kiro_crew.agent_scratch` calls this rather than touching the private pin.
    """
    global _scratch_root_override_pin
    raw = os.environ.get(SCRATCH_ROOT_ENV) or ""
    _scratch_root_override_pin = (raw, None)
    if raw:
        logger.warning("%s=%s is %s, ignoring", SCRATCH_ROOT_ENV, raw, reason)


def _validate_scratch_root_override() -> tuple[Path | None, str | None]:
    """Return ``(resolved override, refusal reason)``: the path iff set AND valid.

    The second element is ``None`` when the override is unset or accepted, else a short
    operator-facing phrase naming why it was refused (so the caller can log the real cause).

    Mirrors :func:`_valid_override_home`: a filesystem/drive root or a known
    system directory is refused via the SAME :func:`_is_unsafe_home` predicate,
    so the scratch override and the data-home override agree on what is too
    dangerous to write under. When refused, ``agent_scratch.scratch_root()``
    ignores it and falls back to ``config_dir()/scratch`` with a one-line
    warning, exactly as :func:`config_dir` does for an unsafe ``KIROCREW_HOME``.

    Called once per distinct env value through :func:`_resolve_scratch_root_override`,
    which pins the result; do not call this directly from allocation/sweep/plan.

    This is the supported alternative to junctioning the scratch directory onto
    another drive, which the Auto-Improvement app's clone setup refuses for safety.
    The returned path is used AS the managed root (not with a ``scratch``
    subcomponent appended), which keeps ``agent_scratch``'s own link/junction
    refusal on the managed root intact: the override names a real directory,
    not a link planted at the ``scratch`` leaf.

    It refuses a SYMLINKED override (its ``realpath`` differs from its lexical path): a
    writable alias at the override name could be repointed to another session's root after
    the first resolve, so only a real directory is accepted. It refuses an override that
    EQUALS, CONTAINS, or lies INSIDE any crew-home spelling --
    the active data home (:func:`config_dir`), the default ``~/.kiro/crew``, AND the legacy
    ``~/.kirocrew`` -- and one that equals or contains the workspace base: the OS sandbox
    masks the resolved scratch root as a hidden tree under BOTH the default and legacy home
    spellings regardless of which is active, so an override that is an ancestor of a crew
    home would hide the governance ceiling below it (turning a tightest-wins policy into the
    permissive default), and an override INSIDE one would hide whatever governance tree sits
    there -- e.g. ``<data home>/profiles`` masks the read-only profile seal -- or, inside the
    legacy home while another is active, produce a redundant nested mask that aborts the
    launcher. A path on a different drive or a sibling of the data home is fine; only a
    symlinked override, an ancestor-or-equal of the protected trees, or a path inside any
    crew home is refused.
    """
    override = os.environ.get(SCRATCH_ROOT_ENV)
    if not override:
        return None, None
    # The override applies on Windows only. The relocated scratch root is masked by a
    # pathname-anchored rule, and the mask protects the tree it is bound over, not a LATER
    # allocation created after the root's own ancestor is renamed: on a non-Windows platform,
    # under an operator-writable parent, an agent that renames an ancestor of the relocated
    # root and recreates it makes ``allocate_scratch`` build subsequent sessions' scratch at
    # the original pathname while the existing mask stays beneath the renamed-aside tree, so
    # those later trees are reachable from another session. The ancestor-rename guards that
    # close this cover only the default home, so the override is honoured only on Windows,
    # whose scratch is a per-session private window the launcher opens directly rather than a
    # pathname mask over an operator-writable tree. On every other platform the override is
    # refused and ``scratch_root()`` falls back to the guarded default (``config_dir()/scratch``),
    # which carries those guards.
    if sys.platform != "win32":
        return None, "unsupported platform"
    # Resolve the override, refusing fail-safe on any resolution failure. ``Path.resolve()``
    # raises ``RuntimeError`` on a self-referential symlink loop (CPython 3.12), and
    # ``allocate_scratch``'s fallback catches only ``OSError``/``ScratchBoundaryError``, so an
    # uncaught resolution error here would propagate out of ``scratch_root()`` and abort agent
    # startup. Refusing instead (fall back to the guarded default root) keeps a misconfigured
    # override a loud log line rather than a crash.
    try:
        p = Path(override).expanduser().resolve()
    except Exception:
        return None, "unresolvable"
    if _is_unsafe_home(p):
        return None, "a system directory"
    # The Windows system directories (%SystemRoot%/%WINDIR%, %ProgramData%, %ProgramFiles%,
    # %ProgramFiles(x86)%) are owned by SYSTEM / Administrators / TrustedInstaller, which the
    # owner trust check accepts -- so without this an elevated gateway pointed at e.g.
    # C:\ProgramData would adopt it and the owner-only lock would rewrite its ACL, stripping
    # ordinary users' access to shared application data. _is_unsafe_home refuses only each
    # folder itself, so refuse everything under them here, BEFORE any adopt or lock.
    if _is_windows_system_dir(p):
        return None, "a system directory"
    # Refuse a SYMLINKED or JUNCTIONED override NAME. The override is used AS the managed
    # root and is masked by the sandbox as a hidden tree; a writable link AT the override
    # name could be repointed to another session's root between the resolve here and a
    # later allocation/sweep/plan, so allocation and the mask would diverge and one
    # session's scratch would be exposed to another. A real directory cannot be repointed
    # that way, so refusing a linked override (fall back to the default) closes the alias
    # entirely. The resolve-ONCE pin in :func:`valid_scratch_root_override` is the second
    # half of the same defence.
    #
    # Test the override NAME with ``platform_compat.is_link_or_junction``, NOT a
    # ``realpath`` vs ``abspath`` compare: ``ntpath.realpath`` normalises casing, the drive
    # letter and 8.3 names, so a real ``d:\scratch`` would compare unequal, and a system
    # symlink in an ancestor (``/home`` -> ``/local/home``) would too. ``os.path.islink``
    # alone misses a Windows junction. The repoint attack is a link AT the name, which is
    # what this tests. Imported lazily to keep this module an import-time leaf.
    from kiro_crew import platform_compat

    if platform_compat.is_link_or_junction(os.path.abspath(os.path.expanduser(override))):
        return None, "a link"
    # Refuse a root that equals, CONTAINS, or lies INSIDE a protected tree. Masking an
    # ancestor of the data home hides the policy ceiling and the operator's files below
    # it; masking a path INSIDE the data home hides whatever governance tree sits there --
    # the sandbox exposes ``profiles``, ``security_policy.json`` and the rest of the
    # read-only governance leaves under ``config_dir()``, and a scratch override pointing
    # at e.g. ``<data home>/profiles`` would mask that leaf as a HIDDEN tree, dropping its
    # read-only seal so the policy silently resolves to the permissive default. The
    # workspace base is refused equal-or-above only: it holds the operator's own work, not
    # policy, so a path merely under it is their choice. The override is meant to RELOCATE
    # scratch to a different drive or a sibling of the data home, never to shadow or
    # tunnel into the home, the governance ceiling, or the workspace.
    #
    # The refusal covers EVERY crew-home spelling, not only the active one: the active data
    # home (``config_dir()``, which may be a custom ``KIROCREW_HOME``), the default
    # ``~/.kiro/crew``, AND the pre-move legacy ``~/.kirocrew``. The sandbox masks the crew
    # hidden leaves under both the default and legacy home spellings regardless of which one
    # is active, so an override inside the OLD ``~/.kirocrew`` home (while a different
    # ``KIROCREW_HOME`` is active) would still be masked twice -- the legacy-home mask and
    # the override's own -- and the redundant nested mask aborts the launcher's mount pin.
    # Refusing an override at, under, or above any of these homes closes that at the source
    # (the module that owns the override) and falls back to the safe default.
    #
    # Both sides are compared with the Windows extended-length prefix folded off: on Windows
    # ``resolve()`` keeps a ``\\?\`` prefix the operator typed while each home and the
    # workspace base resolve plain, so an unfolded compare would accept the prefixed
    # spelling of a path whose plain spelling is refused. The fold is lexical and applies to
    # the comparison only; the returned ``p`` keeps the spelling the operator chose.
    p_cmp = platform_compat.strip_extended_length_prefix(p)
    crew_homes: list[Path] = []
    for home_fn in (config_dir, _default_home, _legacy_home):
        try:
            crew_homes.append(platform_compat.strip_extended_length_prefix(home_fn().resolve()))
        except Exception:  # pragma: no cover - defensive; never block resolution on this
            continue
    for home_cmp in crew_homes:
        if p_cmp == home_cmp or p_cmp in home_cmp.parents or home_cmp in p_cmp.parents:
            return None, "a crew home"
    try:
        workspace_cmp: Path | None = platform_compat.strip_extended_length_prefix(
            _default_workspace_base().resolve()
        )
    except Exception:  # pragma: no cover - defensive
        workspace_cmp = None
    if workspace_cmp is not None and (p_cmp == workspace_cmp or p_cmp in workspace_cmp.parents):
        return None, "the workspace"
    # Refuse an EXISTING override root the current user does not own. The relocated root is
    # locked to its owner at allocation (``restrict_dir_to_owner``), but that pins whatever
    # principal already owns it. On Windows a second local user can create the override path
    # first (the documented ``D:\\kirocrew-scratch`` example) and own it, so adopting it
    # would cement THEIR control over every session's scratch. Deciding this HERE -- in the
    # validator -- makes ``scratch_root()`` the single place that resolves the override, so a
    # refusal falls back to the guarded default for allocation, the sweep, the log cap and
    # the shared-window join alike. A not-yet-created root has no foreign owner (allocation
    # creates it owner-only), so only an existing one is checked. Fail-closed.
    #
    # ``Path.exists()`` swallows only "not found", so a denied stat (on Windows a
    # ``::$DATA`` spelling raises ``WinError 5``) is caught here and refused like an
    # unreadable owner.
    try:
        if p.exists():
            reason = scratch_root_owner_refusal(p)
            if reason is not None:
                return None, reason
    except OSError:
        return None, "unreadable"
    return p, None


def shared_kiro_settings_writable() -> bool:
    """False when this process must not write the user's kiro-cli settings.

    ``~/.kiro/settings/mcp.json`` belongs to the kiro-cli installation, not to a
    Kiro Crew data home, so it is resolved from the real home and a throwaway
    instance shares it with the operator's live one. A pod is throwaway by
    construction: its home is empty, so any decision it reaches about which MCP
    servers should exist is a decision about a different install. Writing that
    decision to the shared file disarms the live instance -- a pod boots with no
    browser-mode marker, concludes browsing is off, and deletes the operator's
    browse entry.

    Keyed on ``KIROCREW_POD`` rather than on the presence of a data-home override,
    because a custom ``KIROCREW_HOME`` is a normal single-instance install (the
    desktop build uses one) and must keep its own registration working. Only an
    instance that declares itself a pod is refused.

    Reads stay allowed. Only the write side is refused, so a pod can still report
    what it sees.
    """
    return not os.environ.get("KIROCREW_POD")


def shared_kiro_agents_writable() -> bool:
    """False when this process must not write the SHARED kiro agents dir.

    ``~/.kiro/agents`` belongs to the kiro-cli installation, like
    ``~/.kiro/settings/mcp.json`` above, and every instance under this ``$HOME``
    reads the same specs. ``agent.rebuild_agent_config`` stamps the writing
    instance's own ``KIROCREW_HOME`` into every managed MCP server entry
    (``_managed_mcp_env``), so a spec written by an instance whose data home is
    NOT the default one poisons every other instance: their stubs resolve
    ``config_dir()`` to the writer's home, find no ``session_pid_<pid>`` mapping
    and a different trust root, and every strict-identity tool fails closed with
    "signed pid mapping did not verify". The writer being durable does
    not help — the pinned home is still wrong for the default-home audience.

    Mirrors :func:`shared_kiro_settings_writable` and starts from its predicate
    (``KIROCREW_POD``), then adds the data-home question that guard deliberately
    does not ask: an active ``KIROCREW_HOME`` override means the specs this
    process would write describe ITS home, not the shared audience's. An
    override that RESOLVES to the default home is carved back in — such an
    instance is the default-home one in substance, and refusing it would leave
    a belt-and-braces ``export KIROCREW_HOME=~/.kiro/crew`` install with specs
    that are never refreshed (and a fresh install with none at all).

    Deciding WHETHER a given write is aimed at the shared dir — and whether a
    refusal would protect anything — is the caller's job: this predicate only
    answers "may THIS process own the shared one".
    ``agent._decline_shared_agent_home`` exempts provably private targets first
    (the ``KIRO_HOME``-derived layouts, so layout ownership is decided there,
    not here) and refuses only when an existing shared spec is present to
    preserve — a relocated-home install on a machine with no default-home spec
    still writes, because there is no audience to poison and refusing would
    leave it with no spec at all. Reads stay allowed, as with the settings
    guard.
    """
    if not shared_kiro_settings_writable():
        return False
    override = _valid_override_home()
    if override is None:
        return True
    return override == _resolve_default_home().resolve()


def config_dir() -> Path:
    global _config_dir_memo
    # Before the memo, which is process-wide: a thread's pin must not enter it.
    if _pinned_homes and (pinned := _pinned_homes.get(threading.get_ident())) is not None:
        return pinned
    override_raw = os.environ.get("KIROCREW_HOME")
    memo = _config_dir_memo
    if memo is not None and memo[0] == override_raw and memo[1] is _resolved_home:
        return memo[2]
    p = _valid_override_home()
    if p is not None:
        # 0o700 at creation: the home is owner-only from the moment it exists,
        # not only after ``ensure_data_home`` tightens it. Applies to the leaf
        # only -- an override's missing parents are the operator's layout and
        # keep their default.
        p.mkdir(parents=True, exist_ok=True, mode=_HOME_CREATE_MODE)
        _config_dir_memo = (override_raw, _resolved_home, p)
        return p
    if os.environ.get("KIROCREW_HOME"):
        logger.warning(
            "KIROCREW_HOME=%s is a system directory, ignoring",
            os.environ.get("KIROCREW_HOME"),
        )
    d = _resolve_default_home()
    # Unlike an override, the missing parent here is ``~/.kiro``, which then
    # holds the agent specs and ``mcp.json`` kiro-cli runs commands from, so it
    # is born owner-only too. An existing ``~/.kiro`` keeps its mode. Imported
    # here: this module imports no ``kiro_crew`` package at load.
    from kiro_crew.owner_only_files import mkdirs_owner_only

    mkdirs_owner_only(d)
    # Drop the recovery-pointer breadcrumb outside ~/.kiro/ (default path only).
    # Best-effort + idempotent; guarded so a breadcrumb failure never blocks the
    # data-home resolution the whole app depends on.
    _write_recovery_breadcrumb(d)
    # Key on ``d``, the home this call resolved, NOT a re-read of ``_resolved_home``:
    # a resolution that bypasses the global (a stubbed resolver, or a reset landing
    # between the resolve and this line) leaves it ``None``, and a ``None`` key would
    # match every later "home not yet resolved" call and serve a stale ``d``.
    _config_dir_memo = (override_raw, d, d)
    return d


def data_home() -> Path:
    """The resolved data home, WITHOUT re-running start-of-process maintenance.

    :func:`config_dir` is *resolve + maintain*: besides resolving the home it
    also ``mkdir``s it and refreshes the recovery breadcrumb (a stat + a read).
    That work belongs to process start -- :func:`ensure_data_home` is the startup
    hook -- not to every caller that merely needs a path; otherwise a request
    handler would refresh the breadcrumb on the event loop just by asking where a
    directory is.

    Use this from any hot or async path. Three cases, in order:

    1. A **valid** ``KIROCREW_HOME`` override -> delegate to :func:`config_dir`
       on every call, so an override set *after* this module was imported is
       still honoured. That branch does not refresh the breadcrumb -- only a
       cheap ``mkdir`` -- so it is already safe.

       The test is :func:`_valid_override_home`, i.e. the SAME predicate
       :func:`config_dir` gates on -- not merely "is the env var set". An
       override naming a system directory is *rejected* there and resolution
       falls through to the default home, so gating on the raw env var would
       send every call down the maintenance path per request. The two predicates
       must not drift apart.
    2. Default home already resolved -> return the cached value directly. No
       ``mkdir``, no breadcrumb.
    3. Not yet resolved -> delegate to :func:`config_dir`, so the FIRST
       resolution in a process still creates the home and refreshes the
       breadcrumb exactly once, per *start*.

    Deliberately NOT a cache of its own: case 1 must stay live, and case 2 reads
    the same ``_resolved_home`` that :func:`config_dir` populates, so there is
    one source of truth for where the home is.
    """
    if _pinned_homes and (pinned := _pinned_homes.get(threading.get_ident())) is not None:
        return pinned
    if _valid_override_home() is not None:
        return config_dir()
    if _resolved_home is not None:
        return _resolved_home
    return config_dir()


def peek_data_home() -> Path:
    """Where the data home IS, without creating or maintaining it.

    :func:`config_dir` and :func:`data_home` both create the home on first
    resolution (and refresh the recovery breadcrumb). A caller that only wants
    to know whether a file *would* be there -- an import-time cache load, a
    read-only inspector -- must not turn "import the package" into "mkdir
    ``~/.kiro/crew``": a test collector imports before any isolation runs, and a
    tool that reports state should not create it. Applies the SAME override
    predicate :func:`config_dir` gates on, so a valid ``KIROCREW_HOME`` and the
    default home agree between reader and writer, and reads nothing else.

    It reads the process's resolution cache but never fills it. Filling it would
    make the next :func:`data_home` take its "already resolved" branch, so the
    first real resolution would skip the maintenance it owes the process start
    (the ``mkdir`` and the recovery breadcrumb). That matters because the
    owner-only file helpers peek on every write that might be in the data home.
    """
    if _pinned_homes and (pinned := _pinned_homes.get(threading.get_ident())) is not None:
        return pinned
    override = _valid_override_home()
    if override is not None:
        return override
    return _resolved_home if _resolved_home is not None else _default_home()


def data_home_display(*parts: str) -> str:
    """A path under the data home, as an operator would type it (``~`` for home).

    Read through :func:`peek_data_home`, so it follows ``KIROCREW_HOME`` and creates
    nothing: a message that tells an operator which file to edit or read must name the
    one that is used. With the default home this is ``~/.kiro/crew/<parts>``.
    """
    path = peek_data_home().joinpath(*parts)
    try:
        return "~/" + path.relative_to(Path.home()).as_posix()
    except (ValueError, RuntimeError):
        return str(path)


def ensure_data_home() -> Path:
    """Eagerly resolve and create the data home — call BEFORE the loop.

    ``config_dir()`` resolves the data home lazily on its first call and also
    ``mkdir``s it and refreshes the recovery breadcrumb. Every real entrypoint
    calls this ONCE from its synchronous prologue, before ``asyncio.run``, so the
    resolution happens on the main thread and every later on-loop ``config_dir()``
    is a cheap cached lookup. Idempotent (the process-lifetime cache makes a
    second call a no-op) and safe to call unconditionally. Returns the resolved
    data home.

    Also the one place the data home itself is tightened to owner-only, which
    makes the guarantee a property of establishing the home rather than of one
    subsystem happening to write there. The alternative — leaning on
    ``VectorMemoryStore.init``'s ``make_owner_only_dir(db_path.parent)`` — only
    reaches the data home while the DEFAULT store's ``memory.db`` sits directly
    in it, so a home whose crews all use NAMED memory stores would never be
    tightened at all. The per-store call still tightens its own directory, which
    is what covers the files SQLite creates inside it.

    Best-effort: ``restrict_dir_to_owner`` is fail-loud by contract, and a home
    that could not be tightened must still be usable — a permission warning is
    the right outcome, an unbootable gateway is not. On POSIX the mode is read
    back afterwards, because a filesystem that takes its modes from its mount
    options (FAT, exFAT) accepts the ``chmod`` and keeps the mode it had: a home
    that still has a group or other bit gets the same warning. The crew log root
    below is not read back: it sits inside the home, on the same mount.

    On Windows the folder's lock reaches only what is created inside it from then
    on, so once it holds, the trust-root files already there get their own pass
    (``data_home_owner.repair_trust_root_acls``), which writes only what it repairs.
    A home that could not be locked skips it: its one warning already says so.
    """
    home = config_dir()
    from kiro_crew.platform_compat import (
        IS_POSIX,
        process_can_read_under_sandbox,
        process_owner_sid_and_integrity,
        restrict_dir_to_owner,
    )

    cannot_restrict = (
        "Cannot restrict the data home %s to owner-only; it may be readable by other users"
    )
    try:
        restrict_dir_to_owner(home)
        # Windows mode bits say nothing about who can read, so only POSIX reads back.
        mode = stat.S_IMODE(os.stat(home).st_mode) if IS_POSIX else 0
    except OSError as exc:
        _warn_cannot_restrict(exc, cannot_restrict, home)
    else:
        if mode & 0o077:
            logger.warning(
                cannot_restrict + ": its mode is still %04o after chmod, which a filesystem "
                "that takes its modes from its mount options (FAT, exFAT) does. Move the data "
                "home to a filesystem that keeps modes. The gateway continues",
                home,
                mode,
            )
        if sys.platform == "win32":
            from kiro_crew.data_home_owner import repair_trust_root_acls

            repair_trust_root_acls(home)
    # UNCONDITIONAL, not in an `else`. The home failing to tighten is the case
    # where the crew log root's own mode matters MOST: it is the only remaining
    # boundary, and skipping it there leaves every lazily created crew log
    # directory at the process umask. The helper reports its own failure, so a
    # filesystem that refuses both still boots.
    #
    # A confined process (below Medium integrity on Windows; on macOS, one whose
    # Seatbelt profile denies reading this very root) cannot be handed the root
    # by the mask that confines it, so it leaves a root it cannot reach to the
    # gateway. Both answers come from the OS, never from an environment marker a
    # caller could set. On macOS only an explicit Seatbelt denial counts: a
    # sandbox that permits the read, or an unknown answer, keeps the repair and
    # its warning, so a root that ordinary permissions refuse is still reported.
    confined = False
    token = process_owner_sid_and_integrity(None)
    if token is not None:
        from kiro_crew.sandbox_windows_launcher import MEDIUM_RID

        _sid, rid = token
        confined = rid < MEDIUM_RID
    else:
        confined = process_can_read_under_sandbox(os.getpid(), home.resolve() / "crew-log") is False
    _ensure_crew_log_root(home, restrict_dir_to_owner, confined=confined)
    return home


def _warn_cannot_restrict(exc: BaseException, message: str, *args: object) -> None:
    """Log a failed owner-only tightening as a warning that reads like one.

    Both tightenings on the startup path are best-effort, so the record is a
    warning either way; what varies is whether a traceback belongs on it. It does
    for an error nobody expected. It does not for ``EPERM`` on macOS, which is an
    expected, user-unclearable condition there: the kernel-protected
    ``com.apple.provenance`` attribute on the data home denies ``chmod`` and
    ``stat`` on the tagged paths even to their owner, even with Full Disk Access,
    so every startup on such a machine hits it. Rendering that as a multi-line
    traceback makes a healthy boot read as a crash and adds nothing the one line
    does not already say, so that arm names the path, the likely cause and the
    fact that startup continues. The same errno also means a path owned by another
    uid (a ``sudo`` run, a root-owned volume), which ``chown`` fixes, so the line
    names that too. The arm is gated on the platform whose quirk it describes: on
    Linux ownership is the only common cause, so ``EPERM`` there keeps the
    traceback like every other unexpected error.
    """
    if sys.platform == "darwin" and isinstance(exc, OSError) and exc.errno == errno.EPERM:
        logger.warning(
            message + " (%s). The likely cause is a kernel-protected provenance attribute on "
            "the path, which denies this even to the owner and cannot be cleared; if the path is "
            "owned by another user instead, chown fixes it. The gateway continues",
            *args,
            exc.strerror or "operation not permitted",
        )
        return
    logger.warning(message, *args, exc_info=True)


def _ensure_crew_log_root(
    home: Path, restrict: Callable[[Path], None], *, confined: bool = False
) -> None:
    """Establish ``<home>/crew-log`` owner-only, before anything writes a crew log.

    Eager rather than lazy because two other mechanisms are stated per PATH and
    both are weaker while the name does not exist: the Linux sandbox bind-mask
    skips a leaf that is absent, and an absent directory has no mode to inherit.
    Creating it here makes the guarantee a property of establishing the home,
    the same argument the caller's own tightening makes for the home itself.

    *restrict* is the caller's already-resolved ``restrict_dir_to_owner``, handed
    down rather than imported again: this module is a LEAF that imports no
    ``kiro_crew`` package at module scope, which ``TestLeafPurity`` pins, so one
    deferred import per entry point is the budget. It is also what covers a
    directory that already exists with a looser mode, and what makes the guarantee
    mean something on Windows.

    Best-effort, for the reason the caller's own tightening is: a read-only or
    exotic filesystem must not make the gateway unbootable, and the sandbox mask
    plus the file-tool fence still stand if this one assertion cannot be made.

    *confined* is set for a process the OS confines: below Medium integrity, such
    as a server behind the Windows harness mask, or one whose macOS Seatbelt
    profile denies reading the root, such as an agent shell running ``kirocrew``. Such a process leaves an
    existing root it cannot list to the gateway, whose own call tightens it. The
    Seatbelt mask hides the root outright, so there even the link check's
    ``lstat`` is refused; a confined process leaves that root to the gateway too,
    which still runs the link check itself.
    """
    root = home / "crew-log"
    try:
        canonical_home = home.resolve()
        try:
            linked = root.is_symlink()
        except PermissionError:
            if not confined:
                raise
            logger.debug("Leaving %s to the gateway: this process cannot read it", root)
            return
        if linked or root.resolve() != canonical_home / "crew-log":
            logger.warning(
                "Refusing crew log root %s: it is a link or resolves outside %s",
                root,
                canonical_home,
            )
            return
        if confined:
            try:
                with os.scandir(root):
                    pass
            except PermissionError:
                logger.debug("Leaving %s to the gateway: this process cannot list it", root)
                return
            except FileNotFoundError:
                pass
        root.mkdir(parents=True, exist_ok=True)
        restrict(root)
        # The kind directories under it need the same two properties, and for the
        # same reason: containment resolves its base first, so a linked
        # ``crew-log/<kind>`` would make the link's target the containment root and
        # every crew log path beneath it would pass while living outside this tree.
        # Establishing them here is what the argument above makes for the root --
        # a name that does not exist has no mode to inherit and is skipped by the
        # sandbox mask. The names are the spellings ``crew_log/store_paths.py::_ROOT_DIR``
        # maps its kinds to; this module imports no ``kiro_crew`` package at module
        # scope, so they are stated rather than read.
        for leaf in ("crews", "sessions"):
            kind_root = root / leaf
            if kind_root.is_symlink() or (
                kind_root.exists() and kind_root.resolve() != canonical_home / "crew-log" / leaf
            ):
                logger.warning(
                    "Refusing crew log kind directory %s: it is a link or resolves outside %s",
                    kind_root,
                    canonical_home,
                )
                continue
            kind_root.mkdir(parents=True, exist_ok=True)
            restrict(kind_root)
    except (OSError, RuntimeError) as exc:
        _warn_cannot_restrict(
            exc,
            "Cannot restrict %s to owner-only; crew logs may be readable by other users",
            root,
        )


def config_package_dir() -> Path:
    """Return the installed ``kiro_crew/config/`` directory.

    This is the source of truth for bundled config data files (``defaults.json``,
    ``prompt.md``, persona/orchestrator prompts). ``paths.py`` lives directly in
    the config package, so this is simply its parent directory.
    """
    return Path(__file__).resolve().parent


def _in_ephemeral_tree(path: Path, env: Mapping[str, str] | None = None) -> bool:
    """Whether *path* lives inside an AppImage's ephemeral runtime mount.

    An AppImage runs from a squashfs the runtime mounts under a randomized
    ``/tmp/.mount_<name>XXXXXX`` directory and unmounts on exit, so anything
    resolved there is valid ONLY for the life of that process. A machine-wide
    launcher aimed into it dangles the moment the app quits.

    ``$APPDIR`` (the mount point) is the authoritative signal; ``$APPIMAGE`` names
    the outer image file, so it cannot answer an ancestry test. The ``.mount_``
    path component is the fallback for a child that inherited no environment.

    Deliberately NOT "anything under the temp directory": that cannot tell a
    reaped work directory from a legitimate install placed there, and a launcher
    whose interpreter is gone is caught by :func:`_bin_is_usable` instead.

    Stdlib-only and subprocess-free: this runs on the gateway start path.
    """
    env = os.environ if env is None else env
    appdir = (env.get("APPDIR") or "").strip()
    if appdir:
        try:
            if path == Path(appdir) or Path(appdir) in path.parents:
                return True
        except (OSError, ValueError):
            pass
    # `.mount_` is the AppImage runtime's own prefix, so this does not condemn
    # unrelated temp paths.
    return any(part.startswith(".mount_") for part in path.parts)


def _under_system_tmp(path: Path) -> bool:
    """Whether *path* lives under the system temp directory.

    Ephemerality signal for the shared-agent-home guard
    (``agent._decline_shared_agent_home``): a CHECKOUT under the temp root is
    throwaway by construction — the OS reaps it on reboot, CI reaps it per job,
    and the automation that clones a per-task scratch tree deletes it when the
    task ends. A machine-wide agent spec stamped from such a checkout outlives
    it and leaves every managed MCP server pointing at a launcher (and possibly
    a pinned data home) that is gone.

    Deliberately NOT folded into :func:`_in_ephemeral_tree`. That predicate
    serves the launcher installer, which rejected a blanket temp-dir rule on
    its own grounds (see its docstring): a dangling launcher is caught by the
    interpreter being gone, and declining costs a legitimate temp install its
    global command. The agent-home guard makes the opposite call because its
    artifact is shared machine-wide and declining costs nothing durable — the
    instance simply uses the specs that already worked. It does subtract the one
    temp resident that is a durable install in disguise: an AppImage's runtime
    mount, excluded at that call site via :func:`_in_ephemeral_tree`. This
    predicate stays a plain "is it under the temp root" answer so each caller
    keeps its own exemptions.

    Compared on RESOLVED paths on both sides, so a symlinked temp root (macOS
    ``/tmp`` -> ``/private/tmp``, ``/var/folders`` -> ``/private/var/folders``)
    and a symlink into the tree land in the same namespace.

    TWO roots are answered against, not one. ``tempfile.gettempdir()`` is the
    root as configured AT CALL TIME (it honours ``$TMPDIR``), matching how the
    rest of this module treats redirected environments — but on macOS launchd
    sets ``$TMPDIR`` to a per-user ``/var/folders/.../T``, so ``gettempdir()``
    alone does NOT contain ``/tmp``, and ``/tmp/<scratch clone>`` would read as
    durable there. POSIX ``/tmp`` is therefore checked as well: it is reaped on
    reboot by contract, so nothing durable lives under it. ``/var/tmp``
    deliberately is not: POSIX has it PRESERVED across reboots, which is the opposite claim.

    That literal is added on POSIX ONLY. ``Path("/tmp")`` is drive-RELATIVE on
    Windows, so ``.resolve()`` anchors it to the current drive and yields
    ``C:\\tmp`` — a path with none of the reboot-reaped meaning the rule rests on,
    and one a checkout may legitimately live under. Windows keeps
    ``gettempdir()`` (``%TEMP%``) as its only root. A root that cannot be
    resolved is skipped rather than guessed.
    """
    roots: list[Path] = []
    candidates = [tempfile.gettempdir()]
    if os.name == "posix":
        candidates.append("/tmp")
    for candidate in candidates:
        try:
            roots.append(Path(candidate).resolve())
        except (OSError, ValueError):  # pragma: no cover - defensive: unusable root
            continue
    # Resolve the PATH too, not just the roots: on macOS `/tmp` resolves to
    # `/private/tmp`, so an unresolved `/tmp/<clone>` would match nothing and read as
    # durable. A symlink pointing OUT of the temp tree is judged by its real target.
    try:
        target = path.resolve()
    except (OSError, ValueError):  # pragma: no cover - defensive: unresolvable path
        target = path
    return any(target == root or root in target.parents for root in roots)


def _in_linked_git_worktree(path: Path) -> bool:
    """Whether *path* lives inside a git **linked worktree** (``git worktree add``).

    A linked worktree's ``.git`` is a FILE holding
    ``gitdir: <git-dir>/worktrees/<name>``; an ordinary clone's ``.git`` is a
    DIRECTORY. Walks up from *path* and answers on the nearest repository marker,
    so a linked worktree is distinguished from the main clone it belongs to.

    The pointer is matched on the ``/worktrees/`` segment rather than
    ``/.git/worktrees/``, because a **bare** repository's git dir *is* the repo
    dir and carries no ``.git`` component — ``git -C myrepo.git worktree add``
    writes ``gitdir: /…/myrepo.git/worktrees/<name>``, which a ``/.git/`` match
    would miss, silently reopening the very bypass this guard exists to close.
    ``/worktrees/`` stays precise: the only other producer of a ``gitdir:``
    ``.git`` file is a submodule, which points into ``modules/`` instead.

    Deliberately stdlib-only and subprocess-free: this runs on the gateway start
    path, where shelling out to ``git`` would add latency and fail wherever git is
    absent (notably the packaged desktop app).
    """
    for parent in (path, *path.parents):
        marker = parent / ".git"
        if marker.is_dir():
            return False  # ordinary clone — nearest marker wins
        if marker.is_file():
            try:
                head = marker.read_text(encoding="utf-8", errors="replace")[:4096]
            except OSError:
                return False
            # Normalize separators so a Windows-style gitdir also matches.
            return head.startswith("gitdir:") and "/worktrees/" in head.replace("\\", "/")
    return False


def kiro_home() -> Path:
    """Return the kiro home (``~/.kiro``), honoring a ``KIRO_HOME`` override.

    ``KIRO_HOME`` is kiro-cli's own documented override for its user-level
    directory. Honoring it here is what lets the agents directory — the specs that
    define which MCP servers exist — stop being unconditionally machine-wide, so a
    non-default instance can be told to own its own copy instead of rewriting the
    real install's (see ``agent._decline_shared_agent_home`` for what that
    rewriting costs: managed MCP servers that read one credential while calling a
    gateway that expects another, and 403 on every call).

    SCOPE CAVEAT — read before setting this. ``KIRO_HOME`` redirects kiro-cli's
    WHOLE user directory (agents, prompts, skills, steering, settings, sessions),
    but KiroCrew currently resolves the host ``~/.kiro`` for most of those readers
    (session transcripts in ``session_map.py`` / ``acp/*`` / ``providers/acp_*.py``
    / ``dashboard/handlers/usage_sessions.py``). The global ``settings/mcp.json``
    follows it: the agent spec builder, the MCP page's reader and its writer.
    Setting ``KIRO_HOME`` therefore moves where kiro-cli WRITES sessions without
    moving where KiroCrew READS them, which breaks session resume. Only the agents
    directory and that MCP file follow it today, so this is not yet a supported way to isolate an
    instance. (``build_pod_env()`` does set it, to ``<pod home>/kiro``.) Bringing
    the remaining readers through this resolver is the prerequisite.

    Rejects the same unsafe targets as :func:`_valid_override_home` (a
    filesystem/drive root, a known POSIX system directory, or a Windows system
    folder itself) so a malformed override degrades to the default rather than
    scattering agent JSON across ``/`` or ``/usr``.
    """
    override = os.environ.get("KIRO_HOME")
    if not override:
        return Path.home() / ".kiro"
    p = Path(override).expanduser().resolve()
    if _is_unsafe_home(p):
        logger.warning("KIRO_HOME=%s is a system directory, ignoring", override)
        return Path.home() / ".kiro"
    return p


#: Test/tooling redirect for :func:`kiro_sessions_dir`, consulted on every call
#: (``None`` = resolve from the environment). Same shape as
#: :data:`_agents_dir_override` and for the same reason: several modules bind
#: ``kiro_sessions_dir`` by name (``from ... import kiro_sessions_dir``), which
#: copies the function OBJECT, so patching this module's attribute would never
#: reach them. A value read inside the function BODY does, because a function's
#: globals are always its defining module's.
_sessions_dir_override: Callable[[], Path] | None = None


def kiro_sessions_dir() -> Path:
    """Where kiro-cli stores its chat transcripts: ``<kiro home>/sessions/cli``.

    Honors ``KIRO_HOME`` for the same reason :func:`kiro_agents_dir` does. This
    matters because ``KIRO_HOME`` is directory-wide: it moves the transcripts too,
    so an instance that redirects its agent specs and then has KiroCrew read
    transcripts from the machine-wide path loses session resume and has its
    mappings pruned. Routing both through the resolver keeps writer and reader in
    agreement.

    Honours :data:`_sessions_dir_override` when one is installed, the same lever
    :func:`kiro_agents_dir` offers for the agent-spec home — this is the third
    ``~/.kiro`` axis (agents, transcripts, and the data home ``KIROCREW_HOME``
    already covers) and it needs its own hook because it is resolved lazily
    (``kiro_home()`` -> ``$KIRO_HOME`` or ``Path.home()/.kiro``) at every call, so
    neither ``KIROCREW_HOME`` nor an import-time path pin can reach it.
    """
    if _sessions_dir_override is not None:
        return _sessions_dir_override()
    return kiro_home() / "sessions" / "cli"


def kiro_oauth_cache_home() -> Path:
    """The OS-level home whose ``.aws/sso/cache`` kiro-cli's MCP OAuth grant pairs
    resolve under, honoring a ``KIROCREW_OS_HOME`` override.

    kiro-cli derives its MCP OAuth artifact directory from the process's real
    ``$HOME`` (``mcp_grant.kiro_oauth_cache_dir()`` calls :func:`Path.home` by
    default) -- unlike the agent-specs/sessions tree above, there is no
    documented kiro-cli env var that relocates just this one subtree.
    ``KIRO_HOME`` does not help either: it moves agents/prompts/skills/sessions,
    not ``~/.aws``, which sits outside ``~/.kiro`` entirely.

    ``KIROCREW_OS_HOME`` is therefore an override owned by Kiro Crew, consulted by
    :func:`kiro_crew.mcp_grant.kiro_oauth_cache_dir` and set by
    :func:`kiro_crew.pod.runtime.build_pod_env` to a pod-owned directory. Setting
    it repoints where every ``mcp_grant`` caller (mint, status, disconnect,
    mcp_discovery's remote probe) STATS and unlinks grant artifacts -- it does
    NOT by itself repoint kiro-cli's own writes, which follow the CHILD
    process's ``$HOME``. The two must be set together: the ACP spawn path
    remaps a pod-spawned kiro-cli child's ``HOME`` to this same directory (see
    ``acp/client.py`` and ``acp/runtime.py``), so kiro-cli's OWN writes and
    every ``mcp_grant`` reader agree on one location -- the same "one resolver,
    both sides read it" shape :func:`kiro_home` uses for agent specs.

    Honoured ONLY when ``KIROCREW_POD`` is exactly ``"1"``, which is the same
    gate the write side (``acp.client._apply_pod_home_remap``) applies. Reads and
    writes must turn on together: an override honoured here but not there would
    repoint grant READS while kiro-cli kept WRITING under the real home,
    recreating precisely the read/write split this resolver exists to close.
    ``build_pod_env`` is the only writer of either variable and sets both, so the
    paired gate costs nothing and removes the asymmetry.

    Rejects the same unsafe targets as :func:`kiro_home` (a filesystem/drive
    root, a known POSIX system directory, or a Windows system folder itself),
    degrading to :func:`Path.home` so a malformed override cannot scatter OAuth
    artifacts across ``/`` or ``/usr``.
    """
    if os.environ.get("KIROCREW_POD") != "1":
        return Path.home()
    override = os.environ.get("KIROCREW_OS_HOME")
    if not override:
        return Path.home()
    p = Path(override).expanduser().resolve()
    if _is_unsafe_home(p):
        logger.warning("KIROCREW_OS_HOME=%s is a system directory, ignoring", override)
        return Path.home()
    return p


def isolated_agents_dir(data_home: Path) -> Path:
    """The dedicated agents dir an ISOLATED instance may own: ``<data home>/kiro/agents``.

    Single definition so the write guard's privacy test and the documented
    ``KIRO_HOME=<data home>/kiro`` recipe cannot drift apart. Deliberately an
    EXACT location rather than "anywhere beneath the data home": an ancestry test
    treats the machine-wide ``~/.kiro/agents`` as private whenever the data home
    happens to be an ancestor of it (``KIROCREW_HOME=$HOME`` is enough), which
    hands an ephemeral instance the shared specs.
    """
    return data_home / "kiro" / "agents"


#: Test/tooling redirect for :func:`kiro_agents_dir`, consulted on every call
#: (``None`` = resolve from the environment). A CALLABLE rather than a path so a
#: caller can decide per call — the suite's own redirect defers to a test that
#: moved ``Path.home`` or ``$KIRO_HOME`` itself, which it cannot know in advance.
#:
#: Why it lives HERE rather than as a per-module hook: many modules bind
#: ``kiro_agents_dir`` by name (``from ... import kiro_agents_dir``), which copies
#: the function OBJECT, so patching this module's attribute never reaches them. A
#: value read inside the function BODY does, because a function's globals are its
#: defining module's, so one assignment here redirects every consumer.
_agents_dir_override: Callable[[], Path] | None = None


def ambient_agents_dir() -> Path:
    """The agents dir the AMBIENT ENVIRONMENT resolves, ignoring any override.

    Exists for exactly one caller: ``agent._decline_shared_agent_home`` asks "is
    the target this instance is about to write the one every instance under this
    environment shares?". That question is about the environment, so it must not
    see a redirect — with the override applied to both sides the comparison is
    trivially equal and the guard mistakes a privately redirected target for the
    shared one, then refuses the write from any ephemeral checkout.

    Not a general-purpose reader. Anything that WRITES or reads the specs in use
    wants :func:`kiro_agents_dir`, which honours the redirect.
    """
    return kiro_home() / "agents"


def kiro_agents_dir() -> Path:
    """Return the kiro agents directory (``<kiro home>/agents``).

    Lives in this leaf module so :mod:`kiro_crew.config.loader` can locate
    installed agent JSONs without importing :mod:`kiro_crew.agent` — which
    imports ``config.loader`` at module load and would create an import cycle.

    Single-valued on purpose: this is the WRITE target as well as the user-level
    read scope. ``apps.bridges._register_agents`` materializes app agents here and
    ``agent.rebuild_agent_config`` writes the managed specs here, so widening it
    to a search path would leave those writers without one obvious destination.
    Project-local discovery is a separate READ-only scope — see
    :func:`project_agents_dir`.

    Honours :data:`_agents_dir_override` when one is installed, which is what
    makes this the single accessor every consumer already routes through. See
    :func:`ambient_agents_dir` for the one caller that must NOT follow it.

    The no-override branch DELEGATES to that function rather than re-spelling
    ``kiro_home() / "agents"``. Two hand-written copies of the default would let a
    later change to the layout land in only one, and the write guard compares this
    resolver's answer against that one -- a stale comparison there reads a shared
    target as private and fails OPEN on the machine-wide home, which is the
    failure class this whole seam exists to prevent.
    """
    if _agents_dir_override is not None:
        return _agents_dir_override()
    return ambient_agents_dir()


def project_agents_dir(project_dir: str | Path) -> Path:
    """The kiro-cli *workspace* agents dir of a project: ``<project>/.kiro/agents``.

    kiro-cli resolves ``--agent <name>`` against ``$PWD/.kiro/agents`` before the
    user-level directory, with NO upward walk — invoked from a subdirectory it does
    not find the repo root's agents. Kiro Crew launches kiro-cli with the session's
    project directory as its cwd, so this is exactly the directory the backend
    itself searches for that session.

    Read-only by construction: nothing in Kiro Crew writes here, because the
    directory belongs to the user's checkout and is typically version-controlled.
    """
    return Path(project_dir) / ".kiro" / "agents"


#: A replacement resolver for :func:`mate_agents_dir`, ``None`` = live. The same
#: shape as :data:`_agents_dir_override`, read inside the body for the same reason;
#: the test floor installs one so no test reaches the operator's real crewmate
#: folder, which holds the generated mate conductor and worker specs too.
_mate_agents_dir_override: Callable[[], Path] | None = None


def mate_agents_dir() -> Path:
    """The Crew-owned crewmate custom-agent folder (``<kiro home>/mates/agents``).

    ``rfc-mate-owned-agent-config``: a crewmate's own file, in the
    :func:`kiro_agents_dir` format, and the mate conductor and worker specs live
    here, a sibling of that folder that resolution reads and the agent picker
    does not. Outside the data home and its sandbox keystone on purpose: only
    unsandboxed gateway handlers write it, sessions get it as a projected KAS
    payload, and the ceiling re-applies at projection. Honours ``KIRO_HOME`` and
    :data:`_mate_agents_dir_override`.
    """
    if _mate_agents_dir_override is not None:
        return _mate_agents_dir_override()
    return kiro_home() / "mates" / "agents"


def spec_dir_for(name: object, agents_dir: Path | None = None) -> Path:
    """The folder a by-name read of *name*'s spec uses: this folder for the mate
    conductor and worker, which Crew writes here, else *agents_dir* (default: the
    user level). The one resolver every by-name spec reader shares."""
    from kiro_crew.agent_files import is_mate_service_agent

    if is_mate_service_agent(name):
        return mate_agents_dir()
    return agents_dir if agents_dir is not None else kiro_agents_dir()


def project_kiro_dir(project_dir: str | Path) -> Path:
    """The ``<project>/.kiro`` directory itself, which also holds agent specs.

    Distinct from :func:`project_agents_dir` because Kiro Crew additionally honors
    ``<project>/.kiro/*.agent-spec.json`` — a Kiro Crew-only convention that
    predates ``.kiro/agents/`` and remains in use by projects driven from Slack.
    """
    return Path(project_dir) / ".kiro"


def _default_workspace_base() -> Path:
    """Return the platform-specific default base for the workspace."""
    if sys.platform == "darwin":
        vol = Path("/Volumes/workplace")
        return vol if vol.is_dir() else Path.home() / "workplace"
    return Path.home() / "workplace"


def _safe_dir_name(key: str) -> str:
    """Sanitize a session key into a safe directory name."""
    name = key.replace("/", "_").replace("\\", "_").replace(":", "_").replace(" ", "_")
    # A key of "." or ".." would otherwise name the folder itself or its parent.
    return f"_{name}" if name in (".", "..") else name


def kiro_hooks_dir_has_parent_segment(value: str | os.PathLike[str]) -> bool:
    """Whether a hooks directory setting contains a literal ``..`` path segment."""
    return ".." in re.split(r"[\\/]", os.fspath(value))


def kiro_hooks_dir_as_written(value: str | os.PathLike[str]) -> Path:
    """Expand and absolutize a hooks directory without folding any ``..`` component."""
    requested = Path(os.path.expanduser(os.fspath(value)))
    return requested if requested.is_absolute() else Path(os.getcwd()) / requested


def _same_folder(first: str, second: str, *, candidate: bool) -> bool:
    """Whether two spellings that differ only in case or Unicode form name one folder on disk.

    Asked of the sensitive-path resolver child within its deadline
    (``security._child_realpath.same_folder``), so a share that does not answer cannot
    stall the check; a folder that does not answer raises
    ``security.paths_resolver.PathResolutionStalled``, which the callers refuse.
    *candidate* is the caller's role (``_same_folder_on_disk``)."""
    # Call time: this module imports no ``kiro_crew`` package at load.
    from kiro_crew.security.paths_resolver import _same_folder_on_disk

    return _same_folder_on_disk(first, second, candidate=candidate)


def _folded_name(name: str) -> str:
    """*name* with case and Unicode compatibility forms folded, so every spelling a volume
    may treat as one name folds alike; the disk then decides (:func:`_same_folder`)."""
    return unicodedata.normalize("NFKC", unicodedata.normalize("NFKC", name).casefold())


def at_or_under(
    path: str | os.PathLike[str], root: str | os.PathLike[str], *, candidate: bool
) -> bool:
    """Whether *path* is *root* or sits inside it, comparing names as the volume does.

    A spelling that differs only in case or Unicode form is the same folder on a volume
    that ignores the difference and another folder on one that keeps it, so such a
    spelling is asked of the disk (:func:`_same_folder`) instead of folded. *candidate*
    is true when *path* is the agent's path and false when both are configured folders.
    """
    parts = os.path.normpath(os.fspath(path)).split(os.sep)
    root_parts = os.path.normpath(os.fspath(root)).split(os.sep)
    if len(root_parts) > 1 and root_parts[-1] == "":
        root_parts.pop()  # a root folder such as "/" ends in a separator
    if len(parts) < len(root_parts):
        return False
    head = parts[: len(root_parts)]
    if head == root_parts:
        return True
    if [_folded_name(p) for p in head] != [_folded_name(p) for p in root_parts]:
        return False
    return _same_folder(
        os.sep.join(head) or os.sep, os.sep.join(root_parts) or os.sep, candidate=candidate
    )


def kiro_state_roots() -> list[Path]:
    """The folders holding Kiro Crew's and kiro-cli's own state: ``~/.kiro``, the data
    home and ``KIRO_HOME``, unresolved and without creating any.

    A user hooks folder that equals or contains one of them is rejected
    (``agent.kiro_hooks_dir``): sealing it read-only would take the agent's own state
    with it.
    """
    return list(dict.fromkeys([Path.home() / ".kiro", peek_data_home(), kiro_home()]))
