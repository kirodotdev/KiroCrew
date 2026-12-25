"""The Linux service installer hands root its bytes on a pipe, never a file path.

``install`` opens a source file by name as root. A file in the user's
``TMPDIR`` can be renamed over by any process of the same account between the
write and the copy, so root would install a unit, overrides file or AppArmor
profile this module never rendered. Every privileged write reads ``/dev/stdin``.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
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

from kiro_crew.service import linux as svc_linux

_WRITERS = {
    "unit": lambda text, dest: svc_linux._write_unit_via_sudo(text),
    "file": lambda text, dest: svc_linux._install_file_via_sudo(text, dest),
}


@pytest.mark.parametrize("writer", sorted(_WRITERS))
def test_no_privileged_argv_names_a_file_the_user_can_write(writer, tmp_path):
    """The argv root runs names only ``/dev/stdin`` and the destination, and the
    text arrives as the call's ``input``."""
    calls: list[tuple[list[str], dict]] = []

    def _fake_run(argv, *_a, **kw):
        calls.append((list(argv), kw))
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    dest = tmp_path / "dest"
    text = "[Service]\nUser=tester\n"
    with (
        patch("kiro_crew.service.linux.subprocess.run", side_effect=_fake_run),
        patch("kiro_crew.service.linux._privilege_prefix", return_value=["sudo"]),
    ):
        _WRITERS[writer](text, dest)

    assert len(calls) == 1, calls
    argv, kw = calls[0]
    assert argv[:2] == ["sudo", "install"], argv
    assert argv[-2] == "/dev/stdin", argv
    sources = argv[2:-1]
    assert not [a for a in sources if os.path.isabs(a) and a != "/dev/stdin"], argv
    assert kw["input"] == text
    assert "stdin" not in kw


def test_the_install_file_writer_raises_on_a_failed_install(tmp_path):
    def _fail(argv, *_a, **_kw):
        return subprocess.CompletedProcess(argv, 1, stdout="", stderr="install: denied")

    with (
        patch("kiro_crew.service.linux.subprocess.run", side_effect=_fail),
        patch("kiro_crew.service.linux._privilege_prefix", return_value=["sudo"]),
    ):
        with pytest.raises(svc_linux.ServiceInstallError, match="install: denied"):
            svc_linux._install_file_via_sudo("x\n", tmp_path / "dest")


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="GNU install on Linux")
@pytest.mark.skipif(shutil.which("install") is None, reason="needs coreutils install")
@pytest.mark.parametrize("writer", sorted(_WRITERS))
def test_install_really_copies_the_piped_bytes(writer, tmp_path, monkeypatch):
    """A real ``install`` reads ``/dev/stdin`` from the pipe. The sudo stand-in
    drops ``-o root -g root`` (the suite is not root) and runs the rest."""
    stand_in = tmp_path / "fake_sudo.py"
    stand_in.write_text(
        "import os, sys\n"
        "argv, out = iter(sys.argv[1:]), []\n"
        "for a in argv:\n"
        "    if a in ('-o', '-g'):\n"
        "        next(argv)\n"
        "        continue\n"
        "    out.append(a)\n"
        "os.execvp(out[0], out)\n",
        encoding="utf-8",
    )
    dest = tmp_path / "out" / "kirocrew.service"
    dest.parent.mkdir()
    monkeypatch.setattr(svc_linux, "UNIT_PATH", dest)
    monkeypatch.chdir(tmp_path)  # the real child writes nothing relative, but runs here
    text = "[Service]\nEnvironment=USER=usuário\n"
    with patch(
        "kiro_crew.service.linux._privilege_prefix", return_value=[sys.executable, str(stand_in)]
    ):
        _WRITERS[writer](text, dest)

    assert dest.read_bytes() == text.encode("utf-8")
    assert oct(dest.stat().st_mode & 0o777) == oct(0o644)


def test_a_non_utf8_path_byte_is_refused_before_anything_runs(tmp_path):
    """A surrogate-escaped byte is never piped as a replacement character."""
    with (
        patch("kiro_crew.service.linux.subprocess.run") as run,
        patch("kiro_crew.service.linux._privilege_prefix", return_value=["sudo"]),
        pytest.raises(UnicodeEncodeError),
    ):
        svc_linux._write_unit_via_sudo("ExecStart=/opt/k\udcffrew\n")

    run.assert_not_called()
