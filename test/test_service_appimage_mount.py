"""A service is never installed to run from an AppImage's temporary mount.

An AppImage runs from ``/tmp/.mount_<name><random>``, which its runtime removes
when the app exits. A unit whose ``ExecStart`` or ``PATH`` names that folder
fails to start once the app is closed, and another local account could then
recreate the folder for systemd to run as this user. So ``kirocrew_bin()``'s
PATH lookup and the service ``PATH`` skip the mount, and ``service install``
refuses a program inside it.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from service_helpers import (  # noqa: F401 -- fixtures are found by name
    _booted_with_systemd,
    _clear_sudo_user,
    _no_host_env_file,
    _no_host_unit_files,
    _posix_installer_path,
    _restart_settle_without_waiting,
)

from kiro_crew.service import common as svc_common
from kiro_crew.service import linux as svc_linux

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX paths")


@pytest.fixture
def mount(tmp_path, monkeypatch) -> Path:
    """An AppImage-shaped mount with an executable bundled ``kirocrew``."""
    root = tmp_path / ".mount_KiroCrA1b2C3"
    bin_dir = root / "resources" / "backend" / "bin"
    bin_dir.mkdir(parents=True)
    for name in ("kirocrew", "python3"):
        (bin_dir / name).write_text("#!/bin/sh\n", encoding="utf-8")
        (bin_dir / name).chmod(0o755)
    (root / "usr" / "sbin").mkdir(parents=True)
    monkeypatch.setenv("APPDIR", str(root))
    monkeypatch.delenv("KIROCREW_SERVICE_BIN", raising=False)
    monkeypatch.setattr(svc_common, "_running_install_bin", lambda: None)
    return root


def test_which_inside_the_mount_falls_through_to_argv0(mount, tmp_path, monkeypatch):
    durable = tmp_path / "opt" / "kirocrew"
    durable.parent.mkdir()
    durable.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", [str(durable)])
    bundled = str(mount / "resources" / "backend" / "bin" / "kirocrew")
    with patch("kiro_crew.service.common.shutil.which", return_value=bundled):
        found = svc_common.kirocrew_bin()

    assert found == os.path.realpath(durable)


def test_a_durable_which_result_is_still_used(mount, tmp_path, monkeypatch):
    durable = tmp_path / "bin" / "kirocrew"
    durable.parent.mkdir()
    durable.write_text("#!/bin/sh\n", encoding="utf-8")
    with patch("kiro_crew.service.common.shutil.which", return_value=str(durable)):
        assert svc_common.kirocrew_bin() == str(durable)


def test_the_service_path_drops_every_mount_entry(mount, monkeypatch):
    """The PATH AppRun gives a shell the AppImage's gateway started."""
    bundled_bin = mount / "resources" / "backend" / "bin"
    monkeypatch.setenv(
        "PATH",
        os.pathsep.join(
            [str(mount), str(mount / "usr" / "sbin"), "/usr/local/bin", "/usr/bin", "/bin"]
            + [str(bundled_bin)]
        ),
    )
    entries = svc_common.service_path("/home/tester").split(":")

    assert not [e for e in entries if ".mount_" in e], entries
    assert "/usr/bin" in entries


def test_the_service_path_drops_a_mount_entry_without_appdir(mount, monkeypatch):
    """A child that inherited no ``APPDIR`` still names the mount by its prefix."""
    monkeypatch.delenv("APPDIR")
    monkeypatch.setenv("PATH", f"/tmp/.mount_KiroCrZz9/usr/bin{os.pathsep}/usr/bin")
    entries = svc_common.service_path("/home/tester").split(":")

    assert "/tmp/.mount_KiroCrZz9/usr/bin" not in entries


@pytest.mark.parametrize("source", ["which", "argv0"])
def test_install_refuses_a_program_inside_the_mount(source, mount, monkeypatch):
    """Both fallbacks leave only the bundled CLI: nothing is written, no sudo runs."""
    bundled = str(mount / "resources" / "backend" / "bin" / "kirocrew")
    monkeypatch.setattr(sys, "argv", [bundled])
    monkeypatch.setenv("USER", "tester")
    monkeypatch.setattr(svc_linux, "_home_for_user", lambda _user: "/home/tester")
    monkeypatch.setattr(svc_linux.os, "geteuid", lambda: 1000, raising=False)
    monkeypatch.setattr(svc_linux, "_require_privilege", lambda: None)  # no sudo needed here
    calls: list[list[str]] = []

    def _no_spawn(argv, *_a, **_kw):
        calls.append(list(argv))
        raise AssertionError(f"spawned {argv}")

    def _which(name, *_a, **_kw):
        if name == "kirocrew":
            return bundled if source == "which" else None
        return f"/usr/bin/{name}"

    with (
        patch("kiro_crew.service.common.shutil.which", side_effect=_which),
        patch("kiro_crew.service.linux.subprocess.run", side_effect=_no_spawn),
        pytest.raises(svc_linux.ServiceInstallError, match="temporary mount"),
    ):
        svc_linux.install()

    assert calls == []
    assert not svc_linux.UNIT_PATH.exists()


def test_a_durable_launcher_later_on_path_wins_over_the_mount(mount, tmp_path, monkeypatch):
    """``which`` stops at the first match; the bundled one must not hide the next."""
    durable_dir = tmp_path / "durable-bin"
    durable_dir.mkdir()
    (durable_dir / "kirocrew").write_text("#!/bin/sh\n", encoding="utf-8")
    (durable_dir / "kirocrew").chmod(0o755)
    bundled_dir = mount / "resources" / "backend" / "bin"
    monkeypatch.setenv("PATH", os.pathsep.join([str(bundled_dir), str(durable_dir)]))
    monkeypatch.setattr(sys, "argv", [str(bundled_dir / "kirocrew")])

    assert svc_common.kirocrew_bin() == str(durable_dir / "kirocrew")


def test_a_path_entry_linked_into_the_mount_is_dropped(mount, tmp_path, monkeypatch):
    link = tmp_path / "tools"
    link.symlink_to(mount / "resources" / "backend" / "bin")
    monkeypatch.setenv("PATH", os.pathsep.join([str(link), "/usr/bin"]))
    entries = svc_common.service_path("/home/tester").split(":")

    assert str(link) not in entries
    assert "/usr/bin" in entries


def test_a_mise_dir_inside_the_mount_is_dropped(mount, monkeypatch):
    """mise's shims dir comes from the environment, so it is checked too."""
    monkeypatch.setenv("MISE_DATA_DIR", str(mount / "mise"))
    monkeypatch.setenv("PATH", "/usr/bin")
    entries = svc_common.service_path("/home/tester").split(":")

    assert not [e for e in entries if ".mount_" in e], entries


def test_install_checks_the_program_the_unit_runs(mount, tmp_path, monkeypatch):
    """The unit's ExecStart is rewritten after kirocrew_bin(); the check reads
    that final program, not the first answer."""
    durable = tmp_path / "bin" / "kirocrew"
    durable.parent.mkdir()
    durable.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setenv("KIROCREW_SERVICE_BIN", str(durable))
    bundled = str(mount / "resources" / "backend" / "bin" / "kirocrew")
    monkeypatch.setattr(svc_linux, "_unit_program", lambda _bin, _uid: bundled)
    monkeypatch.setenv("USER", "tester")
    monkeypatch.setattr(svc_linux, "_home_for_user", lambda _user: "/home/tester")
    monkeypatch.setattr(svc_linux, "_current_uid", lambda _user: 1000)
    monkeypatch.setattr(svc_linux.os, "geteuid", lambda: 1000, raising=False)
    monkeypatch.setattr(svc_linux, "_require_privilege", lambda: None)  # no sudo needed here

    def _no_spawn(argv, *_a, **_kw):
        raise AssertionError(f"spawned {argv}")

    with (
        patch("kiro_crew.service.linux.subprocess.run", side_effect=_no_spawn),
        pytest.raises(svc_linux.ServiceInstallError, match="temporary mount"),
    ):
        svc_linux.install()


def test_the_unit_names_the_launcher_install_checked(mount, tmp_path, monkeypatch):
    """One lookup: a second kirocrew_bin() answer inside the mount never reaches
    ExecStart."""
    durable = tmp_path / "bin" / "kirocrew"
    durable.parent.mkdir()
    durable.write_text("#!/bin/sh\n", encoding="utf-8")
    bundled = str(mount / "resources" / "backend" / "bin" / "kirocrew")
    answers = iter([str(durable)])
    monkeypatch.setattr(svc_linux, "kirocrew_bin", lambda: next(answers, bundled))
    monkeypatch.setattr(svc_linux.selinux, "blocks_system_unit", lambda _p: (False, "allowed"))
    monkeypatch.setenv("USER", "tester")
    monkeypatch.setattr(svc_linux, "_home_for_user", lambda _user: "/home/tester")
    monkeypatch.setattr(svc_linux.os, "geteuid", lambda: 1000, raising=False)
    monkeypatch.setattr(svc_linux, "_require_privilege", lambda: None)  # no sudo needed here
    written: list[str] = []

    def _write(text):
        written.append(text)
        raise svc_linux.ServiceInstallError("stop after the write")

    monkeypatch.setattr(svc_linux, "_write_unit_via_sudo", _write)
    ok = subprocess.CompletedProcess([], 0, stdout="", stderr="")
    with (
        patch("kiro_crew.service.linux.subprocess.run", return_value=ok),
        pytest.raises(svc_linux.ServiceInstallError, match="stop after the write"),
    ):
        svc_linux.install()

    exec_start = [ln for ln in written[0].splitlines() if ln.startswith("ExecStart=")]
    assert exec_start and str(durable) in exec_start[0] and ".mount_" not in exec_start[0]


def test_a_relative_path_match_is_made_absolute(mount, tmp_path, monkeypatch):
    """systemd refuses a relative ExecStart, so a relative PATH entry's match is
    returned absolute."""
    venv_bin = tmp_path / ".venv" / "bin"
    venv_bin.mkdir(parents=True)
    (venv_bin / "kirocrew").write_text("#!/bin/sh\n", encoding="utf-8")
    (venv_bin / "kirocrew").chmod(0o755)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", ".venv/bin")

    assert svc_common.kirocrew_bin() == os.path.join(str(tmp_path), ".venv/bin/kirocrew")


def test_a_dotdot_after_a_link_keeps_the_launcher_found(mount, tmp_path, monkeypatch):
    """``current/..`` follows the link, so the match is not collapsed by name."""
    release = tmp_path / "releases" / "v2"
    release.mkdir(parents=True)
    bin_dir = tmp_path / "releases" / "bin"
    bin_dir.mkdir()
    (bin_dir / "kirocrew").write_text("#!/bin/sh\n", encoding="utf-8")
    (bin_dir / "kirocrew").chmod(0o755)
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "current").symlink_to(release)
    entry = f"{tools}/current/../bin"
    monkeypatch.setenv("PATH", entry)

    found = svc_common.kirocrew_bin()
    assert os.path.isfile(found) and os.path.realpath(found) == str(bin_dir / "kirocrew")


def test_an_empty_path_entry_searches_the_working_directory(mount, tmp_path, monkeypatch):
    """A trailing ``:`` names the working directory, as ``which`` reads it."""
    here = tmp_path / "here"
    here.mkdir()
    (here / "kirocrew").write_text("#!/bin/sh\n", encoding="utf-8")
    (here / "kirocrew").chmod(0o755)
    monkeypatch.chdir(here)
    monkeypatch.setenv("PATH", f"{mount / 'resources' / 'backend' / 'bin'}{os.pathsep}")

    found = svc_common.kirocrew_bin()
    assert os.path.realpath(found) == str(here / "kirocrew")


def test_an_unset_path_searches_the_default_path(mount, tmp_path, monkeypatch):
    """No ``PATH`` at all means ``os.defpath``, as ``which`` reads it."""
    durable = tmp_path / "sys-bin"
    durable.mkdir()
    (durable / "kirocrew").write_text("#!/bin/sh\n", encoding="utf-8")
    (durable / "kirocrew").chmod(0o755)
    monkeypatch.delenv("PATH")
    monkeypatch.setattr(os, "defpath", str(durable))

    assert svc_common.kirocrew_bin() == str(durable / "kirocrew")
