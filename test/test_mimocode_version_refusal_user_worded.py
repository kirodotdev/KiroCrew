"""A MiMo Code start refused by the version gate reaches a chat person with its reason.

``MimoCodeLaunch.resolve_spawn`` refuses a binary outside the tested 0.1 line, or one
that reports no readable version, with Kiro Crew's own wording: the line it found and
the fix (a tested release, or ``MIMO_BIN``). A version check that did not finish is
refused in its own words, asking for a retry. The refusal is raised
``transient=False, user_worded=True``, like the opencode and Copilot CLI version
refusals, so the chat surfaces that key on that bit show it: Telegram's failed-turn
reply, Slack's transport reply and the dashboard side chat. Without the bit each shows
its generic "try again" text, for a start that refuses again every time.

The real ``resolve_spawn`` runs against the fakes ``_MimoCodeLaunchRig`` installs at
the adapter's own seams; no real binary starts.
"""

from __future__ import annotations

import asyncio
import errno
import logging
import os
from types import SimpleNamespace

import pytest
from test_acp_mimocode_launch import _MimoCodeLaunchRig

from kiro_crew.acp.client import AcpError, AcpToolGateUnroutable
from kiro_crew.acp.harness import mimocode as mimocode_mod
from kiro_crew.acp.harness import version_check as version_check_mod
from kiro_crew.slack.transport_dispatch import _transport_error_text
from kiro_crew.telegram.transport_dispatch import _user_safe_failure_reason


def _refused(
    monkeypatch,
    tmp_path,
    *,
    probe_exit: int = 0,
    probe_raise=None,
    probe_stderr="",
    spawn_work_dir=None,
    **rig_kwargs,
) -> AcpToolGateUnroutable:
    rig = _MimoCodeLaunchRig(monkeypatch, tmp_path, **rig_kwargs)
    if spawn_work_dir is not None:
        rig.client._spawn_work_dir = spawn_work_dir
    if probe_exit or probe_raise:
        rig_run = mimocode_mod.subprocess_mod.run

        def _failing_probe(argv, **kwargs):
            if probe_raise is not None and "--version" in argv:
                raise probe_raise
            done = rig_run(argv, **kwargs)
            if "--version" in argv:
                done.returncode = probe_exit
                done.stderr = probe_stderr
            return done

        monkeypatch.setattr(mimocode_mod.subprocess_mod, "run", _failing_probe)
    with pytest.raises(AcpToolGateUnroutable) as raised:
        rig.run()
    assert not {"wrap_readback", "verify"} & set(rig.names()), "the read-back ran"
    return raised.value


def _surfaces_showing(exc: BaseException) -> list[str]:
    """The chat surfaces whose own deciders show *exc*'s text, not their generic one."""
    shown = []
    reason = _user_safe_failure_reason(exc)
    if reason and mimocode_mod.MIMO_INSTALL_COMMAND in reason:
        shown.append("telegram")
    if mimocode_mod.MIMO_INSTALL_COMMAND in _transport_error_text(exc):
        shown.append("slack")
    # dashboard/handlers/side.py shows an AcpError's text only when it is user-worded.
    if isinstance(exc, AcpError) and exc.user_worded:
        shown.append("side-chat")
    return shown


@pytest.mark.parametrize(
    ("probe_stdout", "probe_exit", "issue", "raw"),
    [
        ("0.2.0", 0, "reports version 0.2", "0.2.0"),
        ("0.0.9", 0, "reports version 0.0", "0.0.9"),
        ("mimo: no version", 0, "did not report a readable version", "mimo: no version"),
    ],
    ids=["newer-line", "older-line", "unreadable-version"],
)
def test_a_version_refused_start_shows_its_reason_on_every_chat_surface(
    monkeypatch, tmp_path, probe_stdout, probe_exit, issue, raw
) -> None:
    exc = _refused(monkeypatch, tmp_path, probe_stdout=probe_stdout, probe_exit=probe_exit)
    text = str(exc)
    assert text.startswith("MiMo Code launch refused: ")
    assert issue in text
    assert mimocode_mod.MIMO_INSTALL_COMMAND in text
    assert "MIMO_BIN" in text
    # Only Kiro Crew's own words are marked user-worded: the probe's output is never quoted.
    if raw is not None:
        assert raw not in text
    shown = _surfaces_showing(exc)
    assert shown == ["telegram", "slack", "side-chat"], (
        f"the version refusal reached {len(shown)} of 3 chat surfaces ({shown}); the rest "
        "show their generic try-again text for a start that refuses every time"
    )
    # A respawn probes the same binary, so the refusal is not a retry candidate.
    assert exc.transient is False


@pytest.mark.parametrize(
    ("probe_exit", "probe_raise", "probe_stderr", "detail", "logged_detail"),
    [
        (1, None, "", "(exited 1)", ": exited 1"),
        (-9, None, "", "(killed by signal 9)", ": killed by signal 9"),
        (
            1,
            None,
            "EPERM: operation not permitted, mkdir '/tmp/x'\n",
            "(exited 1)",
            ": exited 1: the OS denied the operation",
        ),
        (
            1,
            None,
            "mimo: something odd\n",
            "(exited 1)",
            ": exited 1, and its stderr holds no message this gateway recognises; "
            "stderr tail: mimo: something odd",
        ),
        (
            0,
            OSError("the sandbox could not start the probe"),
            "",
            "(could not start)",
            ": could not start",
        ),
        (
            0,
            OSError(13, "exec of /tmp/x denied"),
            "",
            "(could not start)",
            f": could not start: {os.strerror(errno.EACCES)}",
        ),
        (
            0,
            mimocode_mod.subprocess_mod.TimeoutExpired(["mimo", "--version"], 15.0),
            "",
            "(timed out after 15s)",
            ": timed out after 15s",
        ),
    ],
    ids=[
        "probe-exited-non-zero",
        "probe-killed-by-signal",
        "probe-stderr-recognised",
        "probe-stderr-unrecognised",
        "probe-could-not-start",
        "probe-exec-denied",
        "probe-timed-out",
    ],
)
def test_a_version_check_that_did_not_finish_asks_for_a_retry(
    monkeypatch, tmp_path, caplog, probe_exit, probe_raise, probe_stderr, detail, logged_detail
) -> None:
    """A check that did not finish says nothing about the binary: it says which way the
    check failed and asks for a retry first."""
    with caplog.at_level(logging.WARNING, logger="kiro_crew.acp.client"):
        exc = _refused(
            monkeypatch,
            tmp_path,
            probe_exit=probe_exit,
            probe_raise=probe_raise,
            probe_stderr=probe_stderr,
        )
    text = str(exc)
    assert text.startswith(
        "MiMo Code launch refused: Kiro Crew could not finish checking MiMo Code's version "
        + detail
    )
    assert "the sandbox could not start the probe" not in text
    assert "/tmp/x" not in text
    logged = [
        r.getMessage()
        for r in caplog.records
        if r.name == version_check_mod.logger.name and "version check failed" in r.getMessage()
    ]
    assert len(logged) == 1 and logged_detail in logged[0] and "/tmp/x" not in logged[0]
    assert "did not report a readable version" not in text
    assert "Send the message again to retry" in text
    assert _surfaces_showing(exc) == ["telegram", "slack", "side-chat"]
    assert exc.transient is False


def _logged_check(caplog, monkeypatch, tmp_path, **kwargs) -> tuple[str, str]:
    with caplog.at_level(logging.WARNING, logger="kiro_crew.acp.client"):
        text = str(_refused(monkeypatch, tmp_path, **kwargs))
    logged = [
        r.getMessage()
        for r in caplog.records
        if r.name == version_check_mod.logger.name and "version check failed" in r.getMessage()
    ]
    assert len(logged) == 1
    return text, logged[0]


def test_an_unrecognised_stderr_tail_reaches_the_log_only(monkeypatch, tmp_path, caplog) -> None:
    text, logged = _logged_check(
        caplog, monkeypatch, tmp_path, probe_exit=1, probe_stderr="mimo: odd at /tmp/x\n"
    )
    assert logged.endswith("; stderr tail: mimo: odd at /tmp/x")
    assert "stderr tail" not in text and "/tmp/x" not in text


def test_a_session_that_keeps_no_record_logs_no_stderr_tail(monkeypatch, tmp_path, caplog) -> None:
    rig = _MimoCodeLaunchRig(monkeypatch, tmp_path)
    rig.client.memory_mode = "temporary"
    rig_run = mimocode_mod.subprocess_mod.run

    def _failing_probe(argv, **kwargs):
        done = rig_run(argv, **kwargs)
        if "--version" in argv:
            done.returncode = 1
            done.stderr = "mimo: odd\n"
        return done

    monkeypatch.setattr(mimocode_mod.subprocess_mod, "run", _failing_probe)
    with caplog.at_level(logging.WARNING, logger="kiro_crew.acp.client"):
        with pytest.raises(AcpToolGateUnroutable):
            rig.run()
    logged = [
        r.getMessage()
        for r in caplog.records
        if r.name == version_check_mod.logger.name and "version check failed" in r.getMessage()
    ]
    assert len(logged) == 1
    assert "stderr tail" not in logged[0] and "odd" not in logged[0]


def test_a_missing_working_directory_is_told_from_a_missing_binary(
    monkeypatch, tmp_path, caplog
) -> None:
    text, logged = _logged_check(
        caplog,
        monkeypatch,
        tmp_path,
        probe_raise=FileNotFoundError(errno.ENOENT, "No such file"),
        spawn_work_dir=str(tmp_path / "gone"),
    )
    assert "(could not start)" in text
    assert logged.endswith(
        f": could not start: {os.strerror(errno.ENOENT)}; "
        "its working directory is missing or not a directory"
    )
    assert "gone" not in logged


def test_a_missing_binary_in_a_present_working_directory_logs_no_directory_note(
    monkeypatch, tmp_path, caplog
) -> None:
    _text, logged = _logged_check(
        caplog,
        monkeypatch,
        tmp_path,
        probe_raise=FileNotFoundError(errno.ENOENT, "No such file"),
        spawn_work_dir=str(tmp_path),
    )
    assert logged.endswith(f": could not start: {os.strerror(errno.ENOENT)}")


def test_the_routing_read_back_refusal_keeps_its_flags(monkeypatch, tmp_path) -> None:
    """The permission-routing refusal below the version gate is not user-worded."""
    rig = _MimoCodeLaunchRig(monkeypatch, tmp_path, routing=("permission is allow", "set ask"))
    with pytest.raises(AcpToolGateUnroutable) as raised:
        rig.run()
    exc = raised.value
    assert exc.user_worded is False
    assert exc.transient is None
    assert _surfaces_showing(exc) == []


def test_the_relocated_home_refusal_keeps_its_flags(monkeypatch, tmp_path) -> None:
    """The ``MIMOCODE_HOME`` refusal above the version gate is not user-worded."""
    rig = _MimoCodeLaunchRig(monkeypatch, tmp_path)
    monkeypatch.setenv("MIMOCODE_HOME", str(tmp_path / "elsewhere"))
    with pytest.raises(AcpToolGateUnroutable, match="MIMOCODE_HOME is set") as raised:
        rig.run()
    exc = raised.value
    assert exc.user_worded is False
    assert exc.transient is None
    assert _surfaces_showing(exc) == []


def test_the_version_check_outcome_is_built_off_the_event_loop(
    monkeypatch, tmp_path, caplog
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
    _logged_check(
        caplog,
        monkeypatch,
        tmp_path,
        probe_raise=FileNotFoundError(errno.ENOENT, "No such file"),
        spawn_work_dir=str(tmp_path / "gone"),
    )
    assert seen == [(str(tmp_path / "gone"), False)]
