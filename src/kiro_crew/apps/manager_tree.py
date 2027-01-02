"""Turning an app's source directory into the tree an install leaves behind.

Validating a source directory and its manifest, the copy itself (what it skips and
which generated dependency artifacts it sweeps), the rules that keep a preserved
``data/`` directory in place across a copy (``gateway_data_dir_obstruction``,
``copy_app_tree_as_installed``), and the update's swap of an app directory's own root
entries and its one restore (``_move_out_old_entries``, ``_restore_old_entries``),
each step through a pin of the directory it lists or renames in (``_pin``).

Part of the ``kiro_crew.apps.manager`` family: callers and tests reach every name here
as ``kiro_crew.apps.manager.<name>``, and a patch there reaches this module too
(:mod:`kiro_crew._facade_mirror`). This module never imports the facade.
"""

from __future__ import annotations

import contextlib
import errno
import logging
import os
import re
import shutil
import stat
from pathlib import Path
from typing import TYPE_CHECKING

from kiro_crew import pinned_fs, platform_compat
from kiro_crew.apps.manager_records import (
    APP_MANIFEST_FILENAME,
    APPROVED_GRANTS_FILENAME,
    INSTALLED_META_FILENAME,
    UPDATE_STAGING_DIRNAME,
    UPDATE_TREE_PHASES,
    _update_tree_prefix,
    app_dir,
    apps_dir,
)
from kiro_crew.apps.manifest import RESERVED_APP_NAME_CODE, AppManifest, is_reserved_app_name
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.owner_only_files import ensure_directory
from kiro_crew.platform_compat import is_link_or_junction

if TYPE_CHECKING:
    from kiro_crew.apps.backend_runtime.provisioning import _PinnedDir

logger = logging.getLogger("kiro_crew.apps.manager")


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------


def _validate_source_path(source: Path) -> list[str]:
    """Validate that a source directory looks like a valid app."""
    # Function-local, so this facade owner gains no module name (``_facade_mirror``).
    from kiro_crew.apps import checked_manifest  # noqa: PLC0415

    return _validate_manifest(source, checked_manifest.read_bytes(source / APP_MANIFEST_FILENAME))


def _validate_manifest(source: Path, manifest_bytes: bytes | None) -> list[str]:
    """Validate *source* as an app whose ``app.json`` holds *manifest_bytes*.

    ``None`` is a source with no ``app.json``. An install or an update passes the
    bytes it read once, so what is validated is what it goes on to check and copy.
    """
    errors: list[str] = []
    if manifest_bytes is None:
        errors.append(f"missing {APP_MANIFEST_FILENAME} in {source}")
        return errors
    try:
        manifest = AppManifest.from_json_bytes(manifest_bytes)
    except ValueError as exc:
        errors.append(f"invalid {APP_MANIFEST_FILENAME}: {exc}")
        return errors
    errors.extend(manifest.validate(app_root=source))
    # A malformed `l10n` locale was dropped at parse: listing copy never refuses an
    # install, so the drop is reported here, the install path, and nowhere else.
    for warning in manifest.l10n.warnings:
        logger.warning("App %s: %s", manifest.name or source.name, warning)
    # `ui.overlays` replaces a host surface by naming an overlay component compiled
    # into the dashboard bundle. An installed app has no way to supply one -- there is
    # no per-overlay `entryPoint` the way `ui.pages` has -- so accepting the manifest
    # here would install an app whose declaration can only fail later as a browser
    # console warning, the one channel an app author never reads. Refuse at install,
    # which is the channel they do read. Builtins are validated by discovery.py and
    # are unaffected.
    if manifest.ui.overlays:
        errors.append(
            "ui.overlays is not available to installed apps: an overlay must name a "
            "component compiled into the dashboard bundle, so a declaration here can "
            "never render"
        )
    if manifest.minKiroCrewVersion:
        ver_err = _check_min_version(manifest.minKiroCrewVersion)
        if ver_err:
            errors.append(ver_err)
    return errors


def _reserved_name_code(source: Path) -> str:
    """Return ``RESERVED_APP_NAME_CODE`` if *source*'s manifest names a reserved app.

    Called on the ``_validate_source_path`` failure path, where the joined prose
    may bundle several findings — the reserved-name refusal is the one the
    frontend needs to distinguish (it can offer "pick another name", not just
    display English). Parses defensively: an unreadable manifest already failed
    validation for its own reason and carries no code.
    """
    try:
        manifest = AppManifest.from_json_file(source / APP_MANIFEST_FILENAME)
    except (OSError, ValueError):
        return ""
    return RESERVED_APP_NAME_CODE if is_reserved_app_name(manifest.name) else ""


def _min_version_refusal_code(source: Path) -> str:
    """Return ``MIN_VERSION_REFUSAL_CODE`` if *source* needs a newer Kiro Crew.

    Called on the ``_validate_source_path`` failure path, like
    ``_reserved_name_code``: the refusal that only an update of Kiro Crew can
    clear carries its own code, so the dashboard does not send the user to the
    app's maker for it. Parses defensively for the same reason.
    """
    from kiro_crew.apps.version import MIN_VERSION_REFUSAL_CODE

    try:
        manifest = AppManifest.from_json_file(source / APP_MANIFEST_FILENAME)
    except (OSError, ValueError):
        return ""
    if manifest.minKiroCrewVersion and _check_min_version(manifest.minKiroCrewVersion):
        return MIN_VERSION_REFUSAL_CODE
    return ""


def _check_min_version(min_version: str) -> str | None:
    """Return error string if current Kiro Crew version is too old, else None."""
    from kiro_crew.apps.version import check_min_version

    return check_min_version(min_version)


def _check_path_safety(path: str) -> bool:
    """Return True if a resource path is safe (no traversal).

    Rejects ``..``, ``/``, and ``\\`` to prevent directory traversal
    when the path is used as a key in file-system lookups (e.g.
    ``apps_dir() / name``).

    On Windows it also rejects a drive spec such as ``D:x``: it has no
    separator, yet joining it onto a path changes the drive. Elsewhere such
    a name is one plain component and stays accepted.
    """
    if os.name == "nt":
        # Call-time import: a module-level one would be served by the facade.
        import ntpath

        if ntpath.splitdrive(path)[0]:
            return False
    return ".." not in path and "/" not in path and "\\" not in path


# Build-input / VCS directories never needed at runtime.  The app-kit runtime
# layout is ``app.json`` + backend code + ``ui/dist/`` — ``node_modules`` is
# npm build input and ``.git`` comes from cloned registry sources.
# ``.kirocrew-deps`` (plus its transient staging/prior siblings) is the
# gateway's own ``pip --target`` provisioning of the app's requirements.txt:
# machine- and platform-specific, re-provisioned at the destination on first
# spawn, and copying it would put a foreign wheel tree FIRST on the child's
# PYTHONPATH, shadowing the correctly provisioned copy.
# ``shutil.ignore_patterns`` matches by basename at every depth, so both
# ``node_modules`` and ``ui/node_modules`` are dropped.  ``build`` is
# deliberately NOT listed: the manifest may reference runtime paths anywhere
# under the app root, and silently dropping a manifest-referenced directory
# would record a successful install with missing files.  A ``build`` symlink
# into a huge build tree is already neutralized by ``symlinks=True``.
_COPY_IGNORE = (
    "node_modules",
    ".git",
    "__pycache__",
    ".venv",
    INSTALLED_META_FILENAME,
    APPROVED_GRANTS_FILENAME,
    ".kirocrew-deps",
    ".kirocrew-deps-staging",
    ".kirocrew-deps-prior",
    ".kirocrew-deps.lock",
)


# The bare fixed name is reserved too (nothing generates it today, but it
# is inside the gateway-owned namespace and a plantable look-alike), so the
# per-transaction suffix is optional. An app-owned name with any OTHER
# suffix shape (e.g. "-assets") does not match and is preserved data.
_DEPS_STAGING_SWEEP_RE = re.compile(r"\.kirocrew-deps-staging(-\d+-[0-9a-f]{8})?")


def copy_skips_name(name: str) -> bool:
    """Whether an install's copy leaves out an entry named *name*, at any depth.

    The names in ``_COPY_IGNORE`` and the strict generated staging pattern. The
    readers that must see the tree as installed (``protected_app_ui``, a plugin
    import's digest) ask this, so they leave out what the copy leaves out.
    """
    return name in _COPY_IGNORE or _DEPS_STAGING_SWEEP_RE.fullmatch(name) is not None


def _is_generated_deps_artifact_name(n: str) -> bool:
    """True only for the EXACT names the gateway's provisioning generates.

    The uninstall sweep deletes what matches; a loose ``.kirocrew-deps*``
    prefix glob also swallowed app-owned entries that merely share the
    prefix (e.g. a user's ``.kirocrew-deps-backup``) and permanently
    deleted preserved data. Generated names are closed-form: the live tree,
    the prior tree, the lock, and pid-nonce staging dirs.
    """
    return (
        n in (".kirocrew-deps", ".kirocrew-deps-prior", ".kirocrew-deps.lock")
        or _DEPS_STAGING_SWEEP_RE.fullmatch(n) is not None
    )


class InstalledTreeRefused(Exception):
    """The tree a copy produced is one the install turns away.

    Raised by :func:`copy_app_tree_as_installed` on the preview copy the desktop
    gate judges, where :func:`install_app` / :func:`update_app` return the same
    refusal on their own copy -- the one predicate asked in both places
    (:func:`gateway_data_dir_obstruction`), so a preview never admits a tree the
    install refuses. Not an :class:`OSError`: the copy succeeded, the layout is the
    app author's to fix, and a retry cannot change it.
    """


InstalledTreeRefused.__module__ = "kiro_crew.apps.manager"


def gateway_data_dir_obstruction(root: Path) -> str:
    """Why :func:`app_data_dir` could not stand in *root*, or ``""`` when it can.

    The gateway's per-app data directory is ``<app dir>/data``, created with
    ``mkdir(exist_ok=True)`` once the install is otherwise complete, and kept in place
    while an update, an install over kept data or a keep-data uninstall replaces or
    removes the app's other root entries, so the runtime's question is two
    questions: can ``mkdir`` stand there, and can the gateway keep
    what stands there whole. A real directory answers both. A link answers
    neither safely: ``mkdir`` may follow one that resolves to a directory, but an
    in-tree directory it names is retired with the old entries an update
    replaces and deleted, silently, on the update's own success path. So a link at ``data`` is
    refused whatever it resolves to, and so is anything else that is not a
    directory: a regular file, a dangling link, a link to a file. Asked of the
    copied tree AFTER the gateway's own part (a preserved ``data/`` put back over
    the copy) and BEFORE the installed record is written, so a source shipping
    such an entry is refused whole instead of leaving ``installed.json`` behind a
    raise; asked of the preview copy by :func:`copy_app_tree_as_installed`, so
    the desktop gate refuses the same tree before any transaction touches the app
    directory; and asked by :func:`install_app` of an app directory ALREADY
    standing at its destination with no installed record -- a prior default
    uninstall's leftover, or an orphaned partial copy -- BEFORE its transaction
    opens, so a pre-existing link or file at ``data`` is refused instead of being
    unlinked by the orphan cleanup that clears such a directory before the copy
    (the same refusal :func:`update_app` and :func:`uninstall_app` make of that
    shape before they mutate anything); and asked by :func:`update_app` of the
    INSTALLED tree in its preflight, BEFORE its transaction opens, so an installed
    ``data`` that is a link or a file -- from before the refusal, or made by the
    app's own runtime -- is refused with the old tree and record untouched instead
    of losing what it names with the retired entries on the update's success
    path. The sentence names the obstruction: it is
    the only explanation the install log, the ``AppResult`` and the audit record
    carry.
    """
    data = root / "data"
    if not os.path.lexists(data):
        return ""
    if is_link_or_junction(data):
        shape = "link"
    else:
        try:
            if data.is_dir():
                return ""
        except OSError:
            pass  # exists, and cannot be followed to a directory: not one
        shape = "file"
    return (
        f"`data` in the app tree is a {shape}; Kiro Crew creates the app's data "
        "directory at that path and cannot install beside it."
    )


def git_checkout_obstruction(root: Path) -> str:
    """Why an update must not replace the files in the app directory *root*, or ``""``.

    A `.git` entry of any shape at the root makes the directory someone's git
    checkout. The copy never carries one (``_COPY_IGNORE``), so it was put there
    after the install, and the update's swap would retire it along with the files
    it tracks. Asked before an update clones, stops or moves anything.
    """
    if not os.path.lexists(root / ".git"):
        return ""
    # Function-local: a module-level name here is served by the manager facade.
    import socket

    from kiro_crew.shell_quoting import shell_quoted

    refusal = (
        f"The app's folder {root} is a git checkout, and updating the app would replace "
        "its files. Nothing was changed. To keep the folder's version, copy the folder "
        f"outside {root.parent}, remove the .git entry here, then run `kirocrew app update "
        f"{shell_quoted(root.name)} --source <the copy>`. To replace it, remove the .git "
        "entry and update again."
    )
    if not hasattr(socket, "AF_UNIX"):
        return refusal  # Native Windows: the CLI that sends an in-place update cannot run.
    return (
        f"{refusal} To keep the checkout and bring the install record up to its files, "
        f"run `kirocrew app update {shell_quoted(root.name)} --in-place`."
    )


def _owned_data_dir(path: Path) -> bool:
    """A directory the gateway can keep in place, or put back: a real one, not a link.

    The shape :func:`install_app` and :func:`update_app` preserve across the copy
    and :func:`preserved_data_awaits` predicts. ``is_dir`` alone follows a link
    and would call a relative link a directory, then the
    tree it names would be removed with the old app files (see
    :func:`gateway_data_dir_obstruction`). ``is_symlink`` alone misses a Windows
    directory junction, so the link test is
    :func:`~kiro_crew.platform_compat.is_link_or_junction`, the one the rest of
    this module uses for that distinction.
    """
    return not is_link_or_junction(path) and path.is_dir()


def _temp_data_name_obstruction(tmp_data: Path) -> str:
    """Why the shared ``.<name>-data-tmp`` name cannot hold the preserved ``data/``,
    or ``""`` when it can.

    An older version moved the app's ``data/`` to that name while it replaced the app
    files. Nothing does now; an install, an update or an uninstall only puts back a
    copy a killed one stranded there. It is
    reclaimable only when what stands there is a real directory the gateway made.
    Anything else at the name was planted by something else. So a link or a file at
    the name is refused before anything moves, and the sentence names it.
    """
    if not os.path.lexists(tmp_data) or _owned_data_dir(tmp_data):
        return ""
    shape = "link" if is_link_or_junction(tmp_data) else "file"
    return (
        f"{tmp_data} is a {shape}; Kiro Crew looks there for app data an interrupted "
        f"install left and cannot use it -- remove it first"
    )


def _copy_app_tree(source: Path, dest: Path) -> None:
    """Copy an app source tree for install/update.

    - Symlinks are never followed. A symlink whose resolved target stays
      inside ``source`` is preserved as a symlink (e.g. an in-tree relative
      link); a symlink resolving OUTSIDE the source root is omitted
      entirely.  This makes the historic failure mode (a ``build`` symlink
      into a multi-GB build tree walked on copy) structurally impossible,
      and it prevents a link like ``ui -> ~/.docker`` from either copying
      or later serving sensitive files through the app UI route (same
      intent as ``snapshot._copytree_safe``).
    - ``ignore``: drop build-input/VCS dirs never needed at runtime.

    Callers on the asyncio event loop must run this off-loop (executor /
    ``asyncio.to_thread``) — a large copy is blocking filesystem I/O.
    """
    src_root = os.path.realpath(source)
    # os.path.isjunction: Python 3.12+ (always False off-Windows). Windows
    # directory junctions are reparse points NOT reported by islink(), and
    # copytree would descend into them despite symlinks=True — omit them.
    _isjunction = getattr(os.path, "isjunction", None)

    def _ignore(dir_path: str, names: list[str]) -> set[str]:
        # Staging dirs carry unique per-transaction suffixes
        # (.kirocrew-deps-staging-<pid>-<nonce>), and an interrupted
        # install's leftover must neither be copied on update nor survive -
        # but the match is the STRICT generated pattern, never a bare
        # prefix: an app-owned name that merely shares the prefix (e.g.
        # ".kirocrew-deps-staging-assets") is the app's data and must copy.
        skip = {n for n in names if copy_skips_name(n)}
        for n in names:
            if n in skip:
                continue
            p = os.path.join(dir_path, n)
            if _isjunction is not None and _isjunction(p):
                # Junctions cannot be preserved as links by copytree; never
                # copy through one (it may point at a sensitive location).
                logger.warning("Omitting directory junction in app source: %s", p)
                skip.add(n)
                continue
            if os.path.islink(p):
                try:
                    target = os.path.realpath(p)
                    escapes = os.path.commonpath([src_root, target]) != src_root
                except ValueError:
                    # commonpath raises for paths on different drives
                    # (Windows) or mixed abs/rel — treat as escaping.
                    escapes = True
                if escapes:
                    logger.warning("Omitting symlink escaping app source root: %s", p)
                    skip.add(n)
        return skip

    shutil.copytree(
        source,
        dest,
        dirs_exist_ok=True,
        symlinks=True,
        ignore=_ignore,
    )

    # Rewrite preserved ABSOLUTE in-tree symlinks to relative form: an
    # absolute link copied verbatim still points into the *source* tree, so
    # the installed copy would silently depend on (and break with) the local
    # source directory. Relative in-tree links are already correct as-is.
    for root, dirs, files in os.walk(dest):
        for n in dirs + files:
            p = os.path.join(root, n)
            if not os.path.islink(p):
                continue
            raw = os.readlink(p)
            if not os.path.isabs(raw):
                continue
            # A *dest* in Windows' extended spelling hands it on to what it resolves.
            plain = platform_compat.strip_extended_length_prefix
            rel_to_src = os.path.relpath(plain(os.path.realpath(p)), plain(src_root))
            os.remove(p)
            os.symlink(os.path.relpath(os.path.join(dest, rel_to_src), os.path.dirname(p)), p)


def preserved_data_awaits(name: str) -> bool:
    """Whether an install of *name* will restore a preserved ``data/`` over the copy.

    :func:`install_app` and :func:`update_app` leave an existing ``data/`` in
    place, so either drops whatever the source shipped under that name: the
    installed app's own directory on an update, one a default uninstall left
    behind, or the ``.{name}-data-tmp`` copy a crashed sibling operation stranded
    (restored the same way). With none of those on
    disk -- a first install -- the source's ``data/`` is what the runtime meets.
    A LINK at either name is not a preserved directory: the install refuses one
    before its record (:func:`gateway_data_dir_obstruction`) and the update
    refuses one (:func:`_owned_data_dir`), so nothing of the gateway's is
    put back over the copy for it.
    """
    dest = app_dir(name)
    return _owned_data_dir(dest / "data") or _owned_data_dir(dest.parent / f".{name}-data-tmp")


def copy_app_tree_as_installed(source: Path, dest: Path, *, data_preserved: bool) -> None:
    """Produce, at *dest*, the tree an install of *source* leaves for the runtime.

    The copy is :func:`_copy_app_tree` itself -- the same call :func:`install_app`
    and :func:`update_app` make, so whatever it drops, omits, preserves or rewrites
    (ignored names at any depth, escaping links, in-tree links kept as links,
    absolute in-tree links rewritten) is not predicted here but produced. Then the
    gateway's own part is applied the way the runtime will meet it: ``.app_secret``
    is removed on every install -- :func:`install_app` and :func:`update_app`
    remove the copied entry, unfollowed, before writing the gateway's own file or
    moving the preserved one back (:func:`_remove_any_shape`, the call made here
    too) -- and ``data`` is removed when *data_preserved* says the install will
    put a preserved directory back over the copied one
    (:func:`preserved_data_awaits`), and kept otherwise -- a first install carries
    the source's ``data/`` as itself, so an entry point under it is the source's
    there and only stops being so on the first update, which this same gate then
    refuses. Both removals are made by the direct path the install itself uses
    (``dest / ".app_secret"``, ``dest / "data"``), so the filesystem answers the one
    question the install's own removal and :func:`app_data_dir`'s ``mkdir`` put to
    it: where names fold case (APFS, NTFS) that path IS a shipped ``Data/``, which
    goes here as the install removes it there; where they do not (a Linux desktop)
    ``Data/`` is the app's own directory, carried as itself by the install and by
    this copy alike. Nothing is probed or listed -- a preview that read the tree by
    any rule other than the install's could only disagree with it. Then the one
    question the install asks of its own copy before writing the record is asked
    of this one: a root ``data`` entry left standing that is not a directory
    (:func:`gateway_data_dir_obstruction`) raises :class:`InstalledTreeRefused`
    with the install's own refusal, so the gate never admits a tree the install
    turns away -- and the refusal lands before any transaction touches the app
    directory, not after ``installed.json`` is written.

    The install-time desktop gate judges this tree instead of the checkout, so a
    layout the copy does not carry into the app directory is missing here exactly
    as it will be missing there. Blocking filesystem work: callers on the event
    loop run it off-loop, as they do the copy.
    """
    _copy_app_tree(source, dest)
    _remove_any_shape(dest / ".app_secret")
    if data_preserved:
        _remove_any_shape(dest / "data")
    refusal = gateway_data_dir_obstruction(dest)
    if refusal:
        raise InstalledTreeRefused(refusal)


def _remove_any_shape(path: Path) -> None:
    """Delete ``path`` whatever it is: tree, file, or dangling link.

    ``shutil.rmtree`` refuses non-directories, so a file-shaped dependency
    artifact (an app writing a FILE named like a deps tree) would survive
    every uninstall and poison the next quarantine rename. Links are
    unlinked, never traversed. Missing is fine.
    """
    if platform_compat.is_link_or_junction(path):
        platform_compat.unlink_link_or_junction(path)
    elif path.is_dir():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# The update's swap of an app directory's own root entries
# ---------------------------------------------------------------------------


def ensure_update_staging_dir() -> Path:
    """The update staging folder, made (``0700``) when missing. A link at its
    gateway-owned name is removed first (its target is untouched). Any other
    non-directory there is left intact and refused with ``NotADirectoryError``."""
    path = apps_dir() / UPDATE_STAGING_DIRNAME
    if platform_compat.is_link_or_junction(path):
        platform_compat.unlink_link_or_junction(path)
    elif os.path.lexists(path) and not path.is_dir():
        raise NotADirectoryError(errno.ENOTDIR, "update staging path is not a directory", str(path))
    ensure_directory(path)
    return path


def _update_trees(name: str, stem: str) -> tuple[Path, Path, Path]:
    """*name*'s ``new``, ``out`` and ``old`` update trees for *stem*, in the sealed staging
    folder beside its pinned path."""
    parent = _pinned_app_dir(name).parent / UPDATE_STAGING_DIRNAME
    new, out, old = (parent / f"{_update_tree_prefix(name, p)}{stem}" for p in UPDATE_TREE_PHASES)
    return new, out, old


def _keep_mark(staging: Path, name: str, stem: str) -> Path:
    """The file in *staging* saying the old files of *stem*'s swap of *name* are kept."""
    return staging / f".{name}-keep-{stem}"


def _pinned_app_dir(name: str) -> Path:
    """*name*'s app directory with its ancestors canonical, the form :func:`_pin` takes."""
    from kiro_crew.apps.backend import _pinned_ancestors  # deferred: backend imports the facade

    return _pinned_ancestors(app_dir(name))


def _pin(path: Path) -> _PinnedDir:
    """Hold the directory *path* for the swap; a link at it, or at an ancestor since it
    was made canonical, raises ``OSError``."""
    from kiro_crew.apps.backend import _PinnedDir  # deferred: backend imports the facade

    return _PinnedDir(path, what=f"update directory {path.name}", during="update")


def _list_pinned(pin: _PinnedDir) -> list[str]:
    """The entry names of the pinned directory, read through its descriptor."""
    if pin.fd is not None and os.listdir in os.supports_fd:
        return sorted(os.listdir(pin.fd))
    pin.verify()
    return sorted(os.listdir(pin.path))


def _lstat_pinned(pin: _PinnedDir, entry: str) -> os.stat_result | None:
    """``lstat`` of *entry* in the pinned directory, or ``None`` when it is absent."""
    if pin.fd is not None:
        return pinned_fs.stat_at(pin.fd, entry)
    pin.verify()
    try:
        return os.lstat(pin.path / entry)
    except FileNotFoundError:
        return None


def _move_entry(
    src: _PinnedDir, entry: str, dst: _PinnedDir, *, read_only_dirs: bool = False
) -> None:
    """Rename *entry* of one pinned directory to the same name in another.

    POSIX refuses a read-only folder a new parent. With *read_only_dirs* one is writable
    for the rename, changed through its own descriptor, which never follows a link. Only
    for entries a retry copies again: a kill in between leaves the folder writable.
    """
    if src.fd is not None and dst.fd is not None:
        try:
            os.replace(entry, entry, src_dir_fd=src.fd, dst_dir_fd=dst.fd)
        except PermissionError:
            st = _lstat_pinned(src, entry)
            if not read_only_dirs or st is None or not stat.S_ISDIR(st.st_mode):
                raise
            if st.st_mode & stat.S_IWUSR:
                raise
            fd = os.open(entry, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=src.fd)
            try:
                os.fchmod(fd, stat.S_IMODE(st.st_mode) | stat.S_IWUSR)
                try:
                    os.replace(entry, entry, src_dir_fd=src.fd, dst_dir_fd=dst.fd)
                finally:
                    os.fchmod(fd, stat.S_IMODE(st.st_mode))
            finally:
                os.close(fd)
        return
    src.verify()
    dst.verify()
    replace_with_retry(src.path / entry, dst.path / entry)


def _move_into(path: Path, dst: _PinnedDir, entry: str) -> None:
    """Rename *path* to *entry* in the pinned directory."""
    if dst.fd is not None:
        os.replace(path, entry, dst_dir_fd=dst.fd)
        return
    dst.verify()
    replace_with_retry(path, dst.path / entry)


def _rename_pinned(pin: _PinnedDir, path: Path) -> None:
    """Rename the pinned directory to *path*, then refuse unless *path* names it."""
    replace_with_retry(pin.path, path)
    pin.path = path
    pin.verify()


def _names_pinned(pin: _PinnedDir) -> bool:
    """Whether the pinned directory's path still names it."""
    try:
        pin.verify()
    except OSError:
        return False
    return True


def _remove_in(pin: _PinnedDir, entry: str) -> None:
    """Remove *entry* of the pinned directory without following a link, best effort."""
    from kiro_crew.apps.backend import _pinned_remove_entry  # deferred: backend imports the facade

    _pinned_remove_entry(pin, pin.path, entry)


def _remove_tree(pin: _PinnedDir) -> None:
    """Remove the pinned directory and its contents; only the directory pinned goes.

    Best effort: a path naming another tree, or a tree that will not go, is
    logged and left to :func:`sweep_completed_swap_leftovers`. The pin is closed
    once the removal holds the same directory: a second open descriptor would keep
    it from going on a Windows drive under WSL 2 (``remove_dir_verified``).
    """
    if not os.path.lexists(pin.path):
        return
    try:
        if pin.fd is None:
            pin.verify()
            shutil.rmtree(pin.path)
            return
        expected = os.fstat(pin.fd)

        def _same_tree(root_fd: int, _tree: pinned_fs.PinnedTree) -> str | None:
            if not os.path.samestat(os.fstat(root_fd), expected):
                return "not the pinned tree"
            pin.close()
            return None

        pinned_fs.remove_tree_pinned(
            str(pin.path), what="app update tree", approve=_same_tree, refusal=OSError
        )
    except OSError:
        logger.warning("Could not remove the update tree %s", pin.path, exc_info=True)


def _remove_unpinned_tree(path: Path) -> None:
    """Remove the tree at *path*: a link or file is unlinked, a directory pinned first."""
    if not os.path.lexists(path):
        return
    if is_link_or_junction(path) or not path.is_dir():
        _remove_any_shape(path)
        return
    try:
        pin = _pin(path)
    except OSError:
        logger.warning("Could not remove the update tree %s", path, exc_info=True)
        return
    try:
        _remove_tree(pin)
    finally:
        pin.close()


def _swapped_root_entries(dest: _PinnedDir) -> list[str]:
    """*dest*'s root entries an update replaces: all but ``data`` and ``.app_secret``.

    Those two are excluded by identity (``lstat``, never a scandir stat, which can
    report no inode on Windows), so a case-folded spelling of one is excluded too.
    """
    kept = [st for st in (_lstat_pinned(dest, leaf) for leaf in ("data", ".app_secret")) if st]
    swapped = []
    for entry in _list_pinned(dest):
        st = _lstat_pinned(dest, entry)
        if st is not None and not any(os.path.samestat(st, k) for k in kept):
            swapped.append(entry)
    return swapped


def _new_pinned_dir(path: Path) -> _PinnedDir:
    """Create the directory *path* and pin it at once."""
    path.mkdir()
    try:
        return _pin(path)
    except OSError:
        with contextlib.suppress(OSError):
            os.rmdir(path)
        raise


def _move_out_old_entries(dest: _PinnedDir, out: _PinnedDir) -> None:
    """Move *dest*'s replaced root entries into the pinned *out*, ``installed.json`` first."""
    entries = _swapped_root_entries(dest)
    if INSTALLED_META_FILENAME in entries:
        _move_entry(dest, INSTALLED_META_FILENAME, out)
    for entry in entries:
        if entry != INSTALLED_META_FILENAME:
            _move_entry(dest, entry, out)


def _put_back_data(name: str, tmp_data: Path) -> None:
    """Move the data an older version set aside back into *name*'s own app folder.

    Through a pin, so a link at the app folder refuses before the only copy moves.
    """
    with contextlib.closing(_pin(_pinned_app_dir(name))) as dest:
        _move_into(tmp_data, dest, "data")


def _move_in_new_entries(
    new: _PinnedDir, dest: _PinnedDir, moved_in: list[str], *, read_only_dirs: bool = False
) -> None:
    """Move every root entry of *new* into *dest*, naming each in *moved_in*; *new* stays,
    empty, for a rollback to move them back into."""
    for entry in _list_pinned(new):
        _move_entry(new, entry, dest, read_only_dirs=read_only_dirs)
        moved_in.append(entry)
    new.verify()


def _restore_old_entries(
    name: str,
    trees: tuple[Path, Path, Path],
    moved_in: list[str] | None,
    dest: _PinnedDir,
    retired: _PinnedDir | None,
    new: _PinnedDir | None = None,
) -> bool:
    """Put an update's old root entries back into the pinned app directory. Idempotent.

    Moves the entries the update moved in (*moved_in*, or with ``None`` every
    replaced root entry) back into the ``new`` tree (*new*, or the directory at its
    name, made when absent), names the *retired* tree ``out`` again while its name
    still names it, moves its entries back with ``installed.json`` last, and
    removes ``out`` and ``new``; every step goes through the pins. ``data`` and
    ``.app_secret`` are never touched. An entry of ``out`` whose name is taken in
    the app directory stops it before anything moves back: it is logged
    (``recovery_ambiguous``) and False is returned.
    """
    new_path, out_path, _old_path = trees
    with contextlib.ExitStack() as held:
        leaving = _swapped_root_entries(dest) if moved_in is None else list(moved_in)
        if leaving and new is None:
            new = _pin(new_path) if os.path.lexists(new_path) else _new_pinned_dir(new_path)
            held.callback(new.close)
        for entry in leaving:
            assert new is not None  # bound above whenever an entry leaves
            _move_entry(dest, entry, new)
        if retired is not None:
            # A retired name naming something other than the pinned tree is left alone; the
            # entries still come back through the pin.
            if retired.path != out_path and _names_pinned(retired):
                _rename_pinned(retired, out_path)
            entries = sorted(
                _list_pinned(retired), key=lambda entry: entry == INSTALLED_META_FILENAME
            )
            if any(_lstat_pinned(dest, entry) is not None for entry in entries):
                logger.warning("recovery_ambiguous: %s has an old entry's name taken", name)
                return False
            for entry in entries:
                _move_entry(retired, entry, dest)
            _remove_tree(retired)
        if new is not None:
            _remove_tree(new)
        else:
            _remove_unpinned_tree(new_path)
    return True
