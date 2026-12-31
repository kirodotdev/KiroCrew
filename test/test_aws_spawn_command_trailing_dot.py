"""A batch-file head spelled with a trailing dot still starts as one quoted cmd.exe line."""

from __future__ import annotations

import pytest

from kiro_crew.deploy import engine
from kiro_crew.shell_quoting import WindowsCommandLine

_CMD = r"C:\Windows\System32\cmd.exe"


@pytest.fixture
def windows(monkeypatch):
    monkeypatch.setattr(engine, "IS_WINDOWS", True)
    monkeypatch.setattr(engine, "trusted_system_bin", {"cmd": _CMD}.get)


@pytest.mark.parametrize(
    "head", [r"C:\tools\server.cmd.", r"C:\tools\server.cmd. ", r"C:\tools\server.BAT.."]
)
def test_a_trailing_dot_batch_head_goes_through_cmd(windows, head):
    out = engine.aws_spawn_command([head, 'a" & calc'])
    assert isinstance(out, WindowsCommandLine)


def test_a_plain_batch_head_still_goes_through_cmd(windows):
    assert isinstance(engine.aws_spawn_command([r"C:\tools\aws.cmd", "s3"]), WindowsCommandLine)


@pytest.mark.parametrize("head", [r"C:\tools\aws.exe", r"C:\tools\aws.exe.", "aws"])
def test_a_program_head_keeps_its_argv(windows, head):
    argv = [head, "s3", "ls"]
    assert engine.aws_spawn_command(argv) == argv


def test_any_head_keeps_its_argv_off_windows(monkeypatch):
    monkeypatch.setattr(engine, "IS_WINDOWS", False)
    argv = ["/usr/bin/server.cmd.", "x"]
    assert engine.aws_spawn_command(argv) == argv
