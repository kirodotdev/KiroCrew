"""On Windows a drive-letter path, with "/" or quoted, is a full path to a script."""

from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

from kiro_crew.approval_reading import analyzer, gateway, steps


@pytest.fixture
def windows_paths(monkeypatch):
    monkeypatch.setattr(steps, "_DRIVES", True)


@pytest.mark.parametrize(
    "command, path",
    [
        ("bash C:/x/clean.sh", "C:/x/clean.sh"),
        ('bash "C:/x/clean.sh"', "C:/x/clean.sh"),
        ('bash "C:\\x\\clean.sh"', "C:\\x\\clean.sh"),
        ("bash 'C:\\x\\clean.sh'", "C:\\x\\clean.sh"),
    ],
)
def test_a_drive_letter_script_is_read(windows_paths, command: str, path: str) -> None:
    assert analyzer.files_run(command) == [path]


@pytest.mark.parametrize(
    "command",
    [
        # The shell takes these backslashes out: the file it runs is not the one typed.
        "bash C:\\x\\clean.sh",
        # Relative to the drive's own folder, which is not known.
        "bash C:clean.sh",
        'bash "C:\\x\\..\\clean.sh"',
        "bash C:/x/../clean.sh",
    ],
)
def test_a_drive_path_that_is_not_certain_is_not_read(windows_paths, command: str) -> None:
    assert analyzer.files_run(command) == []


def test_elsewhere_a_drive_letter_is_no_full_path(monkeypatch) -> None:
    monkeypatch.setattr(steps, "_DRIVES", False)
    assert analyzer.files_run("bash C:/x/clean.sh") == []


@pytest.mark.parametrize(
    "command",
    [
        'bash "\\\\host\\share\\clean.sh"',
        "bash //host/share/clean.sh",
        'bash "//host/share/clean.sh"',
    ],
)
def test_a_path_on_another_machine_is_never_opened(windows_paths, monkeypatch, command) -> None:
    def opened(*args, **kwargs):
        raise AssertionError(f"looked at {args}")

    # Only the reading's own name for ``os``: the test run keeps the real one.
    fake = SimpleNamespace(name=os.name, path=os.path, lstat=opened, stat=opened)
    monkeypatch.setattr(gateway, "os", fake)
    monkeypatch.setattr(gateway, "safe_read_file_bytes_nolink", opened)
    reading = gateway.build(command, "")
    assert not any(script.get("blocks") for step in reading["steps"] for script in step["scripts"])
