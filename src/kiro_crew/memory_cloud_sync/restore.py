"""Owner-terminal first-run restore. Nothing in this module serves HTTP or runs at boot."""

from __future__ import annotations

import asyncio
import os
import stat
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from kiro_crew.config.paths import peek_data_home
from kiro_crew.memory_cloud_sync import cloud, control, instance, records
from kiro_crew.memory_cloud_sync.restore_remote import RestoreRemote, file_sink
from kiro_crew.memory_cloud_sync.restore_snapshot import materialize
from kiro_crew.platform_compat_files import rename_noreplace


@contextmanager
def _directory(path: Path) -> Iterator[int]:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        yield fd
    finally:
        os.close(fd)


def _check_target(destination: Path) -> None:
    # No fallback to an in-place multi-file install on unsupported platforms.
    if not control.host_can_restore():
        raise NotImplementedError("Memory restore requires POSIX exclusive directory publication.")
    active = peek_data_home().resolve()
    parent = destination.parent
    if (
        not destination.is_absolute()
        or destination.name in ("", ".", "..")
        or parent.resolve(strict=True) != parent
        or destination.is_relative_to(active)
        or active.is_relative_to(destination)
    ):
        raise ValueError("Restore needs a separate new home under an existing real directory.")
    # getattr: os.geteuid is absent on Windows; -1 owns no file, so the check refuses there.
    uid = getattr(os, "geteuid", lambda: -1)()
    for ancestor in (parent, *parent.parents):
        st = ancestor.lstat()
        if not stat.S_ISDIR(st.st_mode) or st.st_uid not in (0, uid):
            raise PermissionError("Unsafe parent directory for restored home.")
        if ancestor == parent:
            if st.st_uid != uid or st.st_mode & 0o022:
                raise PermissionError(
                    "Restore requires a parent directory controlled by the owner."
                )
        elif st.st_mode & 0o022 and not st.st_mode & stat.S_ISVTX:
            raise PermissionError("Unsafe ancestor of restored home.")
    if os.path.lexists(destination):
        raise FileExistsError("The destination is already occupied.")


def _flush_home(home: Path) -> None:
    # Close/checkpoint databases first (materialize has returned). Flush every
    # payload and directory before exposing the single top-level name.
    for root, _, files in os.walk(home, topdown=False):
        with _directory(Path(root)) as parent:
            for name in files:
                fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=parent)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
            os.fsync(parent)


async def _install(remote: RestoreRemote, instance_id: str, destination: Path) -> int:
    """Stage a signed download and publish only after complete validation and fresh owner proof."""
    if not records.is_instance_id(instance_id):
        raise ValueError("Invalid Crew instance id.")
    _check_target(destination)
    with (
        _directory(destination.parent) as parent,
        tempfile.TemporaryDirectory(prefix=".crew-restore-", dir=destination.parent) as scratch,
    ):
        work = Path(scratch)
        home = work / "home"
        home.mkdir(mode=0o700)
        with tempfile.TemporaryFile(mode="w+b", dir=work) as raw:
            owner = await remote.download(instance_id, file_sink(raw))
            if not records.is_owner_binding(owner):
                raise cloud.CloudError("Restore", cloud.KIND_ACCOUNT_UNVERIFIED)
            raw.seek(0)
            version, revisions = materialize(raw, instance_id, home)
        instance.create_restored(home / "memory_cloud_sync", instance_id, owner)
        _flush_home(home)
        with _directory(work) as staging:
            confirmed = await remote.verify_unchanged(
                instance_id, version, record_revisions=revisions
            )
            if confirmed != owner:
                raise cloud.CloudError("Restore", cloud.KIND_ACCOUNT_UNVERIFIED)
            # An empty directory or dangling link created during the download
            # must win this race; never check-then-replace it with os.rename.
            rename_noreplace(home.name, destination.name, src_dir_fd=staging, dst_dir_fd=parent)
            os.fsync(parent)
    return len(revisions)


#: The name the terminal restore's refusals are written under in the security event log.
AUDIT_TERMINAL = "memory_restore_cli"


async def _login() -> RestoreRemote:
    from kiro_crew.memory_cloud_sync.service import _shared_crew

    if await asyncio.to_thread(_shared_crew):
        raise cloud.CloudError("Restore", cloud.KIND_FORBIDDEN)
    return await RestoreRemote.from_login()


async def _terminal_login() -> RestoreRemote:
    """The terminal command's login: a request the policy refuses is recorded as its own."""
    remote = await _login()
    remote.audit_tool = AUDIT_TERMINAL
    return remote


def list_instances() -> dict[str, str]:
    """List this signed-in personal home's available source instances."""

    async def run() -> dict[str, str]:
        return await (await _terminal_login()).instances()

    return asyncio.run(run())


def restore_instance(instance_id: str, *, destination: Path) -> int:
    """Install in the absent sibling chosen by the owner CLI under the sign-out lock."""

    async def run() -> int:
        return await _install(await _terminal_login(), instance_id, destination)

    return asyncio.run(run())
