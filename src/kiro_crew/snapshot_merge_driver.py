"""The ``--mode merge`` driver: import a bundle into a live data home, component by component.

:func:`_do_merge` runs once :func:`kiro_crew.snapshot.restore_main` has extracted and screened
the bundle. It refuses an unsafe destination root and a platform that cannot pin before
anything is written, then merges each selected component through the algorithms in
:mod:`kiro_crew.snapshot_merge`, and names each component it leaves to ``--mode replace``.
:func:`_copy_notifications` installs a bundle's notification records where the live home
has none; its docstring records why a platform without ``O_NOFOLLOW`` refuses rather than
falling back. The helpers a test replaces on :mod:`kiro_crew.snapshot` are read through it
when used (:func:`kiro_crew.snapshot_components._facade`), so a patch there reaches the
calls here.
"""

from __future__ import annotations

import filecmp
import functools
import os
from pathlib import Path

from kiro_crew import pinned_fs
from kiro_crew.memory_stores import MEMORY_STORES_DIR_NAME
from kiro_crew.skill_usage import SKILL_USAGE_FILENAME, merge_ledger_file
from kiro_crew.snapshot_archive import _safe_name
from kiro_crew.snapshot_components import (
    _CONFIG_SETTINGS_DOCUMENTS,
    _LOCKED_DOCUMENT_TREES,
    _MERGE_NEVER_INSTALLS_FILES,
    _REPLACE_ONLY_COMPONENTS,
    _WHOLE_TREE_COMPONENTS,
    COMPONENTS,
    CORE_FILES,
    CRONS_HOME_FILE,
    SETTINGS_PICK_FILES,
    ComponentRefused,
    UnsafeComponentRoot,
    _facade,
    _want,
    component_trees,
    safe_tree_root,
)
from kiro_crew.snapshot_merge import (
    NotificationCopyUnsupported,
    _copy_locked,
    _copy_tree_no_overwrite,
    _core_file_not_installed,
    _install_core_file_if_absent,
    _install_notifications,
    _merge_crons,
    _merge_memory,
    _merge_notifications,
    _report_unmerged_databases,
    _serialise_with_notification_writes,
)
from kiro_crew.snapshot_restore import (
    _endorse_restored,
    _install_locked_document,
    _lock_down_restored,
)


def _copy_notifications(src_path: Path, dst_path: Path) -> None:
    """Install the snapshot's notification records, ordered against the live writer.

    The body runs on the dashboard's notification worker when one exists, so a row the
    gateway delivers mid-restore cannot be ordered ahead of the archive's and dropped by
    the reader's positional cap (see :func:`_serialise_with_notification_writes`). A
    restore briefly blocks notification writes; a lost notification is silent.

    Refuses LOUDLY, before anything is opened, where ``O_NOFOLLOW`` does not exist. A
    by-name reparse-point check then a by-name open is a window a concurrent agent can
    time, and ``fstat``'s ``S_ISREG`` passes a reparse point to a regular ``.env``. The
    repo already declines a ctypes ``CreateFileW`` walk (``eval/bench/safepath.py``,
    ``skill_trust.py``). Refusing only loses notification history, which stays in the
    snapshot; falling back could install attacker-chosen bytes.
    """
    if not getattr(os, "O_NOFOLLOW", 0):
        raise NotificationCopyUnsupported(
            f"this platform ({os.name}) has no O_NOFOLLOW, so the notification source "
            "cannot be opened with any guarantee that the name checked is the file "
            "read -- a by-name reparse-point check followed by a by-name open is a "
            "window a concurrent writer chooses the timing of, and fstat's S_ISREG "
            "does not close it because a reparse point to a regular file passes it. "
            "Refusing rather than importing bytes that may not be the archive's: "
            f"{_safe_name(src_path)} was NOT imported and remains in the snapshot"
        )
    _serialise_with_notification_writes(lambda: _install_notifications(src_path, dst_path))


def _do_merge(
    snap: Path, mc: Path, components: list[str] | None, *, allow_unpinned: bool = False
) -> None:
    facade = _facade()
    # BOTH restore modes refuse an unsafe destination tree root up front: a merge that
    # silently skips a tree would report an import that did not happen.
    # REPLACE ONLY components: an artifact is a directory whose files describe each other,
    # so a per-file no-overwrite merge would mix generations. Refused when that is all the
    # operator asked for, skipped with a notice otherwise.
    replace_only = [c for c in _REPLACE_ONLY_COMPONENTS if _want(components, c)]
    if replace_only and components is not None and not set(components) - set(replace_only):
        raise ComponentRefused(
            f"component(s) {', '.join(replace_only)} are restored with --mode replace "
            "only; re-run with that mode."
        )
    # Scoped to the components this MODE writes. Refusing over a replace-only root aborts
    # an import that never reaches it -- a home keeping `uploads/` on another disk behind a
    # link could not merge its memory at all. Never narrows to nothing: a selection of only
    # those was refused above.
    merged_components = [
        c for c in COMPONENTS if _want(components, c) and c not in _REPLACE_ONLY_COMPONENTS
    ]
    facade._refuse_unsafe_destination_roots(mc, merged_components)
    # Asked once, at entry, BEFORE any mutation. The core-file copies below run before
    # any tree call, so gating inside the tree helpers would let a merge on a platform that
    # cannot pin write memory.db, crons.json and the security files first and only then
    # meet the refusal -- either redirecting those writes through a planted link, or
    # aborting with the restore already half applied. The snapshot side gates the same
    # way, at entry.
    facade._staging_is_pinned(allow_unpinned=allow_unpinned, what="merge restore")
    print("🔀 Merge mode — importing...")

    if _want(components, "memory") and (snap / "memory.db").is_file():
        memory_ok = True
        if not (mc / "memory.db").is_file():
            # Pinned, not copy2: see `_install_core_file_if_absent`. The index is
            # only installed beside a memory.db this call installed.
            if _install_core_file_if_absent(snap / "memory.db", mc / "memory.db"):
                if (snap / "memory_index.db").is_file() and not _install_core_file_if_absent(
                    snap / "memory_index.db", mc / "memory_index.db"
                ):
                    # The index is never overwritten, so a leftover one does not
                    # match the memory.db just installed: search misses its rows
                    # until the index is rebuilt.
                    print(f"  ↩️  {_core_file_not_installed(mc / 'memory_index.db', index=True)}")
                print("  Memory: copied (no existing memory.db)")
            else:
                print(f"  ↩️  {_core_file_not_installed(mc / 'memory.db')}")
                memory_ok = False
        else:
            # A refused merge imported nothing, so it must not print the success tick.
            memory_ok = _merge_memory(snap / "memory.db", mc / "memory.db")
        if memory_ok:
            print("  ✅ memory")

    # The markdown half of memory (preferences, projects, history, knowledge). Named
    # by the memory component so restoring memory does not require the whole
    # workspace; no-overwrite so a merge never clobbers newer local files.
    if _want(components, "memory"):
        for tree in COMPONENTS["memory"].trees:
            sd = snap / tree
            if sd.is_dir():
                dd = mc / tree
                # RE-CHECKED after the pre-flight: `workspace` swapped for a link mid-run
                # would make `mkdir(parents=True)` and the copy write outside the data home,
                # and per-file screens do not check ancestors. Merge is additive, so
                # stopping here destroys nothing.
                if safe_tree_root(dd, what="destination root", home=mc) is None:
                    raise UnsafeComponentRoot(
                        f"memory:{tree} stopped resolving inside the data home after the "
                        "pre-flight check passed. A path that was safe moments ago and is "
                        "not now was replaced mid-run (usually a symlink); merging past it "
                        "would write this component outside the data home."
                    )
                if tree == MEMORY_STORES_DIR_NAME:
                    kept, _added = facade._merge_named_stores(sd, dd, allow_unpinned=allow_unpinned)
                    for store in kept:
                        print(
                            f"  ↩️  {tree}/{_safe_name(store)}: kept the existing store; "
                            "the bundle's copy was NOT merged into it. "
                            "To take the bundle's copy instead, use --mode replace."
                        )
                    continue
                dd.mkdir(parents=True, exist_ok=True)
                _report_unmerged_databases(sd, dd, tree)
                _copy_tree_no_overwrite(sd, dd, allow_unpinned=allow_unpinned)

    if _want(components, "crons"):
        sc, dc = snap / CRONS_HOME_FILE, mc / CRONS_HOME_FILE
        crons_ok = True
        if sc.is_file():
            dc.parent.mkdir(exist_ok=True)  # the store's own directory, on a fresh home
            if dc.is_file():
                crons_ok = _merge_crons(sc, dc)
            elif _install_core_file_if_absent(sc, dc):
                print("  Crons: copied (no existing crons)")
            else:
                print(f"  ↩️  {_core_file_not_installed(dc)}")
                crons_ok = False
        if crons_ok:
            print("  ✅ crons")
        else:
            print("  ⚠️  crons: merge skipped (see warning above) — no jobs imported")

    if _want(components, "config"):
        # Merge never overwrites, and for this component that usually means NOTHING is
        # restored: every running install already has a config.json. So each bundle file
        # kept that way is named, the way a kept named store is, and the tick is printed
        # only when no bundle file was left behind -- a bare "✅ config" over a restore
        # that took none of the bundle's settings read as "my settings came back".
        kept_config: list[str] = []
        for f in CORE_FILES["config"]:
            s, d = snap / f, mc / f
            if not s.is_file():
                continue
            if os.path.lexists(d) and (d.is_symlink() or not d.is_file()):
                # A link, directory or other non-file at the name: not a settings file
                # to keep, and not a name to write through or read from. Refused BEFORE
                # the comparison below, which would otherwise read a linked target --
                # possibly a credential file outside the data home. Left as it is.
                kept_config.append(f)
                print(f"  ↩️  {f}: not restored; the existing entry is not a regular file.")
                continue
            if d.is_file() and filecmp.cmp(s, d, shallow=False):
                continue  # the same bytes: nothing of the bundle's was left behind
            if f in COMPONENTS["config"].host_local:
                # This host's own runtime state, never installed, even when missing here.
                # Not a setting, so not reported as one kept (the old silent skip).
                continue
            if f in _MERGE_NEVER_INSTALLS_FILES and not d.is_file():
                # Never installed by a merge: the overlay outranks config.json at load, so
                # a bundle's copy dropped in raw would set every key it names -- sandbox,
                # approval, channel tokens -- past the receiving install's own config.json
                # with none of the dashboard Merge's filtering. Replace takes it.
                kept_config.append(f)
                print(
                    f"  ↩️  {f}: not applied; a merge never installs the bundle's config "
                    "overlay, which would outrank this install's config.json. To take it, "
                    "re-run with --mode replace --components config --include-config."
                )
                continue
            if not os.path.lexists(d):
                # Missing means NOTHING at the name -- `is_file()` is also false for a
                # dangling link, which `shutil.copy2` would follow and so write the
                # bundle's file wherever it points, outside the data home. The pinned
                # copy creates the destination O_CREAT|O_EXCL|O_NOFOLLOW, so a link
                # planted after this check is refused too, never followed.
                if pinned_fs.copy_file_pinned(
                    str(s), str(d), skip_existing=True, on_skip=facade._report_skip
                ):
                    _lock_down_restored(d, "config")
                    # The owner's restore takes effect, not held as pending.
                    _endorse_restored(d, functools.partial(Path.read_bytes, s))
                    print(f"  {f}: restored (was missing)")
                continue
            if f not in _CONFIG_SETTINGS_DOCUMENTS:
                # Host runtime state (`session_map.json`, the project and workspace
                # pointers), not a setting: this host's copy is the right one, and a
                # replace would install the source host's paths, which need not exist.
                continue
            kept_config.append(f)
            # Only the documents a Replace holds back need the pick; a plain Replace
            # installs the rest.
            pick = " --include-config" if f in SETTINGS_PICK_FILES else ""
            print(
                f"  ↩️  {f}: kept the existing file; the bundle's copy was NOT merged "
                "into it. To take the bundle's settings instead, re-run with "
                f"--mode replace --components config{pick}."
            )
        if not kept_config:
            print("  ✅ config")

    if _want(components, "notifications"):
        sn, dn = snap / "notifications.jsonl", mc / "notifications.jsonl"
        notifications_ok = True
        if sn.is_file():
            if dn.is_file():
                # A platform that cannot pin raises NotificationCopyUnsupported
                # from inside the merge, exactly as the copy branch does below --
                # skip that one component loudly and let the rest proceed. A
                # link/FIFO/hardlink refusal on a capable platform is a different
                # class: it raises OSError and aborts, because that is a bad or
                # hostile source, not a platform that cannot do the work.
                try:
                    _merge_notifications(sn, dn)
                except NotificationCopyUnsupported as exc:
                    print(f"  ⚠️  Notifications: SKIPPED -- {exc}")
                    notifications_ok = False
            else:
                # Not `copy2`: a byte-exact copy installs records the live file's
                # own reader refuses, and that reader loses the whole file to one
                # of them. Same abort posture as the merge branch above.
                #
                # The platform refusal is NOT that abort: it says this platform can
                # never do this safely, not that this archive is bad, so it skips one
                # component loudly and lets the rest of the restore proceed. Reported
                # rather than swallowed -- a silent skip is the bug class being fixed.
                try:
                    _copy_notifications(sn, dn)
                    print("  Notifications: copied")
                except NotificationCopyUnsupported as exc:
                    print(f"  ⚠️  Notifications: SKIPPED -- {exc}")
                    notifications_ok = False
        # A skipped component must never report a success tick, exactly as the
        # crons branch gates its own tick on `crons_ok` above.
        if notifications_ok:
            print("  ✅ notifications")

    if _want(components, "dashboard"):
        # Installed only where this install has none: these are this install's own
        # folders and tags, which a merge never overwrites.
        dashboard_ok = True
        for f in CORE_FILES["dashboard"]:
            s, d = snap / f, mc / f
            if not s.is_file():
                continue
            if d.is_file() and filecmp.cmp(s, d, shallow=False):
                continue
            if not os.path.lexists(d) and _install_core_file_if_absent(s, d):
                print(f"  {f}: restored (was missing)")
            elif os.path.lexists(d) and d.is_file() and not d.is_symlink():
                print(
                    f"  ↩  {f}: kept the existing file. To take the bundle's instead, "
                    "re-run with --mode replace --components dashboard."
                )
            else:
                dashboard_ok = False
                print(f"  ↩  {_core_file_not_installed(d)}")
        if dashboard_ok:
            print("  ✅ dashboard")

    if _want(components, "security"):
        for f in CORE_FILES["security"]:
            s, d = snap / f, mc / f
            if s.is_file() and not d.is_file():
                if _copy_locked(s, d):
                    print(f"  {f}: restored (was missing)")
        print("  ✅ security")

    merged: bool | None = True  # False: skill-usage.json was left as it was, so no tick
    if _want(components, "skills") and (snap / SKILL_USAGE_FILENAME).is_file():
        # Merged per skill, not copied where absent; a bundle without one leaves the live file.
        d = mc / SKILL_USAGE_FILENAME
        name = _safe_name(d.name)
        if os.path.lexists(d) and (d.is_symlink() or not d.is_file()):
            merged = False
            print(f"  ↩️  {name}: not restored; the existing entry is not a regular file.")
        elif (merged := merge_ledger_file(d, snap / SKILL_USAGE_FILENAME)) is None:
            print(f"  ↩️  {name}: not merged; the bundle's copy holds no readable use.")
        elif not merged:
            print(f"  ⚠️  {name}: not merged; could not lock, read or write this home's copy.")

    for comp in _WHOLE_TREE_COMPONENTS:
        # A component with no trees this run (`named-workspaces` in a bundle without it)
        # has nothing to merge and reports nothing.
        if not _want(components, comp) or not component_trees(comp):
            continue
        if comp in _REPLACE_ONLY_COMPONENTS:
            # Named, not passed over in silence, and BEFORE the tick below so a component
            # this run did not import never reports one.
            print(
                f"  ⚠️  {comp}: SKIPPED -- restored with --mode replace only, which swaps "
                "the tree whole and keeps the previous one in the pre-restore backup."
            )
            continue
        for dirname in component_trees(comp):
            sd = snap / dirname
            if dirname in _LOCKED_DOCUMENT_TREES:
                if (snap / _LOCKED_DOCUMENT_TREES[dirname]).is_file():
                    _install_locked_document(dirname, snap, mc, only_if_absent=True)
                continue
            if sd.is_dir():
                dd = mc / dirname
                dd.mkdir(parents=True, exist_ok=True)
                _copy_tree_no_overwrite(sd, dd, allow_unpinned=allow_unpinned)
        print(f"  {'⚠️ ' if comp == 'skills' and merged is False else '✅'} {comp}")

    print("✅ Merge complete.")
