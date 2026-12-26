"""The Windows harness mask on an entry whose access list withholds WRITE_OWNER.

Writing a label takes WRITE_OWNER, and an SSH key set up on Windows often gives its
owner Modify alone, which lacks it: only an elevated gateway gets the right there. These tests pin
that the launcher then reads the label instead of refusing at the open. A label that is
already right passes and still hides the entry; one that has to change refuses the
start by the right its write lacks, never by name. The keeper stand-in and the launcher
helpers are ``test_sandbox_windows_mask``'s.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_sandbox_windows_mask import ON_WINDOWS, _keeper, _plan, _run_masked, _set_label

from kiro_crew import platform_compat, sandbox_windows
from kiro_crew import sandbox_windows_launcher as launcher
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


def test_a_label_this_account_may_not_write_refuses_by_the_right_it_lacks(
    monkeypatch, tmp_path
) -> None:
    """A label write denied as on a handle opened to read only refuses the start by the
    count, the right and the error, never by the entry."""
    write_label = launcher.write_label
    mask, _written, home = _keeper(monkeypatch, tmp_path, refuse=set())
    # The launcher's own write, on Win32 stand-ins that deny the label as Windows does.
    monkeypatch.setattr(launcher, "write_label", write_label)
    monkeypatch.setattr(launcher, "_last_error", lambda: launcher._ERROR_ACCESS_DENIED)
    mask._advapi32 = SimpleNamespace(
        InitializeSecurityDescriptor=lambda _descriptor, _revision: True,
        SetSecurityDescriptorSacl=lambda _descriptor, _present, _acl, _defaulted: True,
        SetKernelObjectSecurity=lambda _handle, _information, _descriptor: False,
    )
    mask._kernel32 = SimpleNamespace(Sleep=lambda _ms: None)
    with pytest.raises(launcher.Refusal) as refusal:
        mask.apply(b"user")
    message = str(refusal.value)
    assert message.startswith("1 hidden path(s) could not be protected (a file or folder")
    assert "WRITE_OWNER" in message and "; error 5)" in message
    assert ".aws" not in message and str(home) not in message


# ── The launcher itself, on a Windows host ──

_CHILD = """
import os, sys
for name, action in (
    ("read-key", lambda: open(sys.argv[1]).read()),
    ("list-folder", lambda: os.listdir(sys.argv[2])),
):
    try:
        action()
        print(name, "OK")
    except OSError:
        print(name, "DENIED")
sys.exit(7)
"""


@pytest.fixture
def ssh_home(tmp_path):
    """A scratch home with an SSH folder, on a host where the mask can be applied."""
    if not ON_WINDOWS:
        pytest.skip("the launcher runs on Windows only")
    reason = sandbox_windows._host_refusal()
    if reason:
        pytest.skip(f"this host cannot apply the mask: {reason}")
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    (home / "project").mkdir()
    (tmp_path / "data").mkdir()
    return home


def _modify_only(path: Path) -> None:
    """Give *path* the access list an SSH key on Windows often has: Modify for this
    account and nothing inherited. Skips where this account holds WRITE_OWNER whatever the list
    says (an enabled take-ownership privilege), the open the launcher itself makes."""
    sid = platform_compat.current_user_sid()
    assert sid, "this account's SID could not be read"
    subprocess.run(
        ["icacls", str(path), "/inheritance:r", "/grant:r", f"*{sid}:(M)"],
        cwd=str(path.parent),
        check=True,
        capture_output=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    _advapi32, kernel32 = launcher._win()
    access = launcher._READ_CONTROL | launcher._WRITE_OWNER
    try:
        handle, _share = launcher._open_no_follow(
            kernel32, str(path), access, (launcher._FILE_SHARE_ALL,)
        )
    except OSError as exc:
        assert exc.errno == 5, exc
        return
    kernel32.CloseHandle(handle)
    pytest.skip("this account holds WRITE_OWNER whatever an access list says")


def test_an_entry_that_withholds_write_owner_is_judged_by_its_label(ssh_home, tmp_path) -> None:
    """A key and a folder that already carry the hide label start the harness, which
    reads neither; a key that carries none refuses the start, by the right its label
    write lacks and never by name."""
    home, project = str(ssh_home), str(ssh_home / "project")
    key = ssh_home / ".ssh" / "id_ed25519"
    key.write_text("PLANTED-KEY", encoding="utf-8")
    folder = ssh_home / ".ssh" / "keys.d"
    folder.mkdir()
    unlabelled = ssh_home / ".ssh" / "id_rsa"
    unlabelled.write_text("PLANTED-KEY", encoding="utf-8")
    _set_label(key, launcher.HIDE)
    _set_label(folder, launcher.HIDE)
    for entry in (key, folder, unlabelled):
        _modify_only(entry)
    script = ssh_home / "project" / "child.py"
    script.write_text(_CHILD, encoding="utf-8")
    plan = _plan(
        tmp_path,
        hide=[str(ssh_home / ".ssh")],
        write=[project],
        # The access list lets the child into the whole scratch home, so every DENIED
        # below is the label's doing.
        grant=[home],
        project=project,
        home=home,
    )
    argv = [sys.executable, str(script), str(key), str(folder)]
    code, out, err = _run_masked(plan, argv, project)
    assert code == launcher.EXIT_REFUSED and out == "", err
    assert "WRITE_OWNER" in err and "; error 5)" in err
    assert "id_rsa" not in err and home not in err
    unlabelled.unlink()
    code, out, err = _run_masked(plan, argv, project)
    assert code == 7, err
    assert out.split("\n")[:-1] == ["read-key DENIED", "list-folder DENIED"]
    # The owner is not locked out of the key.
    assert key.read_text(encoding="utf-8") == "PLANTED-KEY"
