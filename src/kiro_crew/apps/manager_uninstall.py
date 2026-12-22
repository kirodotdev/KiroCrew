"""Uninstalling an app, and the execution grant it drops and puts back.

``uninstall_app`` and the ``agent.apps_trusted`` grant in ``config.json`` it removes
(``_drop_trust_grant``), checks (``trust_grant_removal_blocked``) and restores when the
uninstall fails with the app still installed (``_restore_trust_grant``).

Part of the ``kiro_crew.apps.manager`` family: callers and tests reach every name here
as ``kiro_crew.apps.manager.<name>``, and a patch there reaches this module too
(:mod:`kiro_crew._facade_mirror`). This module never imports the facade.
"""

from __future__ import annotations

import contextlib
import errno
import json
import logging
import os
import shutil
import stat
from pathlib import Path

from kiro_crew import platform_compat
from kiro_crew.apps import (
    agent_readonly_dirs,
    credential_masks,
    protected_app_state,
)
from kiro_crew.apps.builtin_fold import carry_folded_switch
from kiro_crew.apps.host_exec_grants import revoke_host_exec
from kiro_crew.apps.manager_builtins import (
    folded_switch_state,
    invalidate_orphan_cache,
    migrated_builtin_cleanup_applies,
)
from kiro_crew.apps.manager_records import (
    INSTALLED_META_FILENAME,
    AppResult,
    InstalledApp,
    _import_app_tree_grants,
    _read_installed,
    app_dir,
    hold_app_record_lock,
    holds_app_record_locks,
    refresh_app_config_keys,
)
from kiro_crew.apps.manager_tree import (
    _DEPS_STAGING_SWEEP_RE,
    _check_path_safety,
    _is_generated_deps_artifact_name,
    _remove_any_shape,
)
from kiro_crew.apps.worker_auto_approve import revoke_app as revoke_worker_auto_approve
from kiro_crew.atomic_write import rename_with_retry
from kiro_crew.config.loader import (  # noqa: F401 - read_config_text: served by the apps.manager facade
    ConfigReadError,
    config_local_path,
    config_path,
    read_config_text,
    read_endorsed_config_text,
    update_config_locked,
)
from kiro_crew.sel import sel

logger = logging.getLogger("kiro_crew.apps.manager")


_UNINSTALL_RETRY_HINT = (
    "Stop the app's backend or close the program using that file, then uninstall again"
)
_APP_DELETE_USES_DIR_FD = platform_compat.IS_POSIX


def _app_entry_exists_at(fd: int, name: str) -> bool:
    """Whether *name* still exists in the pinned app directory."""
    try:
        os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return True


def _remove_posix_app_entry(fd: int, dest: Path, name: str, *, is_dir: bool) -> None:
    """Remove one app entry through *fd*, clearing read-only parents when needed."""
    failed: list[str] = []
    if is_dir:

        def _onexc(func, target: str, exc: BaseException) -> None:
            if getattr(exc, "errno", None) not in (errno.EACCES, errno.EPERM):
                failed.append(target)
                return
            platform_compat._clear_readonly_and_retry(
                func,
                target,
                exc,
                root=os.curdir,
                root_fd=fd,
                failed=failed,
            )

        shutil.rmtree(name, dir_fd=fd, onexc=_onexc)
    else:
        try:
            os.unlink(name, dir_fd=fd)
        except FileNotFoundError:
            return
        except OSError as exc:
            if exc.errno not in (errno.EACCES, errno.EPERM):
                raise
            platform_compat._clear_readonly_and_retry(
                os.unlink,
                name,
                exc,
                root=os.curdir,
                root_fd=fd,
                failed=failed,
            )
    if _app_entry_exists_at(fd, name):
        target = failed[0] if failed else name
        shown = dest / target
        raise PermissionError(errno.EACCES, f"cannot remove app entry {shown}", str(shown))


def _same_directory_at_path(dest: Path, expected: os.stat_result) -> bool:
    """Whether *dest* still names the real directory held by the caller."""
    try:
        current = os.lstat(dest)
    except OSError:
        return False
    return stat.S_ISDIR(current.st_mode) and (
        current.st_dev,
        current.st_ino,
    ) == (expected.st_dev, expected.st_ino)


def _rmtree_app_dir(dest: Path) -> None:
    """Remove the app tree, read-only entries included, and its ``installed.json`` last.

    Every entry but the record goes first, then the record with the folder, so an
    uninstall that stops partway leaves the app listed and a retry finds it. A
    folder that is a link or junction is unlinked alone, never traversed.

    On POSIX the app directory is opened with ``O_DIRECTORY | O_NOFOLLOW`` and
    checked against the directory selected by the caller. Child enumeration and
    removal stay relative to that descriptor, so replacing the app-root name cannot
    redirect deletion. On Windows the held-file retry keeps its path-based behavior;
    the directory pin prevents a rename there, and links or junctions are unlinked.

    An install copies its source's modes, so the tree can hold read-only entries:
    a folder without the write bit on POSIX, a file with the read-only attribute on
    Windows. The read-only clearing hook removes those entries. Whatever still stays
    on Windows goes through :func:`~kiro_crew.platform_compat.remove_with_retry`.
    It waits about three seconds for a file another process holds open, such as a
    backend still closing its ``backend.log``, and raises naming it. The dashboard
    route runs the uninstall in an executor, so the retry may sleep.
    """
    record = os.path.normcase(INSTALLED_META_FILENAME)
    if not _APP_DELETE_USES_DIR_FD:
        rest: list[tuple[str, bool]] = []
        if not platform_compat.is_link_or_junction(dest):
            with os.scandir(dest) as entries:
                rest = [
                    (entry.path, entry.is_dir(follow_symlinks=False))
                    for entry in entries
                    if os.path.normcase(entry.name) != record
                ]
        for path, is_dir in rest:
            if is_dir:
                platform_compat.rmtree_force(path, failures=[])
            else:
                try:
                    os.unlink(path)
                except OSError as exc:
                    platform_compat._clear_readonly_and_retry(os.unlink, path, exc, failed=[])
            if os.path.lexists(path):
                platform_compat.remove_with_retry(path, retry_hint=_UNINSTALL_RETRY_HINT)
        platform_compat.remove_with_retry(dest, retry_hint=_UNINSTALL_RETRY_HINT)
        return

    chosen = os.lstat(dest)
    if stat.S_ISLNK(chosen.st_mode):
        os.unlink(dest)
        return
    if not stat.S_ISDIR(chosen.st_mode):
        raise NotADirectoryError(errno.ENOTDIR, "app path is not a directory", str(dest))

    fd = platform_compat.pin_directory(dest)
    try:
        opened = os.fstat(fd)
        if (opened.st_dev, opened.st_ino) != (chosen.st_dev, chosen.st_ino):
            raise OSError(
                errno.EBUSY,
                "app directory changed before it could be pinned",
                str(dest),
            )
        with os.scandir(fd) as entries:
            rest_names = [
                (entry.name, entry.is_dir(follow_symlinks=False))
                for entry in entries
                if os.path.normcase(entry.name) != record
            ]
        for name, is_dir in rest_names:
            _remove_posix_app_entry(fd, dest, name, is_dir=is_dir)
        if not _same_directory_at_path(dest, opened):
            raise OSError(errno.EBUSY, "app directory was replaced during uninstall", str(dest))
        _remove_posix_app_entry(fd, dest, INSTALLED_META_FILENAME, is_dir=False)
        if not _same_directory_at_path(dest, opened):
            raise OSError(errno.EBUSY, "app directory was replaced during uninstall", str(dest))
    finally:
        os.close(fd)
    os.rmdir(dest)


# ---------------------------------------------------------------------------
# Uninstall
# ---------------------------------------------------------------------------


def _back_up_own_skills(name: str) -> tuple[Path, Path] | None:
    """Move the skills the app wrote for the person out of the catalog, into a backup.

    ``<skills>/<app>/user/`` (``apps/app_owned_skills.py``) is the person's text, so an
    uninstall keeps it under ``<skills>/.app-skill-backups/`` rather than deleting it;
    the dot folder is never walked by skill discovery. Runs before the uninstall
    commits, so an uninstalled app's skills never stay in the catalog: a failure here
    raises ``OSError`` and fails the uninstall, and a later failure puts them back
    (:func:`_restore_own_skills`). Returns the skills root and the backup, or ``None``.
    """
    from kiro_crew.apps import app_owned_skills
    from kiro_crew.apps.bridges import _skills_dir

    root = _skills_dir()
    moved = app_owned_skills.backup_and_remove(root, name, root / app_owned_skills.BACKUPS_DIR_NAME)
    return None if moved is None else (root, moved)


def _restore_own_skills(name: str, backup: tuple[Path, Path] | None) -> None:
    """Put the app's skills back after a failed uninstall; best-effort, logged."""
    if backup is None:
        return
    from kiro_crew.apps import app_owned_skills

    try:
        app_owned_skills.restore_backup(backup[0], name, backup[1])
    except OSError:
        logger.warning(
            "could not put back the skills app %s wrote; they are in %s",
            name,
            backup[1],
            exc_info=True,
        )


def _own_skills_backed_up(name: str, backup: tuple[Path, Path] | None) -> None:
    """After the commit: retire the moved candidates' notices and record the backup."""
    if backup is None:
        return
    from kiro_crew.apps import app_owned_skills

    logger.info("Backed up the skills app %s wrote to %s", name, backup[1])
    try:
        app_owned_skills.retire_backed_up_notices(name, backup[1])
        sel().log_tool_invocation(
            session_key="",
            agent="kirocrew",
            source="app_bridge",
            tool_name="backup_app_owned_skills",
            tool_kind="permission_change",
            outcome="completed",
            resources=f"app={name}",
        )
    except Exception:  # noqa: BLE001 - the uninstall committed; a report never undoes it
        logger.warning("could not report the backup of app %s's skills", name, exc_info=True)


@holds_app_record_locks
def uninstall_app(name: str, *, keep_data: bool = True, retired_builtin: bool = False) -> AppResult:
    """Uninstall an app while preserving its ``data/`` directory by default.

    Passing ``keep_data=False`` is the explicit purge action. Resource
    deregistration should be done before calling this.
    Built-in apps stay locked unless explicitly cleaning up an eligible retired builtin.
    """
    # Imported here, not at module level: the MCP listing imports this module and
    # its import budget has no room (test_mcp_listing_import_budget).
    from kiro_crew.apps import protected_app_ui

    if not _check_path_safety(name):
        return AppResult(ok=False, name=name, error=f"unsafe app name: {name!r}")
    # Held to the end, rollback included: a disable or enable in another process
    # waits, so a rollback never restores a disable record older than theirs.
    hold_app_record_lock(name)
    meta = _read_installed(name)
    if not meta:
        return AppResult(ok=False, name=name, error=f"app {name!r} is not installed")
    if retired_builtin and not migrated_builtin_cleanup_applies(name):
        return AppResult(
            ok=False, name=name, error="not a migrated builtin", error_code="not_orphaned"
        )
    if retired_builtin:
        # A folded app's record is the only copy of its on/off state; the boot
        # cleanup carries it the same way before retiring the record.
        try:
            carry_folded_switch(name, folded_switch_state(name, meta))
        except Exception as exc:  # noqa: BLE001
            return AppResult(
                ok=False,
                name=name,
                error=f"failed to save the setting that replaces this app: {exc}",
                error_code="io_error",
            )
    if meta.lifecycle == "locked" and not retired_builtin:
        return AppResult(
            ok=False,
            name=name,
            error=f"app {name!r} cannot be uninstalled (lifecycle=locked) — use disable instead",
        )
    # The uninstall count's labels, read now while the record still names the
    # version being removed. A retired-builtin cleanup is Crew's own removal, not
    # the person's, so it is not counted.
    counted = None if retired_builtin else _uninstall_labels(name)
    dest = app_dir(name)
    if not dest.is_dir():
        return AppResult(ok=False, name=name, error=f"app {name!r} is not installed")

    # Withdraw the execution grant FIRST, and abort the whole uninstall if it
    # cannot be withdrawn.
    #
    # Runtime admission is keyed on the app NAME, so one left behind can admit a
    # DIFFERENT app later installed under this name — in-process code execution
    # with no consent prompt, because the gate just sees a name it was told to
    # trust. New registry grants additionally bind their install repository, but
    # that does not make an orphaned runtime grant safe. Doing this AFTER the files
    # were deleted (as this did) produced a state
    # the user could not recover from: the app is gone, so there is nothing left to
    # uninstall and no retry that would clear the grant, while the name stays
    # armed. Ordering it first makes the failure retryable — nothing has been
    # destroyed, the user fixes the cause (typically an overlay-owned setting) and
    # runs uninstall again. Same reasoning as the revoke path, which runs teardown
    # before its config write for exactly this reason.
    # The owner's approvals and disable, kept outside the app's tree, are read
    # before anything is withdrawn: one that cannot be read refuses the uninstall
    # with every grant still in place. The one-time import runs first, so no
    # importer recreates the set after it is forgotten.
    try:
        _import_app_tree_grants()
        prior_records = protected_app_state.snapshot_app(name)
    except (OSError, ValueError) as exc:
        return AppResult(
            ok=False,
            name=name,
            error=f"not uninstalling {name!r}: its approved permissions could not be read ({exc})",
        )
    trust_dropped = False
    try:
        # The approved set goes first, so a removal that fails leaves the execution
        # grant untouched; the disable stays until the uninstall commits.
        protected_app_state.forget_grants(name)
        # Durable before anything is deleted, so its scripts stop being served
        # even if the copy itself cannot be removed later (``protected_app_ui``).
        # Refuses only while the protected copy is the one served: off, the
        # default, nothing reads the copy and the uninstall goes ahead as on main.
        try:
            protected_app_ui.withdraw(name)
        except (OSError, ValueError):
            if protected_app_ui.enabled():
                raise
            logger.warning("could not withdraw %r's UI script copy", name, exc_info=True)
        # Recorded BEFORE the withdrawal so a failed delete below can put back
        # exactly what was there — and only when there WAS something. Restoring a
        # grant the app never held would be granting, not restoring.
        had_grant = _has_trust_grant(name)
        granted_repository = _trust_grant_repository(name)
        granted_local = _trust_grant_local(name)
        _drop_trust_grant(name)
        trust_dropped = True
        # Drop any host-exec grant too, for the same name-reuse reason: a grant left
        # behind would authorize a pod for a different app later installed under this
        # name. A no-op unless this app runs code outside the sandbox; a revoke that leaves
        # the marker refuses the uninstall like any other step here.
        if not revoke_host_exec(name):
            raise OSError(f"could not revoke the host-exec grant for {name!r}")
        # And its worker auto-approve grants, so none outlives the app.
        revoke_worker_auto_approve(name)
    except Exception as exc:  # noqa: BLE001 - refuse rather than half-uninstall
        logger.warning("trust-grant cleanup on uninstall of %r failed", name, exc_info=True)
        # The app stays installed: put back the approvals a removal took.
        try:
            protected_app_state.restore_app(name, prior_records)
            protected_app_ui.unwithdraw(name)
        except (OSError, ValueError):
            logger.warning(
                "could not restore %r's approvals and disable after a failed removal",
                name,
                exc_info=True,
            )
        # A step after the trust-grant drop failed: the app stays, so its grant does too.
        if trust_dropped:
            try:
                _restore_trust_grant(
                    name, had_grant, granted_repository, local=granted_local, expected_app=meta
                )
            except Exception:  # noqa: BLE001 - report the real error, never mask it
                logger.warning(
                    "could not restore %r's execution grant after a failed removal",
                    name,
                    exc_info=True,
                )
        return AppResult(
            ok=False,
            name=name,
            error=(
                f"not uninstalling {name!r}: a grant it holds could "
                f"not be removed ({exc}). The grant is keyed on the name, so removing "
                f"the app while it stands would let any future app installed under "
                f"this name run code without asking. Clear the cause and retry."
            ),
            error_code="trust_grant_not_removed",
        )

    from kiro_crew.apps.backend import _pinned_ancestors  # deferred: see below

    quarantined: list[tuple[Path, Path]] = []
    _data_pin = None
    _deps_lock: contextlib.ExitStack | None = None
    own_skills: tuple[Path, Path] | None = None
    try:
        own_skills = _back_up_own_skills(name)
        if keep_data:
            # The manifest leaves with the app directory and the data stays: its
            # credential masks must stand in the record first (apps.credential_masks),
            # and a record that cannot be written refuses the uninstall. The same holds for
            # its read-only directories (apps.agent_readonly_dirs).
            credential_masks.remember_declaration(name)
            agent_readonly_dirs.remember_declaration(name)
            # ONE string for the pin below and every path-based step after it,
            # or verify() guards a path the renames and deletes do not use.
            dest = _pinned_ancestors(dest)
            data = dest / "data"
            # Move data to temp, remove app dir, move data back
            tmp_data = dest.parent / f".{name}-data-tmp"
            if platform_compat.is_link_or_junction(data):
                # A LINKED data dir would make every operation below act on
                # the link's TARGET - an app pointing data at another app's
                # tree (or anywhere else) would have this uninstall rename
                # and delete a foreign deps tree, and "preserve" the victim's
                # data as its own. Refuse: the gateway creates data/ as a
                # real directory, so a link here is never legitimate.
                raise OSError(
                    f"app {name!r} data directory is a symlink/junction; "
                    f"refusing to operate through it"
                )
            if data.is_dir():
                # The check above is a TOCTOU window against a RUNNING
                # backend (CLI uninstall does not stop it first): pin the
                # directory for the whole quarantine transaction - the
                # enumeration and every rename below go through the pin, so
                # a data/ swapped for a link after validation cannot
                # redirect them into another app's tree. Deferred import:
                # backend imports this module at load, so the reverse import
                # must not run at module level (same pattern as bridges).
                from kiro_crew.apps.backend import _PinnedDir

                _data_pin = _PinnedDir(data)
            if data.is_dir():
                # data/ preservation exists for USER data. The gateway's own
                # generated dependency trees (data/.kirocrew-deps*) must NOT
                # ride through an uninstall: a compromised app could plant
                # code there (sitecustomize.py), and a later reinstall under
                # the same name would prepend it to PYTHONPATH - revoked code
                # executing in a fresh install. Updates still keep the trees
                # (update never passes through here). QUARANTINE-RENAME, not
                # delete: the trees are renamed out of data/ (cheap, same
                # filesystem) so a later failure in THIS uninstall can put
                # them back - deleting first would leave a failed uninstall
                # (app still installed) stripped of its working dependencies.
                # Deletion happens only after every destructive step
                # committed. Links are unlinked directly (nothing to restore:
                # the link's target is untouched); rmtree would refuse them.
                assert _data_pin is not None  # bound by the pin block above
                _data_pin.verify()  # enumeration reads through the path
                # Serialize against ACTIVE provisioning: without the same
                # per-app lock the provision transaction holds, a pip run
                # racing this uninstall can create staging (or swap a tree
                # live) AFTER the enumeration below - the tree then survives
                # in preserved data and executes on a same-name reinstall.
                # The lock file is opened through the pin (dir_fd), same as
                # the provisioner's own open.
                _lflags = os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
                _lock_name = (
                    ".kirocrew-deps.lock"
                    if _data_pin.fd is not None
                    else str(data / ".kirocrew-deps.lock")
                )
                # Same creator election as the provisioner: uninstall can race
                # its first open before either caller holds the dependency lock.
                _lfd = platform_compat.open_create_or_existing(
                    _lock_name,
                    _lflags,
                    0o600,
                    dir_fd=_data_pin.fd,
                )
                _deps_lock = contextlib.ExitStack()
                _lf = _deps_lock.enter_context(os.fdopen(_lfd, "r+"))
                _deps_lock.enter_context(platform_compat.file_lock(_lf.fileno(), exclusive=True))
                # NOT the lock file here: we HOLD it - on Windows renaming
                # or deleting an open file fails with WinError 32, which
                # took every uninstall down. It is handled after release.
                _gen_names = [".kirocrew-deps", ".kirocrew-deps-prior"]
                # Staging names are suffixed per transaction; purge every one
                # that matches the STRICT generated pattern. A loose prefix
                # glob here quarantined app-owned same-prefix entries into
                # the doomed set, which the success path deletes at commit -
                # permanent loss of preserved data (same defect the post-move
                # sweep already guards against with the strict matcher).
                _gen_names.extend(
                    p.name
                    for p in data.glob(".kirocrew-deps-staging*")
                    if _DEPS_STAGING_SWEEP_RE.fullmatch(p.name) is not None
                )
                for gen in _gen_names:
                    gen_path = data / gen
                    if platform_compat.is_link_or_junction(gen_path):
                        platform_compat.unlink_link_or_junction(gen_path)
                    elif gen_path.exists():
                        doomed = dest.parent / f".{name}-deps-doomed{gen}"
                        # A stale crash leftover at the doomed name can be
                        # ANY shape (a file-shaped artifact quarantined by a
                        # prior run - rmtree refuses files, so a plain rmtree
                        # here would leave it and the rename below would
                        # fail forever after). Shape-aware, best-effort.
                        try:
                            _remove_any_shape(doomed)
                        except OSError:
                            pass
                        # Pinned move OUT of data/: the source entry is
                        # resolved against the held descriptor, so a swapped
                        # data/ cannot make this quarantine a foreign tree.
                        _data_pin.rename_out(gen, doomed)
                        quarantined.append((doomed, gen_path))
                _deps_lock.close()
                # The lock ARTIFACT rides in preserved data only when it is
                # a regular file (harmless: the next provisioning reopens
                # it without creation flags). Any OTHER shape - a directory or link an app
                # planted at the name - would poison the next transaction's
                # lock open, so purge those now that nothing holds the name.
                _lock_artifact = data / ".kirocrew-deps.lock"
                try:
                    if platform_compat.is_link_or_junction(_lock_artifact):
                        platform_compat.unlink_link_or_junction(_lock_artifact)
                    elif _lock_artifact.is_dir():
                        _data_pin.verify()
                        shutil.rmtree(str(_lock_artifact), ignore_errors=True)
                except OSError:
                    pass
                _data_pin.verify()
                # A rename, never a copy: Windows refuses it while a file in data/ is
                # open, and a copy's delete would stop at that file with the rest gone.
                try:
                    rename_with_retry(data, tmp_data)
                except PermissionError as exc:
                    if getattr(exc, "winerror", None) is None:
                        raise
                    raise PermissionError(
                        exc.errno,
                        f"{data} could not be moved aside ({exc.strerror}); a file in it is "
                        f"likely open in another process. {_UNINSTALL_RETRY_HINT}",
                    ) from exc
                # POST-MOVE sweep: the lock cannot be held across the move
                # (the open lock file lives INSIDE data/ and Windows refuses
                # to move a tree holding an open file), so a fast concurrent
                # provisioning could land a tree in the close-to-move
                # window. The moved tree is PRIVATE now - provisioners
                # target data/, which does not exist at this point - so purging here has
                # no race to lose: any deps tree that slipped in dies before
                # preservation.
                for _late in list(tmp_data.glob(".kirocrew-deps*")):
                    if not _is_generated_deps_artifact_name(_late.name):
                        continue  # app-owned name sharing the prefix: not ours
                    if _late.name == ".kirocrew-deps.lock" and _late.is_file():
                        continue  # regular lock file is harmless
                    try:
                        if platform_compat.is_link_or_junction(_late):
                            platform_compat.unlink_link_or_junction(_late)
                        elif _late.is_dir():
                            shutil.rmtree(str(_late))
                        else:
                            _late.unlink(missing_ok=True)
                    except OSError:
                        pass
                # FAIL LOUD on survivors: a running app still holds open
                # descriptors into the moved tree and can recreate or wedge
                # entries after the sweep - letting one ride into preserved
                # data hands a same-name reinstall revoked .pth code, the
                # exact property this purge exists for. Aborting keeps the
                # app installed and its trees restorable (the except arm
                # below restores the quarantined ones).
                _survivors = [
                    p.name
                    for p in tmp_data.glob(".kirocrew-deps*")
                    if _is_generated_deps_artifact_name(p.name)
                    and not (p.name == ".kirocrew-deps.lock" and p.is_file())
                ]
                if _survivors:
                    raise OSError(
                        f"app {name!r}: generated dependency artifacts resisted the "
                        f"uninstall purge ({', '.join(sorted(_survivors)[:3])}); "
                        f"refusing to preserve them into reinstallable data"
                    )
            if _data_pin is not None:
                _data_pin.close()
            _rmtree_app_dir(dest)
            if tmp_data.is_dir():
                dest.mkdir(parents=True, exist_ok=True)
                rename_with_retry(tmp_data, data)
        else:
            _rmtree_app_dir(dest)
        # Point of commit: every destructive step succeeded, the app is
        # uninstalled - NOW the quarantined trees die. A tree that resists
        # deletion here is logged, not fatal: under its doomed name it is
        # unreachable by any reinstall or PYTHONPATH (the security property
        # the purge exists for), unlike the silently-preserved live tree the
        # fail-loud rule targets.
        for doomed, _orig in quarantined:
            try:
                _remove_any_shape(doomed)
            except OSError as exc:
                logger.warning(
                    "Could not delete quarantined deps tree %s after uninstalling %s: %s",
                    doomed,
                    name,
                    exc,
                )
        quarantined = []
        _own_skills_backed_up(name, own_skills)
    except OSError as exc:
        if _deps_lock is not None:
            try:
                _deps_lock.close()
            except OSError:
                pass
        if _data_pin is not None:
            try:
                _data_pin.close()
            except OSError:
                pass
        # The app is STILL INSTALLED: the skills it wrote go back into the catalog.
        _restore_own_skills(name, own_skills)
        # The delete failed, so the app is STILL INSTALLED. FIRST move the
        # preserved data back home if the failure struck mid-move: a raise
        # after ``data`` was renamed to its temp name would otherwise orphan
        # the user's entire data directory under a hidden dot-name. Restoring
        # it first also gives the quarantined-tree restore below its original
        # parent back.
        if keep_data:
            try:
                _tmp_restore = dest.parent / f".{name}-data-tmp"
                _data_restore = dest / "data"
                if _tmp_restore.is_dir() and not _data_restore.exists():
                    dest.mkdir(parents=True, exist_ok=True)
                    rename_with_retry(_tmp_restore, _data_restore)
            except OSError as restore_exc:
                logger.warning(
                    "Could not restore preserved data for app %s after a " "failed uninstall: %s",
                    name,
                    restore_exc,
                )
        # ... then put the quarantined deps trees back (best-effort; if data
        # could not be restored it may still sit at its temp name, in which
        # case restore beside it there): a failed uninstall must not leave a
        # working app stripped of its provisioned dependencies.
        for doomed, orig in quarantined:
            try:
                target = orig
                if not orig.parent.exists():
                    alt = dest.parent / f".{name}-data-tmp" / orig.name
                    if alt.parent.exists():
                        target = alt
                if doomed.exists() and not target.exists():
                    doomed.rename(target)
            except OSError as restore_exc:
                logger.warning(
                    "Could not restore quarantined deps tree %s for app %s: %s",
                    doomed,
                    name,
                    restore_exc,
                )
        # ... and its grant was
        # withdrawn above, which would leave a trusted app silently stripped of the
        # permission the operator gave it, from an operation that did not even
        # succeed. Put it back.
        #
        # Restoring is not widening: this re-adds the grant the operator had already
        # made, to an app that is still on disk, returning the exact state that
        # existed before this call. The alternative shapes are both worse. Deferring
        # the withdrawal until after a successful delete re-opens the hole the
        # pre-delete ordering exists to close — a withdrawal that then fails leaves
        # the app GONE with its name still armed, and no app left to uninstall means
        # no retry can ever clear it. Leaving the grant withdrawn here is fail-safe
        # but silently punitive. Restoring keeps the withdrawal-first ordering (so a
        # withdrawal failure stays retryable with nothing destroyed) AND leaves a
        # failed uninstall with no side effect on trust.
        restore_note = ""
        try:
            protected_app_state.restore_app(name, prior_records)
            protected_app_ui.unwithdraw(name)
        except (OSError, ValueError) as restore_exc:
            logger.warning(
                "could not restore %r's approvals and disable after a failed uninstall",
                name,
                exc_info=True,
            )
            restore_note = (
                f" Its approved permissions and disable could not be restored "
                f"({restore_exc}). Review and re-approve the app in Settings."
            )
        try:
            _restore_trust_grant(
                name,
                had_grant,
                granted_repository,
                local=granted_local,
                expected_app=meta,
            )
        except Exception as restore_exc:  # noqa: BLE001 - report, never mask the real error
            logger.warning(
                "could not restore %r's execution grant after a failed uninstall",
                name,
                exc_info=True,
            )
            restore_note += (
                f" Its third-party execution grant could not be safely restored "
                f"({restore_exc}). Review the current installed app, then re-grant "
                f"it in Settings only if you still trust that occupant."
            )
        return AppResult(ok=False, name=name, error=f"failed to remove app: {exc}{restore_note}")
    except BaseException:
        # Any other failure also leaves the app installed: its skills go back.
        _restore_own_skills(name, own_skills)
        raise

    # Committed: its Crew API grant goes now, so a failed uninstall, which keeps the
    # App, keeps its grant too. A reinstall under this name gets a new one; a revoke
    # that cannot be written is audited and never fails the uninstall.
    # Deferred: keeps the Crew API grant code off the facade's import path.
    from kiro_crew.apps import crew_api_grant  # noqa: PLC0415

    crew_api_grant.after_uninstall(name)
    work_folders_left: list[str] = []
    still_granted: str | None = None
    if not keep_data:
        # The work folder its conversations worked in is kept, never deleted, and it
        # stops being granted, so a later App under this name works in none of its files.
        from kiro_crew.dashboard.crew_api_conversations import (  # noqa: PLC0415
            leave_work_folders,
        )

        work_folders_left, still_granted = leave_work_folders(name)

    # Committed: only now does the owner's disable go, so the app was never seen
    # enabled while its tree was on disk. A failure leaves it for a later app
    # under this name, which then starts disabled (fail closed).
    try:
        protected_app_state.set_owner_disabled(name, False)
    except (OSError, ValueError):
        logger.warning("could not clear an uninstalled app's disable record", exc_info=True)
    try:
        protected_app_state.forget_deleted_app_crons(name)
    except (OSError, ValueError):
        logger.warning("could not clear an uninstalled app's deleted cron jobs", exc_info=True)
    try:
        protected_app_state.forget_owner_browser_sites(name)
    except (OSError, ValueError):
        logger.warning("could not clear an uninstalled app's browser sites", exc_info=True)
    # The transcripts the gateway recorded as its own turns go too, so a later app
    # under this name resumes none of them.
    from kiro_crew.apps import app_turn_transcripts

    try:
        app_turn_transcripts.forget_app(name)
    except (OSError, ValueError):
        logger.warning("could not clear an uninstalled app's turn transcripts", exc_info=True)
    # Deferred like the transcripts: the Slack messages posted for it go too, so none is
    # a later app's to edit or thread (each also names this install's ``installedAt``).
    from kiro_crew.apps import app_slack_posts

    try:
        app_slack_posts.forget_app(name)
    except (OSError, ValueError):
        logger.warning("could not clear an uninstalled app's Slack post records", exc_info=True)
    # The Bots the owner ticked go only once the uninstall committed, so a failed one
    # keeps them. A record left by a failure here grants nothing to a later install:
    # it names this install's ``installedAt`` (``bot_grant_store.read_granted_bots``).
    # Deferred: an MCP server lists its tools without loading the Bot grant store.
    from kiro_crew.apps.bot_grant_store import remove_granted_bots

    try:
        remove_granted_bots(name)
    except (OSError, ValueError):
        logger.warning("could not remove an uninstalled app's ticked Bots", exc_info=True)
    # Its memory egress consent goes too. A grant left by a failure here (the record is
    # read-only in a sandbox) makes the next install under this name refuse until the
    # grant is removed, so it never reaches another app.
    from kiro_crew.memory_provider.consent import revoke_app_soft

    revoke_app_soft(name)
    protected_app_ui.forget(name)
    refresh_app_config_keys()
    # Deferred: frame_sources stays off an MCP server's pre-list import budget.
    from kiro_crew.apps.frame_sources import refresh_frame_sources  # noqa: PLC0415

    refresh_frame_sources()
    logger.info("Uninstalled app %s (keep_data=%s)", name, keep_data)

    # Withdraw the grant a SECOND time, now that the files are actually gone.
    #
    # The first withdrawal above deliberately runs BEFORE the delete so that a
    # failure is retryable with nothing destroyed. That ordering, though, leaves a
    # cross-process window a dashboard grant can land in — no in-process lock helps,
    # because this runs under `kirocrew app uninstall` in a DIFFERENT process:
    #
    #   this process: drop grant (no-op, none yet) ................ then ... rmtree
    #   dashboard:      app exists? yes -> write grant -> app still exists? yes -> 200
    #
    # Every check on both sides passes, and the grant is left standing over a name
    # no app occupies — the exact orphan both sides exist to prevent, and one that
    # would let a DIFFERENT app later installed under this name execute with no
    # consent prompt.
    #
    # Closing it needs no cross-process lock, only this ordering argument. The grant
    # is orphaned only if the write happened, the delete happened, AND the handler's
    # post-write existence check still saw the app. That check seeing the app means
    # it ran before this `rmtree` finished — so this second withdrawal, which runs
    # after the delete, necessarily runs after that write and therefore SEES the
    # grant. The handler's post-write check covers the opposite interleaving (delete
    # completes first, so the check finds nothing and rolls its own write back).
    # Between them the two guards leave no window, without either side blocking on
    # the other.
    residual = ""
    try:
        _drop_trust_grant(name)
    except Exception as exc:  # noqa: BLE001 - the app is already gone; report, never hide
        # Refusing the uninstall is not available here and would be a lie: the
        # files are deleted. So report it. A live grant over a name with no app is
        # precisely the state that must not stay quiet — it is invisible in the app
        # list (there is no app to show) and only surfaces when something new takes
        # the name.
        logger.warning(
            "app %r was uninstalled but its execution grant could not be withdrawn "
            "afterwards; the grant is still standing",
            name,
            exc_info=True,
        )
        residual = (
            f" WARNING: a third-party execution grant for {name!r} is still in "
            f"agent.apps_trusted and could not be removed ({exc}). Remove it in "
            f"Settings -> Security before installing anything under this name."
        )

    # Drop any dev-mode sentinel entry so an app later reinstalled under this
    # name does not inherit stale dev-mode serving/watching. Lazy import avoids
    # a module-level cycle (dev_mode imports from manager).
    try:
        from kiro_crew.apps.dev_mode import remove_dev_app

        remove_dev_app(name)
    except Exception:
        logger.debug("dev-mode cleanup on uninstall of %r failed", name, exc_info=True)
    # Deregistration unlinked the app's agent specs, but the per-agent lock file
    # beside each and the MCP gateway's overlay copy of it are named after the
    # same spec and would otherwise outlive the app. Lazy import: bridges imports
    # this module at load.
    try:
        from kiro_crew.apps.bridges import purge_uninstalled_agent_residue

        purge_uninstalled_agent_residue(name)
    except Exception:
        logger.debug("agent residue cleanup on uninstall of %r failed", name, exc_info=True)
    # The orphan set may have named this app; a successor installed under the
    # same name must not inherit its stale `orphaned` flag.
    invalidate_orphan_cache()
    # An uninstalled app hides none of its open chats.
    from kiro_crew.apps.hidden_sessions import request_hiding_refresh

    request_hiding_refresh()
    if counted is not None:
        _count_uninstall(counted, keep_data=keep_data)
    left_by_hand: list[str] = []
    if work_folders_left:
        left_by_hand.append(
            f"{name!r}'s Crew API conversations worked in "
            f"{', '.join(work_folders_left)}. Kiro Crew kept these folders: look at what "
            "they hold now."
        )
    if still_granted:
        left_by_hand.append(
            f"Its grant could not be withdrawn: delete {still_granted} before "
            "installing an app under this name."
        )
    if left_by_hand:
        residual += " WARNING: " + " ".join(left_by_hand)
    return AppResult(
        ok=True,
        name=name,
        message=f"uninstalled {name}{residual}",
        warnings=tuple(left_by_hand),
    )


def _uninstall_labels(name: str) -> tuple[str, str] | None:
    """``(app_public_id, app_public_version)`` of *name*; ``None`` when they cannot be read.

    The map is re-read first, while *name*'s install record is still on disk: a CLI
    process never fills it otherwise, and every app would read ``private``. The
    re-read scans the install records, so this runs only off the event loop, as
    ``uninstall_app`` does.
    """
    try:
        from kiro_crew.metrics.feature_usage import (
            app_public_id,
            app_public_version,
            refresh_public_app_ids,
        )

        ids = refresh_public_app_ids()
        return app_public_id(name, ids), app_public_version(name, ids)
    except Exception:  # recording never changes the uninstall's result
        logger.debug("uninstall labels failed for %s", name, exc_info=True)
        return None


def _count_uninstall(labels: tuple[str, str], *, keep_data: bool) -> None:
    """Count one committed uninstall; never raises."""
    try:
        from kiro_crew.metrics.feature_usage import record_app_uninstalled

        record_app_uninstalled(*labels, keep_data=keep_data)
    except Exception:  # recording never changes the uninstall's result
        logger.debug("uninstall count failed for %s", labels[0], exc_info=True)


def trust_grant_removal_blocked(name: str, *, refuse_held_overlay: bool = True) -> str | None:
    """Return why *name*'s execution grant could not be dropped, or ``None``.

    A read-only PRECONDITION. Both uninstall entry points run destructive,
    non-idempotent work (cron deregistration, the app's own ``onUninstall``
    script, backend stop, dependency cleanup) before they reach
    :func:`uninstall_app`, so a refusal discovered inside ``uninstall_app`` is
    not the retryable "nothing has been destroyed" case it was written as: it
    strands a half-removed app and re-runs ``onUninstall`` on every retry. Callers
    therefore ask this FIRST and abort while it is still free to abort — the same
    reason the cron cleanup is ordered ahead of the script.

    A ``config.local.json`` that Windows still refuses to read after the
    sharing-window retry gets a retry reason, because the loader skips a held
    overlay only until the hold ends. *refuse_held_overlay* ``False`` reads it as
    granting nothing instead, for :func:`_drop_trust_grant`.
    """
    # An overlay-owned grant cannot be dropped by writing config.json: the loader
    # deep-merges config.local.json OVER it and save() strips overlay-owned values
    # from the output, so the write is ineffective in both directions.
    #
    # Scoped to a grant this app actually holds. An overlay that pins
    # `apps_trusted` for OTHER apps says nothing about THIS uninstall, and gating
    # on the key's mere presence made every app un-uninstallable for any operator
    # who set it at all — a blanket refusal, not a grant-specific one.
    #
    # Both files are read as the load reads them, with no is_file() check first: a
    # deleted file whose endorsed copy is still in force is that copy, and only
    # FileNotFoundError (neither exists) means absent. Function-local, so the
    # apps.manager facade serves no new name.
    from kiro_crew.atomic_write import retry_read_sharing_window

    local = config_local_path()
    try:
        raw_local = json.loads(
            retry_read_sharing_window(lambda: read_endorsed_config_text(local), local)
        )
    except PermissionError as exc:
        if refuse_held_overlay and platform_compat.IS_WINDOWS:
            # Another program holding the file open looks the same as a permission
            # that denies reading, and the loader skips the overlay only until a hold
            # ends, so "no overlay grant" here could leave this app's grant behind.
            return (
                f"{local} could not be read (another program may be holding it open, or "
                f"its permissions deny reading); try again: {exc}"
            )
        raw_local = {}  # POSIX, or past the precondition: the loader ignores it, as below
    except (OSError, UnicodeError, json.JSONDecodeError):
        raw_local = {}  # absent or unreadable: the loader ignores it, so do we
    agent_local = raw_local.get("agent") if isinstance(raw_local, dict) else None
    if isinstance(agent_local, dict):
        overlay_grants = agent_local.get("apps_trusted")
        # A non-list overlay value cannot express a grant for this app, so
        # there is nothing here that a write would have to survive.
        if isinstance(overlay_grants, list) and name in overlay_grants:
            return f"apps_trusted is set in {local}, which overrides config.json"

    path = config_path()
    try:
        raw = json.loads(read_endorsed_config_text(path))
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        # Report rather than stay silent: a quiet bail here is precisely the
        # "uninstalled but still trusted" state the caller must not reach. The
        # write is still refused (it would erase everything else the file
        # holds) — it just is not refused quietly.
        return f"{path} is unreadable: {exc}"
    # Dropping a grant saves config.json, which is refused while it has a change made
    # outside Kiro Crew pending: say so before any destructive step, not inside it.
    # Function-local, so the apps.manager facade serves no new name.
    from kiro_crew.config import loosening_provenance

    try:
        if _holds_base_grant(raw, name) and loosening_provenance.leaf_pending(
            loosening_provenance.LEAF_CONFIG
        ):
            return loosening_provenance.PENDING_SAVE_REFUSED
    except OSError as exc:
        return f"{path} is unreadable: {exc}"
    return None


def _holds_base_grant(raw: object, name: str) -> bool:
    """Whether the base document *raw* holds any execution grant for *name*."""
    agent_raw = raw.get("agent") if isinstance(raw, dict) else None
    if not isinstance(agent_raw, dict):
        return False
    base_grants = agent_raw.get("apps_trusted")
    repositories = agent_raw.get("apps_trusted_repositories")
    local_grants = agent_raw.get("apps_trusted_local")
    return (
        (isinstance(base_grants, list) and name in base_grants)
        or (isinstance(repositories, dict) and name in repositories)
        or (isinstance(local_grants, list) and name in local_grants)
    )


def _drop_trust_grant(name: str) -> None:
    """Remove *name* from ``agent.apps_trusted``, if present.

    A no-op when the app held no grant, which is the common case. Refuses to write
    over an unparseable ``config.json`` for the same reason the trusted-apps
    endpoints do: ``KiroCrewConfig.load()`` degrades a corrupt file to defaults, so
    a blind load/save would erase everything else the file holds.
    """
    # Past the precondition, which already refused a held overlay: dropping the base
    # grant stays the safe step, and refusing here would leave it armed after the
    # delete or in a rollback.
    blocked = trust_grant_removal_blocked(name, refuse_held_overlay=False)
    if blocked:
        raise RuntimeError(blocked)

    # Operate on the BASE file's own list, not the merged view.
    #
    # `KiroCrewConfig.load()` deep-merges `config.local.json` OVER `config.json`,
    # and a list MERGE REPLACES rather than unions — so with base
    # `apps_trusted: ["foo"]` and overlay `["bar"]`, the merged value is `["bar"]`
    # and a merged-view check concludes `foo` holds no grant and removes nothing.
    # The base entry then survives the uninstall: inert while the overlay stands,
    # but live again the moment the operator edits or drops that overlay key, at
    # which point a DIFFERENT app installed under the name `foo` inherits a grant
    # nobody made for it. Reading merged state to decide a base-file write is the
    # bug; the two layers have to be reasoned about separately.
    #
    # Writing through `cfg.save()` cannot fix it either: save() deliberately
    # strips overlay-owned keys from its output, so the one key we need to rewrite
    # is exactly the one it will not emit. Hence a targeted edit of the raw base
    # document, which also keeps the blast radius to a single key instead of
    # re-serialising the whole config from the model.
    path = config_path()
    try:
        # The grant as the load sees it: where the sandbox seals config.json, a
        # deleted or tampered file still holds the endorsed grant, which must go.
        raw = json.loads(read_endorsed_config_text(path))
    except FileNotFoundError:
        return
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        # RAISE rather than return: a silent bail here is precisely the
        # "uninstalled but still trusted" state the caller must not reach. The
        # write is still refused — it would erase everything else the file holds.
        raise RuntimeError(f"{path} is unreadable: {exc}") from exc
    # Orphaned kind metadata is inert without the name grant, but uninstall still
    # clears it so a later hand edit cannot unexpectedly reactivate old consent.
    # Preserve the no-grant fast path: ordinary uninstalls perform no config write.
    if not _holds_base_grant(raw, name):
        return

    def _revoke(raw_locked: dict) -> dict | None:
        # Re-derived under the advisory lock. The read above decided WHETHER a
        # grant exists (and the fast path for the ordinary no-grant uninstall);
        # this is the read the write is derived from, so a settings write that
        # landed in between is carried forward instead of being reverted.
        agent_locked = raw_locked.get("agent")
        if not isinstance(agent_locked, dict):
            return None
        base_locked = agent_locked.get("apps_trusted")
        repos_locked = agent_locked.get("apps_trusted_repositories")
        local_locked = agent_locked.get("apps_trusted_local")
        if not (
            (isinstance(base_locked, list) and name in base_locked)
            or (isinstance(repos_locked, dict) and name in repos_locked)
            or (isinstance(local_locked, list) and name in local_locked)
        ):
            # Another writer already revoked it. Skip the write rather than
            # rewriting the document with identical bytes.
            return None
        agent_locked["apps_trusted"] = [
            a for a in (base_locked if isinstance(base_locked, list) else []) if a != name
        ]
        if isinstance(repos_locked, dict):
            repos_copy = dict(repos_locked)
            repos_copy.pop(name, None)
            agent_locked["apps_trusted_repositories"] = repos_copy
        if isinstance(local_locked, list):
            agent_locked["apps_trusted_local"] = [a for a in local_locked if a != name]
        return raw_locked

    # Concurrency: this is the repo's standard config read-modify-write, and it
    # inherits that model exactly — no cross-process lock, atomic (tmp+rename) on
    # the way out so no reader can see a torn file. `read_config_for_update`'s own
    # docstring describes the same shape and the same residual exposure, and the
    # base branch has two dozen writers in it, `kirocrew config set` among them, so
    # a CLI write racing a dashboard write can drop the loser's settings today
    # regardless of this function. Closing that properly means locking at the config
    # layer for every writer at once, which is its own change; doing it for this one
    # writer would serialize it against nothing.
    #
    # What is in scope here is not adding exposure: the early returns above mean the
    # ordinary uninstall (no grant on the name) reaches no write at all, and a write
    # happens only when there really is a grant to withdraw — locked by
    # `test_uninstall_writes_no_config_at_all_when_there_is_no_grant`. The write is
    # also a single-key edit of the raw document rather than a re-serialisation of
    # the whole config, so what it can clobber is bounded to a concurrent edit that
    # lands inside the same read-to-write window.
    try:
        update_config_locked(path, mutate=_revoke, stamp_meta=False)
    except ConfigReadError as exc:
        # RAISE rather than return, for the same reason as the read above: a
        # silent bail is the "uninstalled but still trusted" state the caller
        # must not reach. Fails closed, so nothing was written.
        raise RuntimeError(f"{path} is unreadable: {exc}") from exc
    logger.info("Dropped third-party trust grant for uninstalled app %s", name)
    # Audited, because this REVOKES an execution permission. The dashboard's revoke
    # endpoint emits its own SEL event, but this path runs from `kirocrew app
    # uninstall` — so a grant could be withdrawn with nothing in the security event
    # log to show it, and the log is what an operator reconstructs a trust timeline
    # from. A permission boundary that moves silently is exactly what SEL exists to
    # make visible; the log records the transition, not merely the request that
    # caused it. Emitted AFTER the write so it attests something that actually
    # happened, and never allowed to fail the uninstall: losing the audit line is
    # bad, refusing to complete a withdrawal because the audit sink is unavailable
    # is worse.
    try:
        sel().log_api_access(
            caller="cli",
            operation="app_trust_revoke",
            outcome="allowed",
            resources=f"{name}=grant_removed_on_uninstall",
        )
    except Exception:  # noqa: BLE001 - the withdrawal already happened
        logger.warning("could not audit the trust withdrawal for %r", name, exc_info=True)


def _has_trust_grant(name: str) -> bool:
    """Whether the BASE ``config.json`` currently grants *name* execution.

    Reads the base document, not the merged view, for the same reason
    :func:`_drop_trust_grant` writes to it: an overlay list REPLACES rather than
    unions, so the merged value answers a different question than "is there a base
    entry here to put back".
    """
    path = config_path()
    try:
        # Read as the load reads it; FileNotFoundError: neither file nor endorsed copy.
        raw = json.loads(read_endorsed_config_text(path))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return False
    if not isinstance(raw, dict):
        return False
    agent_raw = raw.get("agent")
    if not isinstance(agent_raw, dict):
        return False
    grants = agent_raw.get("apps_trusted")
    return isinstance(grants, list) and name in grants


def _trust_grant_repository(name: str) -> str:
    """Repository binding for *name* in the BASE config, or ``""``."""
    path = config_path()
    try:
        # Read as the load reads it; FileNotFoundError: neither file nor endorsed copy.
        raw = json.loads(read_endorsed_config_text(path))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return ""
    agent_raw = raw.get("agent") if isinstance(raw, dict) else None
    if not isinstance(agent_raw, dict):
        return ""
    repositories = agent_raw.get("apps_trusted_repositories")
    repository = repositories.get(name) if isinstance(repositories, dict) else None
    return repository if isinstance(repository, str) else ""


def _trust_grant_local(name: str) -> bool:
    """Whether *name* has an explicit local grant marker in the BASE config."""
    path = config_path()
    try:
        # Read as the load reads it; FileNotFoundError: neither file nor endorsed copy.
        raw = json.loads(read_endorsed_config_text(path))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return False
    agent_raw = raw.get("agent") if isinstance(raw, dict) else None
    if not isinstance(agent_raw, dict):
        return False
    local_grants = agent_raw.get("apps_trusted_local")
    return isinstance(local_grants, list) and name in local_grants


def _restore_trust_grant(
    name: str,
    had_grant: bool,
    repository: str = "",
    *,
    local: bool = False,
    expected_app: InstalledApp,
) -> None:
    """Put *name*'s grant back after an uninstall failed with the app still installed.

    A no-op when the app held no grant to begin with — restoring one it never had
    would be GRANTING execution permission as a side effect of a failed uninstall,
    which is the one thing this must never do. The durable installed record must
    match *expected_app* both before and after the config write, so a partial delete
    or same-name replacement cannot inherit the old occupant's consent. Also a
    no-op if a grant is already present, so a concurrent re-grant is not duplicated.
    """
    if not had_grant:
        return
    if _read_installed(name) != expected_app:
        raise RuntimeError(
            "the original installed app metadata is missing or changed; "
            "leaving its execution grant withdrawn"
        )
    if _has_trust_grant(name):
        return
    path = config_path()

    def _restore(raw: dict) -> dict:
        # Read and write inside one hold of the ``<config>.json.lock`` sidecar,
        # so the restore cannot republish a document that predates a concurrent
        # settings write. The CLI runs this in its own process, which is exactly
        # the writer an in-process asyncio lock cannot serialize against.
        agent_raw = raw.setdefault("agent", {})
        if not isinstance(agent_raw, dict):
            raise RuntimeError(f"{path} has a non-object agent section")
        # Append only when absent. The pre-lock ``_has_trust_grant`` check above
        # answered "should this restore run at all"; it is not the read this write
        # is derived from, so a dashboard re-grant landing between it and the
        # acquire would otherwise be duplicated into the persisted list. Same
        # guarded shape as the ``apps_trusted_local`` branch below, and the same
        # re-derive-under-the-lock rule ``_drop_trust_grant`` follows.
        grants = agent_raw.get("apps_trusted")
        granted = list(grants) if isinstance(grants, list) else []
        if name not in granted:
            granted.append(name)
        agent_raw["apps_trusted"] = granted
        if repository:
            repositories = agent_raw.get("apps_trusted_repositories")
            bindings = dict(repositories) if isinstance(repositories, dict) else {}
            bindings[name] = repository
            agent_raw["apps_trusted_repositories"] = bindings
        if local:
            local_grants = agent_raw.get("apps_trusted_local")
            local_names = list(local_grants) if isinstance(local_grants, list) else []
            if name not in local_names:
                local_names.append(name)
            agent_raw["apps_trusted_local"] = local_names
        return raw

    try:
        update_config_locked(path, mutate=_restore, stamp_meta=False)
    except ConfigReadError as exc:
        # Unchanged shape: a document that is not a readable JSON object refuses
        # the restore, and ``uninstall_app`` folds it into ``restore_note``.
        raise RuntimeError(f"{path} does not hold a JSON object: {exc}") from exc

    # The CLI and dashboard run in different processes, so a same-name
    # replacement can land after the pre-write check.  Recheck the exact durable
    # occupant after the config write; if it changed, remove every kind of grant
    # we just restored rather than arming replacement code with old consent.
    if _read_installed(name) != expected_app:
        try:
            _drop_trust_grant(name)
        except Exception as rollback_exc:  # noqa: BLE001 - report an armed name
            raise RuntimeError(
                "the installed app changed while its grant was restored and the "
                f"unsafe grant could not be withdrawn ({rollback_exc}); remove it "
                "in Settings before installing or running this name"
            ) from rollback_exc
        raise RuntimeError(
            "the installed app changed while its grant was restored; the grant " "was withdrawn"
        )
    logger.info("Restored %s's trust grant after a failed uninstall", name)
    try:
        sel().log_api_access(
            caller="cli",
            operation="app_trust_restore",
            outcome="allowed",
            resources=f"{name}=grant_restored_after_failed_uninstall",
        )
    except Exception:  # noqa: BLE001
        logger.warning("could not audit the trust restore for %r", name, exc_info=True)
