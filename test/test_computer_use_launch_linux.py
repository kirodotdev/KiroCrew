"""The Linux launch catalog: root-owned desktop entries only, names only."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from kiro_crew.computer_use import launch_linux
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


def test_terminals_are_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(launch_linux, "_secure_chain", lambda path: True)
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
