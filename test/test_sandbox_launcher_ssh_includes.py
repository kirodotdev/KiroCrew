"""The launcher's read-only, user-owned copies of the system ssh config's root-owned includes.

Inside the sandbox's user namespace uid 0 is unmapped, so a root-owned file reads as owned
by ``nobody``, and ssh exits with "Bad owner or permissions" on any included config file it
finds that way. ``find_system_ssh_includes`` follows the system config's ``Include`` lines
on the host before the fork and records the root-owned files ssh accepts;
``stand_in_system_ssh_includes`` binds a read-only copy the user owns over each one once
the masks are placed.

The follower runs for real on a config tree under ``tmp_path``; only ``fstat`` is wrapped,
so chosen files read as owned by root. The stand-in runs against :class:`CoveringLibc`,
whose binds move the copy onto the name as a mount would.
"""

from __future__ import annotations

import errno
import os
import stat
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_sandbox_launcher_program import (
    CoveringLibc,
    RecordingLibc,
    _OsProxy,
    identity,
    launch,
    payload,
)

from kiro_crew import sandbox_launcher_program as program

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="the namespace launcher is Linux-only"
)

_MS_BIND = 4096
_MS_REMOUNT = 32
_MS_RDONLY = 1


#: The uid the follower runs as in these tests, whatever uid runs the suite.
_USER = 4242


def _owned_by(monkeypatch: pytest.MonkeyPatch, owners: dict[Path, int]) -> None:
    """Make ``fstat`` on the launcher's side report each path's uid from *owners*.

    Every file the follower can reach is listed, so the result does not depend on the uid
    that runs the suite; a file not listed reads as another user's.
    """
    uids = {(p.stat().st_dev, p.stat().st_ino): uid for p, uid in owners.items()}
    real_fstat = os.fstat

    def _fstat(fd: int) -> object:
        st = real_fstat(fd)
        uid = uids.get((st.st_dev, st.st_ino), 99999)
        return SimpleNamespace(st_dev=st.st_dev, st_ino=st.st_ino, st_mode=st.st_mode, st_uid=uid)

    monkeypatch.setattr(program, "os", _OsProxy(program.os, fstat=_fstat))


def _tree(base: Path, files: dict[str, str]) -> dict[str, Path]:
    """Write *files* (relative name -> text, ``{root}`` replaced by *base*) under *base*."""
    out = {}
    for name, text in files.items():
        path = base / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.replace("{root}", str(base)).encode())
        path.chmod(0o644)
        out[name] = path
    return out


def _recorded(run: program.Launch, base: Path) -> list[str]:
    prefix = os.fsencode(os.path.realpath(base)) + b"/"
    return [path[len(prefix) :].decode() for path, _ident in run.system_ssh_includes]


def _follow(run: program.Launch, base: Path) -> None:
    program.find_system_ssh_includes(run, os.fsencode(str(base)) + b"/")


def test_the_follower_records_only_root_owned_includes_ssh_would_load(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Relative names resolve under the ssh directory, a last-component ``*`` or ``?``
    glob in sorted order without dot files, words split only where C's isspace splits, a
    cycle is read once, a file ssh refuses is neither recorded nor followed, a user-owned
    file is followed but not recorded, and nothing ssh does not follow here (a home path,
    a token, an escape, a ``[``, a glob higher up, a CR-joined line) is. Each name those
    guards skip exists and is root-owned, so dropping a guard records it."""
    base = tmp_path / "etc-ssh"
    files = _tree(
        base,
        {
            "ssh_config": (
                "Include ssh_config.d/*.conf\n"
                "Include ~/home.conf\n"
                "Include {root}/$HOME.conf\n"
                "Include {root}/%d.conf\n"
                "Include {root}/esc\\aped.conf\n"
                "Include {root}/g*/deep.conf\n"
                "Host x\rInclude {root}/cr.conf\n"
                "Include {root}/q?.conf\n"
                "Include {root}/br[a].conf\n"
                "Include {root}/fs\x1cx.conf\n"
            ),
            "ssh_config.d/50-redhat.conf": "Include {root}/crypto.config\n",
            "ssh_config.d/.hidden.conf": "",
            "ssh_config.d/60-shared.conf": "Include {root}/behind-shared.conf\n",
            "ssh_config.d/70-mine.conf": "Include {root}/behind-mine.conf\n",
            "crypto.config": "Include {root}/ssh_config.d/50-redhat.conf\n",
            "behind-shared.conf": "",
            "behind-mine.conf": "",
            "~/home.conf": "",
            "$HOME.conf": "",
            "%d.conf": "",
            "esc\\aped.conf": "",
            "g1/deep.conf": "",
            "cr.conf": "",
            "q1.conf": "",
            "br[a].conf": "",
            "bra.conf": "",
            "fs\x1cx.conf": "",
            "fs": "",
            "x.conf": "",
        },
    )
    files["ssh_config.d/60-shared.conf"].chmod(0o664)
    owners = {p: 0 for p in files.values()}
    owners[files["ssh_config.d/70-mine.conf"]] = _USER
    _owned_by(monkeypatch, owners)
    run = launch(tmp_path, payload(real_uid=_USER))
    _follow(run, base)
    assert _recorded(run, base) == [
        "ssh_config.d/50-redhat.conf",
        "q1.conf",
        "fs\x1cx.conf",
        "crypto.config",
        "behind-mine.conf",
    ]


def test_the_follower_stops_at_ssh_depth_limit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """ssh reads a file sixteen includes deep and none of its includes."""
    base = tmp_path / "etc-ssh"
    chain = {"ssh_config": "Include c1\n"}
    chain.update({"c%d" % n: "Include c%d\n" % (n + 1) for n in range(1, 20)})
    files = _tree(base, chain)
    _owned_by(monkeypatch, {p: 0 for p in files.values()})
    run = launch(tmp_path, payload(real_uid=_USER))
    _follow(run, base)
    assert _recorded(run, base) == ["c%d" % n for n in range(1, 17)]


def test_the_follower_records_the_name_a_link_resolves_to(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The stand-in pins without following a link, so a linked include is recorded by
    its target's name, as RHEL's crypto-policies back-end is."""
    base = tmp_path / "etc-ssh"
    files = _tree(base, {"ssh_config": "Include linked.conf\n", "real/policy.config": ""})
    (base / "linked.conf").symlink_to(files["real/policy.config"])
    _owned_by(monkeypatch, {p: 0 for p in files.values()})
    run = launch(tmp_path, payload(real_uid=_USER))
    _follow(run, base)
    assert _recorded(run, base) == ["real/policy.config"]


def test_the_follower_skips_a_name_the_kernel_refuses(tmp_path: Path) -> None:
    """A NUL byte in a name, or a missing file, records nothing and raises nothing."""
    assert program._read_ssh_config_file(b"/etc/ssh/\0x") is None
    assert program._ssh_include_matches(b"/no\0such/*.conf") == []
    assert program._read_ssh_config_file(os.fsencode(str(tmp_path / "absent"))) is None


def test_the_reader_stops_at_one_mebibyte(tmp_path: Path) -> None:
    at_cap, past_cap = tmp_path / "at-cap.conf", tmp_path / "past-cap.conf"
    at_cap.write_bytes(b"#" * (1 << 20))
    past_cap.write_bytes(b"#" * ((1 << 20) + 1))
    found = program._read_ssh_config_file(os.fsencode(str(at_cap)))
    assert found is not None and len(found[3]) == 1 << 20
    assert program._read_ssh_config_file(os.fsencode(str(past_cap))) is None


@pytest.mark.parametrize(
    ("pattern", "name", "matched"),
    [
        (b"*.conf", b"50-redhat.conf", True),
        (b"*.conf", b"50-redhat.conf.rpmnew", False),
        (b"q?.conf", b"q1.conf", True),
        (b"q?.conf", b"q.conf", False),
        (b"a*b*c", b"aXbYbZc", True),
        (b"a*b*c", b"aXbYbZ", False),
        (b"**", b"", True),
        (b"exact", b"exact", True),
    ],
)
def test_the_glob_matches_as_glob3_does_for_star_and_question_mark(
    pattern: bytes, name: bytes, matched: bool
) -> None:
    assert program._glob_leaf_matches(pattern, name) is matched


def test_main_records_the_includes_before_it_forks(monkeypatch: pytest.MonkeyPatch) -> None:
    """Before the fork root still reads as uid 0; inside the namespace it reads as nobody."""
    order: list[str] = []

    def _enter(_launch: program.Launch, c2p_w: int, p2c_r: int) -> None:
        os.close(c2p_w)
        os.close(p2c_r)
        order.append("enter_namespaces")

    monkeypatch.setenv("KIROCREW_HOST_PID", "0")
    monkeypatch.setattr(program, "find_system_ssh_includes", lambda _l: order.append("find"))
    monkeypatch.setattr(program.os, "fork", lambda: order.append("fork") or 0)
    monkeypatch.setattr(program, "enter_namespaces", _enter)
    monkeypatch.setattr(program, "run_child", lambda _l, _argv: order.append("run_child"))
    program.main(payload(), libc=RecordingLibc(), argv=["/bin/agent"])
    assert order == ["find", "fork", "enter_namespaces", "run_child"]


def test_run_child_stands_in_after_the_masks_and_before_the_stage_is_retired(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    stages = (
        "pick_stand_in_root",
        "check_crew_home_aliases",
        "preread_exposed_files",
        "pin_seal_parents",
        "stage_stand_ins_privately",
        "place_masks",
        "stand_in_system_ssh_includes",
        "retire_stand_in_stage",
        "confirm_sealed_roots",
        "confirm_crew_home_aliases",
        "report_mount_view",
        "scrub_env",
        "drop_privileges",
        "install_seccomp",
        "refuse_hardlinked_credentials",
        "enter_exec_cwd",
        "exec_agent",
    )
    order: list[str] = []
    for name in stages:
        monkeypatch.setattr(program, name, lambda *_args, name=name: order.append(name))
    program.run_child(launch(tmp_path), ["/bin/agent"])
    assert order.index("place_masks") + 1 == order.index("stand_in_system_ssh_includes")
    assert order.index("stand_in_system_ssh_includes") + 1 == order.index("retire_stand_in_stage")


def _include(tmp_path: Path, text: bytes = b"GSSAPIAuthentication yes\n") -> Path:
    include = tmp_path / "50-redhat.conf"
    include.write_bytes(text)
    include.chmod(0o644)
    return include


def _staged(tmp_path: Path, include: Path, libc: CoveringLibc | None = None) -> program.Launch:
    """A launch with *include* recorded and the stand-in directory as its private stage."""
    run = launch(tmp_path, libc=libc or CoveringLibc())
    st = include.stat()
    run.system_ssh_includes = [(os.fsencode(str(include)), (st.st_dev, st.st_ino))]
    stage = tmp_path / "stand-ins"
    fd = os.open(str(stage), os.O_PATH | os.O_DIRECTORY)
    run.stand_in_stage = (fd, str(stage), None)
    return run


def _close_stage(run: program.Launch) -> None:
    os.close(run.stand_in_stage[0])


def test_a_recorded_include_reads_back_as_a_read_only_copy_the_user_owns(tmp_path: Path) -> None:
    """Same bytes, owned by the user, mode 0444; made read-only before it is bound."""
    include = _include(tmp_path)
    before = identity(str(include))
    run = _staged(tmp_path, include)
    try:
        program.stand_in_system_ssh_includes(run)
    finally:
        _close_stage(run)
    after = include.stat()
    assert (after.st_dev, after.st_ino) != before
    assert include.read_bytes() == b"GSSAPIAuthentication yes\n"
    assert after.st_uid == os.getuid() and stat.S_IMODE(after.st_mode) == 0o444
    kinds = ["remount" if call.flags & _MS_REMOUNT else "bind" for call in run.libc.calls]
    assert kinds == ["bind", "remount", "bind"]
    assert run.libc.calls[1].flags & _MS_RDONLY
    assert run.libc.covered == [str(include)]
    assert run.libc.detached == []


def test_no_private_stage_makes_no_copy(tmp_path: Path) -> None:
    include = _include(tmp_path)
    run = launch(tmp_path, libc=CoveringLibc())
    st = include.stat()
    run.system_ssh_includes = [(os.fsencode(str(include)), (st.st_dev, st.st_ino))]
    program.stand_in_system_ssh_includes(run)
    assert run.libc.calls == []


def test_a_swapped_or_masked_name_is_left_alone(tmp_path: Path) -> None:
    """The name reaches another object than the recorded one: nothing is mounted over it."""
    include = _include(tmp_path)
    run = _staged(tmp_path, include)
    # Made before the old file goes, so the new one cannot reuse its inode number.
    other = tmp_path / "other.conf"
    other.write_bytes(b"Host *\n")
    os.replace(other, include)
    try:
        program.stand_in_system_ssh_includes(run)
    finally:
        _close_stage(run)
    assert run.libc.calls == []
    assert os.listdir(tmp_path / "stand-ins") == []


def test_a_file_group_or_others_can_write_is_left_alone(tmp_path: Path) -> None:
    include = _include(tmp_path)
    run = _staged(tmp_path, include)
    include.chmod(0o664)
    try:
        program.stand_in_system_ssh_includes(run)
    finally:
        _close_stage(run)
    assert run.libc.calls == []


def test_a_failed_read_only_remount_detaches_the_copy_and_leaves_the_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The copy is never bound over the file unless it is read-only; ssh refuses as before."""
    include = _include(tmp_path)
    before = identity(str(include))
    run = _staged(tmp_path, include, CoveringLibc(fail_at=2))
    try:
        program.stand_in_system_ssh_includes(run)
    finally:
        _close_stage(run)
    assert identity(str(include)) == before
    assert len(run.libc.calls) == 2 and len(run.libc.detached) == 1
    assert run.libc.covered == []
    err = capsys.readouterr().err
    assert "standing in %s for ssh read-only failed" % include in err
    assert "continuing with the path sealed" in err


def test_a_failed_final_bind_leaves_the_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    include = _include(tmp_path)
    before = identity(str(include))
    run = _staged(tmp_path, include, CoveringLibc(fail_at=3))
    try:
        program.stand_in_system_ssh_includes(run)
    finally:
        _close_stage(run)
    assert identity(str(include)) == before
    assert run.libc.covered == []
    assert "standing in %s for ssh failed (errno %d)" % (include, errno.EPERM) in (
        capsys.readouterr().err
    )


class _FinalBindMissesTheName(CoveringLibc):
    """A libc whose third mount, the bind over the file, lands nowhere the name reaches."""

    def bound(self, source, target, fstype, flags):  # noqa: ANN001, ANN201
        if len(self.calls) == 3:
            return 0
        return super().bound(source, target, fstype, flags)


def test_a_name_that_does_not_reach_the_copy_only_warns(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Nothing is detached by that name: whatever covers it may be a mask."""
    include = _include(tmp_path)
    run = _staged(tmp_path, include, _FinalBindMissesTheName())
    try:
        program.stand_in_system_ssh_includes(run)
    finally:
        _close_stage(run)
    assert len(run.libc.calls) == 3 and run.libc.detached == []
    assert "(the name does not reach the copy)" in capsys.readouterr().err


def test_a_name_swapped_between_the_read_and_the_pin_is_left_alone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    include = _include(tmp_path)
    run = _staged(tmp_path, include)
    real_read = program._read_ssh_config_file

    def _read_then_swap(path: bytes) -> object:
        found = real_read(path)
        other = tmp_path / "other.conf"
        other.write_bytes(b"Host *\n")
        os.replace(other, include)
        return found

    monkeypatch.setattr(program, "_read_ssh_config_file", _read_then_swap)
    try:
        program.stand_in_system_ssh_includes(run)
    finally:
        _close_stage(run)
    assert run.libc.calls == []
    assert os.listdir(tmp_path / "stand-ins") == []
    assert "(the name reaches another file now)" in capsys.readouterr().err


def test_a_pin_that_would_refuse_skips_only_that_include(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The pin refuses a mask target it cannot pin; here that one include is left as it
    was, with a warning, and the next include and the launch go on."""
    first, second = tmp_path / "a.conf", tmp_path / "b.conf"
    for path in (first, second):
        path.write_bytes(b"Host *\n")
        path.chmod(0o644)
    first_id = identity(str(first))
    run = launch(tmp_path, libc=CoveringLibc())
    run.system_ssh_includes = [
        (os.fsencode(str(path)), identity(str(path))) for path in (first, second)
    ]
    stage = tmp_path / "stand-ins"
    fd = os.open(str(stage), os.O_PATH | os.O_DIRECTORY)
    run.stand_in_stage = (fd, str(stage), None)
    real_open = os.open

    def _open(path, flags, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003, ANN202
        if kwargs.get("dir_fd") is not None and path == b"a.conf":
            raise PermissionError(errno.EACCES, "Permission denied")
        return real_open(path, flags, *args, **kwargs)

    try:
        with monkeypatch.context() as mp:
            mp.setattr(program, "os", _OsProxy(program.os, open=_open))
            program.stand_in_system_ssh_includes(run)
    finally:
        os.close(fd)
    assert identity(str(first)) == first_id
    assert run.libc.covered == [str(second)]
    assert "standing in %s for ssh (the name could not be pinned)" % first in (
        capsys.readouterr().err
    )


@pytest.mark.parametrize(
    ("raised", "code"), [(OSError(errno.EIO, "I/O error"), errno.EIO), (ValueError("NUL"), 0)]
)
def test_an_error_on_one_include_warns_and_the_next_is_still_stood_in(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    raised: Exception,
    code: int,
) -> None:
    calls: list[bytes] = []

    def _stand_in(_launch: program.Launch, path: bytes, _ident: object) -> None:
        calls.append(path)
        if len(calls) == 1:
            raise raised

    monkeypatch.setattr(program, "_stand_in_system_ssh_include", _stand_in)
    run = launch(tmp_path)
    run.stand_in_stage = (-1, str(tmp_path / "stand-ins"), None)
    run.system_ssh_includes = [(b"/etc/ssh/a.conf", (1, 1)), (b"/etc/ssh/b.conf", (1, 2))]
    program.stand_in_system_ssh_includes(run)
    assert calls == [b"/etc/ssh/a.conf", b"/etc/ssh/b.conf"]
    assert "standing in /etc/ssh/a.conf for ssh failed (errno %d)" % code in (
        capsys.readouterr().err
    )


def test_hard_links_to_one_include_are_each_recorded_and_stood_in(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """ssh checks the owner through each name it opens, so both names need a copy; the
    file's own Include lines are still read once."""
    base = tmp_path / "etc-ssh"
    files = _tree(
        base,
        {
            "ssh_config": "Include a.conf b.conf\n",
            "a.conf": "Include {root}/inner.conf\n",
            "inner.conf": "",
        },
    )
    os.link(files["a.conf"], base / "b.conf")
    looked_up: list[bytes] = []
    real_matches = program._ssh_include_matches

    def _matches(word: bytes) -> list[bytes]:
        looked_up.append(word)
        return real_matches(word)

    with monkeypatch.context() as mp:
        _owned_by(mp, {p: 0 for p in files.values()})
        mp.setattr(program, "_ssh_include_matches", _matches)
        run = launch(tmp_path, payload(real_uid=_USER))
        _follow(run, base)
    assert _recorded(run, base) == ["a.conf", "b.conf", "inner.conf"]
    assert [w for w in looked_up if w.endswith(b"/inner.conf")] == [
        os.fsencode(str(base / "inner.conf"))
    ]

    stage = tmp_path / "stand-ins"
    fd = os.open(str(stage), os.O_PATH | os.O_DIRECTORY)
    run.stand_in_stage = (fd, str(stage), None)
    run.system_ssh_includes = run.system_ssh_includes[:2]
    try:
        program.stand_in_system_ssh_includes(run)
    finally:
        os.close(fd)
    a_id, b_id = identity(str(base / "a.conf")), identity(str(base / "b.conf"))
    assert a_id != b_id
    assert run.libc.covered == [
        os.path.realpath(base / "a.conf"),
        os.path.realpath(base / "b.conf"),
    ]
    assert (base / "b.conf").read_bytes() == ("Include %s/inner.conf\n" % base).encode()
