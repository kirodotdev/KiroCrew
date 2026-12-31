"""Sandboxed commands get a tmux socket directory of their own (Linux namespace backend).

``/tmp`` is shared with the host, so a sandboxed ``tmux`` would otherwise use the user's
own socket directory and the server ``$TMUX`` names. The gateway makes
``/tmp/kirocrew-<uid>`` private again (mode 0700) before each namespace spawn, or uses a
private directory beside it, and the launcher's ``scrub_env`` points ``TMUX_TMPDIR`` at it
and drops ``TMUX`` / ``TMUX_PANE``. These tests
drive the directory helper (with a base directory of their own: the suite's guard keeps
every other test off the host's real one), the plan and payload, and the environment
scrub. ``test_sandbox_tmux_real_sandbox.py`` runs real tmux under the real sandbox.
"""

from __future__ import annotations

import logging
import os
import stat
import sys
import tempfile
import types
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from kiro_crew import (
    macos_acl,
    platform_compat,
    sandbox,
    sandbox_argv,
    sandbox_env_scrub,
    sandbox_plan,
)
from kiro_crew.sandbox_plan import BACKEND_NAMESPACE, BACKEND_SEATBELT, SandboxRequest

try:
    from kiro_crew import sandbox_tmux
except ImportError:  # prove.py runs these tests against the base, which has no helper
    sandbox_tmux = None

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="the namespace sandbox is Linux-only"
)

#: The real helper; the suite's guard replaces the module attribute for every test.
_REAL_DIR = getattr(sandbox_tmux, "_tmux_socket_dir", None)
_TMUX_KEYS = ("TMUX", "TMUX_PANE", "TMUX_TMPDIR")


@pytest.fixture
def warned(monkeypatch: pytest.MonkeyPatch) -> None:
    """Start each test before this process has warned or picked a spare directory."""
    if sandbox_tmux is not None:
        monkeypatch.setattr(sandbox_tmux, "_tmux_socket_dir_warned", False)
        monkeypatch.setattr(sandbox_tmux, "_tmux_spare_dir", "", raising=False)


def _warnings(caplog: pytest.LogCaptureFixture, base: Path) -> list[str]:
    # Only the helper's own warnings about a path under this test's base.
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == "kiro_crew.sandbox"
        and r.levelno == logging.WARNING
        and f"{base}{os.sep}" in r.getMessage()
    ]


def test_a_missing_directory_is_made_private_to_this_uid(tmp_path: Path, warned: None) -> None:
    uid = os.getuid()
    made = _REAL_DIR(uid, base=str(tmp_path))
    assert made == str(tmp_path / f"kirocrew-{uid}")
    st = os.lstat(made)
    assert stat.S_ISDIR(st.st_mode) and st.st_uid == uid
    assert stat.S_IMODE(st.st_mode) & 0o077 == 0
    # Every spawn asks again, and an existing private directory is taken as it is.
    (Path(made) / f"tmux-{uid}").mkdir(mode=0o700)
    assert _REAL_DIR(uid, base=str(tmp_path)) == made
    assert (Path(made) / f"tmux-{uid}").is_dir()


def _private(path: str, uid: int) -> None:
    st = os.lstat(path)
    assert stat.S_ISDIR(st.st_mode) and st.st_uid == uid
    assert stat.S_IMODE(st.st_mode) == 0o700


@pytest.mark.parametrize("mode", [0o755, 0o777, 0o1777, 0o500, 0o600])
def test_a_directory_with_another_mode_is_made_private_again_with_its_sessions(
    tmp_path: Path, warned: None, caplog: pytest.LogCaptureFixture, mode: int
) -> None:
    uid = os.getuid()
    path = tmp_path / f"kirocrew-{uid}"
    (path / f"tmux-{uid}").mkdir(mode=0o700, parents=True)
    path.chmod(mode)
    inode = os.lstat(path).st_ino
    with caplog.at_level(logging.WARNING):
        assert _REAL_DIR(uid, base=str(tmp_path)) == str(path)
    _private(str(path), uid)
    assert os.lstat(path).st_ino == inode and (path / f"tmux-{uid}").is_dir()
    assert _warnings(caplog, tmp_path) == []


def _spare(tmp_path: Path, uid: int) -> list[Path]:
    return sorted(tmp_path.glob(f"kirocrew-{uid}-*"))


def test_a_link_is_left_in_place_and_a_private_directory_is_used(
    tmp_path: Path, warned: None
) -> None:
    uid = os.getuid()
    # A stand-in for the user's own /tmp/tmux-<uid>, open to the group so a chmod would show.
    target = tmp_path / f"tmux-{uid}"
    (target / "default").mkdir(parents=True)
    target.chmod(0o750)
    path = tmp_path / f"kirocrew-{uid}"
    path.symlink_to(target)
    spare = _REAL_DIR(uid, base=str(tmp_path))
    assert _spare(tmp_path, uid) == [Path(spare)]
    _private(spare, uid)
    assert path.is_symlink() and os.readlink(path) == str(target)
    assert stat.S_IMODE(os.lstat(target).st_mode) == 0o750
    assert sorted(os.listdir(target)) == ["default"]


def test_a_file_is_left_in_place_and_a_private_directory_is_used_instead(
    tmp_path: Path, warned: None, caplog: pytest.LogCaptureFixture
) -> None:
    uid = os.getuid()
    path = tmp_path / f"kirocrew-{uid}"
    path.write_text("data", encoding="utf-8")
    with caplog.at_level(logging.WARNING):
        spare = _REAL_DIR(uid, base=str(tmp_path))
        assert _spare(tmp_path, uid) == [Path(spare)]
        _private(spare, uid)
        # The same one for the rest of the process, made private again when it was changed.
        # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions
        os.chmod(spare, 0o755)
        assert _REAL_DIR(uid, base=str(tmp_path)) == spare
    _private(spare, uid)
    assert path.read_text(encoding="utf-8") == "data"
    messages = _warnings(caplog, tmp_path)
    assert len(messages) == 1 and str(path) in messages[0] and spare in messages[0]


def test_a_restarted_process_makes_its_own_spare_and_changes_no_other(
    tmp_path: Path, warned: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    uid = os.getuid()
    (tmp_path / f"kirocrew-{uid}").write_text("data", encoding="utf-8")
    # A directory of the user's own whose name only starts like a spare's.
    backup = tmp_path / f"kirocrew-{uid}-backup"
    backup.mkdir()
    backup.chmod(0o750)
    first = _REAL_DIR(uid, base=str(tmp_path))
    assert first and Path(first).parent == tmp_path and Path(first) != backup
    # A stand-in for the socket directory of a tmux server still running in it.
    (Path(first) / f"tmux-{uid}").mkdir(mode=0o700)
    # A gateway restart: the new process has picked no spare yet.
    monkeypatch.setattr(sandbox_tmux, "_tmux_spare_dir", "", raising=False)
    second = _REAL_DIR(uid, base=str(tmp_path))
    assert second and second not in (first, str(backup))
    _private(second, uid)
    assert stat.S_IMODE(os.lstat(backup).st_mode) == 0o750
    assert (Path(first) / f"tmux-{uid}").is_dir()
    assert _spare(tmp_path, uid) == sorted([backup, Path(first), Path(second)])


def test_a_directory_another_uid_owns_is_left_and_a_private_one_is_used(
    tmp_path: Path, warned: None, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    uid = os.getuid()
    path = tmp_path / f"kirocrew-{uid}"
    path.mkdir(mode=0o700)
    real_lstat = os.lstat

    # Only root can give it another owner, so its lstat reports one.
    def lstat_another_uid_owns(p, *args, **kwargs):
        st = real_lstat(p, *args, **kwargs)
        if os.fspath(p) != str(path):
            return st
        return os.stat_result((*st[:4], uid + 1, *st[5:10]))

    with monkeypatch.context() as m, caplog.at_level(logging.WARNING):
        m.setattr(os, "lstat", lstat_another_uid_owns)
        spare = _REAL_DIR(uid, base=str(tmp_path))
    assert _spare(tmp_path, uid) == [Path(spare)]
    assert path.is_dir() and stat.S_IMODE(os.lstat(path).st_mode) == 0o700
    assert "another user owns it" in _warnings(caplog, tmp_path)[0]


class _Acls:
    """macOS extended ACLs by inode: every directory has one its folder handed down."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *, clears: str = "empties") -> None:
        self.cleared: list[int] = []
        self.clears = clears
        monkeypatch.setattr(platform_compat, "IS_MACOS", True)
        monkeypatch.setattr(macos_acl, "has_extended_acl", self.has, raising=False)
        monkeypatch.setattr(macos_acl, "clear_extended_acl", self.clear, raising=False)

    def has(self, fd: int) -> bool:
        return os.fstat(fd).st_ino not in self.cleared or self.clears == "keeps"

    def clear(self, fd: int) -> None:
        if self.clears == "refused":
            raise PermissionError(1, "Operation not permitted")
        self.cleared.append(os.fstat(fd).st_ino)


def test_on_macos_a_directory_it_makes_has_the_acl_it_took_cleared(
    tmp_path: Path, warned: None, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    uid = os.getuid()
    acls = _Acls(monkeypatch)
    with caplog.at_level(logging.WARNING):
        made = _REAL_DIR(uid, base=str(tmp_path))
    assert made == str(tmp_path / f"kirocrew-{uid}")
    _private(made, uid)
    assert acls.cleared == [os.lstat(made).st_ino]
    assert _spare(tmp_path, uid) == [] and _warnings(caplog, tmp_path) == []


def test_on_macos_a_directory_with_an_acl_is_left_and_a_private_one_is_used(
    tmp_path: Path, warned: None, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    uid = os.getuid()
    path = tmp_path / f"kirocrew-{uid}"
    path.mkdir()
    # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions
    path.chmod(0o755)
    (path / f"tmux-{uid}").mkdir(mode=0o700)
    own = os.lstat(path)
    # An ACL entry can let another account in whatever the mode says.
    acls = _Acls(monkeypatch)
    with caplog.at_level(logging.WARNING):
        spare = _REAL_DIR(uid, base=str(tmp_path))
    assert _spare(tmp_path, uid) == [Path(spare)]
    _private(spare, uid)
    # Only the directory it made itself had its ACL cleared; the path kept its mode too.
    assert acls.cleared == [os.lstat(spare).st_ino]
    assert os.path.samestat(os.lstat(path), own) and (path / f"tmux-{uid}").is_dir()
    assert stat.S_IMODE(os.lstat(path).st_mode) == 0o755
    messages = _warnings(caplog, tmp_path)
    assert len(messages) == 1 and str(path) in messages[0] and spare in messages[0]
    assert "access control list" in messages[0]


@pytest.mark.parametrize("clears", ["keeps", "refused"])
def test_on_macos_a_new_directory_whose_acl_stays_is_removed_and_none_is_used(
    tmp_path: Path,
    warned: None,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    clears: str,
) -> None:
    uid = os.getuid()
    path = tmp_path / f"kirocrew-{uid}"
    path.mkdir(mode=0o700)
    (path / f"tmux-{uid}").mkdir(mode=0o700)
    own = os.lstat(path)
    _Acls(monkeypatch, clears=clears)
    with caplog.at_level(logging.WARNING):
        assert _REAL_DIR(uid, base=str(tmp_path)) == ""
        assert _REAL_DIR(uid, base=str(tmp_path)) == ""
    assert _spare(tmp_path, uid) == []
    assert os.path.samestat(os.lstat(path), own) and (path / f"tmux-{uid}").is_dir()
    messages = _warnings(caplog, tmp_path)
    assert len(messages) == 1 and "keep tmux's default socket directory" in messages[0]
    # Both reasons: the path's, and the one the new directory beside it failed with.
    assert str(path) in messages[0] and "unusable (it has an access control list)" in messages[0]
    beside = "it has an access control list" if clears == "keeps" else "Operation not permitted"
    assert f"made beside it ({beside})" in messages[0]


def test_spawns_on_several_threads_pick_the_spare_under_one_lock(
    tmp_path: Path, warned: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    uid = os.getuid()
    (tmp_path / f"kirocrew-{uid}").write_text("data", encoding="utf-8")
    real_mkdtemp = tempfile.mkdtemp
    held: list[bool] = []

    def mkdtemp_noting_the_lock(*args, **kwargs):
        held.append(sandbox_tmux._tmux_dir_lock.locked())
        return real_mkdtemp(*args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(
            sandbox_tmux,
            "tempfile",
            types.SimpleNamespace(mkdtemp=mkdtemp_noting_the_lock),
        )
        spare = _REAL_DIR(uid, base=str(tmp_path))
    # Made and published while no other thread can read or make a spare.
    assert held == [True] and _spare(tmp_path, uid) == [Path(spare)]


def test_a_base_it_cannot_write_in_is_warned_about(
    tmp_path: Path, warned: None, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        assert _REAL_DIR(os.getuid(), base=str(tmp_path / "missing")) == ""
    assert len(_warnings(caplog, tmp_path)) == 1


def test_the_namespace_plan_reads_the_directory_for_this_uid(monkeypatch) -> None:
    calls: list[int] = []
    _count_directory_calls(monkeypatch, calls)
    request = SandboxRequest(tier="standard", backend=BACKEND_NAMESPACE)
    host = sandbox_argv._live_plan_host(request)
    assert calls == [os.getuid()] and getattr(host, "tmux_tmpdir", None) == "/x/k"
    payload = sandbox_plan.namespace_payload(sandbox_plan.plan_confinement(request, host))
    assert payload.get("tmux_tmpdir") == "/x/k"


def test_without_a_directory_the_payload_has_no_key() -> None:
    request = SandboxRequest(tier="strict", backend=BACKEND_NAMESPACE)
    host = sandbox_argv._live_plan_host(request)
    payload = sandbox_plan.namespace_payload(sandbox_plan.plan_confinement(request, host))
    assert getattr(host, "tmux_tmpdir", None) == "" and "tmux_tmpdir" not in payload


def test_the_seatbelt_plan_host_makes_no_directory(monkeypatch) -> None:
    calls: list[int] = []
    _count_directory_calls(monkeypatch, calls)
    host = sandbox_argv._live_plan_host(SandboxRequest(tier="strict", backend=BACKEND_SEATBELT))
    assert calls == [] and getattr(host, "tmux_tmpdir", None) == ""


@pytest.mark.parametrize("given", [{}, {"TMUX_TMPDIR": "/home/u/tmux"}])
@pytest.mark.parametrize("keep_session_bus", [0, 1])
def test_the_child_gets_the_planned_directory_and_no_inherited_server(
    tmp_path: Path, given: dict[str, str], keep_session_bus: int
) -> None:
    from test_sandbox_launcher_program import launch, payload

    environ = {"TMUX": "/tmp/tmux-7/default,123,0", "TMUX_PANE": "%3", "PATH": "/usr/bin", **given}
    extra = {"keep_session_bus": 1} if keep_session_bus else {}
    run = launch(tmp_path, payload(tmux_tmpdir="/tmp/kirocrew-7", **extra), environ=environ)
    program().scrub_env(run)
    assert "TMUX" not in run.environ and "TMUX_PANE" not in run.environ
    assert run.environ["TMUX_TMPDIR"] == "/tmp/kirocrew-7"
    assert run.environ["PATH"] == "/usr/bin"


@pytest.mark.parametrize("given", [{}, {"TMUX_TMPDIR": "/home/u/tmux"}])
def test_without_a_directory_only_the_inherited_server_is_dropped(
    tmp_path: Path, given: dict[str, str]
) -> None:
    from test_sandbox_launcher_program import launch, payload

    environ = {"TMUX": "/tmp/tmux-7/default,123,0", "TMUX_PANE": "%3", **given}
    run = launch(tmp_path, payload(), environ=environ)
    program().scrub_env(run)
    assert "TMUX" not in run.environ and "TMUX_PANE" not in run.environ
    assert run.environ.get("TMUX_TMPDIR") == given.get("TMUX_TMPDIR")


def test_sandbox_off_hands_the_command_back_unchanged(monkeypatch) -> None:
    calls: list[int] = []
    _count_directory_calls(monkeypatch, calls)
    wrapped, cleanup = sandbox.wrap_argv(["/bin/true"], "off")
    assert (wrapped, cleanup) == (["/bin/true"], None)
    assert calls == []


@pytest.mark.parametrize("tier", ["standard", "cc", "strict"])
def test_the_env_u_scrub_shared_with_delegation_names_no_tmux_key(monkeypatch, tier) -> None:
    """The Seatbelt ``env -u`` set, shared with the kiro-cli delegation and the
    first-party carve-out, is unchanged: it never names a tmux variable."""
    for key in _TMUX_KEYS:
        monkeypatch.setenv(key, "x")
    keys = sandbox_env_scrub._sandbox_env_scrub_keys(tier, strip_python_env=True)
    assert not set(keys) & set(_TMUX_KEYS)


def test_the_unsandboxed_fail_open_path_hands_the_command_back_unchanged(monkeypatch) -> None:
    calls: list[int] = []
    _count_directory_calls(monkeypatch, calls)
    monkeypatch.setattr(sandbox, "_governance_sandbox_floor", lambda: None)
    monkeypatch.setattr(sandbox, "_inside_kirocrew_sandbox", lambda: False)
    monkeypatch.setattr(sandbox, "detect_backend", lambda **_: "none")
    monkeypatch.setattr(sandbox, "_allow_unsandboxed_exec", lambda: True)
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: MagicMock())
    assert sandbox.wrap_argv(["/bin/true"], "standard") == (["/bin/true"], None)
    assert calls == []


def test_the_kiro_cli_delegation_unsets_no_tmux_key(monkeypatch) -> None:
    calls: list[int] = []
    _count_directory_calls(monkeypatch, calls)
    for key in _TMUX_KEYS:
        monkeypatch.setenv(key, "x")
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: MagicMock())
    monkeypatch.setattr(sandbox, "_kiro_delegation_warned", True)
    delegated = sandbox._delegate_to_kiro_internal_sandbox(["kiro-cli", "acp"], "standard")
    assert delegated is not None and delegated[0][-2:] == ["kiro-cli", "acp"]
    assert not set(delegated[0]) & set(_TMUX_KEYS)
    assert calls == []


def _count_directory_calls(monkeypatch: pytest.MonkeyPatch, calls: list[int]) -> None:
    """Stand in for the directory helper, recording each uid it is asked for."""
    if sandbox_tmux is not None:
        monkeypatch.setattr(
            sandbox_tmux, "_tmux_socket_dir", lambda uid, base="/tmp": calls.append(uid) or "/x/k"
        )


def program():  # noqa: ANN201
    from kiro_crew import sandbox_launcher_program

    return sandbox_launcher_program
