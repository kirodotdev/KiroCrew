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

import pytest
from test_acp_mimocode_launch import _MimoCodeLaunchRig

from kiro_crew.acp.client import AcpError, AcpToolGateUnroutable
from kiro_crew.acp.harness import mimocode as mimocode_mod
from kiro_crew.slack.transport_dispatch import _transport_error_text
from kiro_crew.telegram.transport_dispatch import _user_safe_failure_reason


def _refused(
    monkeypatch, tmp_path, *, probe_exit: int = 0, probe_raise=None, **rig_kwargs
) -> AcpToolGateUnroutable:
    rig = _MimoCodeLaunchRig(monkeypatch, tmp_path, **rig_kwargs)
    if probe_exit or probe_raise:
        rig_run = mimocode_mod.subprocess_mod.run

        def _failing_probe(argv, **kwargs):
            if probe_raise is not None and "--version" in argv:
                raise probe_raise
            done = rig_run(argv, **kwargs)
            if "--version" in argv:
                done.returncode = probe_exit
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
    ("probe_exit", "probe_raise"),
    [
        (1, None),
        (0, OSError("the sandbox could not start the probe")),
        (0, mimocode_mod.subprocess_mod.TimeoutExpired(["mimo", "--version"], 15.0)),
    ],
    ids=["probe-exited-non-zero", "probe-could-not-start", "probe-timed-out"],
)
def test_a_version_check_that_did_not_finish_asks_for_a_retry(
    monkeypatch, tmp_path, probe_exit, probe_raise
) -> None:
    """A check that did not finish says nothing about the binary: it asks for a retry first."""
    exc = _refused(monkeypatch, tmp_path, probe_exit=probe_exit, probe_raise=probe_raise)
    text = str(exc)
    assert text.startswith(
        "MiMo Code launch refused: Kiro Crew could not finish checking MiMo Code's version"
    )
    assert "did not report a readable version" not in text
    assert "Send the message again to retry" in text
    assert _surfaces_showing(exc) == ["telegram", "slack", "side-chat"]
    assert exc.transient is False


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
