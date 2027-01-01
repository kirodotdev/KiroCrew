"""``sleep`` auto-approves as a read, so a pause adds no card to a read-only command."""

from __future__ import annotations

import pytest

from kiro_crew import platform_compat
from kiro_crew.security.readonly_bash import is_read_only_bash, unsafe_bash_reason


@pytest.fixture(params=[False, True], ids=["posix", "windows"], autouse=True)
def _platform(request: pytest.FixtureRequest, _floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """PowerShell's ``sleep`` is ``Start-Sleep``, which only lets time pass as well."""
    _floor_monkeypatch.setattr(platform_compat, "IS_WINDOWS", request.param)


@pytest.mark.parametrize(
    "cmd",
    [
        "sleep 180",
        "sleep 2.5m",
        "date; sleep 180",
        "date; sleep 180; cat status.txt",
        "sleep 180 && tail -n 5 build.log | grep -c error",
    ],
)
def test_a_pause_alone_or_before_a_read_is_read_only(cmd: str) -> None:
    assert unsafe_bash_reason(cmd) == ""
    assert is_read_only_bash(cmd)


@pytest.mark.parametrize(
    "cmd",
    [
        # The command after the pause still needs its own verb on the allowlist.
        "date; sleep 180; ./deploy.sh",
        "sleep 5; rm -rf build",
        "sleep 5 && git push",
        "sleep 5 > out.txt",
        "sleep $(touch marker)",
        "sleep 5 & rm -rf build",
        # A longer word is a different program, not the allowlisted verb.
        "sleeper 5",
        "./sleep 5",
    ],
)
def test_what_follows_a_pause_still_asks(cmd: str) -> None:
    assert unsafe_bash_reason(cmd) != ""
    assert not is_read_only_bash(cmd)
