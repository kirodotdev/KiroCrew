"""Building a snapshot bundle: the size estimate, the staging pass and the published tarball.

:func:`_build_snapshot` stages the selected components of the data home into a temporary
tree, writes ``MANIFEST.json`` and publishes the owner-only tarball, and
:func:`_estimate_selected_bytes` sizes the same selection before it runs and refuses one past
the entry bound.
:func:`kiro_crew.snapshot.snapshot_main` calls both and turns a refusal into an exit code.
The pinned copy, the consistent SQLite capture and the bundle format live in
:mod:`kiro_crew.snapshot_archive`. The helpers and the clock a test replaces on
:mod:`kiro_crew.snapshot` are read through it when used
(:func:`kiro_crew.snapshot_components._facade`), so a patch there reaches the calls here.
"""

from __future__ import annotations

import getpass
import hashlib
import io
import json
import os
import socket
import stat as _stat
import tarfile
from contextlib import ExitStack
from datetime import timezone
from pathlib import Path, PurePosixPath

from kiro_crew import pinned_fs, platform_compat, sandbox_launch_mark
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.backup_target import BackupTarget
from kiro_crew.cron_service.store_location import component_source
from kiro_crew.mcp_file_save import read_settled
from kiro_crew.member_memory_backup import hold_stores_for_read
from kiro_crew.memory_stores import MEMORY_STORES_DIR_NAME
from kiro_crew.notifications.bus import without_restricted_notes
from kiro_crew.owner_only_files import mkdirs_owner_only, owner_only_opener
from kiro_crew.sandbox_leaves import _CREW_HIDDEN_LEAVES
from kiro_crew.snapshot_archive import (
    MANIFEST_VERSION,
    SKIP_LINKED_TREE_ROOT,
    _copy_database_consistently,
    _count_bundle_trees,
    _data_filter,
    _entries_refusal,
    _rebuildable_root,
    _refuse_oversized_tree,
    _staging_ignore,
    _terminal_safe,
)
from kiro_crew.snapshot_components import (
    _LINKABLE_TREE_ROOTS,
    APP_DATA,
    COMPONENTS,
    NAMED_WORKSPACES,
    Purpose,
    UnsafeComponentRoot,
    _facade,
    app_data_trees,
    is_named_workspace_tree,
    name_crons_for_archive,
    safe_tree_root,
)
from kiro_crew.snapshot_scratch import scratch_tree

#: Whether an account name can carry a ``DOMAIN\`` prefix to cut. Windows only: a
#: POSIX host joined to a domain (Samba winbind) keeps ``SALES\alex`` whole, so its
#: audit rows still tell that account from a local ``alex``.
_DOMAIN_QUALIFIED_ACCOUNTS: bool = platform_compat.IS_WINDOWS


def plain_account_name(name: str) -> str:
    """*name* without a Windows ``DOMAIN\\`` prefix; unchanged off Windows.

    Win32-OpenSSH sets ``USER`` and ``LOGNAME`` to ``domain\\user`` for a domain
    account, while a desktop run names the same person by ``USERNAME`` alone.
    """
    if not _DOMAIN_QUALIFIED_ACCOUNTS:
        return name
    return name.rpartition("\\")[2]


def _caller_name(default: str = "unknown") -> str:
    """The account running the command, for the audit row and the manifest.

    ``USER`` first, so a run with a non-empty ``USER`` records that name; then
    ``USERNAME``, which Windows sets instead; then the login the OS reports; *default*
    when none of them names one. On Windows a ``domain\\user`` form records as
    ``user``, the name the same person records under on the desktop.
    """
    for var in ("USER", "USERNAME"):
        name = plain_account_name(os.environ.get(var) or "")
        if name:
            return name
    try:
        return plain_account_name(getpass.getuser()) or default
    except (ImportError, KeyError, OSError):
        return default


def _fsize(p: Path) -> int:
    try:
        return p.stat().st_size
    except OSError:
        return 0


def _configured_named_workspace_trees(mc: Path) -> tuple[str, ...]:
    """The data-home folders ``named-workspaces`` stages: one per configured workspace whose
    folder is ``<data home>/workspace-<name>`` (`is_named_workspace_tree`).

    Compared by absolute path, not resolved, so a folder reached through a link is still
    found here and then recorded as skipped by staging's `safe_tree_root`, never followed.
    A workspace placed anywhere else is not carried; the left-out notice names it.
    """
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.config.loader_locations import workspace_dir_from_entry

    try:
        workspaces = KiroCrewConfig.load().workspaces
    except Exception:
        # A config that does not load names no workspace; the left-out notice reports the
        # same, so nothing is carried silently.
        return ()
    home = Path(os.path.abspath(mc))
    found: set[str] = set()
    for entry in workspaces.values():
        try:
            rel = Path(os.path.abspath(workspace_dir_from_entry(entry))).relative_to(home)
        except (RuntimeError, ValueError):
            continue  # an unknown "~user", or a folder outside the data home
        if len(rel.parts) == 1 and is_named_workspace_tree(rel.parts[0]):
            found.add(rel.parts[0])
    return tuple(sorted(found))


def _staged_trees(
    mc: Path, comp: str, *, left_out: list[tuple[str, bool]] | None = None
) -> tuple[str, ...]:
    """The trees component *comp* stages from the data home *mc*.

    *left_out* collects the app data folders kept out (:func:`app_data_trees`).
    """
    if comp == NAMED_WORKSPACES:
        return _configured_named_workspace_trees(mc)
    if comp == APP_DATA:
        return app_data_trees(mc, left_out=left_out)
    return COMPONENTS[comp].trees


def _report_app_data_left_out(left_out: list[tuple[str, bool]]) -> None:
    """One line per app data folder this bundle does not carry, in `_report_skip`'s voice."""
    for tree, judged in dict.fromkeys(left_out):
        why = (
            "Kiro Crew hides files in it from its agents"
            if judged
            else "could not read which of its files Kiro Crew hides from its agents"
        )
        print(f"⚠️  Not carrying {_terminal_safe(tree)}: {why}. Copy that folder by hand.")


def _estimate_selected_bytes(mc: Path, selected: list[str]) -> tuple[int, int]:
    """Bytes the *selected* components would stage, and how many entries refused.

    Scoped to the SELECTION, not the data home, so the number matches ``--components``
    and an unstat-able entry outside the selection cannot end the command.

    Overlapping trees are counted ONCE, by the same ancestor collapse staging makes.
    ``_staging_ignore`` is not applied to the bytes: they only feed a 'this may be slow'
    notice, and over-estimating is the safe direction.

    The same walk counts the entries staging would carry, keyed as
    ``_refuse_oversized_tree`` keys the staged tree, and raises that entry refusal when
    they pass ``_MAX_ARCHIVE_MEMBERS``, so a selection that big is refused before any
    copy is made. Here under-counting is the safe direction: what ``_staging_ignore``
    drops, a link, a hardlink alias, a non-regular file, a file ``os.access`` reports
    unreadable and a directory that cannot be listed are not counted, and the check after
    staging stays the final one.

    Symlinks are neither followed nor counted, as in staging. The second value counts
    entries refused for permission; any other error is raised, so a failing disk is not
    reported as a few protected paths.
    """
    # Imported here: `portability` imports the snapshot facade at module load.
    from kiro_crew.portability import REBUILDABLE_DIRS

    total = 0
    unreadable = 0
    seen: set[str] = set()
    entries = 1  # the bundle's root directory
    by_folder: dict[str, int] = {}
    rebuildable: dict[str, int] = {}

    def _count(path: Path) -> bool:
        """Add *path*'s bytes once; True when that first look finds a file staging copies."""
        nonlocal total, unreadable
        key = str(path)
        if key in seen:
            return False
        seen.add(key)
        try:
            st = os.lstat(path)
        except FileNotFoundError:
            # A component names files most homes do not have. Absent is not a refusal
            # and must not be reported as one.
            return False
        except PermissionError:
            unreadable += 1
            return False
        if not _stat.S_ISREG(st.st_mode):
            return False
        total += st.st_size
        # Staging's copy skips a hardlink alias, a Windows reparse point and a file it
        # may not open.
        return (
            st.st_nlink == 1 and not getattr(st, "st_reparse_tag", 0) and os.access(path, os.R_OK)
        )

    def _tally(parent: tuple[str, ...], n: int, name: str = "") -> None:
        """Count *n* entries listed in the folder *parent*, as the staged-tree check does."""
        nonlocal entries
        entries += n
        key = PurePosixPath(*parent[:2]).as_posix() if parent else name
        by_folder[key] = by_folder.get(key, 0) + n
        folder = _rebuildable_root(parent, REBUILDABLE_DIRS)
        if folder is not None:
            rebuildable[folder] = rebuildable.get(folder, 0) + n

    def _on_walk_error(exc: OSError) -> None:
        nonlocal unreadable
        # A tree a component names but this home does not have is the normal case, and
        # `os.walk` reports it here rather than raising -- counting it would report
        # 'unreadable' on a fresh install where nothing was refused.
        if isinstance(exc, (FileNotFoundError, NotADirectoryError)):
            return
        # Only permission errors are counted, as in the staging walks; an EIO or a lost
        # mount is raised, because a count cannot say 'the storage is failing'.
        if not isinstance(exc, PermissionError):
            raise exc
        unreadable += 1

    trees: list[str] = []
    for comp in selected:
        spec = COMPONENTS[comp]
        for f in spec.files:
            _count(mc / f)
        trees.extend(_staged_trees(mc, comp))
    # A tree covered by an ANCESTOR in the selection is dropped, as in staging: `seen`
    # dedupes bytes but not refusals, and the shared subtree is walked only once.
    covered = set(trees)
    for tree in trees:
        if any(
            other != tree and PurePosixPath(tree).is_relative_to(PurePosixPath(other))
            for other in covered
        ):
            continue
        root = mc / tree
        # A tree reached through a link, at its root or a folder above it, is not walked:
        # it is left to staging's `safe_tree_root`. Tested from the home down, so no lstat
        # passes through a link already found.
        parts = PurePosixPath(tree).parts
        if any(
            pinned_fs.is_reparse_point(mc.joinpath(*parts[:i])) for i in range(1, len(parts) + 1)
        ):
            continue
        ignore = _staging_ignore(tree, root)
        # Directories staging leaves out: their bytes are still counted, their entries not.
        dropped: set[str] = set()
        for dirpath, dirnames, filenames in os.walk(root, onerror=_on_walk_error):
            # Reparse points pruned in place: `os.walk` skips symlinked directories but
            # descends into a Windows junction, a tree the operator did not select.
            dirnames[:] = [d for d in dirnames if not pinned_fs.is_reparse_point(Path(dirpath) / d)]
            rel = Path(dirpath).relative_to(mc).parts
            if dirpath in dropped:
                left_out = {*dirnames, *filenames}
            else:
                left_out = ignore(dirpath, [*dirnames, *filenames])
                # Counted once listed, as staging creates only a folder it can open.
                _tally(rel[:-1], 1, rel[-1])
            dropped.update(os.path.join(dirpath, d) for d in dirnames if d in left_out)
            carried = 0
            for fn in filenames:
                if _count(Path(dirpath) / fn) and fn not in left_out:
                    carried += 1
            if carried:
                _tally(rel, carried)
    max_count = _facade()._MAX_ARCHIVE_MEMBERS
    if entries > max_count:
        raise _entries_refusal(max_count, entries, by_folder, rebuildable)
    return total, unreadable


def _report_named_workspaces_left_out(mc: Path, selected: list[str]) -> list[tuple[str, str]]:
    """Name each configured workspace whose folder this bundle's *selected* components do
    not carry, and return them as ``(name, folder)``.

    The opt-in ``named-workspaces`` component carries a folder placed at
    ``workspace-<name>`` in the data home; one placed anywhere else, or a run that did not
    select the component, is named here so an operator moving hosts knows what to copy.

    Advisory only, so nothing here may end the snapshot: it runs after the bundle is written
    and before ``--keep`` prunes. A config that does not load names nothing, and a ``dir``
    that does not place (``~olduser/p`` for an account this host lacks raises
    ``RuntimeError``) is named by its raw value.
    """
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.config.loader_locations import workspace_dir_from_entry

    try:
        workspaces = KiroCrewConfig.load().workspaces
    except Exception:
        return []
    trees = [PurePosixPath(t) for c in selected for t in _staged_trees(mc, c)]
    home = mc.resolve()
    left: list[tuple[str, str]] = []
    for name, entry in sorted(workspaces.items()):
        try:
            folder = workspace_dir_from_entry(entry)
        except Exception:
            left.append((name, str(getattr(entry, "dir", ""))))
            continue
        try:
            rel = PurePosixPath(folder.resolve().relative_to(home).as_posix())
        except (OSError, RuntimeError, ValueError):
            rel = None
        if rel is None or not any(rel.is_relative_to(t) for t in trees):
            left.append((name, str(folder)))
    if left:
        print("Note: Named workspaces are not in this snapshot. Copy each folder by hand:")
        for name, where in left:
            print(f"   {_terminal_safe(name)}: {_terminal_safe(where)}")
    return left


def _build_snapshot(
    mc: Path,
    out: Path,
    name: str,
    *,
    selected: list[str] | None = None,
    purpose: Purpose = Purpose.BACKUP,
    root_name: str | None = None,
    allow_unpinned: bool = False,
    skipped_out: list[dict[str, str]] | None = None,
    max_archive_bytes: int | None = None,
    scratch_dir: Path | None = None,
    backup_target: BackupTarget | None = None,
    install_id: str | None = None,
) -> Path:
    """Stage the data home into a temporary tree and publish it as one tarball.

    Either produces a finished archive or raises; the caller turns a
    :class:`kiro_crew.pinned_fs.PinnedPathRefusal` into an exit code.

    *selected* (default: every component) and *purpose* are resolved by the caller, so no
    policy is decided here. Staging is per-component, so ``--components memory`` is a
    complete memory backup.

    *skipped_out*, when given, is extended with the records written to ``MANIFEST.json``'s
    ``skipped``, so the caller knows whether anything was omitted.

    *name* names the TARBALL and *root_name* (default *name*) the directory inside it: a
    selective bundle marks only the inner directory, because ``--list``, pruning and
    ``--keep`` glob ``kirocrew-snapshot-*.tar.gz``.

    *max_archive_bytes* is the bound ``kirocrew restore`` applies (default
    ``_MAX_ARCHIVE_BYTES``). The staged tree is checked before the tarball exists, so an
    unrestorable bundle is never published (:class:`_ArchiveTooLarge`, nothing written).

    *scratch_dir* is where the staging tree is made (`snapshot_scratch.scratch_tree`); by
    default its own directory under the masked staging root.

    *backup_target*, when given, uploads the tarball bytes to the target as a pack instead
    of writing to *out*. The local tarball path is still returned but may not exist on disk
    when a target is used. *install_id* is required when *backup_target* is given.
    """
    facade = _facade()
    arcname = root_name or name
    if selected is None:
        selected = list(COMPONENTS)
    # Decided once, BEFORE staging: core files alone must also consult the opt-in, and
    # the manifest's "staging" value then describes the whole archive.
    pinned = facade._staging_is_pinned(allow_unpinned=allow_unpinned, what="data home")

    # Every skip is recorded in the manifest, not just printed, so a partial archive says
    # so. Paths are relative to the data home, keeping the machine's layout out of it.
    skipped: list[dict[str, str]] = []

    def _record_skip(reason: str, path: str) -> None:
        try:
            rel = Path(path).relative_to(mc).as_posix()
        except ValueError:
            rel = Path(path).name
        skipped.append({"reason": reason, "path": rel})
        facade._report_skip(reason, path)

    # The tree holds every selected file in the clear, so it is made where no sandbox can
    # read it, on the data home's disk rather than a tmpfs /tmp (`snapshot_scratch`).
    with scratch_tree("snapshot-", scratch_dir) as work:
        stage = work / arcname
        # Always created, so an empty selection still gets its manifest. Only the ROOT:
        # the staging primitive creates each tree and refuses one that already exists.
        stage.mkdir(parents=True, exist_ok=True)

        # Core files, through the pinned primitive, not shutil.copy2: copy2 turns a
        # hardlink into plain bytes the tar screen cannot reject. Where possible each file
        # is opened relative to one data-home descriptor, so a swapped ancestor cannot
        # redirect the read (O_NOFOLLOW covers only the final name).
        mc_fd = pinned_fs.open_dir_pinned(mc, what="data home") if pinned else None
        try:
            for comp in selected:
                for f in COMPONENTS[comp].files:
                    # Where the file is READ from: a home whose cron store could not be
                    # moved still holds the jobs at the old location. Staged under ``f``.
                    read_as = component_source(mc, f)
                    src = mc / read_as
                    if mc_fd is not None:
                        # Stat through mc_fd: a link or junction is not S_ISREG, and no
                        # name is left for a swap to redirect. An absent file is not an
                        # omission; only one that exists and is not regular is recorded.
                        live_st = pinned_fs.stat_at(mc_fd, read_as)
                        if live_st is None:
                            continue
                        if not _stat.S_ISREG(live_st.st_mode):
                            _record_skip(pinned_fs.SKIP_NOT_REGULAR, str(src))
                            continue
                    else:
                        if not src.is_file():
                            continue
                        # Fallback without a descriptor: `is_file()` and `os.open` follow
                        # links, so screen explicitly; `is_reparse_point` also catches a
                        # Windows junction, which `islink` misses.
                        if pinned_fs.is_reparse_point(src):
                            _record_skip(pinned_fs.SKIP_SYMLINK, str(src))
                            continue
                    dest = stage / f
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    if f.endswith(".db"):
                        # The same hardened copy as the tree pass (verified chain, `mode=ro`,
                        # "not a database" vs "unreadable"). SQLite takes only a path, so the
                        # helper's chain check covers the ancestors. `require_database=True`
                        # makes any failure a raise: a success here must never let `--keep`
                        # prune the last good archive for an unrestorable one.
                        _copy_database_consistently(
                            src,
                            dest,
                            root=mc,
                            rel_parts=PurePosixPath(f).parts,
                            require_database=True,
                        )
                    else:

                        def stage_file() -> bytes | None:
                            if f == "mcp.json":
                                dest.unlink(missing_ok=True)
                            copied = pinned_fs.copy_file_pinned(
                                str(src),
                                str(dest),
                                dir_fd=mc_fd,
                                name=read_as if mc_fd is not None else None,
                                on_skip=_record_skip,
                            )
                            return dest.read_bytes() if copied and f == "mcp.json" else None

                        read_settled(src, stage_file)
        finally:
            if mc_fd is not None:
                os.close(mc_fd)
        # The staged copy, never the live file: the bell keeps every note.
        staged_notes = stage / "notifications.jsonl"
        if staged_notes.is_file():
            staged_notes.write_bytes(without_restricted_notes(staged_notes.read_bytes()))
        name_crons_for_archive(stage)

        # Trees. Selections overlap (`memory` names workspace/memory, `workspace` the whole
        # tree), so a tree covered by an ANCESTOR in the selection is dropped: the staging
        # primitive refuses a destination that already exists in a tree it created.
        wanted_trees: list[tuple[str, str]] = []
        # Said here and nowhere else: the size estimate lists the same trees silently.
        app_data_left_out: list[tuple[str, bool]] = []
        for comp in selected:
            for tree in _staged_trees(mc, comp, left_out=app_data_left_out):
                # An unsafe root FAILS the snapshot rather than being skipped: a manifest
                # declaring a component whose tree is missing is worse than no backup.
                # safe_tree_root returns None only for an unsafe or unresolvable root, not
                # for an absent one, so a fresh data home passes.
                if safe_tree_root(mc / tree, what="component root", home=mc) is None:
                    # A named workspace kept on another disk behind a link is a supported
                    # placement too, so it is left out the same way `members/` is.
                    linkable = tree in _LINKABLE_TREE_ROOTS or comp in (NAMED_WORKSPACES, APP_DATA)
                    if linkable and platform_compat.is_link_or_junction(mc / tree):
                        # A supported setup, not an unsafe one: recorded in the manifest
                        # as a missing component and left out, so the backup is still
                        # written and retention keeps the last bundle that holds it.
                        _record_skip(SKIP_LINKED_TREE_ROOT, str(mc / tree))
                        continue
                    raise UnsafeComponentRoot(
                        f"component {comp!r} names the tree {tree!r}, which does not "
                        f"resolve inside the data home. Refusing to write a bundle that "
                        f"would claim to contain {comp!r} without it -- inspect that path "
                        f"(it is usually a symlink) and re-run."
                    )
                wanted_trees.append((comp, tree))
        _report_app_data_left_out(app_data_left_out)
        covered = {t for _, t in wanted_trees}
        staged_trees = [
            (comp, tree)
            for comp, tree in wanted_trees
            if not any(
                other != tree and PurePosixPath(tree).is_relative_to(PurePosixPath(other))
                for other in covered
            )
        ]
        # Kiro Crew's sandbox masks every crew-hidden leaf from the processes it confines (a
        # scheduled command cron, an agent's shell): Linux binds an empty stand-in over it
        # and macOS denies the read. Staging that view would ship an empty tree as if it
        # were the operator's, or record it as merely unreadable, so a masked tree is not
        # read at all and its own reason says why it is missing.
        masked = (
            [PurePosixPath(leaf) for leaf in _CREW_HIDDEN_LEAVES]
            if sandbox_launch_mark.launched_in_sandbox()
            else []
        )
        for comp, tree in staged_trees:
            src_dir = mc / tree
            dst_dir = stage / tree
            tree_path = PurePosixPath(tree)
            if any(tree_path == leaf or leaf in tree_path.parents for leaf in masked):
                _record_skip(pinned_fs.SKIP_MASKED_BY_SANDBOX, str(src_dir))
                continue
            # Explicit stat: `Path.is_dir()` answers False for an unreachable root too, which
            # would drop the whole tree with nothing in `skipped` and let `--keep` prune the
            # last complete archive. `safe_tree_root`'s `resolve(strict=False)` does not
            # raise on a refusal, so it does not catch this.
            try:
                root_st: os.stat_result | None = os.stat(src_dir)
            except PermissionError:
                _record_skip(pinned_fs.SKIP_UNREADABLE_ENTRY, str(src_dir))
                continue
            except FileNotFoundError:
                # ONLY absent is ordinary. EIO, ESTALE, ENOTCONN, ENOTDIR propagate: hiding
                # them would drop the tree silently, as above. The estimate raises the same.
                root_st = None
            if root_st is None or not _stat.S_ISDIR(root_st.st_mode):
                continue
            dst_dir.parent.mkdir(parents=True, exist_ok=True)
            with ExitStack() as admission:
                if tree == MEMORY_STORES_DIR_NAME:
                    # The manifest copy and database backup must see the same generation.
                    admission.enter_context(hold_stores_for_read(src_dir))
                facade._copytree_safe(
                    src_dir,
                    dst_dir,
                    allow_unpinned=allow_unpinned,
                    on_skip=_record_skip,
                    ignore=_staging_ignore(tree, src_dir),
                    # `_record_skip` puts every one of these in MANIFEST.json, which
                    # is what makes tolerating them honest rather than silent.
                    skip_unreadable=True,
                )
                # Include WAL-resident rows through SQLite's backup API, without copying
                # sidecars that belong to the live database rather than this snapshot.
                facade._restage_databases(src_dir, dst_dir, bundle_root=stage, on_skip=_record_skip)

        # Manifest
        held = _count_bundle_trees(stage)
        # Recorded so a reader can tell how the archive was built. "unpinned" means
        # the trees were walked by name, which an ancestor swap during staging could
        # have redirected. Someone deciding whether to trust this archive needs that
        # on the record rather than in the memory of whoever ran the command.
        staging_mode = "pinned" if pinned else "unpinned"
        manifest = {
            "version": MANIFEST_VERSION,
            "created_at": facade.datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "hostname": socket.gethostname(),
            "user": _caller_name(),
            "kirocrew_dir": str(mc),
            "purpose": purpose.value,
            # Which components rode, and what each declared about credential material.
            # A reader of the bundle can answer "is this safe to hand to someone"
            # from the manifest instead of inferring it from the file list.
            "components": {c: COMPONENTS[c].policy.value for c in selected},
            "staging": staging_mode,
            "skipped": skipped,
            "contents": {
                "memory_db": _fsize(stage / "memory.db"),
                "memory_index_db": _fsize(stage / "memory_index.db"),
                "crons_json": _fsize(stage / "crons.json"),
                "config_json": _fsize(stage / "config.json"),
                "notifications_jsonl": _fsize(stage / "notifications.jsonl"),
                **held,
            },
        }
        (stage / "MANIFEST.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        if skipped_out is not None:
            # Taken from the same list the manifest just recorded, at the same point, so
            # the bundle and the caller cannot disagree about what was omitted.
            skipped_out.extend(skipped)
        if staging_mode == "unpinned":
            print(
                "⚠️  Staged by path name (--allow-unpinned-staging): this platform "
                "cannot pin a directory by descriptor, so an ancestor swapped during "
                "staging could have redirected a copy. Recorded in MANIFEST.json."
            )

        # Held to the restore bound BEFORE the tarball exists, so no compression pass is
        # spent and no unrestorable file lands where `--keep` and restore look.
        _refuse_oversized_tree(stage, max_bytes=max_archive_bytes)

        # Output path for the tarball
        outfile = out / f"{name}.tar.gz"

        # Determine target type early to choose write strategy.
        # When backup_target is None, create a LocalDirectoryBackupTarget as
        # the default so direct callers of _build_snapshot (tests, native staging) work.
        from kiro_crew.backup_target_local import LocalDirectoryBackupTarget

        if backup_target is None:
            backup_target = LocalDirectoryBackupTarget(out, archive_name=name)

        is_local = isinstance(backup_target, LocalDirectoryBackupTarget)

        if is_local:
            # LOCAL TARGET: Stream directly to disk (same as base, no memory overhead).
            # The BackupTarget protocol methods (create_set, begin_run, etc.) are no-ops
            # for local writes; the actual file write uses the same atomic write as before.
            mkdirs_owner_only(out)
            tmp_tar = outfile.with_suffix(".tar.gz.tmp")
            raw = open(tmp_tar, "xb", opener=owner_only_opener)
            try:
                with tarfile.open(fileobj=raw, mode="w:gz") as tar:
                    tar.add(str(stage), arcname=arcname, filter=_data_filter)
                raw.close()
                # Lock the archive down BEFORE it is published: it can hold sel_hmac.key.
                platform_compat.restrict_to_owner(str(tmp_tar))
                # Atomic rename (retries Windows sharing violations).
                replace_with_retry(tmp_tar, outfile)
            except BaseException:
                tmp_tar.unlink(missing_ok=True)
                raise
        else:
            # REMOTE TARGET: Build tarball in memory for upload.
            # Remote target requires install_id.
            if install_id is None:
                raise ValueError("install_id is required for remote backup targets")

            # Generate tarball data into memory
            tar_buffer = io.BytesIO()
            with tarfile.open(fileobj=tar_buffer, mode="w:gz") as tar:
                tar.add(str(stage), arcname=arcname, filter=_data_filter)
            tarball_data = tar_buffer.getvalue()
            tarball_sha = hashlib.sha256(tarball_data).hexdigest()

            # Check redaction and prepare redacted copy if needed.
            from kiro_crew.snapshot import RedactionFailed, prepare_redacted_copy

            # Write temp tarball for redaction check into the work directory.
            with scratch_tree("redact-", work) as redact_workdir:
                tmp_for_redact = redact_workdir / "archive-for-redact.tar.gz"
                try:
                    # Create with xb + owner_only_opener so no other account can read it
                    raw = open(tmp_for_redact, "xb", opener=owner_only_opener)
                    try:
                        raw.write(tarball_data)
                    finally:
                        raw.close()
                    # Belt and suspenders: restrict again before external code touches it
                    platform_compat.restrict_to_owner(str(tmp_for_redact))
                    redacted = prepare_redacted_copy(tmp_for_redact, redact_workdir, list(selected))
                    if redacted is not None:
                        # Use redacted data for upload
                        tarball_data = redacted.read_bytes()
                        tarball_sha = hashlib.sha256(tarball_data).hexdigest()
                except RedactionFailed:
                    raise
                finally:
                    tmp_for_redact.unlink(missing_ok=True)

            # Use a synthetic install_id for local targets (they don't need a real one)
            effective_install_id = install_id or "local"

            # F7 fix: Use full install_id in label to avoid collisions.
            set_result = backup_target.create_set(
                effective_install_id, f"kirocrew-{effective_install_id}"
            )
            set_id = set_result["setId"]

            # F3 fix: Read the set's current head to pass as if_head for compare-and-set.
            sets_info = backup_target.list_sets()
            current_head: str | None = None
            for s in sets_info.get("sets", []):
                if s.get("setId") == set_id:
                    current_head = s.get("headRunId")
                    break

            # Begin a run.
            run_result = backup_target.begin_run(
                set_id, install_id=effective_install_id, base_run_id=current_head
            )
            run_id = run_result["runId"]

            # F4 fix: Split large archives into bounded packs.
            MAX_PACK_BYTES = 48 * 1024 * 1024
            pack_shas: list[str] = []

            if len(tarball_data) <= MAX_PACK_BYTES:
                # Small archive: upload as single pack
                upload_result = backup_target.create_pack_upload(
                    set_id, run_id, tarball_sha, len(tarball_data)
                )
                if not upload_result.get("exists"):
                    _upload_with_retry(backup_target, upload_result["uploadId"], tarball_data)
                pack_shas.append(tarball_sha)
            else:
                # Large archive: split into chunks
                offset = 0
                while offset < len(tarball_data):
                    chunk = tarball_data[offset : offset + MAX_PACK_BYTES]
                    chunk_sha = hashlib.sha256(chunk).hexdigest()
                    upload_result = backup_target.create_pack_upload(
                        set_id, run_id, chunk_sha, len(chunk)
                    )
                    if not upload_result.get("exists"):
                        _upload_with_retry(backup_target, upload_result["uploadId"], chunk)
                    pack_shas.append(chunk_sha)
                    offset += MAX_PACK_BYTES

            # Create and commit manifest with pack list.
            manifest_upload_data = json.dumps(
                {
                    "tarball_sha256": tarball_sha,
                    "manifest": manifest,
                    "packs": pack_shas,
                }
            ).encode()
            manifest_sha = hashlib.sha256(manifest_upload_data).hexdigest()
            manifest_upload = backup_target.create_manifest_upload(
                set_id, run_id, manifest_sha, len(manifest_upload_data)
            )
            backup_target.put_upload(manifest_upload["uploadId"], manifest_upload_data)

            # Commit with the current head for compare-and-set.
            backup_target.commit_run(
                set_id,
                run_id,
                manifest_sha256=manifest_sha,
                manifest_upload_id=manifest_upload["uploadId"],
                if_head=current_head,
            )

    return outfile


def _upload_with_retry(
    backup_target: BackupTarget, upload_id: str, data: bytes, max_retries: int = 5
) -> None:
    """Upload data with retry on rate limit errors (F6 fix).

    Applies bounded backoff on 429 rate refusals. Quota stops (daily/total)
    propagate immediately as BackupTargetError.
    """
    import time

    from kiro_crew.backup_target import (
        RATE_BACKOFF_SECONDS,
        BackupTargetError,
        classify_429,
    )

    for attempt in range(max_retries + 1):
        try:
            backup_target.put_upload(upload_id, data)
            backup_target.finalize_upload(upload_id)
            return
        except BackupTargetError as e:
            if e.status != 429:
                raise
            kind = classify_429(str(e))
            if kind in ("daily", "total", "item"):
                # Quota exhausted: propagate immediately with clear message
                raise
            # Rate limit: retry with backoff
            if attempt >= len(RATE_BACKOFF_SECONDS):
                raise
            time.sleep(RATE_BACKOFF_SECONDS[attempt])
