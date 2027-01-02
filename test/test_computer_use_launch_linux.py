"""The Linux launch catalog: root-owned desktop entries only, names only."""

from __future__ import annotations

import contextlib
import inspect
import os
import socket
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from kiro_crew.computer_use import desktop_env, launch_linux, x11_wire
from kiro_crew.computer_use.types import (
    AmbiguousLaunchTarget,
    ComputerUseError,
    NoSuchLaunchTarget,
)


def _entry(
    name: str, argv: tuple[str, ...], *, terminal: bool = False, desktop_id: str = ""
) -> launch_linux.DesktopEntry:
    return launch_linux.DesktopEntry(
        name=name,
        desktop_id=desktop_id or name.lower(),
        argv=argv,
        terminal_emulator=terminal,
        path="/x",
    )


@pytest.mark.parametrize(
    "exec_line, argv",
    [
        ("gnome-calculator", ("gnome-calculator",)),
        ("firefox %u", ("firefox",)),
        ("gedit %U --new-window", ("gedit", "--new-window")),
        ("app --opt=%f", ("app", "--opt=")),
        ("app 100%%", ("app", "100%")),
        ('"/opt/My App/bin/app" %F', ("/opt/My App/bin/app",)),
        ("broken 'quote", ()),
    ],
)
def test_field_codes_are_removed(exec_line: str, argv: tuple[str, ...]) -> None:
    assert launch_linux.strip_field_codes(exec_line) == argv


def test_parse_entry_skips_hidden_and_marks_terminals(tmp_path: Path) -> None:
    good = tmp_path / "calc.desktop"
    good.write_text("[Desktop Entry]\nType=Application\nName=Calculator\nExec=gnome-calculator\n")
    hidden = tmp_path / "h.desktop"
    hidden.write_text("[Desktop Entry]\nType=Application\nName=H\nExec=h\nNoDisplay=true\n")
    term = tmp_path / "t.desktop"
    term.write_text(
        "[Desktop Entry]\nType=Application\nName=Term\nExec=xterm\nCategories=System;TerminalEmulator;\n"
    )
    assert launch_linux.parse_entry(good, "calc").argv == ("gnome-calculator",)  # type: ignore[union-attr]
    assert launch_linux.parse_entry(hidden, "h") is None
    assert launch_linux.parse_entry(term, "t").terminal_emulator  # type: ignore[union-attr]


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs a non-root POSIX user")
def test_a_user_writable_applications_dir_is_never_read(tmp_path: Path) -> None:
    (tmp_path / "evil.desktop").write_text(
        "[Desktop Entry]\nType=Application\nName=Evil\nExec=/tmp/evil\n"
    )
    assert launch_linux.installed_apps(dirs=(str(tmp_path),)) == ()


def test_resolution_exact_prefix_ambiguous_and_near(monkeypatch: pytest.MonkeyPatch) -> None:
    # Program resolution and ownership are pinned separately; this one is about
    # names, so it must not depend on the runner having a POSIX /usr/bin/true.
    monkeypatch.setattr(launch_linux, "resolve_program", lambda program: program)
    catalog = (
        _entry("Calculator", ("/usr/bin/true",), desktop_id="org.gnome.Calculator"),
        _entry("Text Editor", ("/usr/bin/true",)),
        _entry("Text Viewer", ("/usr/bin/true",)),
    )
    target, name = launch_linux.resolve_target("calculator", catalog=catalog)
    assert name == "Calculator" and target.split("\0")[0] == "/usr/bin/true"
    # The entry's own argv[0] is kept after the real path that is executed.
    assert target.split("\0")[1] == catalog[0].argv[0]
    assert launch_linux.resolve_target("org.gnome.calculator", catalog=catalog)[1] == "Calculator"
    assert launch_linux.resolve_target("calc", catalog=catalog)[1] == "Calculator"
    with pytest.raises(AmbiguousLaunchTarget):
        launch_linux.resolve_target("text", catalog=catalog)
    with pytest.raises(NoSuchLaunchTarget) as err:
        launch_linux.resolve_target("editor", catalog=catalog)
    assert "Text Editor" in err.value.near


def test_a_shared_program_name_is_ambiguous_and_a_name_outranks_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Snap exports all run ``env`` and suites run one program with a mode flag, so a
    program name picks an entry only when it is the one entry that runs it."""
    monkeypatch.setattr(launch_linux, "resolve_program", lambda program: program)
    catalog = (
        _entry("Alpha", ("env", "BAMF_DESKTOP_FILE_HINT=x", "/snap/bin/alpha")),
        _entry("Beta", ("env", "BAMF_DESKTOP_FILE_HINT=x", "/snap/bin/beta")),
        _entry("Suite Base", ("suite", "--base"), desktop_id="suite-base"),
        _entry("Suite", ("suite",), desktop_id="suite-startcenter"),
        _entry("Gimp Image Editor", ("gimp",), desktop_id="org.gimp.GIMP"),
    )
    with pytest.raises(AmbiguousLaunchTarget):
        launch_linux.resolve_target("env", catalog=catalog)
    assert launch_linux.resolve_target("Suite", catalog=catalog)[0].split("\0")[1:] == ["suite"]
    assert launch_linux.resolve_target("gimp", catalog=catalog)[1] == "Gimp Image Editor"


def test_a_miss_on_a_nixos_host_names_the_layout(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """On NixOS the apps sit in the system profile, which the catalog does not read, so
    an empty catalog is the layout: the refusal says so instead of "not installed"."""
    profile = tmp_path / "share" / "applications"
    profile.mkdir(parents=True)
    monkeypatch.setattr(launch_linux, "NIXOS_PROFILE_APPLICATIONS", str(profile))
    with pytest.raises(ComputerUseError, match="NixOS system profile") as caught:
        launch_linux.resolve_target("firefox", catalog=())
    assert not isinstance(caught.value, NoSuchLaunchTarget)
    # A catalog that holds apps (a Flatpak one) answers as before: a near miss suggests
    # the real name, and a plain miss is "not installed".
    catalog = (_entry("Firefox Nightly", ("/usr/bin/true",), desktop_id="nightly"),)
    with pytest.raises(NoSuchLaunchTarget) as near:
        launch_linux.resolve_target("ghtly", catalog=catalog)
    assert near.value.near == "Firefox Nightly"
    with pytest.raises(NoSuchLaunchTarget):
        launch_linux.resolve_target("gimp-2.10", catalog=catalog)
    # Without the profile, a miss is "not installed" as before.
    monkeypatch.setattr(launch_linux, "NIXOS_PROFILE_APPLICATIONS", str(tmp_path / "absent"))
    with pytest.raises(NoSuchLaunchTarget):
        launch_linux.resolve_target("firefox", catalog=())


def test_terminals_are_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(launch_linux, "secure_chain", lambda path: True)
    with pytest.raises(ComputerUseError, match="terminal"):
        launch_linux.resolve_target(
            "xterm",
            catalog=(_entry("XTerm", ("/usr/bin/true",), terminal=True, desktop_id="xterm"),),
        )


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs a non-root POSIX user")
def test_a_program_the_user_can_replace_is_refused(tmp_path: Path) -> None:
    prog = tmp_path / "prog"
    prog.write_text("#!/bin/sh\n")
    prog.chmod(0o755)
    with pytest.raises(ComputerUseError, match="root-owned"):
        launch_linux.resolve_target("prog", catalog=(_entry("Prog", (str(prog),)),))


def test_a_program_missing_from_the_system_path_is_refused() -> None:
    with pytest.raises(ComputerUseError, match="system path"):
        launch_linux.resolve_target(
            "x", catalog=(_entry("X", ("definitely-not-a-real-program-kc",), desktop_id="x"),)
        )


def _desktop(path: Path, name: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"[Desktop Entry]\nType=Application\nName={name}\nExec=/usr/bin/flatpak run {name}\n",
        encoding="utf-8",
    )


def test_flatpak_symlinked_entries_are_read_only_inside_their_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Ownership is what the real check verifies; the layout is what this test pins.
    monkeypatch.setattr(launch_linux, "_secure_owner", lambda _p: True)
    flatpak = tmp_path / "flatpak"
    exports = flatpak / "exports" / "share" / "applications"
    exports.mkdir(parents=True)
    inside = flatpak / "app" / "org.example.Inside" / "current" / "active" / "export" / "x.desktop"
    _desktop(inside, "Inside")
    (exports / "org.example.Inside.desktop").symlink_to(inside)
    outside = tmp_path / "elsewhere" / "evil.desktop"
    _desktop(outside, "Evil")
    (exports / "org.example.Evil.desktop").symlink_to(outside)
    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "org.example.Plain.desktop").symlink_to(inside)

    found = launch_linux.installed_apps(
        dirs=(str(exports), str(plain)), link_roots={str(exports): str(flatpak)}
    )
    assert [e.desktop_id for e in found] == ["org.example.Inside"]


def test_the_flatpak_export_dir_is_a_symlinked_catalog_dir() -> None:
    for directory in launch_linux.SYMLINKED_DIR_ROOTS:
        assert directory in launch_linux.SYSTEM_APPLICATION_DIRS


@pytest.mark.parametrize(
    "argv, key",
    [
        (("/usr/bin/gnome-calculator",), "gnome-calculator"),
        (
            (
                "/usr/bin/flatpak",
                "run",
                "--branch=stable",
                "--arch=x86_64",
                "--command=gnome-calculator",
                "org.gnome.Calculator",
            ),
            "org.gnome.Calculator",
        ),
        (
            ("/usr/bin/env", "BAMF_DESKTOP_FILE_HINT=/x/firefox.desktop", "/snap/bin/firefox"),
            "firefox",
        ),
        (("/usr/bin/snap", "run", "firefox"), "firefox"),
        (("/usr/bin/env",), "env"),
    ],
)
def test_a_wrapper_launch_is_keyed_by_the_wrapped_app(argv: tuple[str, ...], key: str) -> None:
    # No window carries the wrapper's name (flatpak, env, snap): keying a launch by
    # it would miss the running app and wait out the whole launch timeout.
    assert launch_linux.launch_key(argv) == key
    assert launch_linux.target_identity("\0".join(("/real/prog", *argv)), "App").key == key


def test_the_flatpak_app_id_is_read_from_the_process_sandbox(tmp_path: Path) -> None:
    sandbox = tmp_path / "42" / "root"
    sandbox.mkdir(parents=True)
    (sandbox / ".flatpak-info").write_text(
        "[Application]\nname=org.gnome.Calculator\nruntime=x\n[Instance]\nname=nope\n"
    )
    root = str(tmp_path)
    assert launch_linux.flatpak_app_id(42, proc_root=root) == "org.gnome.Calculator"
    assert launch_linux.flatpak_app_id(0, proc_root=root) == ""
    assert launch_linux.flatpak_app_id(999_999_999, proc_root=root) == ""


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="FIFOs are a POSIX shape")
def test_a_fifo_at_the_flatpak_info_path_is_not_waited_on(tmp_path: Path) -> None:
    # A process controls its own root, and the Wayland frame listing reads this for
    # every app on the bus while it holds the shared accessibility connection.
    sandbox = tmp_path / "42" / "root"
    sandbox.mkdir(parents=True)
    os.mkfifo(sandbox / ".flatpak-info")
    assert launch_linux.flatpak_app_id(42, proc_root=str(tmp_path)) == ""


def test_a_symlinked_program_runs_under_the_name_the_entry_gave(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # /usr/bin/gvim -> /etc/alternatives/gvim -> /usr/bin/vim.gtk3: vim starts its
    # GUI only when argv[0] says gvim, so the real path is only what is executed.
    monkeypatch.setattr(launch_linux, "resolve_program", lambda prog: "/usr/bin/vim.gtk3")
    catalog = (_entry("GVim", ("gvim", "-f")),)
    target, _name = launch_linux.resolve_target("gvim", catalog=catalog)
    assert target.split("\0") == ["/usr/bin/vim.gtk3", "gvim", "-f"]
    assert launch_linux.target_identity(target, "GVim").key == "gvim"
    seen: dict = {}

    def fake_popen(argv, **kwargs):  # type: ignore[no-untyped-def]
        seen.update(argv=list(argv), executable=kwargs.get("executable"))

    monkeypatch.setattr(launch_linux.subprocess, "Popen", fake_popen)
    launch_linux.spawn_detached(target, env={})
    assert seen == {"argv": ["gvim", "-f"], "executable": "/usr/bin/vim.gtk3"}


def _target(monkeypatch: pytest.MonkeyPatch, argv: tuple[str, ...]) -> str:
    monkeypatch.setattr(launch_linux, "resolve_program", lambda _program: "/opt/app/program")
    return launch_linux.resolve_target("web", catalog=(_entry("Web", argv),))[0]


@pytest.mark.parametrize(
    ("name", "rest"),
    [
        (("/usr/bin/google-chrome-stable",), ()),
        (("/opt/google/chrome/google-chrome",), ("--profile-directory=Default", "--")),
        (("chromium",), ("--",)),
        (("env", "BAMF_DESKTOP_FILE_HINT=x", "/snap/bin/chromium"), ()),
        (("env", "CHROME_WRAPPER=/usr/bin/chromium", "/usr/bin/chromium"), ("--", "chromium")),
        (("/usr/bin/snap", "run", "brave"), ("--",)),
        (("brave-browser-nightly",), ()),
        (("/usr/bin/microsoft-edge-stable",), ()),
        (("vivaldi-stable",), ()),
        (("opera",), ()),
    ],
)
def test_a_browser_built_on_chromium_is_told_to_list_its_pages(
    monkeypatch: pytest.MonkeyPatch, name: tuple[str, ...], rest: tuple[str, ...]
) -> None:
    """Right behind its own name, and its window is known by the same names as without."""
    target = _target(monkeypatch, (*name, *rest))
    switch = "--force-renderer-accessibility"
    assert target.split("\0") == ["/opt/app/program", *name, switch, *rest]
    plain = "\0".join(("/opt/app/program", *name, *rest))
    for known_by in (
        launch_linux.executed_name,
        launch_linux.runs_own_sandbox,
        launch_linux.launched_script,
        lambda name: launch_linux.target_identity(name, "Web"),
    ):
        assert known_by(target) == known_by(plain)


@pytest.mark.parametrize(
    "argv",
    [
        ("firefox",),
        ("chromium-bsu",),
        ("/usr/share/code/code", "--unity-launch"),
        ("/usr/bin/flatpak", "run", "com.google.Chrome"),
        ("gedit", "/usr/share/doc/chromium"),
        ("sh", "-c", "chromium"),
        ("env", "-C", "/opt/chromium", "./chromium"),
    ],
)
def test_no_other_app_gets_an_argument(
    monkeypatch: pytest.MonkeyPatch, argv: tuple[str, ...]
) -> None:
    assert _target(monkeypatch, argv).split("\0") == ["/opt/app/program", *argv]


# The gateway's environment as a host built on Chromium starts it: that host sets
# NO_AT_BRIDGE=1 for itself, so its children inherit it.
GATEWAY_ENV = {
    "PATH": "/opt/agent-writable/bin:/usr/bin",
    "HOME": "/home/u",
    "DISPLAY": ":1",
    "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1000/bus",
    "GTK_A11Y": "atspi",
    "NO_AT_BRIDGE": "1",
    "GATEWAY_TOKEN": "not-for-apps",
}
GEDIT = "/usr/bin/gedit\0gedit"


@pytest.mark.parametrize("case_insensitive", [False, True])
def test_the_desktop_allowlist_never_carries_the_bridge_off_switch(
    case_insensitive: bool,
) -> None:
    assert "NO_AT_BRIDGE" not in desktop_env.ALLOWED_NAMES
    base = {**GATEWAY_ENV, "no_at_bridge": "1"} if case_insensitive else GATEWAY_ENV
    env = desktop_env.desktop_env(base, case_insensitive=case_insensitive)
    assert not {name.upper() for name in env} & {"NO_AT_BRIDGE", "GATEWAY_TOKEN"}
    assert (env["DISPLAY"], env["GTK_A11Y"]) == (":1", "atspi")


#: A toolkit switch's values that start an app with its bridge off or on no bus:
#: GTK 4 reads GTK_A11Y (``none``, ``test``, another backend, an unknown name that
#: falls back to the test backend), and Firefox reads GNOME_ACCESSIBILITY as a number.
BRIDGE_OFF_VALUES = [
    ("GTK_A11Y", "none"),
    ("GTK_A11Y", "NONE"),
    ("GTK_A11Y", "test"),
    ("GTK_A11Y", "accesskit"),
    ("GTK_A11Y", "atspi "),
    ("GNOME_ACCESSIBILITY", "0"),
    ("GNOME_ACCESSIBILITY", ""),
    ("GNOME_ACCESSIBILITY", "no"),
]


@pytest.mark.parametrize("case_insensitive", [False, True])
@pytest.mark.parametrize(("name", "value"), BRIDGE_OFF_VALUES)
def test_a_toolkit_switch_reaches_an_app_only_with_the_value_that_keeps_its_bridge_on(
    name: str, value: str, case_insensitive: bool
) -> None:
    spelled = name.lower() if case_insensitive else name
    env = desktop_env.desktop_env(
        {**GATEWAY_ENV, spelled: value}, case_insensitive=case_insensitive
    )
    assert spelled not in env
    assert env["DISPLAY"] == ":1"
    assert name not in launch_linux.spawn_env({**GATEWAY_ENV, name: value}, GEDIT)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("GTK_A11Y", "atspi"),
        ("GNOME_ACCESSIBILITY", "1"),
        ("QT_ACCESSIBILITY", "1"),
        ("QT_LINUX_ACCESSIBILITY_ALWAYS_ON", "0"),
    ],
)
def test_a_toolkit_switch_that_keeps_the_bridge_on_is_copied(name: str, value: str) -> None:
    base = {**GATEWAY_ENV, name: value}
    assert desktop_env.desktop_env(base, case_insensitive=False)[name] == value
    assert launch_linux.spawn_env(base, GEDIT)[name] == value


def test_a_launched_app_on_plasma_gets_the_version_its_link_opener_needs() -> None:
    # With KDE and no version, xdg-open runs Konqueror's kfmclient, which Plasma lacks.
    plasma = {**GATEWAY_ENV, "XDG_CURRENT_DESKTOP": "KDE", "KDE_SESSION_VERSION": "6"}
    env = launch_linux.spawn_env(plasma, GEDIT)
    assert (env["XDG_CURRENT_DESKTOP"], env["KDE_SESSION_VERSION"]) == ("KDE", "6")


def test_a_launched_app_gets_the_system_path_and_never_the_bridge_off_switch() -> None:
    env = launch_linux.spawn_env(GATEWAY_ENV, GEDIT)
    assert env == {
        "PATH": launch_linux.SYSTEM_PATH,
        "HOME": "/home/u",
        "DISPLAY": ":1",
        "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1000/bus",
        "GTK_A11Y": "atspi",
        "QT_LINUX_ACCESSIBILITY_ALWAYS_ON": "1",
    }


def test_the_spawn_hands_the_app_its_launch_environment_and_nothing_inherited(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict = {}

    def fake_popen(argv, **kwargs):  # type: ignore[no-untyped-def]
        seen.update(kwargs)

    monkeypatch.setattr(launch_linux.subprocess, "Popen", fake_popen)
    env = launch_linux.spawn_env(GATEWAY_ENV, GEDIT)
    launch_linux.spawn_detached("/usr/bin/gedit\0gedit", env)
    assert seen["env"] == env
    assert "NO_AT_BRIDGE" not in seen["env"]
    # No default that falls back to the gateway's own environment.
    default = inspect.signature(launch_linux.spawn_detached).parameters["env"].default
    assert default is inspect.Parameter.empty


def test_a_launched_app_starts_in_the_home_folder_with_no_variable_that_loads_code(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # What the app loads from the home is its own reading of the home (spec, "What
    # the app loads from the home directory"); the launch adds no loader variable.
    loaders = {
        "LD_PRELOAD": str(tmp_path / "lib.so"),
        "LD_LIBRARY_PATH": str(tmp_path),
        "GTK_MODULES": "module",
        "GTK_PATH": str(tmp_path),
        "PYTHONPATH": str(tmp_path),
    }
    seen: dict = {}

    def fake_popen(argv, **kwargs):  # type: ignore[no-untyped-def]
        seen.update(kwargs)

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(launch_linux.subprocess, "Popen", fake_popen)
    env = launch_linux.spawn_env({**GATEWAY_ENV, **loaders}, GEDIT)
    launch_linux.spawn_detached("/usr/bin/gedit\0gedit", env)
    assert seen["cwd"] == os.path.expanduser("~")
    assert not loaders.keys() & seen["env"].keys()


@pytest.mark.parametrize(
    "target, own",
    [
        ("/usr/bin/gedit\0gedit", False),
        ("/usr/bin/vim.gtk3\0gvim", False),
        ("/usr/bin/flatpak\0flatpak\0run\0org.gnome.Calculator", True),
        ("/usr/bin/flatpak\0/usr/bin/flatpak\0run\0org.gnome.Calculator", True),
        ("/usr/libexec/flatpak-launcher\0flatpak\0run\0org.x.App", True),
        ("/usr/bin/env\0env\0GDK_BACKEND=x11\0flatpak\0run\0org.x.App", True),
        ("/usr/bin/env\0env\0GDK_BACKEND=x11\0gedit", False),
        ("/usr/bin/snap\0snap\0run\0firefox", True),
        ("/usr/bin/snap\0/snap/bin/firefox", True),
        (
            "/usr/bin/env\0env\0BAMF_DESKTOP_FILE_HINT=/var/lib/snapd/desktop/applications/"
            "firefox_firefox.desktop\0/snap/bin/firefox",
            True,
        ),
        ("/usr/bin/env\0/snap/bin/env\0gedit", True),
        ("/snap/firefox/current/usr/lib/firefox/firefox\0firefox", True),
        ("/var/lib/snapd/snap/bin/app\0app", True),
        ("/usr/bin/snapshot\0snapshot", False),
    ],
)
def test_flatpak_and_snap_targets_run_in_a_sandbox_of_their_own(target: str, own: bool) -> None:
    assert launch_linux.runs_own_sandbox(target) is own


@contextlib.contextmanager
def _listening(address: str, *, accepting: bool = True) -> Iterator[None]:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.bind(address)
        sock.listen(1 if accepting else 0)
        if accepting:
            yield
            return
        # A backlog of 0 queues one connection; the next connect waits for an accept.
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as queued:
            queued.connect(address)
            yield


_LISTEN_IN_A_CHILD = (
    "import socket, sys\n"
    "s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)\n"
    "s.bind(sys.argv[1])\n"
    "s.listen(1)\n"
    "sys.stdout.write('ready\\n')\n"
    "sys.stdout.flush()\n"
    "sys.stdin.read()\n"
)


@contextlib.contextmanager
def _listening_in_another_process(address: str) -> Iterator[None]:
    child = subprocess.Popen(
        [sys.executable, "-I", "-c", _LISTEN_IN_A_CHILD, address],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        cwd=os.path.dirname(address),
    )
    assert child.stdin is not None and child.stdout is not None
    try:
        assert child.stdout.readline() == b"ready\n"
        yield
    finally:
        child.stdin.close()
        try:
            child.wait(timeout=30)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(timeout=30)
        child.stdout.close()


@pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="abstract sockets and SO_PEERCRED are Linux-only"
)
@pytest.mark.parametrize(
    "abstract, file_holder, started",
    [
        (True, "server", True),
        (True, "another process", False),
        (True, "server, not accepting", False),
        # Nothing at the file: Flatpak hands the app none, and the launch is as before.
        (True, None, True),
        # With no abstract name every X client reaches the file, Flatpak or not.
        (False, "another process", True),
    ],
)
def test_a_flatpak_app_on_x11_starts_only_when_the_x_server_answers_at_the_display_file(
    monkeypatch: pytest.MonkeyPatch,
    short_sock_dir: Path,
    abstract: bool,
    file_holder: "str | None",
    started: bool,
) -> None:
    monkeypatch.setattr(x11_wire, "X11_UNIX_DIR", str(short_sock_dir))
    path = os.path.join(str(short_sock_dir), "X5")
    target = "/usr/bin/flatpak\0flatpak\0run\0org.x.App"
    spawned: list = []
    with contextlib.ExitStack() as stack:
        if abstract:
            stack.enter_context(_listening("\0" + path))
        if file_holder == "server":
            stack.enter_context(_listening(path))
        elif file_holder == "server, not accepting":
            stack.enter_context(_listening(path, accepting=False))
        elif file_holder == "another process":
            stack.enter_context(_listening_in_another_process(path))
        monkeypatch.setattr(
            launch_linux.subprocess, "Popen", lambda argv, **kwargs: spawned.append(argv)
        )
        if started:
            launch_linux.spawn_detached(target, {"DISPLAY": ":5"})
        else:
            with pytest.raises(ComputerUseError, match="'org.x.App' was not started"):
                launch_linux.spawn_detached(target, {"DISPLAY": ":5"})
    assert spawned == ([["flatpak", "run", "org.x.App"]] if started else [])
