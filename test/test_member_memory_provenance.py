"""Lost ancestry cannot turn an isolated process into a host owner.

All process trees and kernel responses here are synthetic. No process detaches,
enters a namespace, starts a gateway or mints an owner token.
"""

from __future__ import annotations

import ctypes
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from kiro_crew import member_memory_auth as auth
from kiro_crew import platform_compat as pc

# This file replaces ctypes.CDLL, find_library or a cached libc handle for a test,
# so the shared macOS handle caches are put back after each one (see conftest.py).
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")


@pytest.fixture
def provenance(tmp_path, monkeypatch):
    parent = {42: 1, 45: 42}
    namespaces = {100: "host", 42: "runtime", 45: "runtime"}
    # The owner belongs to the synthetic process tree, independent of pytest's PID.
    monkeypatch.setattr(auth, "os", SimpleNamespace(**{**vars(os), "getpid": lambda: 100}))
    monkeypatch.setattr(auth, "sys", SimpleNamespace(platform="linux", modules=sys.modules))
    monkeypatch.setattr(auth, "_request_peer_pid", lambda request: 45)
    monkeypatch.setattr(pc, "get_ppid", lambda pid: parent.get(pid, 1))
    monkeypatch.setattr(pc, "get_process_start_id", lambda pid: f"start-{pid}")
    monkeypatch.setattr(
        pc, "process_namespaces_match", lambda pid, other: namespaces[pid] == namespaces[other]
    )
    request = {"internal_auth": True}
    request = SimpleNamespace(get=request.get, headers={})
    return SimpleNamespace(parent=parent, namespaces=namespaces, request=request, home=tmp_path)


def test_unowned_host_keeps_v1_and_owner_bootstrap(provenance):
    provenance.parent[45] = 1
    provenance.namespaces[45] = "host"
    assert auth.local_owner_bootstrap_allowed(provenance.request)


def _register_spawned_backend(monkeypatch, pid, *, name="crew-tunnel", live=True, adopted=False):
    """Make *pid* the gateway's own app-backend record for *name*."""
    from kiro_crew.apps import backend as apps_backend

    record = apps_backend.AppProcess(
        app_name=name,
        pid=pid,
        proc=None if adopted else SimpleNamespace(poll=lambda: None if live else 0),
        adopted_pids=[pid] if adopted else [],
    )
    monkeypatch.setattr(apps_backend, "_processes", {name: record})


def test_a_sandboxed_app_backend_still_bootstraps_the_owner(provenance, monkeypatch):
    """Every app backend gets its own namespace, so the match can never hold."""
    assert auth._verified_host_process(45) is False
    assert not auth.local_owner_bootstrap_allowed(provenance.request)

    _register_spawned_backend(monkeypatch, 45)
    assert auth.local_owner_bootstrap_allowed(provenance.request)


def test_an_adopted_backend_is_not_owner_provenance(provenance, monkeypatch):
    """We hold no handle, so that pid is another supervisor's to vouch for."""
    _register_spawned_backend(monkeypatch, 45, adopted=True)
    assert not auth.local_owner_bootstrap_allowed(provenance.request)


def test_an_exited_backend_is_not_owner_provenance(provenance, monkeypatch):
    """A reaped pid can already belong to something else."""
    _register_spawned_backend(monkeypatch, 45, live=False)
    assert not auth.local_owner_bootstrap_allowed(provenance.request)


def test_unknown_namespace_identity_never_grants_owner(provenance, monkeypatch):
    monkeypatch.setattr(pc, "process_namespaces_match", lambda *args: None)
    monkeypatch.setattr(
        pc, "process_mount_namespaces_match_without_user_namespaces", lambda *args: None
    )
    assert not auth.local_owner_bootstrap_allowed(provenance.request)


@pytest.mark.parametrize("fallback,expected", [(True, True), (False, False), (None, False)])
def test_a_kernel_without_user_namespaces_admits_only_a_shared_mount_view(
    provenance, monkeypatch, fallback, expected
):
    """The mount-only answer decides only when the full comparison is unknown."""
    monkeypatch.setattr(pc, "process_namespaces_match", lambda *args: None)
    calls = []

    def mount_only(pid, other):
        calls.append((pid, other))
        return fallback

    monkeypatch.setattr(pc, "process_mount_namespaces_match_without_user_namespaces", mount_only)
    assert auth._verified_host_process(45) is expected
    assert auth.local_owner_bootstrap_allowed(provenance.request) is expected
    assert calls[0] == (45, 100)

    monkeypatch.setattr(pc, "process_namespaces_match", lambda *args: False)
    calls.clear()
    assert not auth.local_owner_bootstrap_allowed(provenance.request)
    assert calls == []


@pytest.mark.parametrize("sandboxed,expected", [(True, False), (False, True), (None, False)])
def test_macos_unknown_ancestry_needs_positive_unsandboxed_state(
    provenance, monkeypatch, sandboxed, expected
):
    monkeypatch.setattr(auth, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(pc, "process_is_sandboxed", lambda pid: sandboxed)
    provenance.parent[45] = 1
    assert auth.local_owner_bootstrap_allowed(provenance.request) is expected


@pytest.mark.parametrize("platform,expected", [("win32", True), ("unsupported", False)])
def test_native_windows_v1_and_unknown_platform_contract(
    provenance, monkeypatch, platform, expected
):
    monkeypatch.setattr(auth, "sys", SimpleNamespace(platform=platform))
    provenance.parent[45] = 1
    assert auth.local_owner_bootstrap_allowed(provenance.request) is expected


@pytest.mark.parametrize("different", [None, "user", "mnt"])
def test_namespace_comparison_checks_both_kernel_identities(monkeypatch, different):
    monkeypatch.setattr(pc, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(pc, "get_process_start_id", lambda pid: f"start-{pid}")
    reads = []

    def path(name):
        reads.append(name)
        inode = 2 if name == f"/proc/45/ns/{different}" else 1
        return SimpleNamespace(stat=lambda: SimpleNamespace(st_dev=4, st_ino=inode))

    monkeypatch.setattr(pc, "Path", path)
    assert pc.process_namespaces_match(45, 42) is (different is None)
    assert set(reads) == {f"/proc/{pid}/ns/{ns}" for pid in (45, 42) for ns in ("user", "mnt")}


@pytest.mark.parametrize("failure", ["denied", "missing", "recycled"])
def test_namespace_probe_failure_is_unknown(monkeypatch, failure):
    monkeypatch.setattr(pc, "sys", SimpleNamespace(platform="linux"))
    starts = iter(["before", "reference", "after", "reference"])
    monkeypatch.setattr(
        pc, "get_process_start_id", lambda pid: next(starts) if failure == "recycled" else "start"
    )

    def stat():
        if failure == "denied":
            raise PermissionError
        if failure == "missing":
            raise FileNotFoundError
        return SimpleNamespace(st_dev=4, st_ino=1)

    monkeypatch.setattr(pc, "Path", lambda name: SimpleNamespace(stat=stat))
    assert pc.process_namespaces_match(45, 42) is None


@pytest.mark.parametrize(
    "kernel,expected",
    [
        ("no-userns", True),
        ("no-userns-other-mnt", False),
        ("userns", None),
        ("userns-denied", None),
        ("recycled", None),
    ],
)
def test_mount_only_fallback_needs_a_kernel_without_user_namespaces(monkeypatch, kernel, expected):
    monkeypatch.setattr(pc, "sys", SimpleNamespace(platform="linux"))
    starts = iter(["before", "reference", "after", "reference"])
    monkeypatch.setattr(
        pc, "get_process_start_id", lambda pid: next(starts) if kernel == "recycled" else "start"
    )

    def path(name):
        def stat():
            if name.endswith("/ns/user"):
                if kernel == "userns-denied":
                    raise PermissionError
                if kernel != "userns":
                    raise FileNotFoundError
            inode = 2 if kernel == "no-userns-other-mnt" and name == "/proc/45/ns/mnt" else 1
            return SimpleNamespace(st_dev=4, st_ino=inode)

        return SimpleNamespace(stat=stat)

    monkeypatch.setattr(pc, "Path", path)
    assert pc.process_mount_namespaces_match_without_user_namespaces(45, 42) is expected


@pytest.mark.parametrize("platform", ["win32", "darwin", "unsupported"])
def test_namespace_probe_is_unknown_on_other_platforms(monkeypatch, platform):
    monkeypatch.setattr(pc, "sys", SimpleNamespace(platform=platform))
    assert pc.process_namespaces_match(45, 42) is None


@pytest.mark.parametrize("result,expected", [(0, False), (1, True), (-1, None), (2, None)])
def test_seatbelt_probe_queries_only_and_checks_its_result(monkeypatch, result, expected):
    monkeypatch.setattr(pc, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(pc, "get_process_start_id", lambda pid: "start")
    check = Mock(return_value=result)
    load = Mock(return_value=SimpleNamespace(sandbox_check=check))
    monkeypatch.setattr(pc.ctypes, "CDLL", load)
    assert pc.process_is_sandboxed(45) is expected
    load.assert_called_once_with("/usr/lib/libsandbox.dylib", use_errno=True)
    check.assert_called_once_with(45, None, 0)


@pytest.mark.parametrize("failure", ["unavailable", "recycled"])
def test_seatbelt_probe_unavailability_is_unknown(monkeypatch, failure):
    monkeypatch.setattr(pc, "sys", SimpleNamespace(platform="darwin"))
    starts = iter(["before", "after"])
    monkeypatch.setattr(pc, "get_process_start_id", lambda pid: next(starts))
    load = Mock(return_value=SimpleNamespace(sandbox_check=Mock(return_value=0)))
    if failure == "unavailable":
        load.side_effect = OSError
    monkeypatch.setattr(pc.ctypes, "CDLL", load)
    assert pc.process_is_sandboxed(45) is None


@pytest.mark.parametrize("platform", ["win32", "linux", "unsupported"])
def test_seatbelt_probe_is_unknown_on_other_platforms(monkeypatch, platform):
    monkeypatch.setattr(pc, "sys", SimpleNamespace(platform=platform))
    assert pc.process_is_sandboxed(45) is None


@pytest.fixture
def seatbelt_read_probe(monkeypatch):
    monkeypatch.setattr(pc, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(pc, "get_process_start_id", lambda pid: "start")
    check = Mock(return_value=0)
    library = SimpleNamespace(sandbox_check=check)
    load = Mock(return_value=library)
    integer = Mock(in_dll=Mock(return_value=SimpleNamespace(value=0x100)))
    # Replace this module's ctypes binding, not the interpreter-wide ctypes
    # classes that other fixtures and real process helpers may be using.
    monkeypatch.setattr(
        pc, "ctypes", SimpleNamespace(CDLL=load, c_int=integer, c_char_p=ctypes.c_char_p)
    )
    return SimpleNamespace(check=check, library=library, load=load, integer=integer)


@pytest.mark.parametrize("result,expected", [(0, True), (1, False), (-1, None), (2, None)])
def test_seatbelt_read_probe_uses_path_filter_and_variadic_abi(
    tmp_path, seatbelt_read_probe, result, expected
):
    probe = seatbelt_read_probe
    probe.check.return_value = result
    target = tmp_path.resolve() / "memory.db"
    assert pc.process_can_read_under_sandbox(45, target) is expected
    probe.load.assert_called_once_with("/usr/lib/libsandbox.dylib", use_errno=True)
    probe.integer.in_dll.assert_called_once_with(probe.library, "SANDBOX_CHECK_NO_REPORT")
    assert probe.check.argtypes == [probe.integer, ctypes.c_char_p, probe.integer]
    assert probe.check.restype is probe.integer
    pid, operation, flags, path = probe.check.call_args.args
    assert (pid, operation, flags, path.value) == (
        45,
        b"file-read-data",
        0x101,
        os.fsencode(target),
    )
    assert not target.exists()


@pytest.mark.parametrize("failure", ["library", "symbol", "query", "recycled", "no_start"])
def test_seatbelt_read_probe_unknown_never_grants(
    tmp_path, monkeypatch, seatbelt_read_probe, failure
):
    probe = seatbelt_read_probe
    if failure == "library":
        probe.load.side_effect = OSError
    elif failure == "symbol":
        probe.integer.in_dll.side_effect = ValueError
    elif failure == "query":
        probe.check.side_effect = OSError
    else:
        starts = iter([None, None] if failure == "no_start" else ["before", "after"])
        monkeypatch.setattr(pc, "get_process_start_id", lambda pid: next(starts))
    assert pc.process_can_read_under_sandbox(45, tmp_path.resolve() / "memory.db") is None


@pytest.mark.parametrize("platform", ["linux", "win32", "unsupported"])
def test_seatbelt_read_probe_other_platforms_are_unknown(
    tmp_path, monkeypatch, seatbelt_read_probe, platform
):
    monkeypatch.setattr(pc, "sys", SimpleNamespace(platform=platform))
    assert pc.process_can_read_under_sandbox(45, tmp_path.resolve() / "memory.db") is None
    seatbelt_read_probe.load.assert_not_called()


@pytest.mark.parametrize("pid", [True, 0, 1, -1, "45"])
def test_seatbelt_read_probe_rejects_invalid_pid(tmp_path, seatbelt_read_probe, pid):
    assert pc.process_can_read_under_sandbox(pid, tmp_path.resolve() / "memory.db") is None
    seatbelt_read_probe.load.assert_not_called()


def test_seatbelt_read_probe_requires_absolute_path(seatbelt_read_probe):
    assert pc.process_can_read_under_sandbox(45, Path("memory.db")) is None
    seatbelt_read_probe.load.assert_not_called()
