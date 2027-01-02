from __future__ import annotations

import os
import stat
import sys

import pytest

from kiro_crew import atomic_write as aw
from kiro_crew import platform_compat
from kiro_crew import windows_file_attributes as wfa

ARCHIVE = 0x20


@pytest.fixture(autouse=True)
def _no_backoff_sleep(_floor_monkeypatch):
    _floor_monkeypatch.setattr(aw, "_REPLACE_BACKOFF_SECONDS", 0)
    _floor_monkeypatch.setattr(aw, "_REPLACE_BUDGET_MIN_BACKOFF_SECONDS", 0)
    _floor_monkeypatch.setattr(aw, "_REPLACE_BUDGET_MAX_BACKOFF_SECONDS", 0)


@pytest.fixture
def fake_windows(monkeypatch):
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    attributes: dict[str, int] = {}
    sets: list[tuple[str, int]] = []
    real_replace = os.replace

    def _key(path) -> str:
        return os.path.realpath(str(path))

    def _read(path: str) -> tuple[os.stat_result, int]:
        return os.lstat(path), attributes.get(_key(path), ARCHIVE)

    def _set(path: str, value: int) -> None:
        if not os.path.lexists(path):
            raise FileNotFoundError(2, "The system cannot find the file specified", path)
        sets.append((os.path.basename(path), value))
        attributes[_key(path)] = value

    def _replace(src, dst, *args, **kwargs):
        if os.path.exists(dst) and not os.stat(dst).st_mode & stat.S_IWRITE:
            raise PermissionError(13, "Access is denied", str(dst))
        moved = attributes.get(_key(src), ARCHIVE)
        real_replace(src, dst, *args, **kwargs)
        attributes.pop(_key(src), None)
        attributes[_key(dst)] = moved

    monkeypatch.setattr(wfa, "_read_attributes", _read)
    monkeypatch.setattr(wfa, "_set_attributes", _set)
    monkeypatch.setattr(aw.os, "replace", _replace)

    class Fake:
        def mark(self, path, value: int) -> None:
            attributes[_key(path)] = value

        def of(self, path) -> int:
            return attributes.get(_key(path), ARCHIVE)

        calls = sets

    return Fake()


def _staged(tmp_path):
    staged = tmp_path / "staged.tmp"
    staged.write_bytes(b"new")
    return staged


@pytest.mark.parametrize("bits", [0x22, 0x24, 0x26])
def test_atomic_write_keeps_hidden_and_system(tmp_path, fake_windows, bits):
    target = tmp_path / "settings.json"
    target.write_bytes(b"old")
    fake_windows.mark(target, bits)

    aw.atomic_write(target, b"new")

    assert target.read_bytes() == b"new"
    assert fake_windows.of(target) == bits
    assert sorted(p.name for p in tmp_path.iterdir()) == ["settings.json"]


@pytest.mark.parametrize("budget_s", [None, 0])
def test_replace_with_retry_keeps_hidden_and_system(tmp_path, fake_windows, budget_s):
    target = tmp_path / "steering.md"
    target.write_bytes(b"old")
    fake_windows.mark(target, 0x26)

    aw.replace_with_retry(_staged(tmp_path), target, budget_s=budget_s)

    assert target.read_bytes() == b"new"
    assert fake_windows.of(target) == 0x26


def test_replace_with_retry_checked_keeps_hidden(tmp_path, fake_windows):
    target = tmp_path / "store.json"
    target.write_bytes(b"old")
    fake_windows.mark(target, 0x22)

    aw.replace_with_retry_checked(_staged(tmp_path), target, lambda: None)

    assert fake_windows.of(target) == 0x22


def test_a_plain_file_is_left_alone(tmp_path, fake_windows):
    target = tmp_path / "plain.json"
    target.write_bytes(b"old")

    aw.atomic_write(target, b"new")

    assert fake_windows.of(target) == ARCHIVE
    assert fake_windows.calls == []


def test_a_new_file_gets_no_attributes(tmp_path, fake_windows):
    target = tmp_path / "new.json"

    aw.atomic_write(target, b"new")

    assert target.read_bytes() == b"new"
    assert fake_windows.calls == []


def test_the_normal_bit_is_dropped_when_the_bits_are_set(tmp_path, fake_windows):
    target = tmp_path / "t.json"
    target.write_bytes(b"old")
    fake_windows.mark(target, 0x22)
    staged = _staged(tmp_path)
    fake_windows.mark(staged, 0x80)

    aw.replace_with_retry(staged, target)

    assert fake_windows.of(target) == 0x02


def test_bits_set_file_attributes_cannot_take_are_dropped(tmp_path, fake_windows):
    target = tmp_path / "t.json"
    target.write_bytes(b"old")
    fake_windows.mark(target, 0x22)
    staged = _staged(tmp_path)
    fake_windows.mark(staged, 0x820)

    aw.replace_with_retry(staged, target)

    assert fake_windows.calls == [("t.json", 0x22)]


@pytest.mark.parametrize("budget_s", [None, 0])
def test_hidden_survives_a_refused_attempt_over_a_read_only_file(tmp_path, fake_windows, budget_s):
    target = tmp_path / "pinned.json"
    target.write_bytes(b"old")
    os.chmod(target, stat.S_IREAD)
    fake_windows.mark(target, 0x23)

    aw.replace_with_retry(_staged(tmp_path), target, budget_s=budget_s)

    assert target.read_bytes() == b"new"
    assert fake_windows.of(target) == 0x22


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privilege on Windows")
def test_a_linked_destination_is_not_carried(tmp_path, fake_windows):
    real = tmp_path / "real.json"
    real.write_bytes(b"old")
    link = tmp_path / "link.json"
    link.symlink_to(real)
    fake_windows.mark(link, 0x22)

    aw.replace_with_retry(_staged(tmp_path), link)

    assert fake_windows.calls == []


def test_a_hard_linked_source_is_not_carried(tmp_path, fake_windows):
    target = tmp_path / "settings.json"
    target.write_bytes(b"old")
    fake_windows.mark(target, 0x22)
    staged = _staged(tmp_path)
    other = tmp_path / "other.json"
    os.link(staged, other)

    aw.replace_with_retry(staged, target)

    assert target.read_bytes() == b"new"
    assert fake_windows.calls == []
    assert fake_windows.of(target) == ARCHIVE


def test_a_failed_carry_still_replaces_and_logs_no_path(
    tmp_path, fake_windows, monkeypatch, caplog
):
    target = tmp_path / "token.secret"
    target.write_bytes(b"old")
    fake_windows.mark(target, 0x22)

    def _refuse(path: str, value: int) -> None:
        raise PermissionError(5, "Access is denied")

    monkeypatch.setattr(wfa, "_set_attributes", _refuse)

    with caplog.at_level("WARNING", logger=wfa.logger.name):
        aw.atomic_write(target, b"new")

    assert target.read_bytes() == b"new"
    warned = [r for r in caplog.records if "Hidden or System" in r.getMessage()]
    assert warned
    assert "token.secret" not in caplog.text


@pytest.mark.parametrize("failing", ["dst", "src"])
def test_a_failed_attribute_read_warns_without_the_path(
    tmp_path, fake_windows, monkeypatch, caplog, failing
):
    target = tmp_path / "token.secret"
    target.write_bytes(b"old")
    fake_windows.mark(target, 0x22)
    staged = _staged(tmp_path)
    refused = str(target if failing == "dst" else staged)
    read = wfa._read_attributes

    def _refuse(path: str):
        if os.path.realpath(path) == os.path.realpath(refused):
            raise PermissionError(5, "Access is denied", path)
        return read(path)

    monkeypatch.setattr(wfa, "_read_attributes", _refuse)

    with caplog.at_level("WARNING", logger=wfa.logger.name):
        aw.replace_with_retry(staged, target)

    assert target.read_bytes() == b"new"
    warned = [r for r in caplog.records if r.name == wfa.logger.name]
    assert len(warned) == 1
    assert "could not read a file's attributes" in warned[0].getMessage()
    assert "PermissionError" in warned[0].getMessage()
    assert "token.secret" not in caplog.text
    assert "staged.tmp" not in caplog.text


@pytest.mark.parametrize("arm", ["count", "budget", "checked"])
def test_a_missing_source_temp_warns_without_the_path_and_keeps_the_destination(
    tmp_path, fake_windows, caplog, arm
):
    target = tmp_path / "token.secret"
    target.write_bytes(b"old")
    fake_windows.mark(target, 0x22)
    missing = tmp_path / "staged.tmp"

    with caplog.at_level("WARNING", logger=wfa.logger.name):
        with pytest.raises(FileNotFoundError):
            if arm == "checked":
                aw.replace_with_retry_checked(missing, target, lambda: None)
            elif arm == "budget":
                aw.replace_with_retry(missing, target, budget_s=0)
            else:
                aw.replace_with_retry(missing, target)

    assert target.read_bytes() == b"old"
    assert fake_windows.of(target) == 0x22
    assert fake_windows.calls == []
    warned = [r for r in caplog.records if r.name == wfa.logger.name]
    assert len(warned) == 1
    assert "could not read a file's attributes" in warned[0].getMessage()
    assert "FileNotFoundError" in warned[0].getMessage()
    assert "token.secret" not in caplog.text
    assert "staged.tmp" not in caplog.text


def test_posix_reads_no_attributes(tmp_path, monkeypatch):
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)

    def _unexpected(path: str):
        raise AssertionError("attributes read off Windows")

    monkeypatch.setattr(wfa, "_read_attributes", _unexpected)
    target = tmp_path / "x.json"
    target.write_bytes(b"old")

    aw.replace_with_retry(_staged(tmp_path), target)

    assert target.read_bytes() == b"new"


@pytest.mark.parametrize("budget_s", [None, 0])
def test_a_failed_replace_writes_no_attribute(tmp_path, fake_windows, monkeypatch, budget_s):
    target = tmp_path / "held.json"
    target.write_bytes(b"old")
    fake_windows.mark(target, 0x26)
    staged = _staged(tmp_path)

    def _held(src, dst, *args, **kwargs):
        raise PermissionError(32, "The process cannot access the file", str(dst))

    monkeypatch.setattr(aw.os, "replace", _held)

    with pytest.raises(PermissionError):
        aw.replace_with_retry(staged, target, budget_s=budget_s)

    assert fake_windows.calls == []
    assert fake_windows.of(staged) == ARCHIVE
    assert fake_windows.of(target) == 0x26
    assert target.read_bytes() == b"old"


def test_an_interrupted_checked_replace_writes_no_attribute(tmp_path, fake_windows):
    target = tmp_path / "t.json"
    target.write_bytes(b"old")
    fake_windows.mark(target, 0x22)
    staged = _staged(tmp_path)

    def _refuse() -> None:
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        aw.replace_with_retry_checked(staged, target, _refuse)

    assert fake_windows.calls == []
    assert target.read_bytes() == b"old"


def test_the_temp_is_not_marked_while_the_rename_is_retried(tmp_path, fake_windows, monkeypatch):
    target = tmp_path / "history.jsonl"
    target.write_bytes(b"old")
    fake_windows.mark(target, 0x22)
    staged = _staged(tmp_path)
    seen: list[int] = []
    replace = aw.os.replace

    def _refuse_once(src, dst, *args, **kwargs):
        seen.append(fake_windows.of(src))
        if len(seen) == 1:
            raise PermissionError(32, "The process cannot access the file", str(dst))
        replace(src, dst, *args, **kwargs)

    monkeypatch.setattr(aw.os, "replace", _refuse_once)

    aw.replace_with_retry(staged, target)

    assert seen == [ARCHIVE, ARCHIVE]
    assert fake_windows.of(target) == 0x22


def test_a_file_swapped_in_after_the_rename_is_not_marked(tmp_path, fake_windows, monkeypatch):
    target = tmp_path / "t.json"
    target.write_bytes(b"old")
    fake_windows.mark(target, 0x22)
    other = tmp_path / "other.json"
    other.write_bytes(b"other")
    replace = aw.os.replace

    def _replace_then_swap(src, dst, *args, **kwargs):
        replace(src, dst, *args, **kwargs)
        replace(other, dst)

    monkeypatch.setattr(aw.os, "replace", _replace_then_swap)

    aw.replace_with_retry(_staged(tmp_path), target)

    assert target.read_bytes() == b"other"
    assert fake_windows.calls == []
    assert fake_windows.of(target) == ARCHIVE


def test_a_volume_without_file_ids_gets_no_carry(tmp_path, fake_windows, monkeypatch):
    target = tmp_path / "t.json"
    target.write_bytes(b"old")
    fake_windows.mark(target, 0x22)
    other = tmp_path / "other.json"
    other.write_bytes(b"other")
    read = wfa._read_attributes
    replace = aw.os.replace

    def _no_file_id(path: str) -> tuple[os.stat_result, int]:
        info, attributes = read(path)
        _, (fields, extras) = info.__reduce__()
        return os.stat_result((fields[0], 0, *fields[2:]), extras), attributes

    def _replace_then_swap(src, dst, *args, **kwargs):
        replace(src, dst, *args, **kwargs)
        replace(other, dst)

    monkeypatch.setattr(wfa, "_read_attributes", _no_file_id)
    monkeypatch.setattr(aw.os, "replace", _replace_then_swap)

    aw.replace_with_retry(_staged(tmp_path), target)

    assert target.read_bytes() == b"other"
    assert fake_windows.calls == []
    assert fake_windows.of(target) == ARCHIVE


def test_an_interrupt_after_the_rename_keeps_the_bits(tmp_path, fake_windows, monkeypatch):
    target = tmp_path / "t.json"
    target.write_bytes(b"old")
    fake_windows.mark(target, 0x22)
    replace = aw.os.replace

    def _replace_then_interrupt(src, dst, *args, **kwargs):
        replace(src, dst, *args, **kwargs)
        raise KeyboardInterrupt

    monkeypatch.setattr(aw.os, "replace", _replace_then_interrupt)

    with pytest.raises(KeyboardInterrupt):
        aw.replace_with_retry(_staged(tmp_path), target)

    assert target.read_bytes() == b"new"
    assert fake_windows.of(target) == 0x22


def test_a_destination_gone_after_a_failed_replace_logs_nothing(
    tmp_path, fake_windows, monkeypatch, caplog
):
    target = tmp_path / "t.json"
    target.write_bytes(b"old")
    fake_windows.mark(target, 0x22)

    def _remove_then_refuse(src, dst, *args, **kwargs):
        if os.path.exists(dst):
            os.unlink(dst)
        raise PermissionError(32, "The process cannot access the file", str(dst))

    monkeypatch.setattr(aw.os, "replace", _remove_then_refuse)

    with caplog.at_level("WARNING", logger=wfa.logger.name):
        with pytest.raises(PermissionError):
            aw.replace_with_retry(_staged(tmp_path), target, budget_s=0)

    assert not [r for r in caplog.records if r.name == wfa.logger.name]


def _held(src, dst, *args, **kwargs):
    raise PermissionError(5, "Access is denied", str(dst))


@pytest.mark.parametrize("budget_s", [None, 0])
def test_a_failed_replace_puts_the_read_only_bit_back(
    tmp_path, fake_windows, monkeypatch, budget_s
):
    target = tmp_path / "pinned.json"
    target.write_bytes(b"old")
    os.chmod(target, stat.S_IREAD)
    monkeypatch.setattr(aw.os, "replace", _held)

    with pytest.raises(PermissionError):
        aw.replace_with_retry(_staged(tmp_path), target, budget_s=budget_s)

    assert not os.stat(target).st_mode & stat.S_IWRITE
    assert target.read_bytes() == b"old"


def test_a_failed_checked_replace_puts_the_read_only_bit_back(tmp_path, fake_windows, monkeypatch):
    target = tmp_path / "pinned.json"
    target.write_bytes(b"old")
    os.chmod(target, stat.S_IREAD)
    monkeypatch.setattr(aw.os, "replace", _held)

    with pytest.raises(PermissionError):
        aw.replace_with_retry_checked(_staged(tmp_path), target, lambda: None)

    assert not os.stat(target).st_mode & stat.S_IWRITE


def test_an_interrupt_after_the_clear_puts_the_read_only_bit_back(
    tmp_path, fake_windows, monkeypatch
):
    target = tmp_path / "pinned.json"
    target.write_bytes(b"old")
    os.chmod(target, stat.S_IREAD)
    calls = {"n": 0}

    def _refuse_then_interrupt(src, dst, *args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise PermissionError(5, "Access is denied", str(dst))
        assert os.stat(dst).st_mode & stat.S_IWRITE
        raise KeyboardInterrupt

    monkeypatch.setattr(aw.os, "replace", _refuse_then_interrupt)

    with pytest.raises(KeyboardInterrupt):
        aw.replace_with_retry(_staged(tmp_path), target)

    assert calls["n"] == 2
    assert not os.stat(target).st_mode & stat.S_IWRITE


def test_a_file_swapped_in_during_a_failed_replace_stays_writable(
    tmp_path, fake_windows, monkeypatch
):
    target = tmp_path / "pinned.json"
    target.write_bytes(b"old")
    os.chmod(target, stat.S_IREAD)
    other = tmp_path / "other.json"
    other.write_bytes(b"other")
    real_replace = os.replace
    calls = {"n": 0}

    def _swap_then_hold(src, dst, *args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 2:
            real_replace(other, dst)
        raise PermissionError(5, "Access is denied", str(dst))

    monkeypatch.setattr(aw.os, "replace", _swap_then_hold)

    with pytest.raises(PermissionError):
        aw.replace_with_retry(_staged(tmp_path), target)

    assert target.read_bytes() == b"other"
    assert os.stat(target).st_mode & stat.S_IWRITE


def test_a_failed_replace_leaves_a_writable_file_writable(tmp_path, fake_windows, monkeypatch):
    target = tmp_path / "plain.json"
    target.write_bytes(b"old")
    monkeypatch.setattr(aw.os, "replace", _held)

    with pytest.raises(PermissionError):
        aw.replace_with_retry(_staged(tmp_path), target, budget_s=0)

    assert os.stat(target).st_mode & stat.S_IWRITE
    assert target.read_bytes() == b"old"


def test_a_failed_read_only_restore_keeps_the_replace_error_and_names_no_path(
    tmp_path, fake_windows, monkeypatch, caplog
):
    target = tmp_path / "token.secret"
    target.write_bytes(b"old")
    os.chmod(target, stat.S_IREAD)
    monkeypatch.setattr(aw.os, "replace", _held)
    real_chmod = os.chmod

    def _refuse_set(path, mode, *args, **kwargs):
        if not mode & stat.S_IWRITE:
            raise PermissionError(5, "Attribute change refused", str(path))
        real_chmod(path, mode, *args, **kwargs)

    monkeypatch.setattr(wfa.os, "chmod", _refuse_set)

    with caplog.at_level("WARNING", logger=wfa.logger.name):
        with pytest.raises(PermissionError, match="Access is denied"):
            aw.replace_with_retry(_staged(tmp_path), target, budget_s=0)

    warned = [r.getMessage() for r in caplog.records if r.name == wfa.logger.name]
    assert any("read-only" in m for m in warned)
    assert not any("token.secret" in m for m in warned)


@pytest.mark.skipif(sys.platform != "win32", reason="file attributes are Windows-only")
@pytest.mark.parametrize("bits", [0x22, 0x24, 0x26])
def test_real_windows_replace_keeps_hidden_and_system(tmp_path, bits):
    import ctypes

    kernel32 = getattr(ctypes, "WinDLL")("kernel32", use_last_error=True)
    kernel32.GetFileAttributesW.argtypes = [ctypes.c_wchar_p]
    kernel32.GetFileAttributesW.restype = ctypes.c_uint32
    kernel32.SetFileAttributesW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32]

    written = tmp_path / "written.txt"
    replaced = tmp_path / "replaced.txt"
    for target in (written, replaced):
        target.write_bytes(b"old")
        assert kernel32.SetFileAttributesW(str(target), bits)

    aw.atomic_write(written, b"new")
    aw.replace_with_retry(_staged(tmp_path), replaced)

    for target in (written, replaced):
        assert target.read_bytes() == b"new"
        assert kernel32.GetFileAttributesW(str(target)) & 0x06 == bits & 0x06


@pytest.mark.skipif(sys.platform != "win32", reason="file attributes are Windows-only")
@pytest.mark.parametrize("arm", ["count", "budget", "checked"])
def test_real_windows_failed_replace_keeps_read_only(tmp_path, arm):
    import ctypes

    kernel32 = getattr(ctypes, "WinDLL")("kernel32", use_last_error=True)
    kernel32.GetFileAttributesW.argtypes = [ctypes.c_wchar_p]
    kernel32.GetFileAttributesW.restype = ctypes.c_uint32
    kernel32.SetFileAttributesW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32]
    kernel32.CreateFileW.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
    ]
    kernel32.CreateFileW.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]

    target = tmp_path / "pinned.txt"
    target.write_bytes(b"OLD")
    assert kernel32.SetFileAttributesW(str(target), 0x21)
    handle = kernel32.CreateFileW(str(target), 0x80000000, 0x3, None, 3, 0x80, None)
    assert handle not in (None, ctypes.c_void_p(-1).value)
    try:
        try:
            with pytest.raises(PermissionError):
                if arm == "checked":
                    aw.replace_with_retry_checked(_staged(tmp_path), target, lambda: None)
                elif arm == "budget":
                    aw.replace_with_retry(_staged(tmp_path), target, budget_s=0)
                else:
                    aw.replace_with_retry(_staged(tmp_path), target)
        finally:
            kernel32.CloseHandle(handle)

        attributes = kernel32.GetFileAttributesW(str(target))
        assert attributes != 0xFFFFFFFF
        assert attributes & 0x01
        assert target.read_bytes() == b"OLD"
    finally:
        kernel32.SetFileAttributesW(str(target), 0x20)
