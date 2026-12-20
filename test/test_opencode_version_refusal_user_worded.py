"""An opencode start refused by the version gate reaches a chat person with its reason.

``OpencodeLaunch.resolve_spawn`` refuses a binary outside the tested major, or one
that reports no readable version, with Kiro Crew's own wording: the major it found
and the fix (a tested release, or ``OPENCODE_BIN``). A version check that did not
finish is refused in its own words, asking for a retry. The refusal is raised
``transient=False, user_worded=True``, like Copilot CLI's version refusal, so the
chat surfaces that key on that bit show it: Telegram's failed-turn reply, Slack's
transport reply and the dashboard side chat. Without the bit each shows its generic
"try again" text, for a start that refuses again every time.

The real ``resolve_spawn`` runs against the fakes ``_OpencodeLaunchRig`` installs at
the adapter's own seams; no real binary starts.
"""

from __future__ import annotations

import asyncio
import subprocess

import pytest
from test_acp_opencode_backend import _OpencodeLaunchRig

from kiro_crew.acp.client import AcpError, AcpToolGateUnroutable
from kiro_crew.acp.harness import opencode as opencode_mod
from kiro_crew.agent_sdk.drivers.acp import self_served_cached_negative
from kiro_crew.slack.transport_dispatch import _transport_error_text
from kiro_crew.telegram.transport_dispatch import _user_safe_failure_reason

_ENV_CONFIG = "OPENCODE_CONFIG_CONTENT"


def _refused(monkeypatch, tmp_path, *, probe_run=None, **rig_kwargs) -> AcpToolGateUnroutable:
    monkeypatch.delenv("OPENCODE_BIN", raising=False)
    monkeypatch.delenv(_ENV_CONFIG, raising=False)
    rig = _OpencodeLaunchRig(monkeypatch, tmp_path, **rig_kwargs)
    if probe_run is not None:
        monkeypatch.setattr(opencode_mod.subprocess_mod, "run", probe_run)
    with pytest.raises(AcpToolGateUnroutable) as raised:
        rig.run()
    return raised.value


def _surfaces_showing(exc: BaseException) -> list[str]:
    """The chat surfaces whose own deciders show *exc*'s text, not their generic one."""
    shown = []
    reason = _user_safe_failure_reason(exc)
    if reason and opencode_mod.OPENCODE_INSTALL_COMMAND in reason:
        shown.append("telegram")
    if opencode_mod.OPENCODE_INSTALL_COMMAND in _transport_error_text(exc):
        shown.append("slack")
    # dashboard/handlers/side.py shows an AcpError's text only when it is user-worded.
    if isinstance(exc, AcpError) and exc.user_worded:
        shown.append("side-chat")
    return shown


@pytest.mark.parametrize(
    ("probe_stdout", "issue", "raw"),
    [
        ("opencode 3.0.1", "major 3", "3.0.1"),
        ("opencode 2.0.27", "below 2.6.5", "2.0.27"),
        ("opencode 2.8.1", "at or above 2.7.0", "2.8.1"),
        ("opencode 2.6.5-beta.1", "pre-release", "2.6.5-beta.1"),
        ("0.104.0", "major 0", "0.104.0"),
        ("", "did not report a readable version", None),
    ],
    ids=[
        "untested-newer-major",
        "below-the-2x-floor",
        "past-the-2x-ceiling",
        "2x-pre-release",
        "older-major",
        "unreadable-version",
    ],
)
def test_a_version_refused_start_shows_its_reason_on_every_chat_surface(
    monkeypatch, tmp_path, probe_stdout, issue, raw
) -> None:
    exc = _refused(monkeypatch, tmp_path, probe_stdout=probe_stdout)
    text = str(exc)
    assert issue in text
    assert opencode_mod.OPENCODE_INSTALL_COMMAND in text
    assert "OPENCODE_BIN" in text
    # Only Kiro Crew's own words are marked user-worded: the probe's output is never quoted.
    if raw is not None:
        assert raw not in text
    shown = _surfaces_showing(exc)
    assert shown == ["telegram", "slack", "side-chat"], (
        f"the version refusal reached {len(shown)} of 3 chat surfaces ({shown}); the rest "
        "show their generic try-again text for a start that refuses every time"
    )
    # A respawn refuses again until a release is installed: not a retry candidate.
    assert exc.transient is False


@pytest.mark.parametrize(
    ("probe_exit", "probe_raise"),
    [
        (1, None),
        (0, OSError("the sandbox could not start the probe")),
        (0, subprocess.TimeoutExpired(["opencode", "--version"], 15.0)),
    ],
    ids=["probe-exited-non-zero", "probe-could-not-start", "probe-timed-out"],
)
def test_a_version_check_that_did_not_finish_asks_for_a_retry(
    monkeypatch, tmp_path, probe_exit, probe_raise
) -> None:
    """A check that did not finish says nothing about the binary: it asks for a retry first."""

    def _failing_probe(argv, **kwargs):
        if probe_raise is not None:
            raise probe_raise
        return subprocess.CompletedProcess(argv, probe_exit, stdout="1.19.0", stderr="")

    exc = _refused(monkeypatch, tmp_path, probe_run=_failing_probe)
    text = str(exc)
    assert "version check of the resolved binary did not finish" in text
    assert "did not report a readable version" not in text
    assert "Send the message again to retry" in text
    assert _surfaces_showing(exc) == ["telegram", "slack", "side-chat"]
    assert exc.transient is False


@pytest.mark.parametrize("reported", ["opencode 2.0.27", "opencode 3.0.0"])
def test_a_refused_release_is_not_kept_for_the_next_start(monkeypatch, tmp_path, reported) -> None:
    """The release that the refusal names can lie in another folder, beside this file."""

    def _timed_out(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, 15.0)

    launch_mod, backend = opencode_mod.launch_mod, opencode_mod.ACP_BACKEND_OPENCODE
    resolve = launch_mod.resolve_self_served_launch  # the rig below puts a fake in its place
    old, new = tmp_path / "old-opencode", tmp_path / "new-opencode"
    old.touch()
    new.touch()
    found = [str(new)]
    monkeypatch.setattr(launch_mod, "_resolve_self_served_bin", lambda _b: (found[0], "/bin"))
    monkeypatch.setitem(launch_mod._self_served_bin_caches, backend, (str(old), ""))

    _refused(monkeypatch, tmp_path, probe_run=_timed_out)
    assert asyncio.run(resolve(backend))[0] == str(old)  # it says nothing about the file

    _refused(monkeypatch, tmp_path, probe_stdout=reported)
    # A start while no release is installed finds none, and that miss is not kept.
    found[0] = None
    with pytest.raises(AcpError, match="not found"):
        asyncio.run(resolve(backend))
    assert self_served_cached_negative(backend) is False
    found[0] = str(new)
    assert asyncio.run(resolve(backend))[0] == str(new)
    assert launch_mod._self_served_bin_caches[backend][0] == str(new)


def test_the_routing_read_back_refusal_keeps_its_flags(monkeypatch, tmp_path) -> None:
    """The permission-routing refusal below the version gate is not user-worded."""
    exc = _refused(monkeypatch, tmp_path, routing=("permissive", "fix it"))
    assert exc.user_worded is False
    assert exc.transient is None
    assert _surfaces_showing(exc) == []
