"""The argv rule for the aws-handout helper reads the ``py`` and ``pythonw`` launchers.

On Windows ``py``, ``py -3``, ``pyw``, ``pythonw`` and ``pythonw.exe`` run a script as
``python`` does, so running the helper through them gets the refusal ``python`` gets.
Other scripts, ``-m`` modules and the helper only named (not run) stay allowed. The
PowerShell, ``wsl.exe`` and backslash-path spellings are not read here. Text is only
judged; nothing runs.
"""

from __future__ import annotations

import pytest

from kiro_crew.security import is_denied

pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

_HELPER = "~/.kiro/crew/aws-handout/credential_helper.py --socket /made-up/h.sock"


def _refused_by(cmd: str) -> "str | None":
    reason = is_denied(cmd)
    return None if reason is None else reason.splitlines()[0]


@pytest.mark.parametrize(
    "launcher",
    [
        "py",
        "py -3",
        "py -3.12",
        "py -3.12-64",
        "py -V:3.12",
        "pyw",
        "pythonw",
        "pythonw.exe",
        "py.exe -3",
        "C:/Windows/py.exe",
    ],
)
@pytest.mark.parametrize("windows", [False, True])
def test_a_launcher_running_the_helper_is_refused_like_python(launcher, windows, monkeypatch):
    monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", windows)
    reason = _refused_by(f"{launcher} {_HELPER}")
    assert reason is not None
    assert reason == _refused_by(f"python3 {_HELPER}")


@pytest.mark.parametrize(
    "cmd",
    [
        f"python3 {_HELPER}",
        f"python3 -I -S {_HELPER}",
        f"/usr/bin/python3.12 {_HELPER}",
    ],
)
def test_the_python_spellings_stay_refused(cmd):
    assert _refused_by(cmd) is not None


@pytest.mark.parametrize(
    "cmd",
    [
        "py -3 script.py",
        "py -m pip install -r requirements.txt",
        "pythonw app.pyw",
        "py C:\\work\\tool.py",
        "py -3.12 -m venv .venv",
        "pyw gui.pyw --config settings.ini",
        "py -m py_compile ~/.kiro/crew/aws-handout/credential_helper.py",
        "py -3 -m py_compile ~/.kiro/crew/aws-handout/credential_helper.py",
        "ls -l ~/.kiro/crew/aws-handout/credential_helper.py",
        "pytest test/test_aws_vend_handout.py",
        "pyenv install 3.12",
        "git commit -m 'refuse py aws-handout/credential_helper.py runs'",
    ],
)
@pytest.mark.parametrize("windows", [False, True])
def test_a_launcher_running_anything_else_stays_allowed(cmd, windows, monkeypatch):
    monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", windows)
    assert _refused_by(cmd) is None
