"""A Linux sandboxed child reaches no user bus and no other socket in the user runtime dir.

The per-user runtime directory (``/run/user/<uid>``, and ``$XDG_RUNTIME_DIR`` where the
gateway names another) holds the session bus, the systemd user manager's private socket,
the keyring and gpg-agent sockets and whatever else the desktop session puts there. A
child that can connect to the bus can ask the user manager to start a process outside
the sandbox, so every sandboxed child gets none of it, whoever launched it and whatever
its command is called. There is no exemption list.

Three layers, each tested here in both directions:

* the namespace launcher covers each runtime root with an empty read-only tmpfs after
  every mask is placed, and refuses to exec when a root cannot be resolved or hidden;
* the launcher's environment scrub drops every bus and runtime-dir locator, by name and
  by value, and leaves an inert bus address so no client starts a private bus;
* the parent side never hands a sandboxed child a locator either: the ``env -u`` shim
  inside the cgroup scope drops every one, not only those it added.
"""

from __future__ import annotations

import errno
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest
from test_sandbox_launcher_program import RecordingLibc, launch, payload, refusal

from kiro_crew import sandbox
from kiro_crew import sandbox_launcher_program as program
from kiro_crew import sandbox_plan
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="the namespace launcher is Linux only"
)

_MS_RDONLY = 1
_MS_NOSUID = 2
_MS_NODEV = 4
_MS_NOEXEC = 8

#: What the inert address reads as: an explicit address no client can connect to and none
#: falls back from (``github_runner.INERT_SESSION_BUS_ADDRESS``).
_INERT = "disabled:"


class EmptyingLibc(RecordingLibc):
    """A libc whose tmpfs mount hides everything under its target, as a real one does."""

    def __init__(self, aside: Path, **kwargs) -> None:  # noqa: ANN003
        super().__init__(**kwargs)
        self.aside = aside

    def bound(self, source, target, fstype, flags):  # noqa: ANN001, ANN201
        if fstype == b"tmpfs":
            path = os.fsdecode(target)
            if path.startswith("/proc/self/fd/"):
                path = os.readlink(path)
            moved = self.aside / str(len(self.calls))
            os.rename(path, moved)
            os.mkdir(path)
        return 0


@pytest.fixture(autouse=True)
def _runtime_parent_trusted(_floor_monkeypatch, request):
    """Test runtime roots sit in tmp_path, which this uid owns; trust it by default.

    The rule that refuses a user-controlled parent has its own test below.
    """
    if request.node.name != "test_launcher_refuses_a_runtime_root_whose_parent_this_user_controls":
        _floor_monkeypatch.setattr(
            program, "_refuse_user_controlled_parent", lambda launch, root: None
        )


def _runtime_root(tmp_path: Path) -> Path:
    """A runtime dir holding what a desktop session puts there."""
    root = tmp_path / "run-user"
    (root / "systemd").mkdir(parents=True)
    (root / "systemd" / "private").write_text("")
    (root / "bus").write_text("")
    (root / "keyring").mkdir()
    (root / "keyring" / "control").write_text("")
    (root / "gnupg").mkdir()
    (root / "gnupg" / "S.gpg-agent").write_text("")
    root.chmod(0o700)
    return root


def _hiding_launch(tmp_path: Path, roots: list[str], libc: RecordingLibc) -> program.Launch:
    return launch(tmp_path, payload(user_runtime_roots=roots), libc=libc)


# -- the launcher hides each runtime root -------------------------------------------------


def test_launcher_covers_each_runtime_root_with_an_empty_read_only_tmpfs(tmp_path) -> None:
    root = _runtime_root(tmp_path)
    other = _runtime_root(tmp_path / "xdg")
    aside = tmp_path / "aside"
    aside.mkdir()
    libc = EmptyingLibc(aside)
    run = _hiding_launch(tmp_path, [str(root), str(other)], libc)

    assert refusal(program.hide_user_runtime_roots, run) is None

    assert os.listdir(root) == [] and os.listdir(other) == []
    tmpfs = [call for call in libc.calls if call.fstype == b"tmpfs"]
    assert [call.target_path for call in tmpfs] == [str(root), str(other)]
    for call in tmpfs:
        assert call.flags & _MS_RDONLY, "the cover must be read-only"
        assert call.flags & (_MS_NOSUID | _MS_NODEV | _MS_NOEXEC) == (
            _MS_NOSUID | _MS_NODEV | _MS_NOEXEC
        )


def test_launcher_refuses_when_a_runtime_root_cannot_be_covered(tmp_path) -> None:
    root = _runtime_root(tmp_path)
    run = _hiding_launch(tmp_path, [str(root)], RecordingLibc(fail_at=1, fail_errno=errno.EPERM))

    message = refusal(program.hide_user_runtime_roots, run)

    assert message is not None and "sandbox: BLOCKED" in message
    assert str(root) in message


def test_launcher_refuses_when_the_cover_leaves_the_bus_in_view(tmp_path) -> None:
    """A mount call that returns 0 but hides nothing is a failed control, not a pass."""
    root = _runtime_root(tmp_path)
    run = _hiding_launch(tmp_path, [str(root)], RecordingLibc())

    message = refusal(program.hide_user_runtime_roots, run)

    assert message is not None and "sandbox: BLOCKED" in message


@pytest.mark.parametrize("roots", [[], ["relative/run"], ["/"]])
def test_launcher_refuses_runtime_roots_it_cannot_resolve(tmp_path, roots) -> None:
    run = _hiding_launch(tmp_path, roots, RecordingLibc())

    message = refusal(program.hide_user_runtime_roots, run)

    assert message is not None and "sandbox: BLOCKED" in message
    assert run.libc.calls == []


def test_launcher_refuses_a_runtime_root_that_is_not_a_directory(tmp_path) -> None:
    planted = tmp_path / "not-a-dir"
    planted.write_text("")
    run = _hiding_launch(tmp_path, [str(planted)], RecordingLibc())

    message = refusal(program.hide_user_runtime_roots, run)

    assert message is not None and "sandbox: BLOCKED" in message


def test_launcher_refuses_an_absent_root_it_could_appear_under(tmp_path) -> None:
    """An absent root under a writable parent could be created later, in view: refuse."""
    run = _hiding_launch(tmp_path, [str(tmp_path / "absent")], RecordingLibc())

    message = refusal(program.hide_user_runtime_roots, run)

    assert message is not None and "sandbox: BLOCKED" in message
    assert run.libc.calls == []


@pytest.mark.skipif(
    os.getuid() == 0 if hasattr(os, "getuid") else False,
    reason="root can create any absent root; refused by design",
)
def test_launcher_skips_an_absent_root_this_uid_cannot_create(tmp_path) -> None:
    """Under an unwritable ancestor the name cannot appear later; nothing to hide."""
    run = _hiding_launch(tmp_path, ["/nonexistent-root-dir/run/user/1"], RecordingLibc())

    assert refusal(program.hide_user_runtime_roots, run) is None
    assert run.libc.calls == []


def test_launcher_covers_run_user_when_the_uid_dir_is_not_there_yet(tmp_path, monkeypatch) -> None:
    """A runtime dir logind creates after the spawn starts must stay out of view."""
    stat_of, isdir_of = os.stat, os.path.isdir

    def _stat(path, *a, **kw):  # noqa: ANN001, ANN002, ANN003, ANN202
        if path == "/run/user/4242":
            raise FileNotFoundError(path)
        if path == "/run/user":
            return stat_of(tmp_path)
        return stat_of(path, *a, **kw)

    monkeypatch.setattr(program.os, "stat", _stat)
    monkeypatch.setattr(program.os.path, "isdir", lambda p: p == "/run/user" or isdir_of(p))
    monkeypatch.setattr(program.os, "listdir", lambda p: [])
    libc = RecordingLibc()
    run = _hiding_launch(tmp_path, ["/run/user/4242"], libc)

    assert refusal(program.hide_user_runtime_roots, run) is None
    assert [c.target_path for c in libc.calls if c.fstype == b"tmpfs"] == ["/run/user"]


def test_launcher_covers_the_childs_own_runtime_dir_too(tmp_path) -> None:
    """A caller-chosen XDG_RUNTIME_DIR the plan did not name is hidden as well."""
    planned = _runtime_root(tmp_path)
    chosen = _runtime_root(tmp_path / "caller")
    aside = tmp_path / "aside"
    aside.mkdir()
    run = launch(
        tmp_path,
        payload(user_runtime_roots=[str(planned)]),
        libc=EmptyingLibc(aside),
        environ={"XDG_RUNTIME_DIR": str(chosen), "MY_BUS": "unix:path=%s/bus" % chosen},
    )

    assert refusal(program.hide_user_runtime_roots, run) is None
    program.scrub_env(run)

    assert os.listdir(chosen) == []
    assert "MY_BUS" not in run.environ and "XDG_RUNTIME_DIR" not in run.environ


def test_run_child_hides_the_runtime_roots_after_the_masks_and_before_exec(
    tmp_path, monkeypatch
) -> None:
    order: list[str] = []
    stages = (
        "pick_stand_in_root",
        "check_crew_home_aliases",
        "preread_exposed_files",
        "pin_seal_parents",
        "stage_stand_ins_privately",
        "place_masks",
        "retire_stand_in_stage",
        "confirm_sealed_roots",
        "confirm_crew_home_aliases",
        "report_mount_view",
        "hide_user_runtime_roots",
        "scrub_env",
        "drop_privileges",
        "install_seccomp",
        "refuse_hardlinked_credentials",
        "enter_exec_cwd",
        "exec_agent",
    )
    for name in stages:
        monkeypatch.setattr(program, name, lambda *a, _n=name: order.append(_n))

    program.run_child(launch(tmp_path), ["/bin/agent"])

    hide = order.index("hide_user_runtime_roots")
    assert hide > order.index("retire_stand_in_stage"), order
    assert hide > order.index("confirm_crew_home_aliases"), order
    assert hide < order.index("scrub_env") < order.index("exec_agent"), order


def test_namespace_plan_names_both_runtime_roots(tmp_path, monkeypatch) -> None:
    xdg = tmp_path / "xdg-runtime"
    xdg.mkdir()
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(xdg))

    plan = sandbox._spawn_plan("namespace", "standard")
    roots = sandbox_plan.namespace_payload(plan)["user_runtime_roots"]

    assert roots[0] == sandbox_plan.user_runtime_root(os.getuid())
    assert str(xdg) in roots


def test_namespace_plan_names_the_uid_root_without_xdg(monkeypatch) -> None:
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)

    plan = sandbox._spawn_plan("namespace", "standard")

    assert sandbox_plan.namespace_payload(plan)["user_runtime_roots"] == [
        sandbox_plan.user_runtime_root(os.getuid())
    ]


def test_launcher_refuses_a_runtime_root_whose_parent_this_user_controls(tmp_path) -> None:
    """Under a parent this uid owns, the dir could be swapped for a decoy mid-check."""
    root = _runtime_root(tmp_path)
    run = _hiding_launch(tmp_path, [str(root)], RecordingLibc())

    message = refusal(program.hide_user_runtime_roots, run)

    assert message is not None and "could be swapped" in message
    assert run.libc.calls == []


def test_launcher_covers_the_directory_a_symlinked_runtime_root_reaches(tmp_path) -> None:
    """A link at the name is followed once, through the pin, and its target covered."""
    real = _runtime_root(tmp_path)
    link = tmp_path / "linked-run"
    link.symlink_to(real)
    aside = tmp_path / "aside"
    aside.mkdir()
    run = _hiding_launch(tmp_path, [str(link)], EmptyingLibc(aside))

    assert refusal(program.hide_user_runtime_roots, run) is None
    assert os.listdir(real) == []


def test_launcher_mounts_on_the_pinned_directory_not_the_name(tmp_path) -> None:
    """The cover goes on the descriptor of the directory that was checked."""
    root = _runtime_root(tmp_path)
    aside = tmp_path / "aside"
    aside.mkdir()
    libc = EmptyingLibc(aside)
    run = _hiding_launch(tmp_path, [str(root)], libc)

    assert refusal(program.hide_user_runtime_roots, run) is None
    target = [c.target for c in libc.calls if c.fstype == b"tmpfs"][0]
    assert os.fsdecode(target).startswith("/proc/self/fd/"), target


# -- the launcher's environment scrub -----------------------------------------------------


def test_launcher_scrub_drops_every_bus_and_runtime_locator(tmp_path) -> None:
    root = str(tmp_path / "run-user")
    environ = {
        "DBUS_SESSION_BUS_ADDRESS": "unix:path=%s/bus" % root,
        "DBUS_SYSTEM_BUS_ADDRESS": "unix:path=/run/dbus/system_bus_socket",
        "DBUS_STARTER_ADDRESS": "unix:path=%s/bus" % root,
        "XDG_RUNTIME_DIR": root,
        # Named like nothing above: dropped because its value lies in a hidden root.
        "PIPEWIRE_REMOTE": "%s/pipewire-0" % root,
        "MY_AGENT_SOCKET": root,
        "KEEP_ME": "1",
        # A longer name the root is a prefix of is another directory, and stays.
        "NOT_A_ROOT_CHILD": root + "0/x",
        # A sibling spelled with punctuation is removed with the root: the rule errs
        # toward removing.
        "SIBLING": root + "-sibling/x",
    }
    run = launch(tmp_path, payload(user_runtime_roots=[root]), environ=environ)

    program.scrub_env(run)

    for key in (
        "DBUS_SYSTEM_BUS_ADDRESS",
        "DBUS_STARTER_ADDRESS",
        "XDG_RUNTIME_DIR",
        "PIPEWIRE_REMOTE",
        "MY_AGENT_SOCKET",
        "SIBLING",
    ):
        assert key not in run.environ, key
    assert run.environ["DBUS_SESSION_BUS_ADDRESS"] == _INERT
    assert run.environ["KEEP_ME"] == "1"
    assert run.environ["NOT_A_ROOT_CHILD"] == root + "0/x"


def test_launcher_scrub_drops_a_bus_address_a_provider_cli_env_carries(
    tmp_path, monkeypatch
) -> None:
    """``provider_cli_env`` pins the real socket for gh/glab/az; the child still gets none."""
    from kiro_crew import github_runner

    root = tmp_path / "run-user"
    root.mkdir()
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(root))
    # Bound by a relative name: a socket path is capped at 108 bytes, tmp_path is not.
    monkeypatch.chdir(root)
    sock = socket.socket(socket.AF_UNIX)
    sock.bind("bus")
    try:
        env = github_runner.apply_session_bus_address({})
    finally:
        sock.close()
    # The control: on this layout the gateway does pin the real socket for the CLI.
    assert env["DBUS_SESSION_BUS_ADDRESS"].startswith("unix:path="), env
    run = launch(tmp_path, payload(user_runtime_roots=[str(root)]), environ=dict(env))

    program.scrub_env(run)

    assert run.environ["DBUS_SESSION_BUS_ADDRESS"] == _INERT


def test_launcher_scrub_keeps_path_lists_minus_their_runtime_entries(tmp_path) -> None:
    root = str(tmp_path / "run-user")
    environ = {
        "PATH": "/usr/bin:%s/fnm_multishells/1/bin:/bin" % root,
        "LD_LIBRARY_PATH": "%s/lib" % root,
        "XDG_DATA_DIRS": "/usr/share",
    }
    run = launch(tmp_path, payload(user_runtime_roots=[root]), environ=environ)

    program.scrub_env(run)

    assert run.environ["PATH"] == "/usr/bin:/bin"
    assert "LD_LIBRARY_PATH" not in run.environ
    assert run.environ["XDG_DATA_DIRS"] == "/usr/share"


@pytest.mark.parametrize("mode", [0o755, 0o1777])
def test_launcher_refuses_a_runtime_root_that_is_not_a_private_user_dir(tmp_path, mode) -> None:
    """XDG_RUNTIME_DIR=/tmp and the like are not runtime dirs; covering them hides too much."""
    root = _runtime_root(tmp_path)
    root.chmod(mode)
    run = _hiding_launch(tmp_path, [str(root)], RecordingLibc())

    message = refusal(program.hide_user_runtime_roots, run)

    assert message is not None and "mode 0700" in message
    assert run.libc.calls == []


def test_launcher_refuses_a_runtime_root_that_holds_the_agents_home(tmp_path) -> None:
    root = _runtime_root(tmp_path)
    home = root / "home"
    home.mkdir()
    run = launch(
        tmp_path,
        payload(user_runtime_roots=[str(root)]),
        libc=RecordingLibc(),
        environ={"HOME": str(home)},
    )

    message = refusal(program.hide_user_runtime_roots, run)

    assert message is not None and "XDG_RUNTIME_DIR" in message
    assert run.libc.calls == []


def test_launcher_normalises_a_cosmetic_runtime_root_spelling(tmp_path) -> None:
    root = _runtime_root(tmp_path)
    aside = tmp_path / "aside"
    aside.mkdir()
    libc = EmptyingLibc(aside)
    run = _hiding_launch(tmp_path, [str(root) + "/./", "/" + str(root)], libc)

    assert refusal(program.hide_user_runtime_roots, run) is None
    assert [c.target_path for c in libc.calls if c.fstype == b"tmpfs"] == [str(root)]


def test_launcher_scrub_keeps_relative_path_entries_and_drops_typed_values(tmp_path) -> None:
    root = str(tmp_path / "run-user")
    environ = {
        "PATH": "%s/fnm/bin:.:/usr/bin" % root,
        "KRB5CCNAME": "FILE:%s/krb5cc" % root,
    }
    run = launch(tmp_path, payload(user_runtime_roots=[root]), environ=environ)

    program.scrub_env(run)

    assert run.environ["PATH"] == ".:/usr/bin"
    assert "KRB5CCNAME" not in run.environ


def test_launcher_scrub_keeps_bare_relative_entries_of_a_named_path_list(tmp_path) -> None:
    """A path list is known by name too: one runtime-dir entry beside a bare-relative one
    (``node_modules/.bin``) costs the child only that entry, not its whole PATH."""
    root = str(tmp_path / "run-user")
    environ = {
        "PATH": "%s/fnm/bin:node_modules/.bin:/opt/tools/bin" % root,
        "PKG_CONFIG_PATH": "lib/pkgconfig:%s/pc" % root,
        "XDG_CONFIG_DIRS": "%s/xdg:etc/xdg" % root,
    }
    run = launch(tmp_path, payload(user_runtime_roots=[root]), environ=environ)

    program.scrub_env(run)

    assert run.environ["PATH"] == "node_modules/.bin:/opt/tools/bin"
    assert run.environ["PKG_CONFIG_PATH"] == "lib/pkgconfig"
    assert run.environ["XDG_CONFIG_DIRS"] == "etc/xdg"


def test_launcher_scrub_drops_a_value_mentioning_a_root_in_any_spelling(tmp_path) -> None:
    """A variable that is not a search-path list goes whole when its value mentions a
    hidden root in any spelling: doubled slashes, ``./`` and ``..`` steps, ``%XX``
    escapes, a relative ``run/user/<uid>``, inside a compiler flag or a command line."""
    root = str(tmp_path / "run-user")
    rel = root.lstrip("/")
    environ = {
        "DOUBLED": "x=" + root.replace("/run-user", "//./run-user") + "/bus",
        "DOTDOT": "unix:path=%s/../run-user/bus" % root,
        "ESCAPED": "unix:path=%s/bus" % "".join("%%%02X" % ord(c) for c in root),
        "RELATIVE": rel + "/bus",
        "CFLAGS": "-O2 -I%s/include" % root,
        "LDFLAGS": "-L%s/lib -lfoo" % root,
        "EDITOR": "/usr/bin/vim -u %s/vimrc" % root,
        "TYPED": "custom/type:%s/bus" % root,
        "OPTS": "--opt=/a:%s/sock" % root,
        "AT": "user@%s/x" % root,
        "KEEP_ME": "/usr/bin/vim -u /etc/vimrc",
    }
    names = [k for k in environ if k != "KEEP_ME"]
    run = launch(tmp_path, payload(user_runtime_roots=[root]), environ=dict(environ))

    program.scrub_env(run)

    for key in names:
        if key != "KEEP_ME":
            assert key not in run.environ, (key, run.environ.get(key))
    assert run.environ["KEEP_ME"] == "/usr/bin/vim -u /etc/vimrc"


def test_launcher_scrub_keeps_the_other_entries_of_a_search_path_list(tmp_path) -> None:
    """``PATH`` and names ending in ``PATH`` or ``_DIRS`` lose only the entries that
    mention or resolve into a hidden root; bare relative entries stay."""
    root = tmp_path / "run-user"
    cwd = tmp_path / "work" / "project"
    cwd.mkdir(parents=True)
    rel = os.path.relpath(root, cwd)
    environ = {
        "PATH": "%s/bin:bin:node_modules/.bin:%s/x:/usr/bin" % (root, rel),
        "MANPATH": "/usr/share/man:%s//man" % root,
        "PKG_CONFIG_PATH": "lib/pkgconfig:%s/pc" % root,
        "XDG_CONFIG_DIRS": "%s/xdg:etc/xdg" % root,
        "LD_LIBRARY_PATH": "%s/lib" % root,
    }
    run = launch(tmp_path, payload(user_runtime_roots=[str(root)]), environ=environ)
    run.exec_cwd = str(cwd)

    program.scrub_env(run)

    assert run.environ["PATH"] == "bin:node_modules/.bin:/usr/bin"
    assert run.environ["MANPATH"] == "/usr/share/man"
    assert run.environ["PKG_CONFIG_PATH"] == "lib/pkgconfig"
    assert run.environ["XDG_CONFIG_DIRS"] == "etc/xdg"
    assert "LD_LIBRARY_PATH" not in run.environ


def test_launcher_scrub_keeps_a_surviving_empty_search_path_entry(tmp_path) -> None:
    """An empty ``PATH`` entry is the working directory: removing the runtime entry beside
    it leaves that entry, not an unset ``PATH``."""
    root = str(tmp_path / "run-user")
    run = launch(tmp_path, payload(user_runtime_roots=[root]), environ={"PATH": "%s/bin:" % root})

    program.scrub_env(run)

    assert run.environ["PATH"] == ""


def test_launcher_skips_a_runtime_root_nested_in_one_already_covered(tmp_path) -> None:
    root = _runtime_root(tmp_path)
    aside = tmp_path / "aside"
    aside.mkdir()
    run = _hiding_launch(tmp_path, [str(root), str(root / "sub")], EmptyingLibc(aside))

    assert refusal(program.hide_user_runtime_roots, run) is None


def test_launcher_refuses_an_absent_root_for_uid_0(tmp_path) -> None:
    plan = payload(user_runtime_roots=["/nonexistent-user-runtime-root/run/user/0"], real_uid=0)
    run = launch(tmp_path, plan, libc=RecordingLibc())

    message = refusal(program.hide_user_runtime_roots, run)

    assert message is not None and "Leave XDG_RUNTIME_DIR unset" in message


def test_parent_rule_reads_the_directory_a_link_reaches(tmp_path, monkeypatch) -> None:
    """A link in a trusted place still lands in the parent of what it points to."""
    seen: list[str] = []
    monkeypatch.setattr(
        program, "_refuse_user_controlled_parent", lambda launch, root: seen.append(root)
    )
    real = _runtime_root(tmp_path)
    link = tmp_path / "linked-run"
    link.symlink_to(real)
    aside = tmp_path / "aside"
    aside.mkdir()
    run = _hiding_launch(tmp_path, [str(link)], EmptyingLibc(aside))

    assert refusal(program.hide_user_runtime_roots, run) is None
    assert seen == [str(real)]


# -- the parent side: sandboxed_spawn_argv ------------------------------------------------


def _scope_available(monkeypatch) -> None:
    monkeypatch.setattr(sandbox, "_probe_cgroup_scope", lambda: (True, ""))
    monkeypatch.setattr(sandbox, "cgroup_scope_argv", lambda argv: ["<systemd-run>", *argv])
    monkeypatch.setattr(sandbox, "wrap_argv", lambda argv, **kw: (list(argv), None))


def _unset_keys(argv: list[str]) -> set[str]:
    return {argv[i + 1] for i, token in enumerate(argv[:-1]) if token == "-u"}


@pytest.mark.parametrize(
    "command",
    [
        ["/bin/sh", "-c", "systemd-run --user --wait true"],
        # An agent command named like a provider CLI login: the name grants nothing.
        ["gh", "auth", "login"],
        ["glab", "auth", "login"],
        ["az", "login"],
    ],
)
def test_scope_shim_drops_locators_the_gateway_env_already_held(monkeypatch, command) -> None:
    """The reported gap: the locators were dropped only when the wrapper had added them."""
    _scope_available(monkeypatch)
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/run/user/4242")
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "unix:path=/run/user/4242/bus")

    argv, env, _cleanup = sandbox.sandboxed_spawn_argv(command)

    assert argv[0] == "<systemd-run>"
    assert {"XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS"} <= _unset_keys(argv), argv
    # ... and the child gets the inert address in their place, set after the -u flags.
    shim_end = max(i for i, token in enumerate(argv) if token == "-u") + 2
    assert argv[shim_end] == "DBUS_SESSION_BUS_ADDRESS=" + _INERT, argv
    # systemd-run itself still needs them to reach the user manager.
    assert env["XDG_RUNTIME_DIR"] == "/run/user/4242"


def test_provider_cli_env_reaches_the_child_with_no_bus(monkeypatch) -> None:
    """A sandboxed gh/glab/az spawn drops the address ``provider_cli_env`` pinned."""
    from kiro_crew import github_runner

    _scope_available(monkeypatch)
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/run/user/4242")
    env = github_runner.apply_session_bus_address({"PATH": "/usr/bin"})

    argv, _env, _cleanup = sandbox.sandboxed_spawn_argv(["/usr/bin/glab", "api", "user"], env=env)

    assert "DBUS_SESSION_BUS_ADDRESS" in _unset_keys(argv), argv


def test_a_caller_chosen_runtime_dir_is_masked_by_the_plan(tmp_path, monkeypatch) -> None:
    """A runtime dir only the caller's env names is handed to the plan as a hidden dir."""
    seen: dict = {}

    def _wrap(argv, **kw):
        seen.update(kw)
        return list(argv), None

    monkeypatch.setattr(sandbox, "_probe_cgroup_scope", lambda: (False, "off"))
    monkeypatch.setattr(sandbox, "cgroup_scope_argv", lambda argv: list(argv))
    monkeypatch.setattr(sandbox, "wrap_argv", _wrap)
    chosen = tmp_path / "alt-runtime"
    chosen.mkdir(mode=0o700)

    _argv, env, _cleanup = sandbox.sandboxed_spawn_argv(
        ["/bin/true"], env={"PATH": "/usr/bin", "XDG_RUNTIME_DIR": str(chosen)}
    )

    assert str(chosen) in seen.get("extra_hidden_dirs", ()), seen
    assert "XDG_RUNTIME_DIR" not in env
    # The identity seen now goes with it, so a directory gone or swapped by the time
    # the launcher masks it refuses there (test_sandbox_caller_pinned_ids.py) instead
    # of being skipped.
    info = os.lstat(chosen)
    assert seen.get("extra_hidden_dir_ids") == ((str(chosen), info.st_dev, info.st_ino),), seen


@pytest.mark.parametrize("change", ["removed", "replaced"])
def test_a_caller_runtime_dir_gone_before_the_mask_refuses_in_the_launcher(
    tmp_path, monkeypatch, change
) -> None:
    """The dir exists when the spawn is prepared, then is removed or swapped before the
    launcher masks it: the identity recorded at preparation makes the mask refuse
    instead of skipping a name a host process could fill again."""
    seen: dict = {}
    monkeypatch.setattr(sandbox, "_probe_cgroup_scope", lambda: (False, "off"))
    monkeypatch.setattr(sandbox, "cgroup_scope_argv", lambda argv: list(argv))
    monkeypatch.setattr(sandbox, "wrap_argv", lambda argv, **kw: seen.update(kw) or (argv, None))
    chosen = tmp_path / "alt-runtime"
    chosen.mkdir(mode=0o700)
    sandbox.sandboxed_spawn_argv(
        ["/bin/true"], env={"PATH": "/usr/bin", "XDG_RUNTIME_DIR": str(chosen)}
    )
    ids = {path: [dev, ino] for path, dev, ino in seen["extra_hidden_dir_ids"]}

    if change == "replaced":
        # Moved aside, not removed, so the new directory cannot reuse the old inode.
        chosen.rename(tmp_path / "alt-runtime-old")
        chosen.mkdir(mode=0o700)
        assert os.lstat(chosen).st_ino != ids[str(chosen)][1]
    else:
        chosen.rmdir()
    (tmp_path / "stage").mkdir()
    run = launch(
        tmp_path / "stage",
        payload(sensitive_dirs=list(seen["extra_hidden_dirs"]), sensitive_dir_ids=ids),
    )

    message = refusal(program.mask_sensitive, run)
    assert message is not None and message.startswith("sandbox: BLOCKED"), message

    # Control: the same mask with no recorded identity goes ahead without refusing,
    # which is the skip-or-cover-the-substitute gap the identity closes.
    (tmp_path / "unpinned").mkdir()
    unpinned = launch(
        tmp_path / "unpinned", payload(sensitive_dirs=list(seen["extra_hidden_dirs"]))
    )
    assert refusal(program.mask_sensitive, unpinned) is None


def test_a_caller_runtime_dir_that_is_not_a_directory_refuses(tmp_path, monkeypatch) -> None:
    wrapped: list = []
    monkeypatch.setattr(sandbox, "_probe_cgroup_scope", lambda: (False, "off"))
    monkeypatch.setattr(sandbox, "cgroup_scope_argv", lambda argv: list(argv))
    monkeypatch.setattr(sandbox, "wrap_argv", lambda argv, **kw: wrapped.append(kw) or (argv, None))
    real = tmp_path / "real-runtime"
    real.mkdir()
    link = tmp_path / "link-runtime"
    link.symlink_to(real)

    with pytest.raises(RuntimeError, match="is not a directory"):
        sandbox.sandboxed_spawn_argv(
            ["/bin/true"], env={"PATH": "/usr/bin", "XDG_RUNTIME_DIR": str(link)}
        )
    assert wrapped == []


def test_an_absent_caller_runtime_dir_this_user_could_create_refuses(tmp_path, monkeypatch) -> None:
    """The plan's hidden-dir mask skips an absent dir, so one the user could make later
    refuses the spawn rather than leaving its future contents in the child's view."""
    wrapped: list = []
    monkeypatch.setattr(sandbox, "_probe_cgroup_scope", lambda: (False, "off"))
    monkeypatch.setattr(sandbox, "cgroup_scope_argv", lambda argv: list(argv))
    monkeypatch.setattr(sandbox, "wrap_argv", lambda argv, **kw: wrapped.append(kw) or (argv, None))
    chosen = tmp_path / "not-yet" / "runtime"

    with pytest.raises(RuntimeError, match="does not exist"):
        sandbox.sandboxed_spawn_argv(
            ["/bin/true"], env={"PATH": "/usr/bin", "XDG_RUNTIME_DIR": str(chosen)}
        )
    assert wrapped == []


def test_without_a_scope_the_returned_env_holds_no_locator(monkeypatch) -> None:
    monkeypatch.setattr(sandbox, "_probe_cgroup_scope", lambda: (False, "off"))
    monkeypatch.setattr(sandbox, "cgroup_scope_argv", lambda argv: list(argv))
    monkeypatch.setattr(sandbox, "wrap_argv", lambda argv, **kw: (list(argv), None))
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/run/user/4242")
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "unix:path=/run/user/4242/bus")
    monkeypatch.setenv("DBUS_SYSTEM_BUS_ADDRESS", "unix:path=/run/dbus/system_bus_socket")

    _argv, env, _cleanup = sandbox.sandboxed_spawn_argv(["gh", "auth", "login"])

    for key in ("XDG_RUNTIME_DIR", "DBUS_SYSTEM_BUS_ADDRESS"):
        assert key not in env, key
    # Never no address: a client with none autolaunches a private bus that outlives it.
    assert env["DBUS_SESSION_BUS_ADDRESS"] == _INERT


# -- the app openCommand child ------------------------------------------------------------


@pytest.mark.asyncio
async def test_open_command_child_gets_no_bus_address(tmp_path, monkeypatch) -> None:
    """The manifest's shell gets no bus address; its runtime dir is hidden by the launcher.

    ``XDG_RUNTIME_DIR`` stays in the spawn env because ``systemd-run`` reads it before
    the launcher runs; the launcher's scrub drops it before the app's command execs.
    """
    from test_s29_spawn_env_regression import open_app_spawn

    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "unix:path=/run/user/4242/bus")

    spawn = await open_app_spawn(tmp_path, monkeypatch)

    assert "DBUS_SESSION_BUS_ADDRESS" not in spawn.env, spawn.env.get("DBUS_SESSION_BUS_ADDRESS")


# -- end to end, where this host can build a namespace sandbox -----------------------------

_PROBE = (
    "import os, socket, sys\n"
    "root = sys.argv[1]\n"
    "s = socket.socket(socket.AF_UNIX)\n"
    "try:\n"
    "    s.connect(os.path.join(root, 'bus'))\n"
    "    print('CONNECTED')\n"
    "except OSError as exc:\n"
    "    print('REFUSED', exc.errno)\n"
    "print('LISTED', sorted(os.listdir(root)))\n"
    "print('ENV', os.environ.get('DBUS_SESSION_BUS_ADDRESS'), os.environ.get('XDG_RUNTIME_DIR'))\n"
)


def _host_bus_reachable(root: Path) -> bool:
    s = socket.socket(socket.AF_UNIX)
    try:
        s.connect(str(root / "bus"))
        return True
    except OSError:
        return False
    finally:
        s.close()


@pytest.mark.xdist_group(name="subprocess_spawn")
@pytest.mark.skipif(
    bool(os.environ.get("KIROCREW_SANDBOX_ACTIVE")),
    reason="a nested namespace sandbox cannot be built inside one",
)
def test_a_real_sandboxed_child_sees_an_empty_runtime_dir_and_no_bus(monkeypatch) -> None:
    """One real child: its runtime dir is empty, it cannot connect to the user bus, and
    it holds only the inert bus address."""
    if sandbox.detect_backend() != "namespace":
        pytest.skip("no namespace sandbox backend on this host")
    # A runtime dir directly under /run/user is trusted by the launcher whoever can write
    # /run/user, so a root host with /run/user/0 runs this too.
    root = Path(sandbox_plan.user_runtime_root(os.getuid()))
    if not root.is_dir():
        pytest.skip("this host has no runtime dir for this uid")
    bus_on_host = _host_bus_reachable(root)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(root))
    # Real namespace masking only: no systemd-run scope in the operator's user manager.
    monkeypatch.setattr(sandbox, "_probe_cgroup_scope", lambda: (False, "test"))
    monkeypatch.setattr(sandbox, "cgroup_scope_argv", lambda argv: list(argv))
    argv, env, cleanup = sandbox.sandboxed_spawn_argv(
        [sys.executable, "-I", "-S", "-c", _PROBE, str(root)], mode="standard"
    )
    try:
        out = subprocess.run(
            argv,
            env=env,
            capture_output=True,
            encoding="utf-8",
            timeout=FALLBACK_TIMEOUT_SECS,
        )
    finally:
        if cleanup:
            os.unlink(cleanup)
    assert "CONNECTED" not in out.stdout, out.stdout + out.stderr
    assert "LISTED []" in out.stdout, out.stdout + out.stderr
    assert "ENV %s None" % _INERT in out.stdout, out.stdout + out.stderr
    if bus_on_host:
        assert "REFUSED" in out.stdout, out.stdout + out.stderr
