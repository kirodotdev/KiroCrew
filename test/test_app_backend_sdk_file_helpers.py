"""The backend SDK's owner-only and lock-file helpers (seam level 22).

What is pinned: each name is the gateway's own helper, looked up at call time so
nothing is a copy, and published at level 22; the owner-only helpers give the modes the
gateway's own files get; the lock-file open never truncates; and the tolerant JSON read
answers its default for an absent or malformed file.
"""

from __future__ import annotations

import json
import logging
import os
import stat
from pathlib import Path

import pytest

from kiro_crew import atomic_write, owner_only_files, platform_compat
from kiro_crew.apps import backend_sdk as sdk
from kiro_crew.apps.backend_sdk import process as sdk_process
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_FILE_NAMES = (
    "mkdirs_owner_only",
    "owner_only_opener_for",
    "prepare_owner_only_sqlite",
    "read_json_or",
)
_PROCESS_NAMES = ("open_create_or_existing", "open_lock_file", "stat_owned_by_current_user")

_POSIX_ONLY = pytest.mark.skipif(platform_compat.IS_WINDOWS, reason="POSIX mode bits")


def test_every_name_is_exported_at_seam_level_twenty_two() -> None:
    for name in (*_FILE_NAMES, *_PROCESS_NAMES):
        assert name in sdk.__all__ and name in dir(sdk), name
        assert sdk._EXPORT_LEVELS[name] == 22 <= sdk.SDK_LEVEL, name
        assert callable(getattr(sdk, name)), name
    for name in _FILE_NAMES:
        assert sdk._LAZY_EXPORTS[name] == "files", name
    for name in _PROCESS_NAMES:
        assert sdk._LAZY_EXPORTS[name] == "process", name
        assert name in sdk_process.__all__, name


# ── owner-only creation ─────────────────────────────────────────────────────


@_POSIX_ONLY
def test_mkdirs_owner_only_creates_every_missing_directory_0700(tmp_path: Path) -> None:
    target = tmp_path / "a" / "b" / "c"
    sdk.mkdirs_owner_only(target)
    for made in (tmp_path / "a", tmp_path / "a" / "b", target):
        assert stat.S_IMODE(made.stat().st_mode) == 0o700, made


def test_mkdirs_owner_only_is_the_gateway_helper_read_at_call_time(monkeypatch) -> None:
    seen: list[object] = []
    monkeypatch.setattr(owner_only_files, "mkdirs_owner_only", seen.append)
    sdk.mkdirs_owner_only("some/dir")
    assert seen == ["some/dir"]


def test_owner_only_opener_for_is_the_gateway_answer(monkeypatch, tmp_path: Path) -> None:
    from kiro_crew.config.paths import data_home

    inside = Path(data_home()) / "apps" / "probe" / "data" / "ledger.jsonl"
    assert sdk.owner_only_opener_for(inside) is owner_only_files.owner_only_opener
    assert sdk.owner_only_opener_for(tmp_path / "elsewhere.jsonl") is (
        owner_only_files.owner_only_opener_for(tmp_path / "elsewhere.jsonl")
    )
    monkeypatch.setattr(owner_only_files, "owner_only_opener_for", lambda path: None)
    assert sdk.owner_only_opener_for(inside) is None


@_POSIX_ONLY
def test_an_append_through_the_opener_is_born_owner_only() -> None:
    from kiro_crew.config.paths import data_home

    target = Path(data_home()) / "apps" / "probe" / "data" / "ledger.jsonl"
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(target, "a", encoding="utf-8", opener=sdk.owner_only_opener_for(target)) as fh:
        fh.write("{}\n")
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


@_POSIX_ONLY
def test_prepare_owner_only_sqlite_creates_an_empty_0600_database(tmp_path: Path) -> None:
    db = tmp_path / "campaigns.sqlite"
    sdk.prepare_owner_only_sqlite(db)
    assert db.is_file() and db.stat().st_size == 0
    assert stat.S_IMODE(db.stat().st_mode) == 0o600


def test_prepare_owner_only_sqlite_is_the_gateway_helper(monkeypatch) -> None:
    seen: list[object] = []
    monkeypatch.setattr(owner_only_files, "prepare_owner_only_sqlite", seen.append)
    sdk.prepare_owner_only_sqlite(":memory:")
    assert seen == [":memory:"]


# ── the tolerant JSON read ──────────────────────────────────────────────────


def test_read_json_or_reads_a_file_and_defaults_quietly(tmp_path: Path, caplog) -> None:
    log = logging.getLogger("probe.app")
    good = tmp_path / "settings.json"
    good.write_text(json.dumps({"a": 1}), encoding="utf-8")
    assert sdk.read_json_or(good, {}, logger=log) == {"a": 1}
    bad = tmp_path / "broken.json"
    bad.write_text("{not json", encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="probe.app"):
        assert sdk.read_json_or(tmp_path / "absent.json", [], logger=log) == []
        assert sdk.read_json_or(bad, {"d": 0}, logger=log, what="probe settings") == {"d": 0}
    assert not [r for r in caplog.records if r.name == "probe.app"]


def test_read_json_or_is_the_gateway_read_at_call_time(monkeypatch) -> None:
    seen: list[tuple] = []

    def fake(path, default, *, logger, what=None):
        seen.append((path, default, logger, what))
        return "owner"

    monkeypatch.setattr(atomic_write, "read_json_or", fake)
    log = logging.getLogger("probe.app")
    assert sdk.read_json_or("p.json", None, logger=log, what="doc") == "owner"
    assert seen == [("p.json", None, log, "doc")]


# ── lock files ──────────────────────────────────────────────────────────────


def test_open_lock_file_never_truncates_and_locks(tmp_path: Path) -> None:
    lock = tmp_path / "state.lock"
    lock.write_bytes(b"held")
    with sdk.open_lock_file(lock) as fd:
        assert isinstance(fd, int)
        with sdk.file_lock(fd, timeout=FALLBACK_TIMEOUT_SECS):
            # Through the locking descriptor itself: on Windows the locked byte
            # range refuses a read from any other handle until it is released.
            os.lseek(fd, 0, os.SEEK_SET)
            assert os.read(fd, 16) == b"held"
    assert lock.read_bytes() == b"held"


def test_open_lock_file_without_create_refuses_an_absent_file(tmp_path: Path) -> None:
    lock = tmp_path / "missing.lock"
    with pytest.raises(FileNotFoundError):
        with sdk.open_lock_file(lock, create=False):
            pass
    assert not lock.exists()


@_POSIX_ONLY
def test_open_lock_file_creates_a_missing_file_0600(tmp_path: Path) -> None:
    lock = tmp_path / "new.lock"
    with sdk.open_lock_file(lock):
        pass
    assert stat.S_IMODE(lock.stat().st_mode) == 0o600


def test_open_create_or_existing_opens_the_same_file_twice(tmp_path: Path) -> None:
    target = tmp_path / "sidecar.lock"
    first = sdk.open_create_or_existing(target, os.O_RDWR, 0o600)
    try:
        second = sdk.open_create_or_existing(target, os.O_RDWR, 0o600)
        try:
            a, b = os.fstat(first), os.fstat(second)
            assert (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino)
        finally:
            os.close(second)
    finally:
        os.close(first)


def test_open_create_or_existing_is_the_gateway_open(monkeypatch) -> None:
    seen: list[tuple] = []

    def fake(path, flags, mode=0o600, *, dir_fd=None):
        seen.append((path, flags, mode, dir_fd))
        return 7

    monkeypatch.setattr(platform_compat, "open_create_or_existing", fake)
    assert sdk.open_create_or_existing("n.lock", os.O_RDWR, dir_fd=3) == 7
    assert seen == [("n.lock", os.O_RDWR, 0o600, 3)]


def test_stat_owned_by_current_user_answers_for_a_file_this_process_made(tmp_path: Path) -> None:
    mine = tmp_path / "mine.txt"
    mine.write_text("x", encoding="utf-8")
    assert sdk.stat_owned_by_current_user(mine.stat()) is True
    assert sdk.stat_owned_by_current_user(mine.stat()) is (
        platform_compat.stat_owned_by_current_user(mine.stat())
    )
