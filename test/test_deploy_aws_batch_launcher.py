"""Both ``run_aws`` chokepoints start an AWS CLI v1 ``aws.cmd`` with a line cmd.exe reads back.

On Windows CreateProcess runs a ``.cmd`` through ``cmd.exe``, which reads the command line
again, so the quoting ``subprocess.list2cmdline`` writes does not hold there: an argument
holding a quote and an ``&`` (an object key in the ``--delete`` document) did not arrive
whole. For a batch launcher the spawn now gets the line
``shell_quoting.windows_batch_command_line`` writes, and every other launcher keeps its argv.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import sandbox_rlimit, shell_quoting
from kiro_crew.cloud import aws
from kiro_crew.deploy import engine

_KEY_DOC = json.dumps(
    {"Objects": [{"Key": 'a"&echo.MARKER"'}], "Quiet": True}, separators=(",", ":")
)
_ARGS = ["s3api", "delete-objects", "--bucket", "b", "--delete", _KEY_DOC]
_CMD = r"C:\Windows\System32\cmd.exe"


def _as_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    # raising=False: with the fix reverted these names are absent, and the test
    # should then fail on its assertion rather than on the patch.
    monkeypatch.setattr(engine, "IS_WINDOWS", True, raising=False)
    monkeypatch.setattr(engine, "trusted_system_bin", lambda name: _CMD, raising=False)


def _spawned(monkeypatch: pytest.MonkeyPatch, head: str) -> object:
    seen: dict[str, object] = {}

    def fake_popen_limited(argv: object, **kwargs: object) -> SimpleNamespace:
        seen["argv"] = argv
        return SimpleNamespace(returncode=0, communicate=lambda timeout: ("", ""))

    _as_windows(monkeypatch)
    monkeypatch.setattr(engine, "resolve_aws_bin", lambda: head)
    monkeypatch.setattr(engine, "wrap_argv", lambda argv, **kw: (list(argv), None))
    monkeypatch.setattr(engine, "cgroup_scope_argv", lambda argv: list(argv))
    monkeypatch.setattr(engine, "popen_limited", fake_popen_limited)
    engine.run_aws(_ARGS, "p")
    return seen["argv"]


def test_a_batch_launcher_gets_a_cmd_line_and_an_exe_keeps_its_argv(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _spawned(monkeypatch, r"C:\aws\Scripts\aws.cmd") == (
        r'"C:\Windows\System32\cmd.exe" /e:ON /v:OFF /d /s /c ""C:\aws\Scripts\aws.cmd" s3api'
        r" delete-objects --bucket b --delete"
        r' "{""Objects"":[{""Key"":""a\\""&echo.MARKER\\""""}],""Quiet"":true}" --profile p"'
    )
    assert _spawned(monkeypatch, r"C:\aws\aws.exe") == [r"C:\aws\aws.exe", *_ARGS, "--profile", "p"]


def test_the_cloud_runner_starts_a_batch_launcher_with_the_same_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, object] = {}

    class FakeProc:
        returncode = 0

        def communicate(self, timeout: int) -> tuple[str, str]:
            return "", ""

    def fake_popen_limited(argv: object, **kwargs: object) -> FakeProc:
        seen["argv"] = argv
        return FakeProc()

    _as_windows(monkeypatch)
    monkeypatch.setattr(aws, "resolve_aws_bin", lambda: r"C:\aws\Scripts\aws.cmd")
    monkeypatch.setattr(aws, "wrap_argv", lambda argv, **kw: (list(argv), None))
    monkeypatch.setattr(aws, "cgroup_scope_argv", lambda argv: list(argv))
    monkeypatch.setattr(aws, "popen_limited", fake_popen_limited)

    assert aws.run_aws(["sts", "get-caller-identity", "--query", 'a"&b']) == (0, "", "")
    assert seen["argv"] == (
        r'"C:\Windows\System32\cmd.exe" /e:ON /v:OFF /d /s /c'
        r' ""C:\aws\Scripts\aws.cmd" sts get-caller-identity --query "a""&b""'
    )


def test_only_a_written_command_line_is_spawned_as_one_string() -> None:
    # The profile that asks for nothing takes the no-shim path, as every Windows spawn does.
    profile = sandbox_rlimit.RLIMIT_PROFILE_NONE
    line = shell_quoting.WindowsCommandLine(r'"C:\aws\aws.cmd" s3api')
    plain = r'"C:\x.exe" y'

    assert sandbox_rlimit._prepare_limited_spawn(line, profile, {}, "test")[0] is line
    assert sandbox_rlimit._prepare_limited_spawn(plain, profile, {}, "test")[0] == list(plain)


_WHOLE = [
    'a"&echo.MARKER"',
    "100%PATH%",
    "x^y|z<w>v",
    "!PATH!",
    "trail\\",
    'back\\"slash',
    "",
    "two words",
    "plain",
]


@pytest.mark.skipif(sys.platform != "win32", reason="cmd.exe runs the batch launcher")
@pytest.mark.parametrize(
    ("runner", "args"),
    [
        (engine, [*_ARGS, *_WHOLE]),
        (aws, ["sts", "get-caller-identity", _KEY_DOC, *_WHOLE]),
    ],
    ids=["deploy", "cloud"],
)
def test_a_batch_launcher_receives_every_argument_whole(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, runner: Any, args: list[str]
) -> None:
    printer = tmp_path / "print_argv.py"
    printer.write_text("import json, sys\nprint(json.dumps(sys.argv[1:]))\n", encoding="utf-8")
    launcher = tmp_path / "aws.cmd"
    launcher.write_text(f'@echo off\r\n"{sys.executable}" "{printer}" %*\r\n', encoding="utf-8")
    monkeypatch.setattr(runner, "resolve_aws_bin", lambda: str(launcher))
    monkeypatch.setattr(runner, "wrap_argv", lambda argv, **kw: (list(argv), None))
    monkeypatch.setattr(runner, "cgroup_scope_argv", lambda argv: list(argv))

    rc, out, err = runner.run_aws(args, "")

    assert (rc, err) == (0, "")
    assert out.splitlines() == [json.dumps(args)]
