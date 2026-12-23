"""The profile freshness check reuses its directory listing without missing an edit.

Every gated tool call fingerprints the profiles directory. The name listing is
reused while the directory's own stat is unchanged; each file is still stat'd on
every call, so an edit is enforced on the very next call.
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.platform import governance_profiles as gp
from kiro_crew.platform.governance import resolve

_GATE_CALLS = 20


@pytest.fixture
def profiles_dir(tmp_path, monkeypatch):
    d = tmp_path / "profiles"
    d.mkdir()
    monkeypatch.setattr(gp, "_PROFILES_DIR", d)
    gp.reset_store()
    yield d
    gp.reset_store()


@pytest.fixture
def settled(monkeypatch):
    # A directory made inside a test is never two seconds old, so the settle window
    # is moved back far enough for the listing to count as settled.
    monkeypatch.setattr(gp, "_LISTING_SETTLE_NS", -(10**15), raising=False)
    # Reuse is pinned on, so these counts hold on every platform's filesystem.
    monkeypatch.setattr(gp, "_dir_times_track_entries", lambda st_dev: True, raising=False)
    monkeypatch.setattr(
        gp,
        "_start_listing_probe",
        lambda key, dir_sig: gp._classify_listing_directory(key, dir_sig),
        raising=False,
    )


@pytest.fixture
def listings(profiles_dir, monkeypatch):
    calls: list[str] = []
    real_iterdir = Path.iterdir

    def _counting(self, *args, **kwargs):
        if str(self) == str(profiles_dir):
            calls.append(str(self))
        return real_iterdir(self, *args, **kwargs)

    monkeypatch.setattr(Path, "iterdir", _counting)
    return calls


def _pin_directory_times(
    monkeypatch, directory: Path, *, mtime_ns: int, ctime_ns: int
) -> tuple[int, int, int, int]:
    real_stat = Path.stat
    current = real_stat(directory)
    pinned = SimpleNamespace(
        st_dev=current.st_dev,
        st_ino=current.st_ino,
        st_mtime_ns=mtime_ns,
        st_ctime_ns=ctime_ns,
    )

    def _stat(self, *args, **kwargs):
        if self == directory:
            return pinned
        return real_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", _stat)
    return (pinned.st_dev, pinned.st_ino, pinned.st_mtime_ns, pinned.st_ctime_ns)


def _cron_profile(allow: list[str]) -> str:
    return json.dumps(
        {
            "name": "cron",
            "bind": {"type": "surface", "id": "cron"},
            "tools": {"mode": "allow", "allow": allow},
        }
    )


def _permits(op: str) -> bool:
    prof = gp.resolve_active_scope("cron:j:r")
    assert prof is not None and prof.name == "cron"
    return resolve(None, prof, "tools", op).permitted


def test_settled_directory_listing_is_reused_after_classification(profiles_dir, settled, listings):
    (profiles_dir / "cron.json").write_text(_cron_profile(["read"]))

    for _ in range(_GATE_CALLS):
        assert _permits("read")

    # The first signature is classified, then one extra relist caches that verdict.
    assert len(listings) == 3


def test_whole_second_directory_times_are_listed_on_every_call(
    profiles_dir, settled, monkeypatch, listings
):
    (profiles_dir / "cron.json").write_text(_cron_profile(["read"]))
    _pin_directory_times(
        monkeypatch,
        profiles_dir,
        mtime_ns=1_000_000_000,
        ctime_ns=2_000_000_000,
    )

    for _ in range(3):
        assert gp._profile_names(profiles_dir) == ("cron.json",)

    assert len(listings) == 3


def test_unclassified_signature_does_not_read_mount_table_on_calling_thread(
    profiles_dir, monkeypatch, listings
):
    (profiles_dir / "cron.json").write_text(_cron_profile(["read"]))
    monkeypatch.setattr(gp, "_LISTING_SETTLE_NS", -(10**15), raising=False)
    signature = _pin_directory_times(
        monkeypatch,
        profiles_dir,
        mtime_ns=1_000_000_001,
        ctime_ns=2_000_000_001,
    )
    mount_reads: list[int] = []
    probe_requests: list[tuple[str, tuple[int, int, int, int]]] = []
    monkeypatch.setattr(
        gp,
        "_dir_times_track_entries",
        lambda st_dev: mount_reads.append(st_dev) or True,
    )
    monkeypatch.setattr(
        gp,
        "_start_listing_probe",
        lambda key, dir_sig: probe_requests.append((key, dir_sig)),
        raising=False,
    )

    for _ in range(3):
        assert gp._profile_names(profiles_dir) == ("cron.json",)

    assert mount_reads == []
    assert probe_requests == [(str(profiles_dir), signature)]
    assert len(listings) == 3


def test_positive_probe_verdict_caches_the_next_listing(profiles_dir, monkeypatch, listings):
    (profiles_dir / "cron.json").write_text(_cron_profile(["read"]))
    monkeypatch.setattr(gp, "_LISTING_SETTLE_NS", -(10**15), raising=False)
    _pin_directory_times(
        monkeypatch,
        profiles_dir,
        mtime_ns=1_000_000_001,
        ctime_ns=2_000_000_001,
    )
    probes: list[int] = []
    monkeypatch.setattr(
        gp,
        "_dir_times_track_entries",
        lambda st_dev: probes.append(st_dev) or True,
    )
    monkeypatch.setattr(
        gp,
        "_start_listing_probe",
        lambda key, dir_sig: gp._classify_listing_directory(key, dir_sig),
        raising=False,
    )

    for _ in range(3):
        assert gp._profile_names(profiles_dir) == ("cron.json",)

    assert len(probes) == 1
    assert len(listings) == 2


def test_a_probe_that_raises_lets_a_later_call_probe_again(profiles_dir, monkeypatch, listings):
    (profiles_dir / "cron.json").write_text(_cron_profile(["read"]))
    monkeypatch.setattr(gp, "_LISTING_SETTLE_NS", -(10**15), raising=False)
    _pin_directory_times(
        monkeypatch,
        profiles_dir,
        mtime_ns=1_000_000_001,
        ctime_ns=2_000_000_001,
    )
    probe_results = iter([RuntimeError("mount table unreadable"), True])

    def _probe(st_dev):
        result = next(probe_results)
        if isinstance(result, Exception):
            raise result
        return result

    def _start_and_let_the_thread_die(key, dir_sig):
        with contextlib.suppress(RuntimeError):
            gp._classify_listing_directory(key, dir_sig)

    monkeypatch.setattr(gp, "_dir_times_track_entries", _probe)
    monkeypatch.setattr(gp, "_start_listing_probe", _start_and_let_the_thread_die, raising=False)

    for _ in range(4):
        assert gp._profile_names(profiles_dir) == ("cron.json",)

    # The failed probe and the successful one each leave their call uncached; the
    # third call caches and the fourth reuses it.
    assert len(listings) == 3


def test_listing_taken_right_after_a_change_is_not_reused(profiles_dir, monkeypatch, listings):
    monkeypatch.setattr(gp, "_LISTING_SETTLE_NS", 10**15, raising=False)
    (profiles_dir / "cron.json").write_text(_cron_profile(["read"]))

    for _ in range(_GATE_CALLS):
        assert _permits("read")

    assert len(listings) == _GATE_CALLS + 1


def test_listing_is_not_reused_where_directory_times_are_untrusted(
    profiles_dir, settled, monkeypatch, listings
):
    monkeypatch.setattr(gp, "_dir_times_track_entries", lambda st_dev: False)
    (profiles_dir / "cron.json").write_text(_cron_profile(["read"]))

    for _ in range(_GATE_CALLS):
        assert _permits("read")

    assert len(listings) == _GATE_CALLS + 1


def test_backward_wall_clock_step_invalidates_reused_listing(
    profiles_dir, settled, monkeypatch, listings
):
    wall_ns = [2_000_000_000_000_000_000]
    monotonic_ns = [100_000_000_000]
    monkeypatch.setattr(
        gp,
        "time",
        SimpleNamespace(time_ns=lambda: wall_ns[0], monotonic_ns=lambda: monotonic_ns[0]),
    )
    (profiles_dir / "cron.json").write_text(_cron_profile(["read"]))

    assert gp._profile_names(profiles_dir) == ("cron.json",)
    wall_ns[0] -= 2_000_000_000
    monotonic_ns[0] += 1_000_000_000

    assert gp._profile_names(profiles_dir) == ("cron.json",)
    assert len(listings) == 2


def test_listing_survives_a_half_second_backward_step_but_not_more(
    profiles_dir, settled, monkeypatch, listings
):
    wall_ns = [2_000_000_000_000_000_000]
    monotonic_ns = [100_000_000_000]
    monkeypatch.setattr(
        gp,
        "time",
        SimpleNamespace(time_ns=lambda: wall_ns[0], monotonic_ns=lambda: monotonic_ns[0]),
    )
    (profiles_dir / "cron.json").write_text(_cron_profile(["read"]))

    assert gp._profile_names(profiles_dir) == ("cron.json",)
    # The first call starts classification; the second caches the same clock offset.
    assert gp._profile_names(profiles_dir) == ("cron.json",)
    wall_ns[0] -= 500_000_000
    assert gp._profile_names(profiles_dir) == ("cron.json",)
    wall_ns[0] += 3_600_000_000_000
    assert gp._profile_names(profiles_dir) == ("cron.json",)
    assert len(listings) == 2

    wall_ns[0] -= 3_600_000_000_001
    assert gp._profile_names(profiles_dir) == ("cron.json",)
    assert len(listings) == 3


def test_untrusted_mount_is_probed_once_per_directory_signature(profiles_dir, settled, monkeypatch):
    probes: list[int] = []

    def _does_not_track_entries(st_dev: int) -> bool:
        probes.append(st_dev)
        return False

    monkeypatch.setattr(gp, "_dir_times_track_entries", _does_not_track_entries)
    (profiles_dir / "cron.json").write_text(_cron_profile(["read"]))

    assert gp._profile_names(profiles_dir) == ("cron.json",)
    assert gp._profile_names(profiles_dir) == ("cron.json",)
    st = profiles_dir.stat()
    os.utime(profiles_dir, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
    assert gp._profile_names(profiles_dir) == ("cron.json",)

    assert len(probes) == 2


def test_in_place_edit_is_enforced_on_the_next_call(profiles_dir, settled, listings):
    path = profiles_dir / "cron.json"
    path.write_text(_cron_profile(["read", "code"]))
    assert _permits("code")
    listed = len(listings)

    path.write_text(_cron_profile(["read"]))

    assert not _permits("code")
    assert _permits("read")
    # The edit is caught by the file stat. The first call finished classification,
    # so the next call relists to cache the verdict before the reload lists once.
    assert len(listings) == listed + 2


def test_replaced_profile_file_is_enforced_on_the_next_call(profiles_dir, settled):
    path = profiles_dir / "cron.json"
    path.write_text(_cron_profile(["read", "code"]))
    assert _permits("code")

    staged = profiles_dir / "cron.json.tmp"
    staged.write_text(_cron_profile(["read"]))
    replace_with_retry(staged, path)

    assert not _permits("code")


def _add_cron_after_other(profiles_dir: Path) -> None:
    (profiles_dir / "other.json").write_text(
        json.dumps({"name": "other", "bind": {"type": "surface", "id": "heartbeat"}})
    )
    assert gp.get_store_profile("other") is not None
    assert gp.get_store_profile("cron") is None
    (profiles_dir / "cron.json").write_text(_cron_profile(["read"]))


def test_new_profile_file_is_seen_on_the_next_call(profiles_dir):
    # Both files land inside the settle window, so the listing between them is
    # never reused, even when both writes share one directory timestamp.
    _add_cron_after_other(profiles_dir)

    assert _permits("read")


def test_new_profile_file_is_seen_after_a_reused_listing(profiles_dir, settled):
    _add_cron_after_other(profiles_dir)
    # Past the settle window a new entry always lands on a later directory
    # timestamp; the test moves the timestamp instead of waiting for it.
    st = profiles_dir.stat()
    os.utime(profiles_dir, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))

    assert _permits("read")


def test_deleted_directory_is_seen_as_absent(profiles_dir, settled):
    path = profiles_dir / "cron.json"
    path.write_text(_cron_profile(["read"]))
    assert gp._dir_fingerprint(profiles_dir)[0][0] == "cron.json"

    path.unlink()
    profiles_dir.rmdir()

    assert gp._dir_fingerprint(profiles_dir) == (("<absent>", str(profiles_dir)),)


_linux_only = pytest.mark.skipif(
    not sys.platform.startswith("linux") or not hasattr(os, "makedev"),
    reason="the mount table is read only on Linux",
)


def _mount_line(major: int, minor: int, fs_type: str) -> str:
    return f"36 35 {major}:{minor} / /profiles rw,relatime shared:1 - {fs_type} /dev/x rw\n"


@pytest.fixture
def mountinfo(tmp_path, monkeypatch):
    path = tmp_path / "mountinfo"
    monkeypatch.setattr(gp, "_MOUNTINFO", path)
    return path


@_linux_only
@pytest.mark.parametrize(
    ("fs_type", "tracks"), [("ext4", True), ("fuse.s3fs", False), ("nfs4", False)]
)
def test_mount_type_decides_whether_directory_times_are_trusted(mountinfo, fs_type, tracks):
    mountinfo.write_text(_mount_line(1, 2, "proc") + _mount_line(259, 3, fs_type))

    assert gp._dir_times_track_entries(os.makedev(259, 3)) is tracks


@_linux_only
def test_device_missing_from_the_mount_table_is_not_trusted(mountinfo):
    mountinfo.write_text(_mount_line(259, 3, "ext4"))

    assert gp._dir_times_track_entries(os.makedev(259, 4)) is False


@_linux_only
def test_device_id_given_to_a_later_mount_is_judged_by_that_mount(mountinfo):
    dev = os.makedev(0, 45)
    mountinfo.write_text(_mount_line(0, 45, "tmpfs"))
    assert gp._dir_times_track_entries(dev) is True

    mountinfo.write_text(_mount_line(0, 45, "fuse.s3fs"))

    assert gp._dir_times_track_entries(dev) is False


@_linux_only
def test_missing_mount_table_is_not_trusted(mountinfo):
    assert gp._dir_times_track_entries(os.makedev(259, 3)) is False
