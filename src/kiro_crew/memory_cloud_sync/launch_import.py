"""Import in the newly provisioned EC2 service home, while its gateway is stopped."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import stat
import sys
import tempfile
from pathlib import Path
from typing import Any

from kiro_crew.atomic_write import rename_with_retry, replace_with_retry
from kiro_crew.memory_cloud_sync import (
    cloud,
    instance,
    launch_empty,
    launch_sources,
    records,
    restore,
)
from kiro_crew.platform import boot_platform
from kiro_crew.platform_compat import effective_uid


def _selection() -> tuple[str, str]:
    # Only SSM's privileged supervisor supplies this input. A CLI/agent process
    # cannot authorize itself with an argv flag, environment variable or file.
    fd = sys.stdin.fileno()
    info = os.fstat(fd)
    if not (
        effective_uid() not in (None, 0)
        and info.st_uid == 0
        and stat.S_ISFIFO(info.st_mode)
        and os.readlink(f"/proc/self/fd/{fd}").startswith("pipe:[")
    ):
        raise ValueError
    source, _, owner = sys.stdin.buffer.read(98).decode("ascii").partition(":")
    if not records.is_instance_id(source) or not records.is_owner_binding(owner):
        raise ValueError
    return source, owner


def _discard(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


def _install_stores(home: Path, restored: Path) -> None:
    for suffix in ("-wal", "-shm", "-journal"):
        (home / ("memory.db" + suffix)).unlink(missing_ok=True)
    replace_with_retry(restored / "memory.db", home / "memory.db")
    for leaf in ("workspace/memory", "memory_stores"):
        _discard(home / leaf)
        if (restored / leaf).exists():
            rename_with_retry(restored / leaf, home / leaf)


def _clear_indexes(home: Path) -> None:
    from kiro_crew.memory_graph_files import is_graph_layout_file

    for leaf in ("memory_index.db", "workspace/memory_index.db"):
        for suffix in ("", "-wal", "-shm", "-journal"):
            (home / (leaf + suffix)).unlink(missing_ok=True)
    for leaf in ("memory.faiss", "memory.ids.json", "memory.db.index", "backups"):
        _discard(home / leaf)
    for path in home.iterdir():
        if is_graph_layout_file((path.name,)):
            _discard(path)


def _replace_sync(home: Path, restored: Path) -> None:
    _discard(home / "memory_cloud_sync")
    rename_with_retry(restored / "memory_cloud_sync", home / "memory_cloud_sync")


def _write_config(home: Path, base: dict, roster: dict) -> None:
    from kiro_crew.atomic_write import atomic_write_at
    from kiro_crew.config import loosening_provenance as lp

    merged = {**base, "default_agent": roster["default_agent"]}
    for section in ("agents", "memory_stores"):
        rows = dict(base.get(section, {}))
        for key, value in roster[section].items():
            rows[key] = {**rows.get(key, {}), **value}
        merged[section] = rows
    text = json.dumps(merged, indent=2) + "\n"
    with launch_empty._directory(home) as fd:
        with lp.endorsing_at(fd, lp.LEAF_CONFIG, text):
            atomic_write_at(fd, lp.LEAF_CONFIG, text, fsync=True, mode=0o600)
        if (
            lp.endorsed_copy_at(fd, lp.LEAF_CONFIG) != text.encode()
            or (home / lp.LEAF_CONFIG).read_bytes() != text.encode()
        ):
            raise ValueError("Roster write unconfirmed")


def _digest(path: Path) -> bytes:
    with path.open("rb") as data:
        return hashlib.file_digest(data, "sha256").digest()


def _publish(home: Path, restored: Path, base: dict, receipt: dict) -> None:
    from kiro_crew.atomic_write import atomic_write

    roster = json.loads((restored / "config.json").read_bytes())
    if any(restored.glob("memory.db-*")):
        raise ValueError("The staged global store is not closed")
    checks = {Path("memory.db"): _digest(restored / "memory.db")}
    for leaf in ("workspace", "memory_stores", "memory_cloud_sync"):
        for path in (restored / leaf).rglob("*"):
            if path.is_file():
                checks[path.relative_to(restored)] = _digest(path)
    _install_stores(home, restored)
    _clear_indexes(home)
    _replace_sync(home, restored)
    _write_config(home, base, roster)
    path = home / "memory_cloud_sync" / launch_empty.RECEIPT
    atomic_write(path, json.dumps(receipt), fsync=True, restrict_to_owner=True)
    if json.loads(path.read_bytes()) != receipt or any(
        _digest(home / rel) != expected for rel, expected in checks.items()
    ):
        raise ValueError("Import unconfirmed")


async def _stage(home: Path, source: str, owner: str, config: Any) -> None:
    audit = "memory_cloud_restore_launch"
    # The selection came from the launch (:func:`_selection`): the owner's choice in
    # the creation wizard is the opt-in for this one load. This home's own sync
    # setting is not asked and is not changed; the security policy still decides.
    if launch_sources._destination_refusal(audit):
        raise ValueError("Import not permitted")
    generation, remote = await launch_sources._pinned_login(audit, chosen_load=True)
    if await remote.registered_owner(source) != owner:
        raise cloud.CloudError("Restore", cloud.KIND_ACCOUNT_UNVERIFIED)
    with tempfile.TemporaryDirectory(dir=home.parent, prefix=".crew-import-") as directory:
        scratch = Path(directory)
        base = launch_empty.inspect(home, config, scratch, owner)
        restored = scratch / "restored"
        count = await restore._install(remote, source, restored)
        own = instance.recorded(restored / "memory_cloud_sync")
        if own is None or (own.source_id, own.owner_binding) != (source, owner):
            raise ValueError("Snapshot owner changed")
        receipt = dict(source_id=source, owner=owner, destination=own.id, count=count)

        def publish() -> None:
            if launch_sources._destination_refusal(audit):
                raise ValueError("Import not permitted")
            _publish(home, restored, base, receipt)

        launch_sources._as_owner(publish, generation)


def _import(source: str, owner: str) -> None:
    from kiro_crew import platform_compat
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.config.paths import peek_data_home

    home = peek_data_home()
    # The POSIX gateway holds this directory inode locked for its lifetime.
    # Fail closed on unsupported filesystems; don't stamp gateway.lock on refusal.
    with launch_empty._directory(home) as fd:
        if not platform_compat.try_acquire_lock_or_raise(fd, exclusive=True):
            raise ValueError("Gateway running")
        config = KiroCrewConfig.load()
        boot_platform(config)
        asyncio.run(_stage(home, source, owner, config))


if __name__ == "__main__":
    try:
        _import(*_selection())
        from kiro_crew.cloud.launch_memory_import import _DONE

        print(_DONE)
    except Exception:
        sys.exit(1)  # No credential, upstream text, role, path or memory in SSM output.
