"""The ``long paths`` row of ``kirocrew doctor`` on Windows."""

from __future__ import annotations

import sys
import types

import pytest

from kiro_crew import cli_doctor
from kiro_crew.doctor_checks import install


@pytest.fixture
def windows(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(cli_doctor.platform_compat, "IS_WINDOWS", True)


def _run(capsys) -> str:
    install._doctor_long_paths()
    return capsys.readouterr().out


def test_no_row_off_windows(monkeypatch, capsys) -> None:
    monkeypatch.setattr(cli_doctor.platform_compat, "IS_WINDOWS", False)
    monkeypatch.setattr(install, "_long_paths_value", lambda: pytest.fail("read off Windows"))
    assert _run(capsys) == ""


def test_on_is_a_clean_row(windows, monkeypatch, capsys) -> None:
    monkeypatch.setattr(install, "_long_paths_value", lambda: (1, 4))
    assert _run(capsys) == "  long paths:  ✅ on (LongPathsEnabled = 1)\n"


def test_off_warns_with_the_admin_fix_and_says_it_is_partial(windows, monkeypatch, capsys) -> None:
    monkeypatch.setattr(install, "_long_paths_value", lambda: (0, 4))
    out = _run(capsys)
    assert out.startswith("  long paths:  ⚠  off (LongPathsEnabled = 0)\n")
    command = (
        r"New-ItemProperty -Path HKLM:\SYSTEM\CurrentControlSet\Control\FileSystem"
        " -Name LongPathsEnabled -Value 1 -PropertyType DWord -Force"
    )
    assert f"\n               {command}\n" in out
    assert "administrator" in out
    assert "only in part" in " ".join(out.split())
    assert "259 characters" in " ".join(out.split())
    assert "restart Kiro Crew" in " ".join(out.split())


def test_a_string_value_is_off_and_shown_as_read(windows, monkeypatch, capsys) -> None:
    monkeypatch.setattr(install, "_long_paths_value", lambda: ("1", 1))
    assert _run(capsys).startswith("  long paths:  ⚠  off (LongPathsEnabled = '1')\n")


def test_a_qword_of_one_is_off_and_says_its_type(windows, monkeypatch, capsys) -> None:
    # REG_QWORD (11) reads back as the int 1, but Windows reads only a DWORD.
    monkeypatch.setattr(install, "_long_paths_value", lambda: (1, 11))
    out = _run(capsys)
    assert out.startswith("  long paths:  ⚠  off (LongPathsEnabled = 1, not a DWORD)\n")
    assert "-PropertyType DWord" in out


def test_unreadable_value_says_so(windows, monkeypatch, capsys) -> None:
    monkeypatch.setattr(install, "_long_paths_value", lambda: None)
    assert _run(capsys) == "  long paths:  ⚠  could not read LongPathsEnabled\n"


def _fake_winreg(monkeypatch, query):
    opened: list[tuple[object, str]] = []

    class _Key:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def open_key(hive, path):
        opened.append((hive, path))
        return _Key()

    module = types.SimpleNamespace(
        HKEY_LOCAL_MACHINE="HKLM",
        OpenKey=open_key,
        QueryValueEx=lambda key, name: query(name),
    )
    monkeypatch.setitem(sys.modules, "winreg", module)
    return opened


def test_value_is_read_from_the_file_system_key(monkeypatch) -> None:
    opened = _fake_winreg(monkeypatch, lambda name: (1 if name == "LongPathsEnabled" else 9, 4))
    assert install._long_paths_value() == (1, 4)
    assert opened == [("HKLM", r"SYSTEM\CurrentControlSet\Control\FileSystem")]


def test_missing_value_is_the_windows_default(monkeypatch) -> None:
    def query(name):
        raise FileNotFoundError(name)

    _fake_winreg(monkeypatch, query)
    assert install._long_paths_value() == (0, 4)


def test_denied_read_is_unknown(monkeypatch) -> None:
    def query(name):
        raise PermissionError(name)

    _fake_winreg(monkeypatch, query)
    assert install._long_paths_value() is None


def test_a_failed_registry_open_is_unknown(monkeypatch) -> None:
    def query(name):
        raise OSError(name)

    _fake_winreg(monkeypatch, query)
    assert install._long_paths_value() is None


def test_no_winreg_module_is_unknown(monkeypatch) -> None:
    monkeypatch.setitem(sys.modules, "winreg", None)
    assert install._long_paths_value() is None


def test_a_string_value_is_returned_as_read(monkeypatch) -> None:
    _fake_winreg(monkeypatch, lambda name: ("1", 1))
    assert install._long_paths_value() == ("1", 1)
