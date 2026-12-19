"""Deleting a file another handle holds (``unlink_with_retry``), and the speech load marker's
clear built on it: Windows refuses the delete while the availability check reads the marker.
The fakes refuse it as Windows does; the Windows-only tests hold the marker open for real."""

from __future__ import annotations

import asyncio
import errno
import json
import logging
import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_platform_compat_filesystem import _native_identity

from kiro_crew import atomic_write as aw
from kiro_crew import platform_compat
from kiro_crew.stt import preflight

_SHARING_VIOLATION = 32  # another handle holds the file without sharing delete
_LOCK_VIOLATION = 33  # a byte-range lock
_ACCESS_DENIED = 5  # a read-only file (or an ACL) refuses the delete
_FOREVER = 10_000
_NEXT_START_TOKEN = "0000feedface0000"  # what a later gateway process mints at import
_OTHER_GATEWAY_TOKEN = "0000b0b0b0b00000"  # and a second live gateway


@pytest.fixture
def held(tmp_path: Path) -> Path:
    path = tmp_path / "held.json"
    path.write_text("{}", encoding="utf-8")
    return path


@pytest.fixture
def marker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Arm the fuse for this binary, as ``_build_model_fused`` does before a load."""
    ident = preflight._BinaryIdentity("/x/_pywhispercpp.so", 1, 1)
    monkeypatch.setattr(preflight, "binary_identity", lambda: ident)
    preflight.write_load_marker(tmp_path, "/m/ggml-base.bin")
    path = tmp_path / preflight.LOAD_MARKER_NAME
    assert path.is_file()
    return path


def _full_id(fd: int) -> tuple[int, bytes]:
    """A full Windows file id (``FileIdInfo``), read off the POSIX inode."""
    opened = os.fstat(fd)
    return opened.st_dev, b"F128" + opened.st_ino.to_bytes(16, "big")


def _as_on(monkeypatch, *, windows: bool) -> None:
    """Delete as on Windows (the identity reads and deletes run their POSIX stand-ins) or POSIX."""
    if windows and platform_compat.IS_WINDOWS:
        pytest.skip("simulates Windows on POSIX; Windows itself deletes natively")
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", windows)
    monkeypatch.setattr(platform_compat, "opened_file_identity", _full_id)
    monkeypatch.setattr(aw, "_REPLACE_BACKOFF_SECONDS", 0)  # attempt COUNTS are what these pin


def _refused_unlink(monkeypatch, target, faults, winerror, during=None) -> list[str]:
    """Make *target*'s first *faults* deletes raise as Windows does (running *during* first)."""
    real = os.unlink
    calls: list[str] = []

    def _unlink(path, *args, **kwargs):
        if os.fsdecode(path) != os.fspath(target):  # another module's or thread's: uncounted
            return real(path, *args, **kwargs)
        calls.append(os.fsdecode(path))
        if len(calls) <= faults:
            if during is not None:
                during(os.fsdecode(path))
            exc = PermissionError(errno.EACCES, "simulated refusal", os.fsdecode(path))
            exc.winerror = winerror  # type: ignore[attr-defined]
            raise exc
        real(path, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", _unlink)
    return calls


def _clear(models_dir: Path, caplog, *, windows: bool | None = True) -> list:
    """Clear the marker as on Windows, POSIX or (None) this host; return the WARNINGs."""
    level = caplog.at_level(logging.DEBUG, logger=preflight.logger.name)
    with level, pytest.MonkeyPatch.context() as platform:
        if windows is not None:
            _as_on(platform, windows=windows)
        preflight.clear_load_marker(models_dir)
    mine = (r for r in caplog.records if r.name == preflight.logger.name)
    return [r.getMessage() for r in mine if r.levelno == logging.WARNING]


def _next_start(models_dir: Path, monkeypatch: pytest.MonkeyPatch) -> preflight.Verdict:
    """What a later gateway process decides about loading speech."""
    monkeypatch.setattr(preflight, "_PROCESS_TOKEN", _NEXT_START_TOKEN)
    return preflight.previous_load_crashed(models_dir)


@pytest.mark.parametrize(
    ("windows", "winerror", "faults", "tries"),
    [
        (True, _SHARING_VIOLATION, 1, 2),
        (True, _LOCK_VIOLATION, 1, 2),
        (True, _SHARING_VIOLATION, aw._REPLACE_MAX_ATTEMPTS - 1, aw._REPLACE_MAX_ATTEMPTS),
        (True, _LOCK_VIOLATION, aw._REPLACE_MAX_ATTEMPTS - 1, aw._REPLACE_MAX_ATTEMPTS),
        # Refusals that stay: past the count, a read-only file or an ACL, and POSIX.
        (True, _SHARING_VIOLATION, _FOREVER, aw._REPLACE_MAX_ATTEMPTS),
        (True, _ACCESS_DENIED, _FOREVER, 1),
        (False, _SHARING_VIOLATION, _FOREVER, 1),
    ],
)
def test_only_windows_sharing_violations_retry(held, monkeypatch, windows, winerror, faults, tries):
    _as_on(monkeypatch, windows=windows)
    calls = _refused_unlink(monkeypatch, held, faults, winerror)

    if faults < _FOREVER:
        aw.unlink_with_retry(held)
    else:
        with pytest.raises(PermissionError) as raised:
            aw.unlink_with_retry(held)
        assert raised.value.winerror == winerror  # type: ignore[attr-defined]

    assert len(calls) == tries
    assert held.exists() is (faults == _FOREVER)


@pytest.mark.parametrize("windows", [True, False])
def test_a_missing_file_raises_file_not_found_without_retrying(tmp_path, monkeypatch, windows):
    gone = tmp_path / "gone.json"
    _as_on(monkeypatch, windows=windows)
    calls = _refused_unlink(monkeypatch, gone, 0, _SHARING_VIOLATION)

    with pytest.raises(FileNotFoundError):
        aw.unlink_with_retry(gone)

    assert len(calls) == 1


@pytest.mark.parametrize("full_id", [True, False], ids=["full-file-id", "fat-legacy-index"])
def test_a_file_published_at_the_name_during_the_wait_stays(held, monkeypatch, full_id):
    theirs = held.with_name("theirs.json")

    def _publish(_name: str) -> None:  # another process's atomic publish while the delete waits
        theirs.write_text('{"token": "theirs"}', encoding="utf-8")
        os.replace(theirs, held)  # rename-ok: stands in for the other process's publish

    _as_on(monkeypatch, windows=True)
    calls = _refused_unlink(monkeypatch, held, 1, _SHARING_VIOLATION, during=_publish)
    if not full_id:  # FAT's positional index cannot tell theirs from the first: one try
        legacy = (0, b"F064" + bytes(8))
        monkeypatch.setattr(platform_compat, "opened_file_identity", lambda _fd: legacy)

    with pytest.raises(FileNotFoundError if full_id else PermissionError):
        aw.unlink_with_retry(held)

    assert held.read_text(encoding="utf-8") == '{"token": "theirs"}'
    assert len(calls) == 1


def test_every_retry_deletes_by_the_identity_read_first_never_by_name(held, monkeypatch):
    _as_on(monkeypatch, windows=True)
    calls = _refused_unlink(monkeypatch, held, _FOREVER, _SHARING_VIOLATION)
    first = aw._full_file_id(held)
    asked: list[tuple] = []

    def _unlink_if_identity(*args, **kwargs) -> bool:
        asked.append((args, kwargs))
        return False

    monkeypatch.setattr(platform_compat, "unlink_path_if_identity", _unlink_if_identity)

    with pytest.raises(PermissionError):
        aw.unlink_with_retry(held)

    assert len(calls) == 1  # the plain first try; no retry deletes by name
    # keep_read_only: a file made read-only during the wait is never stripped of it and deleted.
    expected = ((held, first), {"directory": False, "keep_read_only": True})
    assert asked == [expected] * (aw._REPLACE_MAX_ATTEMPTS - 1)
    assert held.exists()


def test_a_directory_at_the_name_is_never_removed(tmp_path):
    planted = tmp_path / "held.json"
    (planted / "inside").mkdir(parents=True)

    with pytest.raises(OSError):
        aw.unlink_with_retry(planted)

    assert (planted / "inside").is_dir()


@pytest.mark.asyncio
@pytest.mark.parametrize(("offload", "tries"), [(False, 1), (True, 3)])
async def test_on_the_loop_it_reraises_and_offloaded_it_retries(held, monkeypatch, offload, tries):
    _as_on(monkeypatch, windows=True)
    calls = _refused_unlink(monkeypatch, held, 2, _SHARING_VIOLATION)

    if offload:
        await asyncio.to_thread(aw.unlink_with_retry, held)
    else:
        with pytest.raises(PermissionError):
            aw.unlink_with_retry(held)

    assert len(calls) == tries
    assert held.exists() is not offload


@pytest.mark.parametrize(
    ("windows", "winerror", "faults", "tries"),
    [
        (True, _SHARING_VIOLATION, 1, 2),
        (True, _SHARING_VIOLATION, aw._REPLACE_MAX_ATTEMPTS - 1, aw._REPLACE_MAX_ATTEMPTS),
        # Clears that fail: a hold past the retry, a read-only marker, and POSIX (no retry).
        (True, _SHARING_VIOLATION, _FOREVER, aw._REPLACE_MAX_ATTEMPTS),
        (True, _ACCESS_DENIED, _FOREVER, 1),
        (False, _SHARING_VIOLATION, 1, 1),
    ],
)
def test_a_held_marker_is_cleared_once_released_or_warns_naming_it(
    marker, monkeypatch, caplog, windows, winerror, faults, tries
):
    calls = _refused_unlink(monkeypatch, marker, faults, winerror)
    stays = faults >= tries

    warnings = _clear(marker.parent, caplog, windows=windows)

    assert len(warnings) == (1 if stays else 0), warnings
    assert all(str(marker) in w for w in warnings)
    # A marker left behind cannot be told from a crash: the next start refuses, as on main.
    verdict = _next_start(marker.parent, monkeypatch)
    assert verdict.ok is not stays, f"{verdict.code}: {verdict.detail}"
    assert verdict.code == (preflight.CODE_LOAD_CRASHED if stays else "")
    assert marker.is_file() if stays else not marker.exists()
    assert len(calls) == tries


def test_a_marker_already_gone_counts_as_cleared(tmp_path, caplog):
    assert _clear(tmp_path, caplog) == []
    assert _clear(tmp_path / "missing-models-dir", caplog) == []


def test_a_marker_removed_by_its_holder_during_the_wait_counts_as_cleared(
    marker, monkeypatch, caplog
):
    calls = _refused_unlink(monkeypatch, marker, 1, _SHARING_VIOLATION, during=os.unlink)

    assert _clear(marker.parent, caplog) == []

    assert not marker.exists()
    assert _next_start(marker.parent, monkeypatch).ok
    assert len(calls) == 1


def test_a_marker_another_gateway_arms_during_the_wait_stays(marker, monkeypatch, caplog):
    def _other_arms(_name: str) -> None:
        monkeypatch.setattr(preflight, "_PROCESS_TOKEN", _OTHER_GATEWAY_TOKEN)
        preflight.write_load_marker(marker.parent, "/m/ggml-base.bin")

    calls = _refused_unlink(monkeypatch, marker, 1, _SHARING_VIOLATION, during=_other_arms)

    assert _clear(marker.parent, caplog) == []

    # Its fuse is intact: were that load to die, the next start would refuse.
    assert json.loads(marker.read_text(encoding="utf-8"))["token"] == _OTHER_GATEWAY_TOKEN
    assert _next_start(marker.parent, monkeypatch).code == preflight.CODE_LOAD_CRASHED
    assert len(calls) == 1


def test_a_directory_at_the_marker_name_stays_and_speech_still_loads(tmp_path, monkeypatch, caplog):
    planted = tmp_path / preflight.LOAD_MARKER_NAME
    planted.mkdir()
    (planted / "kept.txt").write_text("x", encoding="utf-8")

    warnings = _clear(tmp_path, caplog)

    # Only a file is ever deleted: the tree stays, and it is not a marker.
    assert (planted / "kept.txt").is_file()
    assert len(warnings) == 1, warnings
    assert str(planted) in warnings[0]
    assert _next_start(tmp_path, monkeypatch).ok


@pytest.mark.skipif(not platform_compat.IS_WINDOWS, reason="only Windows refuses the delete")
@pytest.mark.parametrize("released", [True, False], ids=["released-in-the-wait", "held-past-it"])
def test_a_reader_really_holding_the_marker(marker, monkeypatch, caplog, released):
    _native_identity(marker)  # skips a volume with no full file id, where the clear tries once
    # The reader's own open; released by the retry's first sleep, or held past the window.
    reader = [platform_compat.open_file_no_reparse(marker, nonblocking=True, links_only=True)]
    sleeps: list[float] = []

    def _sleep(seconds: float) -> None:
        sleeps.append(seconds)
        while released and reader:
            os.close(reader.pop())

    monkeypatch.setattr(aw, "time", SimpleNamespace(sleep=_sleep, monotonic=time.monotonic))
    try:
        warnings = _clear(marker.parent, caplog, windows=None)
    finally:
        while reader:
            os.close(reader.pop())

    assert sleeps, "the open marker never refused the delete"
    assert marker.exists() is not released
    assert len(warnings) == (0 if released else 1), warnings
    assert all(str(marker) in w for w in warnings)
    assert _next_start(marker.parent, monkeypatch).ok is released
