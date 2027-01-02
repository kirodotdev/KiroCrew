"""``sudo -H kirocrew service install`` writes the unit and the AppArmor profile the
account's own install would.

Under ``sudo -H`` the process has root's ``HOME`` and no ``KIROCREW_HOME``, so its own
managed-venv layout is one beside root's data home. The unit then named one version's
tree, which no service start ever moved off and a later prune deleted.
"""

from __future__ import annotations

import os
import shlex
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from service_helpers import (  # noqa: F401 -- fixtures are found by name
    _clear_sudo_user,
    _no_host_env_file,
    _no_host_unit_files,
    durable_dir_fixture,
)

from kiro_crew.atomic_write import rename_with_retry
from kiro_crew.config import paths
from kiro_crew.platform import tree_liveness, wheel_engine
from kiro_crew.platform.wheel_engine import ManagedVenvLayout
from kiro_crew.service import apparmor, common, linux, linux_systemctl

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="the systemd unit is Linux-only"
)

_LOADED = linux_systemctl._UnitState(
    scope="system", load="loaded", active="active", sub="running", unit_id="kirocrew.service"
)


@pytest.fixture
def account(monkeypatch, durable_dir) -> Path:
    """A ``sudo -H`` process for ``alice``: her home, while ``HOME`` is root's."""
    alice, root = durable_dir / "home" / "alice", durable_dir / "root"
    alice.mkdir(parents=True)
    root.mkdir()
    for name in ("KIROCREW_HOME", "KIROCREW_VENV", "KIROCREW_SERVICE_BIN", "KIROCREW_POD"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SUDO_USER", "alice")
    monkeypatch.setenv("USER", "root")
    monkeypatch.setenv("HOME", str(root))
    monkeypatch.setattr(linux, "_home_for_user", lambda _user: str(alice))
    monkeypatch.setattr(linux, "_current_uid", lambda _user: os.getuid())
    # The mode-bit check looks that uid up; a container's may have no passwd entry.
    import pwd

    entry = SimpleNamespace(pw_name="alice", pw_gid=os.getgid(), pw_dir=str(alice))
    monkeypatch.setattr(pwd, "getpwuid", lambda _uid: entry)
    monkeypatch.setattr(os, "getgrouplist", lambda _name, gid: [gid, *os.getgroups()])
    # The service PATH drops entries under root's home, where a root run may keep its temp dir.
    monkeypatch.setattr(common, "_root_home", lambda: str(root))
    # Nor does the resolver persist a launcher in a linked worktree or an AppImage mount.
    monkeypatch.setattr(paths, "_in_linked_git_worktree", lambda _path: False)
    monkeypatch.setattr(paths, "_in_ephemeral_tree", lambda _path: False)
    own = _layout(root)
    monkeypatch.setattr(wheel_engine, "managed_venv_layout", lambda: own)
    monkeypatch.setattr(apparmor, "should_install", lambda: (True, "restricted"))
    return alice


def _layout(home: Path) -> ManagedVenvLayout:
    legacy = home / ".kiro" / "crew-venv"
    return ManagedVenvLayout(legacy=legacy, stable_link=legacy.with_name(f"{legacy.name}-current"))


def _tree(layout: ManagedVenvLayout, version: str | None) -> Path:
    """The installer's venv, or with *version* a completed tree an update built."""
    tree = layout.legacy if version is None else layout.versioned_tree(version)
    (tree / "bin").mkdir(parents=True)
    (tree / "bin" / "kirocrew").write_text("#!/bin/sh\n", encoding="utf-8")
    (tree / "bin" / "kirocrew").chmod(0o755)
    # As in a real venv, the interpreter is a symlink that leads out of the tree. To a stub:
    # a test may change its mode.
    python = layout.legacy.with_name("base-python3")
    python.touch(mode=0o755)
    (tree / "bin" / "python3").symlink_to(python)
    if version is not None:
        (tree / tree_liveness.TREE_MARKER).write_text(f"{layout.legacy}\n", encoding="utf-8")
        (tree / tree_liveness.LIVENESS_LOCK).touch()
        package = tree / "lib" / "python3.12" / "site-packages" / "kiro_crew" / "platform"
        package.mkdir(parents=True)
        (package / "tree_liveness.py").touch()
    return tree


def _run_from(monkeypatch, tree: Path) -> None:
    monkeypatch.setattr(common.sys, "executable", str(tree / "bin" / "python3"))


def _exec_start() -> str:
    unit = linux.render_unit()
    return next(line for line in unit.splitlines() if line.startswith("ExecStart="))


def _attachment() -> str:
    launcher = common.service_attach_path(common.kirocrew_bin())
    resolved, problem = apparmor.validate_exec_path(launcher, expected_uid=os.getuid())
    assert resolved is not None, problem
    return apparmor.service_attachment(resolved, os.getuid())


@pytest.mark.parametrize("version", ["0.18.0", None], ids=["update-tree", "installer-venv"])
def test_the_unit_names_the_stable_link_and_the_profile_covers_the_next_tree(
    account, monkeypatch, version
):
    layout = _layout(account)
    installed = _tree(layout, None)
    tree = _tree(layout, version) if version else installed
    layout.stable_link.symlink_to(tree)
    _run_from(monkeypatch, tree)

    program = layout.stable_link / "bin" / "kirocrew"
    assert _exec_start() == f'ExecStart="{program}" gateway --no-open'

    attached = _attachment()
    promoted = _tree(layout, "0.18.1")
    for later in (tree, promoted, installed):
        assert apparmor.attachment_covers(attached, os.path.realpath(later / "bin" / "kirocrew"))
    assert attached == f"{Path(os.path.realpath(account))}/.kiro/crew-venv{{,-*}}/bin/kirocrew"


def _refuse(monkeypatch, refused: Path) -> None:
    """*refused* fails the ownership check, as a path another account owns does."""
    refused = Path(os.path.realpath(refused))
    monkeypatch.setattr(
        apparmor,
        "_substitutable_by_others",
        lambda path, expected_uid=None, candidate=None: (
            "another owner" if path == refused else None
        ),
    )


def _refuse_all(monkeypatch) -> None:
    """Every launcher fails the ownership check, as in a group-writable folder."""
    monkeypatch.setattr(
        apparmor,
        "_substitutable_by_others",
        lambda path, expected_uid=None, candidate=None: "group-writable",
    )


def _give_away(
    monkeypatch, path: Path, mode: int, own_group: bool = False, to_root: bool = True
) -> None:
    """*path* gets *mode* and another owner, and keeps the account's group only on request."""
    path.chmod(mode)
    real_stat, theirs = os.stat, os.path.realpath(path)
    uid = 0 if to_root else os.getuid() + 1
    gid = max(os.getgroups() + [os.getgid()]) + 1

    def stat(target, *args, **kwargs):
        info = real_stat(target, *args, **kwargs)
        if isinstance(target, int) or os.fspath(target) != theirs:
            return info
        return os.stat_result([*info[:4], uid, os.getgid() if own_group else gid, *info[6:]])

    monkeypatch.setattr(os, "stat", stat)


@pytest.mark.parametrize(
    "why",
    [
        "exact-attachment",
        "installer-venv-elsewhere",
        "installer-venv-absent",
        "installer-venv-loops",
    ],
)
def test_a_link_the_profile_cannot_follow_is_not_named_under_sudo(account, monkeypatch, why):
    """The kernel would run the launcher the link leads to next outside the profile. The
    attachment is the running launcher's exact path."""
    layout = _layout(account)
    tree = _tree(layout, "0.18.0")
    layout.stable_link.symlink_to(tree)
    _run_from(monkeypatch, tree)
    following = None
    if why == "exact-attachment":
        _refuse(monkeypatch, layout.legacy.parent)
        following = "0.18.1"
    elif why == "installer-venv-loops":
        layout.legacy.symlink_to(layout.legacy.name)
        following = "0.18.1"
    elif why == "installer-venv-elsewhere":
        elsewhere = account / "elsewhere"
        _tree(ManagedVenvLayout(legacy=elsewhere, stable_link=elsewhere), None)
        layout.legacy.symlink_to(elsewhere)
    program, attached = _exec_start().split('"')[1], _attachment()

    if why == "installer-venv-absent":
        _tree(layout, None)  # what a later run of the installer builds
    layout.stable_link.unlink()
    layout.stable_link.symlink_to(_tree(layout, following) if following else layout.legacy)

    assert apparmor.attachment_covers(attached, os.path.realpath(program))
    assert program == str(tree / "bin" / "kirocrew")
    assert attached == os.path.realpath(program)


@pytest.mark.parametrize("restricted", [True, False], ids=["restricted", "unrestricted"])
def test_a_promoted_launcher_the_profile_refuses_is_not_started_under_sudo(
    account, monkeypatch, restricted
):
    """The account may not be able to start it, and it would get no profile, while the
    running launcher passes both."""
    layout = _layout(account)
    monkeypatch.setattr(apparmor, "should_install", lambda: (restricted, "forced"))
    installed = _tree(layout, None)
    tree, promoted = _tree(layout, "0.18.0"), _tree(layout, "0.18.1")
    _refuse(monkeypatch, promoted / "bin" / "kirocrew")  # as after an update run by root
    layout.stable_link.symlink_to(promoted)

    for running in (tree, installed):
        _run_from(monkeypatch, running)
        assert f'"{running}/bin/kirocrew"' in _exec_start()
        assert _attachment() == os.path.realpath(running / "bin" / "kirocrew")


@pytest.mark.parametrize("restricted", [True, False], ids=["restricted", "unrestricted"])
@pytest.mark.skipif(sys.platform == "linux" and os.getuid() == 0, reason="root is the account")
@pytest.mark.parametrize(
    "roots, mode, own_group, follows",
    [
        (None, 0, False, True),
        (".", 0o755, False, True),
        (".", 0o700, False, False),
        ("bin", 0o700, False, False),
        ("bin/kirocrew", 0o700, False, False),
        ("bin/kirocrew", 0o711, False, False),
        ("bin", 0o710, True, True),
        ("bin", 0o705, True, False),
    ],
    ids=[
        "account",
        "root-open-tree",
        "root-only-tree",
        "root-only-bin",
        "root-only-launcher",
        "unreadable-launcher",
        "group-may-enter",
        "group-may-not-enter",
    ],
)
def test_with_both_launchers_refused_only_one_the_account_can_run_is_followed(
    account, monkeypatch, restricted, roots, mode, own_group, follows
):
    """A group-writable folder refuses every launcher in it, so the refusal does not say
    whether the account can run one that root left in the promoted tree."""
    layout = _layout(account)
    monkeypatch.setattr(apparmor, "should_install", lambda: (restricted, "forced"))
    installed = _tree(layout, None)
    tree, promoted = _tree(layout, "0.18.0"), _tree(layout, "0.18.1")
    layout.stable_link.symlink_to(promoted)
    _refuse_all(monkeypatch)
    if roots is not None:
        _give_away(monkeypatch, promoted / roots, mode, own_group)

    for running in (tree, installed):
        _run_from(monkeypatch, running)
        monkeypatch.setenv("PATH", f"{tree / 'bin'}{os.pathsep}/usr/bin")
        named = layout.stable_link if follows else running
        assert f'"{named}/bin/kirocrew"' in _exec_start()
        entries = common.service_path(str(account)).split(":")
        assert (str(tree / "bin") in entries) != follows
        assert (str(layout.stable_link / "bin") in entries) == follows


@pytest.mark.skipif(sys.platform == "linux" and os.getuid() == 0, reason="root is the account")
@pytest.mark.parametrize("restricted", [True, False], ids=["restricted", "unrestricted"])
@pytest.mark.parametrize("where", ["bin", "on-the-way", "interpreter", "pip-sh-interpreter"])
def test_a_folder_only_root_can_enter_is_not_followed_when_the_profile_accepts_it(
    account, monkeypatch, restricted, where
):
    """The ownership check trusts root, so it passes a launcher in such a folder. The link
    may lead through one, and the launcher's interpreter may be in one."""
    layout = _layout(account)
    monkeypatch.setattr(apparmor, "should_install", lambda: (restricted, "forced"))
    installed = _tree(layout, None)
    tree, promoted = _tree(layout, "0.18.0"), _tree(layout, "0.18.1")
    closed, target = promoted / "bin", promoted
    if where != "bin":
        closed = account / "root-only"
        closed.mkdir()
    if where == "on-the-way":
        target = closed / "next"
        target.symlink_to(promoted)
    elif where != "bin":
        python = promoted / "bin" / "python3"
        (closed / "python3").symlink_to(python.readlink())
        python.unlink()
        python.symlink_to(closed / "python3")
        # pip's own form for a path too long, or with a space, for the first line.
        by_sh = f"#!/bin/sh\n'''exec' \"{python}\" \"$0\" \"$@\"\n' '''\n"
        text = by_sh if where == "pip-sh-interpreter" else f"#!{python}\n"
        (promoted / "bin" / "kirocrew").write_text(text, encoding="utf-8")
    layout.stable_link.symlink_to(target)
    _give_away(monkeypatch, closed, 0o700)

    for running in (tree, installed):
        _run_from(monkeypatch, running)
        assert f'"{running}/bin/kirocrew"' in _exec_start()


@pytest.mark.parametrize("theirs", [".", "bin", "bin/kirocrew", "bin/python3"])
def test_a_third_accounts_launcher_is_not_followed_when_both_are_refused(
    account, monkeypatch, theirs
):
    """The account could run it, but its owner could replace it."""
    layout = _layout(account)
    tree, promoted = _tree(layout, "0.18.0"), _tree(layout, "0.18.1")
    layout.stable_link.symlink_to(promoted)
    _refuse_all(monkeypatch)
    _give_away(monkeypatch, promoted / theirs, 0o755, to_root=False)
    _run_from(monkeypatch, tree)

    assert f'"{tree}/bin/kirocrew"' in _exec_start()


@pytest.mark.parametrize("restricted", [True, False], ids=["restricted", "unrestricted"])
@pytest.mark.parametrize("kind", ["no-execute-bit", "fifo"])
def test_a_promoted_launcher_that_cannot_be_executed_is_not_started_under_sudo(
    account, monkeypatch, restricted, kind
):
    layout = _layout(account)
    monkeypatch.setattr(apparmor, "should_install", lambda: (restricted, "forced"))
    installed = _tree(layout, None)
    tree, promoted = _tree(layout, "0.18.0"), _tree(layout, "0.18.1")
    launcher = promoted / "bin" / "kirocrew"
    if kind == "fifo":  # reading its first line would wait for a writer
        launcher.unlink()
        os.mkfifo(launcher, 0o755)
    else:
        launcher.chmod(0o644)
    layout.stable_link.symlink_to(promoted)

    for running in (tree, installed):
        _run_from(monkeypatch, running)
        assert f'"{running}/bin/kirocrew"' in _exec_start()


def test_an_install_is_refused_when_selinux_denies_the_launcher_behind_the_link(
    account, monkeypatch, tmp_path
):
    """The unit starts that launcher, not the installer's own one the install runs from."""
    layout = _layout(account)
    installed = _tree(layout, None)
    layout.stable_link.symlink_to(_tree(layout, "0.18.1"))
    _run_from(monkeypatch, installed)
    linked = f"{layout.stable_link}/bin/kirocrew"
    monkeypatch.setattr(linux, "_SYSTEMD_BOOTED_DIR", tmp_path)
    monkeypatch.setattr(linux, "_require_privilege", lambda: None)
    monkeypatch.setattr(
        linux.selinux, "blocks_system_unit", lambda path: (path == linked, f"denied {path}")
    )

    with pytest.raises(linux.ServiceInstallError, match="denied .*crew-venv-current"):
        linux.install()


def test_the_selinux_context_is_asked_about_the_launcher_the_unit_starts(account, monkeypatch):
    layout = _layout(account)
    installed = _tree(layout, None)
    layout.stable_link.symlink_to(_tree(layout, "0.18.1"))
    _run_from(monkeypatch, installed)
    asked: list[str] = []
    monkeypatch.setattr(linux.selinux, "installer_context", asked.append)

    assert _exec_start().split('"')[1] == f"{layout.stable_link}/bin/kirocrew"
    assert asked == [f"{layout.stable_link}/bin/kirocrew"]


def test_a_managed_updates_version_folder_keeps_its_attachment_under_sudo(account):
    """That launcher is outside the venv layout, so the stable link does not decide it."""
    tool = Path(os.path.realpath(account)) / ".toolbox" / "tools" / "kirocrew"
    (tool / "0.18.0" / "bin").mkdir(parents=True)
    launcher = tool / "0.18.0" / "bin" / "kirocrew"

    assert apparmor.service_attachment(launcher, os.getuid()) == f"{tool}/*/bin/kirocrew"


def test_an_operators_own_launcher_gets_its_exact_path_under_sudo(account, monkeypatch):
    layout = _layout(account)
    _tree(layout, None)
    tree = _tree(layout, "0.18.0")
    layout.stable_link.symlink_to(tree)
    monkeypatch.setenv("KIROCREW_SERVICE_BIN", str(tree / "bin" / "kirocrew"))

    assert f'"{tree}/bin/kirocrew"' in _exec_start()
    assert _attachment() == os.path.realpath(tree / "bin" / "kirocrew")


@pytest.mark.parametrize(
    "version, name", [("0.18.0", "crew-venv-current"), (None, "crew-venv")], ids=["update", "fixed"]
)
def test_an_exact_attachment_changes_nothing_for_the_accounts_own_install(
    account, monkeypatch, version, name
):
    layout = _layout(account)
    monkeypatch.delenv("SUDO_USER")
    monkeypatch.setattr(wheel_engine, "managed_venv_layout", lambda: layout)
    tree = _tree(layout, version)
    layout.stable_link.symlink_to(tree)
    _run_from(monkeypatch, tree)
    _refuse(monkeypatch, layout.legacy.parent)

    assert f'"{layout.legacy.with_name(name)}/bin/kirocrew"' in _exec_start()
    assert _attachment() == os.path.realpath(tree / "bin" / "kirocrew")


def test_a_looping_installer_venv_does_not_stop_the_accounts_own_install(account, monkeypatch):
    layout = _layout(account)
    monkeypatch.delenv("SUDO_USER")
    monkeypatch.setattr(wheel_engine, "managed_venv_layout", lambda: layout)
    tree = _tree(layout, "0.18.0")
    layout.stable_link.symlink_to(tree)
    layout.legacy.symlink_to(layout.legacy.name)
    _run_from(monkeypatch, tree)

    assert f'"{layout.stable_link}/bin/kirocrew"' in _exec_start()
    assert _attachment() == f"{os.path.realpath(layout.legacy.parent)}/crew-venv-*/bin/kirocrew"


@pytest.mark.parametrize("version", ["0.18.0", None], ids=["update-tree", "installer-venv"])
@pytest.mark.parametrize("parent", ["plain", "exact-attachment", "group-writable"])
def test_a_host_without_the_restriction_keeps_the_stable_link(
    account, monkeypatch, version, parent
):
    layout = _layout(account)
    tree = _tree(layout, version)
    layout.stable_link.symlink_to(tree)
    _run_from(monkeypatch, tree)
    if parent == "exact-attachment":
        _refuse(monkeypatch, layout.legacy.parent)
    elif parent == "group-writable":
        _refuse_all(monkeypatch)
    monkeypatch.setattr(apparmor, "should_install", lambda: (False, "not restricted"))

    assert f'"{layout.stable_link}/bin/kirocrew"' in _exec_start()


@pytest.mark.parametrize("case", ["no-sudo", "crew-venv", "own-tree"])
def test_this_process_own_layout_wins_where_it_is_the_right_one(account, monkeypatch, case):
    own = wheel_engine.managed_venv_layout()
    if case == "no-sudo":
        monkeypatch.delenv("SUDO_USER")
    elif case == "crew-venv":
        monkeypatch.setenv("KIROCREW_VENV", str(account / "elsewhere"))
    else:
        _run_from(monkeypatch, _tree(own, "0.18.0"))

    assert common.service_venv_layout() == own


def test_a_prune_after_later_updates_keeps_the_program_the_unit_names(account, monkeypatch):
    layout = _layout(account)
    _tree(layout, None)
    first = _tree(layout, "0.18.0")
    layout.stable_link.symlink_to(first)
    _run_from(monkeypatch, first)
    program = Path(_exec_start().split('"')[1])

    now = time.time()
    for n, version in enumerate(("0.18.1", "0.18.2"), start=1):
        newest = _tree(layout, version)
        os.utime(newest / "bin" / "kirocrew", (now + n, now + n))
    os.utime(first / "bin" / "kirocrew", (now, now))
    layout.stable_link.unlink()
    layout.stable_link.symlink_to(newest)
    monkeypatch.setattr(sys, "prefix", str(account / "elsewhere"))
    wheel_engine._prune_superseded_trees(layout)

    assert not first.exists()
    assert program.resolve() == (newest / "bin" / "kirocrew").resolve()


def test_the_service_path_names_the_stable_link(account, monkeypatch):
    layout = _layout(account)
    _tree(layout, None)
    tree = _tree(layout, "0.18.0")
    layout.stable_link.symlink_to(tree)
    _run_from(monkeypatch, tree)
    monkeypatch.setenv("PATH", f"{tree / 'bin'}{os.pathsep}/usr/bin")

    entries = common.service_path(str(account)).split(":")

    assert str(layout.stable_link / "bin") in entries
    assert str(tree / "bin") not in entries


def test_a_home_relative_crew_home_is_read_from_the_accounts_home(account, monkeypatch):
    """The service expands the baked ``~`` against its own HOME, not root's."""
    monkeypatch.setenv("KIROCREW_HOME", "~/crew-data")
    legacy = Path(os.path.realpath(account)) / "crew-data-venv"
    layout = ManagedVenvLayout(legacy, legacy.with_name("crew-data-venv-current"))
    _tree(layout, None)
    tree = _tree(layout, "0.18.0")
    layout.stable_link.symlink_to(tree)
    _run_from(monkeypatch, tree)

    assert common.service_venv_layout() == layout
    assert f'"{layout.stable_link}/bin/kirocrew"' in _exec_start()
    assert _attachment() == f"{legacy}{{,-*}}/bin/kirocrew"

    monkeypatch.setenv("KIROCREW_VENV", str(account / "elsewhere"))
    assert common.service_venv_layout() == wheel_engine.managed_venv_layout()


@pytest.mark.parametrize("sudo", [True, False], ids=["sudo-H", "own-account"])
@pytest.mark.parametrize("marker", ["another-spelling", "unreadable"])
def test_the_link_is_followed_whatever_the_updates_marker_holds(account, monkeypatch, marker, sudo):
    """An update run with another spelling of the data home records that spelling."""
    layout = _layout(account)
    if not sudo:
        monkeypatch.delenv("SUDO_USER")
        monkeypatch.setattr(wheel_engine, "managed_venv_layout", lambda: layout)
    tree = _tree(layout, None)
    update = _tree(layout, "0.18.1")
    layout.stable_link.symlink_to(update)
    recorded = update / tree_liveness.TREE_MARKER
    if marker == "unreadable":
        recorded.unlink()
        recorded.mkdir()
    else:
        recorded.write_text(f"{account}/elsewhere/crew-venv\n", encoding="utf-8")
    _run_from(monkeypatch, tree)

    assert f'"{layout.stable_link}/bin/kirocrew"' in _exec_start()
    monkeypatch.setattr(linux_systemctl, "_loaded_program", lambda _s: f"{tree}/bin/kirocrew")
    assert linux_systemctl._exec_start_line(_LOADED) is not None

    # The same holds for an install run from the update itself, once it has a marker file.
    if marker == "another-spelling":
        _run_from(monkeypatch, update)
        assert f'"{layout.stable_link}/bin/kirocrew"' in _exec_start()


@pytest.mark.parametrize("start", ["update-tree", "installer-venv"])
@pytest.mark.parametrize(
    "kind", ["unrelated", "sibling-install", "tombstone", "unfinished", "cycle", "dir"]
)
def test_a_stable_name_that_leads_outside_the_layout_is_not_started(
    account, monkeypatch, kind, start
):
    """Another install beside this one shares the name prefix and ships a launcher; a
    tree queued for deletion or left unfinished may still hold one."""
    layout = _layout(account)
    legacy = _tree(layout, None)
    tree = _tree(layout, "0.18.0") if start == "update-tree" else legacy
    if kind == "cycle":
        layout.stable_link.symlink_to(layout.stable_link.name)
    elif kind == "dir":
        (layout.stable_link / "bin").mkdir(parents=True)
        (layout.stable_link / "bin" / "kirocrew").write_text("#!/bin/sh\n", encoding="utf-8")
    elif kind == "tombstone":
        built = _tree(layout, "0.19.0")
        tombstone = built.with_name(f".{built.name}.deleting-4242")
        rename_with_retry(built, tombstone)
        layout.stable_link.symlink_to(tombstone)
    elif kind == "unfinished":
        built = _tree(layout, "0.19.0")
        (built / tree_liveness.TREE_MARKER).unlink()
        (built / wheel_engine._SHADOW_SENTINEL).touch()
        layout.stable_link.symlink_to(built)
    else:
        name = "other-venv" if kind == "unrelated" else "crew-venv-beta"
        other = legacy.with_name(name)
        _tree(ManagedVenvLayout(legacy=other, stable_link=other), None)
        layout.stable_link.symlink_to(other)
    _run_from(monkeypatch, tree)

    assert f'"{tree}/bin/kirocrew"' in _exec_start()
    assert _attachment() == os.path.realpath(tree / "bin" / "kirocrew")
    monkeypatch.setattr(linux_systemctl, "_loaded_program", lambda _s: f"{legacy}/bin/kirocrew")
    assert linux_systemctl._exec_start_line(_LOADED) is None


@pytest.mark.parametrize(
    "crew_home",
    ["{}/elsewhere", "elsewhere", "{}/to-elsewhere"],
    ids=["absolute", "relative", "symlink"],
)
def test_an_accepted_crew_home_gives_the_layout_beside_it(account, monkeypatch, crew_home):
    """The same one this process's own data home gives for that override."""
    monkeypatch.chdir(account)
    (account / "to-elsewhere").symlink_to("elsewhere")
    (account / "elsewhere").mkdir()
    monkeypatch.setenv("KIROCREW_HOME", crew_home.format(account))

    expected = Path(f"{os.path.realpath(account)}/elsewhere-venv")
    assert common.service_venv_layout().legacy == expected == Path(f"{paths.data_home()}-venv")


@pytest.mark.parametrize(
    "crew_home",
    ["", "/", "/etc/kirocrew", "relative-etc", "to-etc", "~/to-etc", "~/to-root"],
)
def test_a_crew_home_the_service_rejects_falls_back_to_the_default(account, monkeypatch, crew_home):
    """``config_dir()`` ignores an override that resolves to a system directory."""
    (account / "to-etc").symlink_to("/etc/kirocrew")
    (account / "to-root").symlink_to("/")
    monkeypatch.chdir(account)
    if crew_home == "relative-etc":
        crew_home = os.path.relpath("/etc/kirocrew", os.path.realpath(account))
    monkeypatch.setenv("KIROCREW_HOME", crew_home)
    layout = _layout(account)
    _tree(layout, None)
    tree = _tree(layout, "0.18.0")
    layout.stable_link.symlink_to(tree)
    _run_from(monkeypatch, tree)

    assert common.service_venv_layout() == layout
    assert f'"{layout.stable_link}/bin/kirocrew"' in _exec_start()


@pytest.mark.parametrize("where", ["crew-home", "root-venv"])
def test_a_symlink_loop_in_either_home_does_not_stop_the_install(account, monkeypatch, where):
    tree = _tree(_layout(account), "0.18.0")
    if where == "crew-home":
        (account / "crew-data").symlink_to("crew-data")
        monkeypatch.setenv("KIROCREW_HOME", "~/crew-data")
    else:
        own = wheel_engine.managed_venv_layout().legacy
        own.parent.mkdir()
        own.symlink_to(own.name)
    _run_from(monkeypatch, tree)

    assert f'"{tree}/bin/kirocrew"' in _exec_start()


def test_status_reads_the_service_accounts_layout(account, monkeypatch):
    """The loaded unit is compared with the same layout the install rendered it from."""
    layout = _layout(account)
    program = _tree(layout, None) / "bin" / "kirocrew"
    layout.stable_link.symlink_to(_tree(layout, "0.18.1"))
    monkeypatch.setattr(linux_systemctl, "_loaded_program", lambda _state: str(program))

    line = linux_systemctl._exec_start_line(_LOADED)

    assert line is not None
    program = shlex.quote(f"{layout.stable_link}/bin/kirocrew")
    assert f"run `{program} service install`" in line


def test_status_under_sudo_does_not_suggest_a_launcher_the_account_may_not_start(
    account, monkeypatch
):
    layout = _layout(account)
    program = _tree(layout, None) / "bin" / "kirocrew"
    promoted = _tree(layout, "0.18.1")
    layout.stable_link.symlink_to(promoted)
    _refuse(monkeypatch, promoted / "bin" / "kirocrew")
    monkeypatch.setattr(linux_systemctl, "_loaded_program", lambda _state: str(program))

    assert linux_systemctl._exec_start_line(_LOADED) is None
