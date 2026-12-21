"""A pending directory is a confirmed request; the active directory is the commit."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from pathlib import Path
from typing import Any

from kiro_crew.memory_cloud_sync.records import is_instance_id, is_owner_binding
from kiro_crew.memory_generation import PARENT, memory_home

RECORD_FILE = "restore.json"
STATE_APPLYING = "applying"  # Earlier live importer: never resume its partial stores.
STATE_PENDING = "pending"
STATE_LOADED = "loaded"

# What a staged generation may hold. Staging measures its tree with these before it
# publishes, so the one pass a gateway start makes over a published stage ends within
# them whatever the directory holds by then. A snapshot is at most 64 MiB of rows for at
# most 129 stores and 366 history documents; the limits leave room for each store's
# schema, its text index and the copies a row's text is kept in.
MAX_STAGE_ENTRIES = 4096
MAX_STAGE_BYTES = 1 << 30
_MAX_STAGE_DEPTH = 8


def _euid() -> int:
    # getattr: os.geteuid is absent on Windows; -1 owns no file, so the check refuses there.
    return getattr(os, "geteuid", lambda: -1)()


def _regular(fd: int) -> os.stat_result:
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_uid != _euid() or info.st_nlink != 1:
        raise ValueError("Unsafe restore file")
    return info


def tree_digest(fd: int) -> str:
    """Hash the closed stage, including names and directory boundaries, without following links.

    Reads at most :data:`MAX_STAGE_ENTRIES` names and :data:`MAX_STAGE_BYTES` bytes and
    raises ``ValueError`` past either, for the tree being staged and for a published one alike.
    """
    return _digest(fd, [MAX_STAGE_ENTRIES, MAX_STAGE_BYTES], 0)


def _digest(fd: int, budget: list[int], depth: int) -> str:
    """*budget* is ``[names left, bytes left]`` for the whole tree, spent as the walk goes."""
    if depth > _MAX_STAGE_DEPTH:
        raise ValueError("Oversize restore stage")
    names = []
    with os.scandir(fd) as entries:
        for entry in entries:
            budget[0] -= 1
            if budget[0] < 0:
                raise ValueError("Oversize restore stage")
            names.append(entry.name)
    h = hashlib.sha256()
    for name in sorted(names):
        if depth == 0 and name == RECORD_FILE:
            continue
        meta = os.stat(name, dir_fd=fd, follow_symlinks=False)
        directory = stat.S_ISDIR(meta.st_mode)
        flags = os.O_DIRECTORY if directory else 0
        child = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | flags, dir_fd=fd)
        try:
            info = os.fstat(child)
            if not os.path.samestat(meta, info) or info.st_uid != _euid():
                raise ValueError("Unsafe restore stage")
            if directory:
                digest = _digest(child, budget, depth + 1)
            else:
                _regular(child)
                file_hash = hashlib.sha256()
                while chunk := os.read(child, 1 << 20):
                    budget[1] -= len(chunk)
                    if budget[1] < 0:
                        raise ValueError("Oversize restore stage")
                    file_hash.update(chunk)
                digest = file_hash.hexdigest()
            h.update(os.fsencode(name) + b"\0" + bytes([directory]) + digest.encode("ascii"))
        finally:
            os.close(child)
    return h.hexdigest()


def read_at(fd: int) -> dict[str, Any]:
    leaf = os.open(RECORD_FILE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    with os.fdopen(leaf, "rb") as f:
        if _regular(f.fileno()).st_size > 8 << 20:
            raise ValueError("Oversize restore receipt")
        raw = json.load(f)
    if not (
        isinstance(raw, dict)
        and is_instance_id(raw.get("destination"))
        and is_instance_id(raw.get("source_id"))
        and raw["destination"] != raw["source_id"]
        and is_owner_binding(raw.get("owner"))
        and type(raw.get("count")) is int
        and 0 <= raw["count"] <= 20_000
        and isinstance(raw.get("revisions"), dict)
        and raw["count"] == len(raw["revisions"])
        and isinstance(raw.get("version"), str)
        and 0 < len(raw["version"]) <= 256
        and all(
            isinstance(raw.get(key), str) and re.fullmatch(r"[0-9a-f]{64}", raw[key])
            for key in ("digest", "binding", "login")
        )
        and isinstance(raw.get("control"), list)
        and len(raw["control"]) == 2
        and all(type(n) is int for n in raw["control"])
        and all(
            isinstance(key, str) and 0 < len(key) <= 256 and type(rev) is int and rev >= 0
            for key, rev in raw["revisions"].items()
        )
    ):
        raise ValueError("Invalid restore receipt")
    return raw


def read(directory: Path) -> dict[str, Any]:
    from kiro_crew.memory_cloud_sync.restore import _directory

    home = directory.parent
    root = memory_home(home)
    active = root != home
    path = root if active else home / PARENT / "pending"
    if active or os.path.lexists(path):
        if os.name != "posix":
            raise ValueError("Unsupported memory generation")
        with _directory(home / PARENT) as parent:
            fd = os.open(path.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            try:
                raw = read_at(fd)
                control = os.fstat(parent)
                if raw["control"] != [control.st_dev, control.st_ino]:
                    raise ValueError("Generation belongs to a different home")
                return {**raw, "state": STATE_LOADED if active else STATE_PENDING}
            finally:
                os.close(fd)
    # Refuse to overlay an old completed or interrupted import.
    old = directory / RECORD_FILE
    if not os.path.lexists(old):
        return {}
    if not stat.S_ISREG(old.lstat().st_mode):
        raise ValueError("Unsafe legacy receipt")
    raw = json.loads(old.read_bytes())
    if (
        not isinstance(raw, dict)
        or raw.get("state") not in (STATE_APPLYING, STATE_LOADED)
        or not is_instance_id(raw.get("source_id"))
        or not raw.get("nonce")
    ):
        raise ValueError("Unusable legacy receipt")
    return raw


def upload_blocked(directory: Path) -> bool:
    try:
        return read(directory).get("state") in (STATE_APPLYING, STATE_PENDING)
    except (ValueError, OSError):
        return True
