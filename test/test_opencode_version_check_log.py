from __future__ import annotations

import asyncio
import errno
import logging
import os
from types import SimpleNamespace

import pytest
from test_acp_opencode_backend import (
    _ENV_BIN,
    _ENV_CONFIG,
    _EPERM_STDERR,
    _GITHUB_TOKEN_SHAPE,
    _version_gate,
    _version_refusal,
)

from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.harness import strands_readback
from kiro_crew.acp.harness import version_check as version_check_mod
from kiro_crew.acp_backends import ACP_BACKEND_OPENCODE


@pytest.fixture(autouse=True)
def _no_ambient_opencode_env(_floor_monkeypatch):
    _floor_monkeypatch.delenv(_ENV_BIN, raising=False)
    _floor_monkeypatch.delenv(_ENV_CONFIG, raising=False)


def _logged_version_check(caplog, client: AcpClient) -> tuple[str, str]:
    with caplog.at_level(logging.WARNING, logger="kiro_crew.acp.client"):
        issue, _remedy = _version_refusal(client, "/opt/bin/opencode")
    logged = [
        r.getMessage()
        for r in caplog.records
        if r.name == version_check_mod.logger.name and "opencode version check" in r.getMessage()
    ]
    assert len(logged) == 1
    return issue, logged[0]


@pytest.mark.parametrize(
    ("stderr", "logged_tail"),
    [
        ("opencode: odd at /tmp/x\n", "; stderr tail: opencode: odd at /tmp/x"),
        ("a\nb\nc\nd\ne\nf\ng\n", "; stderr tail: c | d | e | f | g"),
        (f"token {_GITHUB_TOKEN_SHAPE}\n", "; stderr tail: stderr withheld: redacted content"),
        (
            f"token {_GITHUB_TOKEN_SHAPE}\nb\nc\nd\ne\nf\ng\n",
            "; stderr tail: stderr withheld: redacted content",
        ),
        (
            "y" * 50 + _GITHUB_TOKEN_SHAPE + "z" * 990 + "\n",
            "; stderr tail: stderr withheld: redacted content",
        ),
        (
            "opencode: \x1b[2Kodd\x07\tx\n",
            "; stderr tail: opencode: \\u001B[2Kodd\\u0007\\u0009x",
        ),
    ],
    ids=[
        "unrecognised",
        "last-five-lines",
        "credential-withheld",
        "credential-before-the-last-five-lines",
        "credential-across-the-length-cut",
        "control-characters-spelled-out",
    ],
)
def test_an_unrecognised_stderr_tail_reaches_the_log_only(
    tmp_path, monkeypatch, caplog, stderr, logged_tail
) -> None:
    _version_gate(monkeypatch, returncode=1, stdout="1.19.0", stderr=stderr)
    client = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_OPENCODE)
    issue, logged = _logged_version_check(caplog, client)
    assert logged.endswith(logged_tail) and logged.isprintable()
    assert "stderr tail" not in issue and "/tmp/x" not in issue
    assert _GITHUB_TOKEN_SHAPE not in logged


def test_a_session_that_keeps_no_record_logs_no_stderr_tail(tmp_path, monkeypatch, caplog) -> None:
    _version_gate(monkeypatch, returncode=1, stdout="1.19.0", stderr="opencode: odd\n")
    client = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_OPENCODE)
    client.memory_mode = "temporary"
    _issue, logged = _logged_version_check(caplog, client)
    assert "stderr tail" not in logged and "odd" not in logged


def test_a_start_failure_other_than_a_missing_path_keeps_its_own_cause(
    tmp_path, monkeypatch, caplog
) -> None:
    _version_gate(monkeypatch, raise_exc=PermissionError(errno.EACCES, "No access"))
    client = AcpClient(work_dir=tmp_path / "gone", acp_backend=ACP_BACKEND_OPENCODE)
    _issue, logged = _logged_version_check(caplog, client)
    assert logged.endswith(f": could not start: {os.strerror(errno.EACCES)}")


def test_a_long_stderr_tail_is_bounded_in_the_log(tmp_path, monkeypatch, caplog) -> None:
    _version_gate(monkeypatch, returncode=1, stdout="1.19.0", stderr="x" * 5000 + "END\n")
    client = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_OPENCODE)
    _issue, logged = _logged_version_check(caplog, client)
    tail = logged.split("; stderr tail: ", 1)[1]
    assert tail.endswith("END") and len(tail) == strands_readback.READBACK_ERROR_MAX_CHARS


def test_the_stderr_tail_is_judged_by_the_active_policy(tmp_path, monkeypatch, caplog) -> None:
    monkeypatch.setattr(
        version_check_mod, "redact_via_context", lambda text: text.replace("hush", "[REDACTED]")
    )
    _version_gate(monkeypatch, returncode=1, stdout="1.19.0", stderr="opencode: hush\n")
    client = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_OPENCODE)
    _issue, logged = _logged_version_check(caplog, client)
    assert logged.endswith("; stderr tail: stderr withheld: redacted content")
    assert "hush" not in logged


def test_the_version_check_outcome_is_built_off_the_event_loop(
    tmp_path, monkeypatch, caplog
) -> None:
    seen: list[tuple[str, bool]] = []
    real_isdir = os.path.isdir

    def _isdir(path):
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            seen.append((str(path), False))
        else:
            seen.append((str(path), True))
        return real_isdir(path)

    probe_os = SimpleNamespace(path=SimpleNamespace(isdir=_isdir), strerror=os.strerror)
    monkeypatch.setattr(version_check_mod, "os", probe_os)
    _version_gate(monkeypatch, raise_exc=FileNotFoundError(errno.ENOENT, "No such file"))
    client = AcpClient(work_dir=tmp_path / "gone", acp_backend=ACP_BACKEND_OPENCODE)
    _logged_version_check(caplog, client)
    assert seen == [(str(tmp_path / "gone"), False)]


def test_a_recognised_stderr_logs_no_tail(tmp_path, monkeypatch, caplog) -> None:
    _version_gate(monkeypatch, returncode=1, stdout="1.19.0", stderr=_EPERM_STDERR)
    client = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_OPENCODE)
    _issue, logged = _logged_version_check(caplog, client)
    assert "stderr tail" not in logged


@pytest.mark.parametrize(
    ("exc", "work_dir_name", "os_text"),
    [
        (FileNotFoundError(errno.ENOENT, "No such file"), "gone", os.strerror(errno.ENOENT)),
        (NotADirectoryError(errno.ENOTDIR, "Not a dir"), "a-file", os.strerror(errno.ENOTDIR)),
    ],
    ids=["missing", "not-a-directory"],
)
def test_a_missing_working_directory_is_told_from_a_missing_binary(
    tmp_path, monkeypatch, caplog, exc, work_dir_name, os_text
) -> None:
    (tmp_path / "a-file").write_text("", encoding="utf-8")
    _version_gate(monkeypatch, raise_exc=exc)
    client = AcpClient(work_dir=tmp_path / work_dir_name, acp_backend=ACP_BACKEND_OPENCODE)
    issue, logged = _logged_version_check(caplog, client)
    assert "(could not start)" in issue
    assert logged.endswith(
        f": could not start: {os_text}; its working directory is missing or not a directory"
    )
    assert work_dir_name not in logged


def test_a_missing_binary_in_a_present_working_directory_logs_no_directory_note(
    tmp_path, monkeypatch, caplog
) -> None:
    _version_gate(monkeypatch, raise_exc=FileNotFoundError(errno.ENOENT, "No such file"))
    client = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_OPENCODE)
    _issue, logged = _logged_version_check(caplog, client)
    assert logged.endswith(f": could not start: {os.strerror(errno.ENOENT)}")
