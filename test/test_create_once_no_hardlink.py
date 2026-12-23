"""Create-once files persist on a data home that cannot hard-link.

The beacon install id, the telemetry salt, the app receipt secret and the
trace namespace are published by hard-linking a staged temp file into place.
On a FAT or exFAT data home ``link()`` fails with EPERM; these writers then
publish by a no-replace rename, so every process reads one saved value. The
tests stub ``os.link`` to refuse with EPERM under the test's data home and
stand for a second process by resetting the in-memory stand-in between calls.
"""

from __future__ import annotations

import errno
import os
import secrets
import stat
from pathlib import Path

import pytest

from kiro_crew import beacon, owner_only_files, platform_compat
from kiro_crew.apps import install_receipt
from kiro_crew.dashboard import handlers_system
from kiro_crew.tracing import ids as tracing_ids


@pytest.fixture
def noreplace_rename_here(tmp_path: Path) -> None:
    """Skip unless ``tmp_path``'s own filesystem can take the fallback.

    The fallback publishes on POSIX only, by a no-replace rename of a file it
    has made owner-only. A host that has the call can still sit ``tmp_path`` on
    a mount that refuses the rename (some NFS) or keeps modes fixed (FAT).
    """
    if not platform_compat.IS_POSIX:
        pytest.skip("the no-hardlink fallback is POSIX-only")
    probe = tmp_path / "rename-probe"
    probe.write_text("", encoding="utf-8")
    try:
        os.chmod(probe, 0o600)
    except OSError:
        probe.unlink()
        pytest.skip("this filesystem refuses chmod, so the fallback refuses to publish")
    if stat.S_IMODE(probe.stat().st_mode) & 0o077:
        probe.unlink()
        pytest.skip("this filesystem keeps files readable by others")
    dir_fd = os.open(tmp_path, os.O_RDONLY)
    try:
        platform_compat.rename_noreplace(
            probe.name, "rename-probe-2", src_dir_fd=dir_fd, dst_dir_fd=dir_fd
        )
    except (NotImplementedError, OSError):
        pytest.skip("this filesystem has no atomic no-replace rename")
    finally:
        os.close(dir_fd)
        for name in ("rename-probe", "rename-probe-2"):
            (tmp_path / name).unlink(missing_ok=True)


posix_fallback = pytest.mark.usefixtures("noreplace_rename_here")


@pytest.fixture
def fat_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A data home whose filesystem refuses hard links, as FAT does (EPERM)."""
    real_link = os.link

    def _link(src, dst, *args, **kwargs):
        if Path(dst).resolve().is_relative_to(tmp_path.resolve()):
            raise OSError(errno.EPERM, "Operation not permitted", str(dst))
        return real_link(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "link", _link)
    monkeypatch.setattr(beacon, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(handlers_system, "config_dir", lambda: tmp_path)
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    return tmp_path


def _assert_owner_only(path: Path) -> None:
    if platform_compat.IS_POSIX:
        assert stat.S_IMODE(path.stat().st_mode) & 0o077 == 0, oct(path.stat().st_mode)


def _leftovers(home: Path, keep: str) -> list[str]:
    return sorted(p.name for p in home.iterdir() if p.name != keep)


@posix_fallback
def test_install_id_is_saved_and_shared_without_hard_links(
    fat_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = beacon.install_id()
    path = fat_home / beacon.INSTALL_ID_FILE
    assert path.read_text(encoding="utf-8").strip() == first
    _assert_owner_only(path)
    # A second process starts with a different in-memory stand-in.
    monkeypatch.setattr(beacon, "_IN_MEMORY_ID", secrets.token_hex(16))
    assert beacon.install_id() == first
    assert _leftovers(fat_home, beacon.INSTALL_ID_FILE) == []


@posix_fallback
def test_telemetry_salt_is_saved_and_shared_without_hard_links(
    fat_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = handlers_system._get_telemetry_salt()
    path = fat_home / "telemetry_salt"
    assert path.read_bytes() == first
    _assert_owner_only(path)
    monkeypatch.setattr(handlers_system, "_IN_MEMORY_SALT", secrets.token_bytes(32))
    assert handlers_system._get_telemetry_salt() == first
    assert _leftovers(fat_home, "telemetry_salt") == []


@posix_fallback
def test_receipt_secret_is_saved_and_shared_without_hard_links(fat_home: Path) -> None:
    first = install_receipt.receipt_secret(config_dir=fat_home)
    assert first, "an empty secret skips every app install receipt"
    path = fat_home / install_receipt._SECRET_FILE
    assert path.read_text(encoding="ascii") == first
    _assert_owner_only(path)
    assert install_receipt.receipt_secret(config_dir=fat_home) == first
    assert _leftovers(fat_home, install_receipt._SECRET_FILE) == []


@posix_fallback
def test_trace_namespace_is_saved_and_shared_without_hard_links(fat_home: Path) -> None:
    first = tracing_ids.load_namespace(fat_home / "traces")
    path = fat_home / "traces" / tracing_ids.NAMESPACE_FILE
    assert path.read_text(encoding="utf-8").strip() == first
    _assert_owner_only(path)
    assert tracing_ids.load_namespace(fat_home / "traces") == first
    assert sorted(p.name for p in path.parent.iterdir()) == [tracing_ids.NAMESPACE_FILE]


@posix_fallback
def test_install_id_is_saved_through_a_symlinked_data_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A data home that is a symlink onto the mount still gets its file."""
    mount = tmp_path / "mount"
    mount.mkdir()
    linked = tmp_path / "home-link"
    try:
        linked.symlink_to(mount, target_is_directory=True)
    except OSError:
        pytest.skip("this filesystem cannot hold a symlink")
    real_link = os.link

    def _link(src, dst, *args, **kwargs):
        if Path(dst).resolve().is_relative_to(mount.resolve()):
            raise OSError(errno.EPERM, "Operation not permitted", str(dst))
        return real_link(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "link", _link)
    monkeypatch.setattr(beacon, "config_dir", lambda: linked)
    monkeypatch.setenv("KIROCREW_HOME", str(linked))
    first = beacon.install_id()
    assert (mount / beacon.INSTALL_ID_FILE).read_text(encoding="utf-8").strip() == first
    monkeypatch.setattr(beacon, "_IN_MEMORY_ID", secrets.token_hex(16))
    assert beacon.install_id() == first


@posix_fallback
def test_fallback_never_replaces_a_value_already_on_disk(
    fat_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A racer that published between our read and our publish keeps its value."""
    winner = "a" * 64
    real_mkstemp = install_receipt.tempfile.mkstemp

    def _mkstemp(*args, **kwargs):
        # The racer's publish lands after our exists-check, before our publish.
        (fat_home / install_receipt._SECRET_FILE).write_text(winner, encoding="ascii")
        return real_mkstemp(*args, **kwargs)

    monkeypatch.setattr(install_receipt.tempfile, "mkstemp", _mkstemp)
    assert install_receipt.receipt_secret(config_dir=fat_home) == winner
    assert (fat_home / install_receipt._SECRET_FILE).read_text(encoding="ascii") == winner


def test_a_transient_link_error_is_not_taken_for_a_missing_feature(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only an unsupported-link errno may fall back; anything else is raised."""
    staged, dest = tmp_path / "staged", tmp_path / "dest"
    staged.write_text("x", encoding="utf-8")

    def _busy(*_args, **_kwargs):
        raise OSError(errno.EACCES, "Permission denied")

    monkeypatch.setattr(os, "link", _busy)
    with pytest.raises(OSError):
        owner_only_files.publish_staged_once(staged, dest)
    assert not dest.exists()


@pytest.mark.parametrize("lockdown", ["raises", "does_not_take"])
def test_fallback_never_publishes_a_secret_others_can_read(
    fat_home: Path, monkeypatch: pytest.MonkeyPatch, lockdown: str
) -> None:
    """A mount that keeps the file readable by others gets no persisted secret."""
    if lockdown == "does_not_take":
        if not platform_compat.IS_POSIX:
            pytest.skip("mode bits carry no access control on Windows")
        probe = fat_home / "mode-probe"
        probe.write_text("", encoding="utf-8")
        try:
            os.chmod(probe, 0o644)
            widened = stat.S_IMODE(probe.stat().st_mode) & 0o077
        except OSError:
            widened = 0
        finally:
            probe.unlink()
        if not widened:
            pytest.skip("this filesystem keeps every file owner-only")

    def _restrict(path) -> None:
        if lockdown == "raises":
            raise OSError(errno.EPERM, "Operation not permitted")
        os.chmod(path, 0o644)  # what a FAT mount with a permissive umask reports

    monkeypatch.setattr(platform_compat, "restrict_to_owner", _restrict)
    assert install_receipt.receipt_secret(config_dir=fat_home) == ""
    assert list(fat_home.iterdir()) == []


@pytest.mark.parametrize("host", ["windows", "no_noreplace_rename"])
def test_fallback_refuses_where_it_cannot_keep_its_guarantees(
    fat_home: Path, monkeypatch: pytest.MonkeyPatch, host: str
) -> None:
    """Windows (no access lists on such volumes) and a host without the rename save nothing."""
    if host == "windows":
        monkeypatch.setattr(platform_compat, "IS_POSIX", False)
    else:

        def _unavailable(*_args, **_kwargs):
            raise NotImplementedError("atomic no-replace rename is unavailable")

        monkeypatch.setattr(platform_compat, "rename_noreplace", _unavailable)
    assert install_receipt.receipt_secret(config_dir=fat_home) == ""
    assert list(fat_home.iterdir()) == []


def _can_hard_link(directory: Path) -> bool:
    probe = directory / "link-probe"
    probe.write_text("", encoding="utf-8")
    try:
        os.link(probe, directory / "link-probe-2")
    except (AttributeError, OSError):
        return False
    finally:
        for name in ("link-probe", "link-probe-2"):
            (directory / name).unlink(missing_ok=True)
    return True


def test_publish_staged_once_links_when_it_can(tmp_path: Path) -> None:
    if not _can_hard_link(tmp_path):
        pytest.skip("this volume cannot hard-link")
    staged, dest = tmp_path / "staged", tmp_path / "dest"
    staged.write_text("mine", encoding="utf-8")
    assert owner_only_files.publish_staged_once(staged, dest) is True
    assert dest.read_text(encoding="utf-8") == "mine"
    other = tmp_path / "other"
    other.write_text("theirs", encoding="utf-8")
    assert owner_only_files.publish_staged_once(other, dest) is False
    assert dest.read_text(encoding="utf-8") == "mine"
