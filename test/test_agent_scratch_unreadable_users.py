"""A live process the sweep cannot read must not lose its scratch tree to a delete.

``agent_scratch_users.scratch_users`` reads a process's working directory, open
descriptors and environment. A process that is not dumpable refuses all three, so
it could use a dead owner's tree with nothing to say so, and the sweep deleted
the tree under it after an idle hour. Such a tree now waits
``_HIDDEN_USER_IDLE_SECONDS`` with no write. A process that started before the tree
was created holds nothing, so the cleanup of newer trees goes on beside a
long-lived ``ssh-agent``.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import time
import types
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from kiro_crew import agent_scratch as sc
from kiro_crew import agent_scratch_users as users

try:
    from kiro_crew import agent_scratch_hidden as probe
except ImportError:  # prove.py imports this file with the fix reverted
    probe = types.SimpleNamespace(possible_user=lambda hidden, tree: None)

#: The real check, bound before the suite's per-test guard replaces it.
_possible_user = probe.possible_user

#: Says it is running once it is not dumpable, then blocks until its stdin closes.
_NOT_DUMPABLE = """
import ctypes, sys
assert ctypes.CDLL(None).prctl(4, 0, 0, 0, 0) == 0
print("ready", flush=True)
sys.stdin.read()
"""

_WAIT_SECONDS = 60


@pytest.fixture
def scratch_root(monkeypatch, tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(sc, "config_dir", lambda: home)
    return home / "scratch"


@contextmanager
def _not_dumpable_user(tree: Path, cwd: Path | None = None) -> Iterator[int]:
    """The pid of a live process started in *tree* (or *cwd*) that is not dumpable."""
    child = subprocess.Popen(
        [sys.executable, "-I", "-c", _NOT_DUMPABLE],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        env={**os.environ, **sc.scratch_env(tree)},
        cwd=cwd or tree,
        start_new_session=True,
    )
    assert child.stdin is not None and child.stdout is not None
    try:
        assert child.stdout.readline() == b"ready\n"
        yield child.pid
    finally:
        child.stdin.close()
        child.stdout.close()
        try:
            child.wait(timeout=_WAIT_SECONDS)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(timeout=_WAIT_SECONDS)


@pytest.mark.skipif(sys.platform != "linux", reason="only Linux has the dumpable flag")
def test_a_user_that_cannot_be_read_keeps_its_tree_until_the_long_idle_wait_ends(
    scratch_root: Path, monkeypatch, caplog
) -> None:
    tree = sc.allocate_scratch("dashboard-chat-89")
    (tree / "work.txt").write_text("kept")
    gone = subprocess.Popen([sys.executable, "-I", "-c", ""], start_new_session=True)
    assert gone.wait(timeout=_WAIT_SECONDS) == 0
    assert sc.record_owner(tree, gone.pid) == "recorded"
    later = time.time() + 2 * sc._UNOWNED_GRACE_SECONDS

    # The child's parent is this test, which stands for what adopts a dead agent's orphans.
    monkeypatch.setattr(
        probe, "adopters", lambda: (frozenset({os.getpid()}), frozenset()), raising=False
    )
    with _not_dumpable_user(tree) as pid:
        try:
            listed = os.listdir("/proc")
        except OSError:
            listed = []
        if str(pid) not in listed:
            pytest.skip("this host's /proc cannot be listed or leaves the process out")
        if users._readlink(f"/proc/{pid}/cwd") is not None:
            pytest.skip("this user may read every process, so nothing is hidden from it")
        # Whatever else this host runs is not this test's subject.
        monkeypatch.setattr(
            probe,
            "possible_user",
            lambda hidden, at: _possible_user([h for h in hidden if h[0] == pid], at),
            raising=False,
        )
        with caplog.at_level(logging.WARNING, logger=sc.logger.name):
            assert sc.sweep_dead_scratch(now=later) == 0
        assert tree.is_dir(), "the process that cannot be read may still use the tree"
        assert f"live pid {pid} cannot be inspected and may still use it" in caplog.text

        started = sc.platform_compat.get_process_start_id(pid)
        assert probe.still_hidden(pid, started)
        assert not probe.still_hidden(pid, "another start id")
        assert not probe.still_hidden(
            os.getpid(), sc.platform_compat.get_process_start_id(os.getpid())
        )

        written = time.time()
        assert sc.sweep_dead_scratch(now=written + sc._HIDDEN_USER_IDLE_SECONDS - 3600) == 0
        assert (tree / "work.txt").read_text() == "kept"
        assert sc.sweep_dead_scratch(now=written + sc._HIDDEN_USER_IDLE_SECONDS + 3600) == 1
        assert not tree.exists(), "the hold has an end, so the disk is freed"

    assert not probe.still_hidden(pid, started)
    again = sc.allocate_scratch("dashboard-chat-90")
    assert sc.record_owner(again, gone.pid) == "recorded"
    assert sc.sweep_dead_scratch(now=later) == 1, "with that process gone the hour applies"


_EVERY_ID = b"         0          0 4294967295\n"
_NO_CAPS, _ROOT_CAPS = "0000000000000000", "000001ffffffffff"
_GROUP = 4242


def _own_entry(proc: Path, options: str, caps: str = _NO_CAPS, gid_map: bytes = _EVERY_ID) -> None:
    """``/proc/self`` in a made-up *proc*, as a process with *caps* reads it."""
    own = proc / "self"
    place = str(proc).replace(" ", r"\040")  # as the kernel writes a space
    own.mkdir(parents=True, exist_ok=True)
    (own / "mountinfo").write_text(
        f"24 1 0:22 / /elsewhere rw - proc proc rw,hidepid=2\n"
        f"25 1 0:22 / {place} rw,nosuid,nodev,noexec shared:5 - proc proc {options}\n",
        newline="\n",
    )
    (own / "status").write_text(f"Name:\tx\nCapEff:\t{caps}\n", newline="\n")
    (own / "gid_map").write_bytes(gid_map)


@pytest.mark.skipif(sys.platform == "win32", reason="/proc mounts and group ids are POSIX")
@pytest.mark.parametrize(
    ("options", "groups", "caps", "gid_map", "leaves_out"),
    [
        pytest.param("rw", [100], _NO_CAPS, _EVERY_ID, False, id="plain"),
        pytest.param("rw,subset=pid", [100], _NO_CAPS, _EVERY_ID, False, id="subset-alone"),
        pytest.param("rw,hidepid=1", [100], _NO_CAPS, _EVERY_ID, False, id="listed-unreadable"),
        pytest.param("rw,hidepid=noaccess", [100], _NO_CAPS, _EVERY_ID, False, id="same-by-name"),
        pytest.param("rw,hidepid=2", [100], _NO_CAPS, _EVERY_ID, True, id="user"),
        pytest.param("rw,hidepid=invisible", [100], _NO_CAPS, _EVERY_ID, True, id="user-by-name"),
        pytest.param("rw,hidepid=2", [100], _ROOT_CAPS, _EVERY_ID, False, id="root"),
        pytest.param(
            f"rw,gid={_GROUP},hidepid=invisible",
            [100, _GROUP],
            _NO_CAPS,
            _EVERY_ID,
            False,
            id="group-member",
        ),
        pytest.param(
            f"rw,gid={_GROUP},hidepid=2", [100], _NO_CAPS, _EVERY_ID, True, id="not-in-group"
        ),
        pytest.param("rw,hidepid=2", [0], _NO_CAPS, _EVERY_ID, False, id="default-group"),
        pytest.param(
            "rw,hidepid=2", [0], _NO_CAPS, b"0 1000 1\n", True, id="renumbered-groups-prove-nothing"
        ),
        pytest.param(
            "rw,hidepid=2", [0], _ROOT_CAPS, b"0 1000 1\n", True, id="root-of-a-namespace-only"
        ),
        pytest.param(
            f"rw,gid={_GROUP},hidepid=ptraceable",
            [_GROUP],
            _NO_CAPS,
            _EVERY_ID,
            True,
            id="ptraceable-exempts-no-group",
        ),
        pytest.param("rw,hidepid=4", [0], _ROOT_CAPS, _EVERY_ID, False, id="ptraceable-root"),
    ],
)
def test_only_a_listing_that_leaves_our_processes_out_says_so(
    tmp_path: Path, monkeypatch, options, groups, caps, gid_map, leaves_out: bool
) -> None:
    proc = tmp_path / "a space" / "proc"
    _own_entry(proc, options, caps, gid_map)
    monkeypatch.setattr(os, "getegid", lambda: groups[0])
    monkeypatch.setattr(os, "getgroups", lambda: groups)
    assert probe.leaves_ours_out(proc) is leaves_out

    found: list = []
    users.scratch_users(tmp_path, (), found, proc_root=proc)
    assert found == ([(probe.UNLISTED, None)] if leaves_out else [])


@pytest.mark.parametrize("missing", ["mountinfo", "status", "gid_map"])
def test_an_unreadable_own_entry_counts_as_a_listing_that_leaves_some_out(
    tmp_path: Path, missing: str
) -> None:
    _own_entry(tmp_path / "proc", "rw,hidepid=2")
    (tmp_path / "proc" / "self" / missing).unlink()
    assert probe.leaves_ours_out(tmp_path / "proc")


def test_a_proc_mount_the_table_does_not_name_counts_as_one_that_hides(tmp_path: Path) -> None:
    """``/proc`` reached through a link, as in a chroot: what its mount hides is unknown."""
    _own_entry(tmp_path / "procfs", "rw,hidepid=2")
    shutil.copytree(tmp_path / "procfs" / "self", tmp_path / "proc" / "self")
    assert probe.leaves_ours_out(tmp_path / "proc")


def test_a_process_list_that_cannot_be_read_proves_no_tree_unused(
    tmp_path: Path, monkeypatch
) -> None:
    def refuse(path: object) -> list[str]:
        raise PermissionError(path)

    _own_entry(tmp_path / "proc", "rw")
    found: list = []
    with monkeypatch.context() as patch:
        patch.setattr(os, "listdir", refuse)
        assert users.scratch_users(tmp_path, (), found, proc_root=tmp_path / "proc") == {}
    assert found == [(probe.UNLISTED, None)]


@pytest.mark.parametrize("hides", [True, False])
def test_a_process_that_proc_does_not_list_keeps_a_dead_tree_for_the_long_wait(
    scratch_root: Path, monkeypatch, caplog, hides: bool
) -> None:
    hiding = [hides]
    monkeypatch.setattr(probe, "possible_user", _possible_user, raising=False)
    monkeypatch.setattr(probe, "leaves_ours_out", lambda root: hiding[0], raising=False)
    monkeypatch.setattr(
        users,
        "scratch_users",
        lambda root, keys, hidden: hidden.extend([(0, None)] if hiding[0] else []) or {},
    )
    monkeypatch.setattr(sc, "_pgroup_alive", lambda pid: False)
    tree = sc.allocate_scratch("dashboard-chat-89")
    sc.record_owner(tree, 2**22 - 1)
    written = time.time()

    with caplog.at_level(logging.DEBUG, logger=sc.logger.name):
        assert sc.sweep_dead_scratch(now=written + 2 * sc._UNOWNED_GRACE_SECONDS) == (not hides)
        if not hides:
            return
        assert sc.sweep_dead_scratch(now=written + sc._HIDDEN_USER_IDLE_SECONDS - 3600) == 0
    lines = [
        r.getMessage()
        for r in caplog.records
        if r.name == sc.logger.name and f"keeping {tree.name!r}" in r.getMessage()
    ]
    assert len(lines) == 2
    for line in lines:
        assert "a live process that /proc does not list may still use it" in line
        assert "pid " not in line, "no pid is known, so none is named"

    assert sc.sweep_dead_scratch(now=written + sc._HIDDEN_USER_IDLE_SECONDS + 3600) == 1
    assert not tree.exists()


_CREATED = 2_000_000.0


@pytest.mark.parametrize(
    ("started", "created", "holds"),
    [
        pytest.param(_CREATED + 10, _CREATED, True, id="started-in-the-tree"),
        pytest.param(_CREATED - 10, _CREATED, True, id="within-a-clock-step"),
        pytest.param(_CREATED - 90_000, _CREATED, False, id="older-than-the-tree"),
        pytest.param(None, _CREATED, True, id="start-unknown"),
        pytest.param(_CREATED - 90_000, None, True, id="creation-unknown"),
    ],
)
def test_only_a_process_that_can_have_started_in_the_tree_holds_it(
    tmp_path: Path, monkeypatch, started, created, holds: bool
) -> None:
    monkeypatch.setattr(sc.platform_compat, "birth_time", lambda info, *, path: created)
    assert _possible_user([(4242, started)], tmp_path) == (4242 if holds else None)


@pytest.mark.skipif(sys.platform == "win32", reason="/proc entries are owned by a uid")
@pytest.mark.parametrize(
    ("error", "state", "threads", "is_hidden"),
    [
        pytest.param(PermissionError, b"S", 1, True, id="refused"),
        pytest.param(PermissionError, b"Z", 1, False, id="refused-but-ended"),
        pytest.param(PermissionError, b"Z", 2, True, id="refused-main-thread-ended"),
        pytest.param(PermissionError, b"Z", None, True, id="refused-thread-count-unknown"),
        pytest.param(FileNotFoundError, b"Z", 2, True, id="main-thread-ended"),
        pytest.param(FileNotFoundError, b"Z", None, True, id="thread-count-unknown"),
        pytest.param(FileNotFoundError, b"Z", 1, False, id="ended"),
    ],
)
def test_only_a_process_that_still_runs_is_hidden(
    tmp_path: Path,
    monkeypatch,
    error: type[OSError],
    state: bytes,
    threads: int | None,
    is_hidden: bool,
) -> None:
    def refuse(path: str) -> str:
        raise error(path)

    entry = tmp_path / "proc" / "2001"
    entry.mkdir(parents=True)
    _own_entry(tmp_path / "proc", "rw")
    (entry / "stat").write_bytes(b"2001 (helper) %s 1" % state)
    if threads is not None:
        (entry / "status").write_bytes(b"Threads:\t%d\n" % threads)
    found: list = []
    monkeypatch.setattr(probe, "adopters", lambda: (frozenset({1}), frozenset()), raising=False)
    with monkeypatch.context() as patch:
        patch.setattr(os, "readlink", refuse)
        patch.setattr(users, "_prefixes", lambda root: ())
        users.scratch_users(tmp_path, (), found, proc_root=tmp_path / "proc")
    assert found == ([(2001, None)] if is_hidden else [])


@pytest.mark.skipif(sys.platform != "linux", reason="only Linux has the dumpable flag")
def test_a_hidden_child_of_a_live_process_holds_no_tree(scratch_root: Path, monkeypatch) -> None:
    """A server that a live agent or the gateway started, here with this test as its parent."""
    monkeypatch.setattr(probe, "possible_user", _possible_user, raising=False)
    tree = sc.allocate_scratch("dashboard-chat-89")
    sc.record_owner(tree, 2**22 - 1)
    monkeypatch.setattr(sc, "_pgroup_alive", lambda pid: False)
    monkeypatch.setattr(probe, "adopters", lambda: (frozenset({1}), frozenset()), raising=False)
    outside = scratch_root.parent
    with _not_dumpable_user(tree, cwd=outside) as pid:
        if not os.path.isdir(f"/proc/{pid}") or users._readlink(f"/proc/{pid}/cwd") is not None:
            pytest.skip("the child is not hidden on this host")
        hidden: list = []
        users.scratch_users(scratch_root, (), hidden)
        assert pid not in [found for found, _ in hidden]
        mine = (frozenset({os.getpid()}), frozenset())
        monkeypatch.setattr(probe, "adopters", lambda: mine, raising=False)
        users.scratch_users(scratch_root, (), hidden)
        assert pid in [found for found, _ in hidden], "the same child, once its parent adopts"


#: The made-up process table below: what each pid is, and its session.
_HIDDEN = {300, 200}  # this user's, and refusing to be read
_ROOTS = {210}  # refusing too, but another user's: the sshd of one login
_ABOVE = 220  # a shell this process was started from
_CONTAINER_INIT = 260
_NAMED = {270: b"tini\n", 280: b"Relay(64)\n"}


@pytest.mark.parametrize(
    ("parents", "session", "orphan"),
    [
        pytest.param({300: 1}, 300, True, id="handed-to-init"),
        pytest.param({300: 50}, 300, True, id="handed-to-the-users-systemd"),
        pytest.param({300: 299}, 300, True, id="parent-just-ended"),
        pytest.param({300: 200, 200: 1}, 300, True, id="hidden-parent-handed-to-init"),
        pytest.param({300: 220, 220: 1}, 300, True, id="handed-to-one-above-the-gateway"),
        pytest.param({300: 260, 260: 1}, 300, True, id="handed-to-a-containers-init"),
        pytest.param({300: 210, 210: 1}, 300, False, id="sshd-session-of-a-login"),
        pytest.param({300: 230, 230: 1}, 300, False, id="server-of-a-live-agent"),
        pytest.param({300: 220, 220: 1}, 220, False, id="sudo-in-the-gateways-shell"),
        pytest.param({300: 200, 200: 230, 230: 1}, 300, False, id="behind-sudo-in-a-shell"),
        pytest.param({300: 260, 260: 1}, 260, True, id="in-the-session-of-a-containers-init"),
        pytest.param({220: 1}, 220, False, id="above-the-gateway-itself"),
        pytest.param({300: 230, 230: 1}, 290, True, id="from-a-session-its-parent-is-not-in"),
        pytest.param({300: 200, 200: 230, 230: 1}, 290, True, id="the-same-and-a-hidden-parent"),
        pytest.param({300: 210, 210: 1}, 210, False, id="sshd-session-in-its-parents-session"),
        pytest.param({300: 270, 270: 1}, 300, True, id="handed-to-tini"),
        pytest.param({300: 270, 270: 1}, 270, False, id="started-by-tini"),
        pytest.param({300: 280, 280: 1}, 300, True, id="handed-to-the-relay-of-wsl"),
    ],
)
def test_only_a_hidden_process_that_lost_its_parent_is_an_orphan(
    tmp_path: Path, monkeypatch, parents: dict[int, int], session: int, orphan: bool
) -> None:
    for pid, parent in parents.items():
        own = session if pid == 300 else pid
        (tmp_path / str(pid)).mkdir()
        (tmp_path / str(pid) / "stat").write_bytes(b"%d (x) S %d 1 %d" % (pid, parent, own))
        (tmp_path / str(pid) / "comm").write_bytes(_NAMED.get(pid, b"x\n"))
        inside = 1 if pid == _CONTAINER_INIT else pid
        (tmp_path / str(pid) / "status").write_bytes(b"NSpid:\t%d\t%d\n" % (pid, inside))
    monkeypatch.setattr(probe, "refuses_reads", lambda entry, pid, root: pid in _HIDDEN | _ROOTS)
    monkeypatch.setattr(probe, "is_ours", lambda pid, root: pid not in _ROOTS)
    adopting = (frozenset({1, 50}), frozenset({_ABOVE}))
    assert probe.is_orphan(min(parents, key=lambda pid: pid != 300), adopting, tmp_path) is orphan


def test_the_sweeping_process_adopts_no_orphans() -> None:
    known, above = probe.adopters()
    assert 1 in known
    assert os.getpid() not in known | above


@pytest.mark.skipif(sys.platform != "linux", reason="only Linux notes the boot")
@pytest.mark.parametrize(
    ("noted", "now", "recorded", "holds"),
    [
        pytest.param("90:boot-a", "90:boot-a", -7200, True, id="same-boot-and-a-stepped-clock"),
        pytest.param("90:boot-a", "91:boot-b", -7200, False, id="rebooted"),
        pytest.param("90:boot-a", "90:boot-b", -7200, False, id="rebooted-with-the-same-ticks"),
        pytest.param("90:boot-a", "5000:boot-a", -7200, False, id="container-started-again"),
        pytest.param("90:boot-a", "5000:boot-a", -600, True, id="a-container-beside-this-one"),
        pytest.param(None, "90:boot-a", -7200, True, id="record-with-no-boot"),
        pytest.param("90:boot-a", None, -7200, True, id="boot-unknown-now"),
    ],
)
def test_only_a_tree_from_an_earlier_boot_is_held_by_nothing(
    scratch_root: Path,
    monkeypatch,
    noted: str | None,
    now: str | None,
    recorded: int,
    holds: bool,
) -> None:
    boot, booted = {1: noted}, time.time() - 50_000
    monkeypatch.setattr(probe, "started_at", lambda pid, root: booted)
    monkeypatch.setattr(sc.platform_compat, "process_incarnation_id", boot.get)
    tree = sc.allocate_scratch("dashboard-chat-89")
    if noted and "user.kirocrew.boot" not in os.listxattr(tree / sc.OWNER_FILENAME):
        pytest.skip("this filesystem stores no user attributes")
    os.utime(tree / sc.OWNER_FILENAME, (booted + recorded, booted + recorded))
    boot[1] = now
    assert _possible_user([(4242, None)], tree) == (4242 if holds else None)
    assert sc.adopt_owner(tree, os.getpid()) == "recorded"
    assert _possible_user([(4242, None)], tree) == 4242, "a start in it makes it this boot's"


@pytest.mark.skipif(sys.platform != "linux", reason="only Linux notes the boot")
def test_a_clock_set_forward_before_a_gateway_restart_lets_go_of_no_tree(
    scratch_root: Path, monkeypatch
) -> None:
    tree = sc.allocate_scratch("dashboard-chat-89")
    booted = probe.started_at(1, Path("/proc"))
    if booted is None:
        pytest.skip("this host does not say when pid 1 started")
    os.utime(tree / sc.OWNER_FILENAME, (booted + 60, booted + 60))  # soon after the boot
    # The restart: nothing in memory says when the boot was before the step.
    monkeypatch.setattr(probe, "_booted", None, raising=False)
    stepped = time.time() + 2 * 3600
    monkeypatch.setattr(probe, "time", types.SimpleNamespace(time=lambda: stepped))
    assert _possible_user([(4242, None)], tree) == 4242


def test_a_tree_held_for_a_hidden_process_is_walked_once(
    scratch_root: Path, monkeypatch, caplog
) -> None:
    suspects = [os.getpid()]  # alive for the whole test
    scans: list[int] = []
    walked: list[Path] = []
    walk = sc._tree_newest_mtime

    def record(root: Path, fallback: float) -> float:
        walked.append(root)
        return walk(root, fallback)

    monkeypatch.setattr(sc, "_pgroup_alive", lambda pid: False)
    monkeypatch.setattr(sc, "_tree_newest_mtime", record)
    monkeypatch.setattr(users, "scratch_users", lambda root, keys, hidden: scans.append(1) or {})
    monkeypatch.setattr(
        probe, "possible_user", lambda hidden, tree: next(iter(suspects), None), raising=False
    )
    monkeypatch.setattr(probe, "still_hidden", lambda pid, started: pid in suspects, raising=False)
    tree = sc.allocate_scratch("dashboard-chat-89")
    sc.record_owner(tree, 2**22 - 1)
    later = time.time() + 2 * sc._UNOWNED_GRACE_SECONDS

    with caplog.at_level(logging.DEBUG, logger=sc.logger.name):
        for hour in range(3):
            assert sc.sweep_dead_scratch(now=later + hour * 3600) == 0
    assert walked == [tree], "the first sweep's walk answers for the next ones"
    assert len(scans) == 1, "and so does its read of the process table"
    assert caplog.text.count(f"pid {os.getpid()} cannot be inspected") == 3

    suspects.clear()
    assert sc.sweep_dead_scratch(now=later + 3 * 3600) == 1, "that process has ended"
    assert walked[:2] == [tree, tree], "no delete without a walk in the same sweep"
    assert len(scans) == 2, "nor without a fresh read of the process table"


def test_a_tree_kept_for_a_seen_use_is_judged_again_once_that_user_hides(
    scratch_root: Path, monkeypatch, caplog
) -> None:
    seen: dict[str, int] = {}
    monkeypatch.setattr(users, "scratch_users", lambda root, keys, hidden: seen)
    monkeypatch.setattr(probe, "possible_user", lambda hidden, tree: os.getpid(), raising=False)
    monkeypatch.setattr(probe, "still_hidden", lambda pid, started: True, raising=False)
    tree = sc.allocate_scratch("dashboard-chat-89")
    (tree / sc.OWNER_FILENAME).unlink()
    seen[tree.name] = os.getpid()
    later = time.time() + sc._UNOWNED_IDLE_SECONDS + 3600
    assert sc.sweep_dead_scratch(now=later) == 0
    assert tree.is_dir(), "a use that was seen keeps it"

    seen.clear()
    sc.sweep_dead_scratch(now=later + 3600)
    assert not tree.exists(), "a tree with no owner record gets no longer hold"


def test_a_user_that_hides_does_not_warn_again_within_the_day(
    scratch_root: Path, monkeypatch, caplog
) -> None:
    seen: dict[str, int] = {}
    monkeypatch.setattr(sc, "_pgroup_alive", lambda pid: False)
    monkeypatch.setattr(users, "scratch_users", lambda root, keys, hidden: seen)
    monkeypatch.setattr(probe, "possible_user", lambda hidden, tree: os.getpid(), raising=False)
    monkeypatch.setattr(probe, "still_hidden", lambda pid, started: True, raising=False)
    tree = sc.allocate_scratch("dashboard-chat-89")
    sc.record_owner(tree, 2**22 - 1)
    seen[tree.name] = os.getpid()
    later = time.time() + 2 * sc._UNOWNED_GRACE_SECONDS
    with caplog.at_level(logging.DEBUG, logger=sc.logger.name):
        assert sc.sweep_dead_scratch(now=later) == 0
        seen.clear()
        assert sc.sweep_dead_scratch(now=later + 3600) == 0
    lines = [
        (r.levelname, "inspected" in r.getMessage())
        for r in caplog.records
        if "keeping" in r.getMessage()
    ]
    assert lines == [("WARNING", False), ("DEBUG", True)]


def test_a_tree_with_no_owner_record_keeps_its_own_rule(scratch_root: Path, monkeypatch) -> None:
    monkeypatch.setattr(users, "scratch_users", lambda root, keys, hidden: {})
    monkeypatch.setattr(probe, "possible_user", lambda hidden, tree: 4242, raising=False)
    tree = sc.allocate_scratch("dashboard-chat-89")
    (tree / sc.OWNER_FILENAME).unlink()
    sc.sweep_dead_scratch(now=time.time() + sc._UNOWNED_IDLE_SECONDS + 3600)
    assert not tree.exists()
    assert [moved.name.endswith(tree.name) for moved in sc.quarantine_dir().iterdir()] == [True]


def test_a_codex_kill_asks_no_process_it_cannot_read(scratch_root: Path, monkeypatch) -> None:
    monkeypatch.setattr(sc, "_pgroup_alive", lambda pid: False)
    monkeypatch.setattr(users, "scratch_users", lambda root, keys, hidden: {})
    monkeypatch.setattr(probe, "possible_user", lambda hidden, tree: 4242, raising=False)
    state = sc.allocate_scratch("codex-state")
    sc.record_owner(state, 2**22 - 1)
    assert sc.sweep_dead_scratch(only=state.name) == 1
    assert not state.exists()
