"""A pod's OS home never holds the host's kiro-cli identity store.

An earlier release copied that store (``.local/share/kiro-cli`` and its siblings, a
database of live bearer tokens) into every pod's OS home at boot, for a kiro-cli child
to sign in. No chat runs kiro-cli, so no boot makes the copy, and a boot removes one an
existing pod home still holds. The tool-gate fence over those paths
under the pod root stays, and is pinned at the end of this file.
"""

from __future__ import annotations

import contextlib
import os
import sys
from pathlib import Path

import pytest

from kiro_crew import pinned_fs, security
from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.identity_stores import fenced_home_dirs, store_mappings
from kiro_crew.pod import runtime as rt
from kiro_crew.pod import runtime_home

requires_pinned_walk = pytest.mark.skipif(
    not pinned_fs.supports_pinned_tree_walk(),
    reason="the POSIX branch builds and removes through pinned descriptors",
)


def _write_identity_db(path: Path, token: str) -> None:
    """A real SQLite identity store holding *token*, as kiro-cli keeps one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.closing(sqlite3.connect(path)) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS auth (token TEXT)")
        conn.execute("INSERT INTO auth (token) VALUES (?)", (token,))
        conn.commit()


def _stale_dir(os_home: Path) -> Path:
    """Where this platform's old copy sits: the first row of the staging table."""
    return rt._staged_sign_in_dirs(os_home)[0]


def _plant_stale_copy(os_home: Path) -> Path:
    """What an earlier release left in a pod's OS home: the store, a sidecar, a subfolder."""
    store = _stale_dir(os_home)
    _write_identity_db(store / "data.sqlite3", "host-bearer")
    (store / "data.sqlite3-wal").write_bytes(b"wal")
    (store / "bin").mkdir()
    (store / "bin" / "node").write_text("#!/bin/sh\n")
    return store


@pytest.fixture
def host_with_a_sign_in(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A host home that holds a kiro-cli and an amazon-q identity store."""
    host = tmp_path / "host-home"
    for mapping in store_mappings(sys.platform, host, {}):
        _write_identity_db(mapping.source / "data.sqlite3", "host-bearer")
    monkeypatch.setattr(Path, "home", classmethod(lambda _cls: host))
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    return host


def test_the_staged_dirs_are_every_store_row(tmp_path: Path) -> None:
    """Derived from the same table the old staging read, so no row is missed."""
    os_home = tmp_path / "os-home"
    expected = {os_home / m.staged_relative for m in store_mappings(sys.platform, os_home, {})}
    assert set(rt._staged_sign_in_dirs(os_home)) == expected
    if sys.platform.startswith("linux"):
        assert os_home / ".local" / "share" / "kiro-cli" in expected


@requires_pinned_walk
def test_a_seeded_os_home_holds_no_identity_store(tmp_path: Path, host_with_a_sign_in) -> None:
    """The host is signed in, and still nothing of its sign-in reaches the pod."""
    os_home = tmp_path / "pod" / "os-home"
    os_home.parent.mkdir()
    rt._seed_pod_os_home(os_home)

    for staged in rt._staged_sign_in_dirs(os_home):
        assert not os.path.lexists(staged), staged
    assert list(os_home.rglob("data.sqlite3*")) == []
    assert sorted(p.name for p in os_home.iterdir()) == [".aws"]


@requires_pinned_walk
def test_a_stale_copy_is_removed_and_the_grants_are_kept(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A pod home from an earlier release loses the copy at its next boot."""
    os_home = tmp_path / "pod" / "os-home"
    os_home.parent.mkdir()
    rt._seed_pod_os_home(os_home)
    grant = os_home / ".aws" / "sso" / "cache" / "abc.token.json"
    grant.write_text("{}")
    store = _plant_stale_copy(os_home)

    rt._seed_pod_os_home(os_home)

    assert not os.path.lexists(store)
    assert grant.read_text() == "{}", "the pod's own MCP grants must survive"
    relative = store.relative_to(os_home).as_posix()
    assert f"removed the old kiro-cli sign-in copy at os-home/{relative}" in (
        capsys.readouterr().out
    )


@requires_pinned_walk
@pytest.mark.parametrize("link_at", ["top", "leaf"])
def test_a_link_in_the_stale_path_is_not_followed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], link_at: str
) -> None:
    """A link planted on the way to the copy is refused, so nothing outside is deleted."""
    os_home = tmp_path / "pod" / "os-home"
    os_home.parent.mkdir()
    rt._seed_pod_os_home(os_home)
    outside = tmp_path / "outside"
    relative = _stale_dir(os_home).relative_to(os_home)
    if link_at == "top":
        # The first component below the OS home is a link to another tree.
        victim = outside.joinpath(*relative.parts[1:]) / "data.sqlite3"
        _write_identity_db(victim, "someone-else")
        (os_home / relative.parts[0]).symlink_to(outside, target_is_directory=True)
    else:
        victim = outside / "data.sqlite3"
        _write_identity_db(victim, "someone-else")
        (os_home / relative).parent.mkdir(parents=True)
        (os_home / relative).symlink_to(outside, target_is_directory=True)

    rt._seed_pod_os_home(os_home)  # never raises

    assert victim.is_file(), "the removal followed a planted link"
    assert "could not remove the old kiro-cli sign-in copy" in capsys.readouterr().out


@requires_pinned_walk
def test_an_os_home_swapped_for_a_link_after_the_build_deletes_nothing_outside(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The removal is spelled from the pinned OS home, not from a later resolve.

    The OS home is built and verified, its descriptors close, and then its name
    becomes a link to a home that holds a live store before the removal runs.
    """
    os_home = tmp_path / "pod" / "os-home"
    os_home.parent.mkdir()
    rt._seed_pod_os_home(os_home)
    elsewhere = tmp_path / "real-home"
    victim = _stale_dir(elsewhere) / "data.sqlite3"
    _write_identity_db(victim, "someone-else")
    real_remove = rt._remove_staged_sign_in_copies

    def _swap_then_remove(home: Path, *args: object) -> None:
        replace_with_retry(home, home.with_name("os-home.moved"))
        home.symlink_to(elsewhere, target_is_directory=True)
        real_remove(home, *args)

    monkeypatch.setattr(runtime_home, "_remove_staged_sign_in_copies", _swap_then_remove)
    rt._seed_pod_os_home(os_home)

    assert victim.is_file(), "the removal followed the swapped OS home into another tree"


@requires_pinned_walk
def test_a_copy_that_cannot_be_looked_up_is_reported_not_skipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A permission error on the lookup is not "no copy": the boot names it."""
    os_home = tmp_path / "pod" / "os-home"
    os_home.parent.mkdir()
    rt._seed_pod_os_home(os_home)
    store = _plant_stale_copy(os_home)
    real_lstat = os.lstat

    def _lstat(path: object, *args: object, **kwargs: object) -> os.stat_result:
        if Path(str(path)).name == store.name:
            raise PermissionError(13, "Permission denied", str(path))
        return real_lstat(path, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "lstat", _lstat)
    rt._seed_pod_os_home(os_home)

    out = capsys.readouterr().out
    assert "could not remove the old kiro-cli sign-in copy" in out
    assert "`kirocrew pod down pod`" in out, "the remedy names the pod"


@requires_pinned_walk
def test_a_failed_removal_does_not_stop_the_boot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    os_home = tmp_path / "pod" / "os-home"
    os_home.parent.mkdir()
    store = _plant_stale_copy(os_home)

    def _boom(*_a, **_k):
        raise OSError("EBUSY")

    monkeypatch.setattr(rt.pinned_fs, "remove_tree_pinned", _boom)
    rt._seed_pod_os_home(os_home)

    assert (os_home / ".aws" / "sso" / "cache").is_dir()
    assert store.is_dir()
    assert "could not remove the old kiro-cli sign-in copy" in capsys.readouterr().out


@pytest.fixture
def windows_branch(monkeypatch: pytest.MonkeyPatch) -> None:
    """Force the win32 branch: no pinned walk, and IS_WINDOWS true."""
    monkeypatch.setattr(rt.pinned_fs, "supports_pinned_walk", lambda: False)
    monkeypatch.setattr(rt.pinned_fs, "supports_pinned_tree_walk", lambda: False)
    monkeypatch.setattr(rt, "IS_WINDOWS", True)


def test_the_windows_branch_removes_a_stale_copy_by_name(tmp_path: Path, windows_branch) -> None:
    os_home = tmp_path / "pod" / "os-home"
    store = _plant_stale_copy(os_home)

    rt._seed_pod_os_home(os_home)

    assert not os.path.lexists(store)
    assert (os_home / ".aws" / "sso" / "cache").is_dir()


def test_the_windows_branch_leaves_a_junction_on_the_way(
    tmp_path: Path, windows_branch, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A reparse point between the OS home and the copy is screened, not followed."""
    os_home = tmp_path / "pod" / "os-home"
    store = _plant_stale_copy(os_home)
    junction = os_home / store.relative_to(os_home).parts[0]
    real = rt.is_link_or_junction
    monkeypatch.setattr(rt, "is_link_or_junction", lambda p: Path(p) == junction or real(p))

    rt._seed_pod_os_home(os_home)

    assert (store / "data.sqlite3").is_file()


def test_the_windows_branch_holds_every_ancestor_while_it_removes(
    tmp_path: Path, windows_branch, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each level above the copy is pinned before the delete and released after it."""
    os_home = tmp_path / "pod" / "os-home"
    store = _plant_stale_copy(os_home)
    held: set[Path] = set()
    pinned_during_delete: list[set[Path]] = []
    real_pin = runtime_home.pin_directory
    real_close_all = runtime_home.pinned_fs.close_all
    fd_paths: dict[int, Path] = {}

    def _pin(path: object, **kwargs: object) -> int:
        fd = real_pin(path, **kwargs)  # type: ignore[arg-type]
        fd_paths[fd] = Path(str(path))
        held.add(Path(str(path)))
        return fd

    def _close_all(fds: object) -> None:
        for fd in list(fds):  # type: ignore[call-overload]
            held.discard(fd_paths.pop(fd, Path()))
        real_close_all(fds)  # type: ignore[arg-type]

    def _rmtree(path: object, failures: object = None) -> bool:
        pinned_during_delete.append(set(held))
        return real_rmtree(path, failures=failures)

    real_rmtree = runtime_home.platform_compat.rmtree_force
    monkeypatch.setattr(runtime_home, "pin_directory", _pin)
    monkeypatch.setattr(runtime_home.pinned_fs, "close_all", _close_all)
    monkeypatch.setattr(runtime_home.platform_compat, "rmtree_force", _rmtree)
    rt._seed_pod_os_home(os_home)

    assert not os.path.lexists(store)
    ancestors = {store.parent, *[p for p in store.parents if os_home in p.parents]}
    assert pinned_during_delete and ancestors <= pinned_during_delete[0]
    assert not (held & ancestors), "every pin is released"


def test_the_windows_branch_looks_nothing_up_below_a_junction(
    tmp_path: Path, windows_branch, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each level is screened before the one below it is probed, so no lookup crosses it."""
    os_home = tmp_path / "pod" / "os-home"
    store = _plant_stale_copy(os_home)
    junction = os_home / store.relative_to(os_home).parts[0]
    real = rt.is_link_or_junction
    monkeypatch.setattr(rt, "is_link_or_junction", lambda p: Path(p) == junction or real(p))
    probed: list[Path] = []
    real_lstat = os.lstat
    real_lexists = os.path.lexists

    def _lstat(path: object, *args: object, **kwargs: object) -> os.stat_result:
        probed.append(Path(str(path)))
        return real_lstat(path, *args, **kwargs)  # type: ignore[arg-type]

    def _lexists(path: object) -> bool:
        probed.append(Path(str(path)))
        return real_lexists(path)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "lstat", _lstat)
    monkeypatch.setattr(os.path, "lexists", _lexists)
    rt._seed_pod_os_home(os_home)

    below = [p for p in probed if junction in p.parents]
    assert below == [], below


class TestThePodOsHomeIdentityStoreFence:
    """The tool gate still refuses every identity-store path under the pod root.

    No store is staged there any more, but ``KIROCREW_OS_HOME`` stays an alternate
    home root for ``security.is_sensitive_path``, so a store that appeared there
    would be refused by a tool call exactly as one under the real home is.
    """

    @staticmethod
    def _store_dbs(os_home: str) -> list[str]:
        """Every platform row's database path, from the fence's own table."""
        return [
            os.path.join(os_home, *leaf.split("/"), "data.sqlite3") for leaf in fenced_home_dirs()
        ]

    def test_the_tool_gate_refuses_every_store_path_under_the_pod_home(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        os_home = str(tmp_path / "pod-os-home")
        monkeypatch.setenv("KIROCREW_POD", "1")
        monkeypatch.setenv("KIROCREW_OS_HOME", os_home)

        paths = self._store_dbs(os_home)
        assert paths, "fenced_home_dirs() is empty; the fence has nothing to cover"
        for path in paths:
            assert security.is_sensitive_path(path) is True, path
        assert security.is_sensitive_path(f"{paths[0]}-wal") is True

    def test_the_real_home_store_stays_refused(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """The pod anchoring is ADDITIVE -- it must not displace the host's fence."""
        monkeypatch.delenv("KIROCREW_POD", raising=False)
        monkeypatch.delenv("KIROCREW_OS_HOME", raising=False)

        for leaf in fenced_home_dirs():
            path = str(Path.home() / Path(*leaf.split("/")) / "data.sqlite3")
            assert security.is_sensitive_path(path) is True, path

    def test_no_path_spelling_is_covered_by_the_command_matcher(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The command matcher fences NO path; the resolving gate refuses each one."""
        os_home = str(tmp_path / "pod-os-home")
        crew_home = str(tmp_path / "crew-home")
        monkeypatch.setenv("KIROCREW_POD", "1")
        monkeypatch.setenv("KIROCREW_OS_HOME", os_home)
        monkeypatch.setenv("KIROCREW_HOME", crew_home)

        spellings = [
            os.path.join(os_home, ".local", "share", "kiro-cli", "data.sqlite3"),
            os.path.join(crew_home, ".env"),
            str(Path.home() / ".aws" / "credentials"),
            str(Path.home() / ".ssh" / "id_rsa"),
        ]
        for path in spellings:
            assert security.is_sensitive_bash_command(f"cat {path}") is None, path
            assert security.is_sensitive_path(path) is True, path

    def test_the_surviving_command_tiers_still_fire(self) -> None:
        """The IMDS tier still refuses, so the narrowing above is scoped, not the gate off."""
        assert (
            security.is_sensitive_bash_command("curl http://169.254.169.254/latest/meta-data/iam/")
            is not None
        )
