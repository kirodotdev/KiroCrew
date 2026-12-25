"""``kirocrew pod logs <name>`` on systemd when ``journalctl`` does not deliver the tail.

A journalctl that exits non-zero, or cannot be started, fails the verb the way every
other ``pod`` verb fails: one ``pod:`` line on stderr and exit 1. Driven through the
real ``kirocrew pod`` parser and ``dispatch``; journalctl is faked through the
``subprocess`` name ``pod/cli.py`` holds, never the shared standard-library module.
"""

from __future__ import annotations

import argparse
import signal
import subprocess
import types

import pytest
from pod_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _isolate_pod_host_state,
    _systemd_backend,
)

from kiro_crew import cli_parser_admin
from kiro_crew.pod import cli as pod_cli
from kiro_crew.pod import runtime as rt


def _exit_code(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    cli_parser_admin.register_pod_parser(parser.add_subparsers(dest="command"))
    try:
        pod_cli.dispatch(parser.parse_args(["pod", *argv]))
    except SystemExit as exc:
        return 0 if exc.code is None else int(exc.code)
    return 0


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """A systemd host whose user manager answers; the journalctl runs are recorded."""
    monkeypatch.setattr(rt, "IS_LINUX", True)
    monkeypatch.setattr(rt, "require_backend", lambda: None)
    monkeypatch.setattr(rt, "_systemctl_env", lambda: {"LC_ALL": "C"})
    return []


def _journalctl(monkeypatch: pytest.MonkeyPatch, calls: list[list[str]], outcome: object) -> None:
    def run(cmd, *args, **kwargs):  # noqa: ANN001, ANN202
        calls.append(list(cmd))
        if isinstance(outcome, OSError):
            raise outcome
        return subprocess.CompletedProcess(cmd, outcome)

    proxy = types.ModuleType("subprocess")
    proxy.__dict__.update(vars(subprocess))
    proxy.run = run  # type: ignore[attr-defined]
    monkeypatch.setattr(pod_cli, "subprocess", proxy)


def _pod_lines(err: str) -> list[str]:
    return [ln for ln in err.splitlines() if ln.startswith("pod: ")]


def test_a_journalctl_that_fails_fails_the_verb(
    calls: list[list[str]], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    _journalctl(monkeypatch, calls, 1)
    assert _exit_code(["logs", "alpha", "-n", "20"]) == 1
    captured = capsys.readouterr()
    assert calls[0][0] == "journalctl" and calls[0][-3:] == ["-n", "20", "--no-pager"]
    assert captured.out == ""
    assert _pod_lines(captured.err) == [
        "pod: journalctl exited 1 reading the journal of pod 'alpha'"
    ]


def test_a_journalctl_that_cannot_start_is_one_line_not_a_traceback(
    calls: list[list[str]], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    _journalctl(monkeypatch, calls, FileNotFoundError(2, "No such file or directory"))
    assert _exit_code(["logs", "alpha"]) == 1
    assert _pod_lines(capsys.readouterr().err) == [
        "pod: could not run journalctl to read the journal of pod 'alpha'"
        " (No such file or directory)"
    ]


def test_a_journalctl_that_succeeds_exits_zero(
    calls: list[list[str]], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    _journalctl(monkeypatch, calls, 0)
    assert _exit_code(["logs", "alpha"]) == 0
    assert capsys.readouterr().err == ""
    assert len(calls) == 1


def test_a_reader_that_closes_the_pipe_is_not_a_failure(
    calls: list[list[str]], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """``pod logs x | head``: journalctl dies of SIGPIPE after the tail was read."""
    _journalctl(monkeypatch, calls, -13)  # SIGPIPE; Windows has no signal.SIGPIPE
    assert _exit_code(["logs", "alpha"]) == 0
    assert capsys.readouterr().err == ""


def test_a_journalctl_killed_by_another_signal_says_so(
    calls: list[list[str]], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    _journalctl(monkeypatch, calls, -signal.SIGTERM)
    assert _exit_code(["logs", "alpha"]) == 1
    assert _pod_lines(capsys.readouterr().err) == [
        f"pod: journalctl was killed by signal {int(signal.SIGTERM)}"
        " reading the journal of pod 'alpha'"
    ]
