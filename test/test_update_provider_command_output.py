"""What a policy update command says reaches the gateway log, redacted then cut."""

from __future__ import annotations

import logging
import sys

import pytest
from redaction_structured_cases import github_classic

from kiro_crew.platform import update_provider
from kiro_crew.platform.update_provider import CommandProvider
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = pytest.mark.skipif(
    sys.platform == "win32",
    reason="runs real commands; _shell_exec_args refuses every command on Windows by design",
)

_KEY = github_classic(seed=21)  # a token the credential plan redacts
_OPAQUE = "k7m2p9q4r8s3t6v1"  # only a credential after ``Bearer ``: no rule reads it alone
_CUT = 300  # the documented length of one logged excerpt


@pytest.fixture(autouse=True)
def _short_apply_deadline(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    # A stalled apply child must hit the provider's own deadline, and be stopped
    # and reaped, before the 120 s per-test timeout ends the test.
    _floor_monkeypatch.setattr(update_provider, "_APPLY_TIMEOUT_SECS", FALLBACK_TIMEOUT_SECS)


def _info_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == update_provider.__name__ and r.levelno == logging.INFO
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(("rc", "error"), [(0, "check_command produced no version"), (1, "")])
async def test_a_check_that_offers_no_update_logs_its_stderr(
    caplog: pytest.LogCaptureFixture, rc: int, error: str
) -> None:
    provider = CommandProvider(check_command=f"echo 'updates are paused' >&2; exit {rc}")
    with caplog.at_level(logging.INFO, logger=update_provider.__name__):
        result = await provider.check()
    assert (result.available, result.error) == (False, error), "the verdict must not change"
    assert _info_lines(caplog) == [
        f"CommandProvider.check: no update (rc={rc}): updates are paused"
    ]


@pytest.mark.asyncio
async def test_every_such_check_logs_again_and_a_silent_one_logs_nothing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    talking = CommandProvider(check_command="echo 'connection reset' >&2; exit 1")
    silent = CommandProvider(check_command="exit 1")
    with caplog.at_level(logging.INFO, logger=update_provider.__name__):
        await talking.check()
        await silent.check()
        await talking.check()
    assert _info_lines(caplog) == ["CommandProvider.check: no update (rc=1): connection reset"] * 2


@pytest.mark.asyncio
async def test_a_credential_straddling_the_check_cut_is_not_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Placed so a cut BEFORE redaction would bisect the token and leak its prefix.
    padding = "x" * (_CUT - len(_KEY) // 2 - 1)
    provider = CommandProvider(check_command=f"echo '{padding} {_KEY} trailing' >&2; exit 1")
    with caplog.at_level(logging.INFO, logger=update_provider.__name__):
        await provider.check()
    lines = _info_lines(caplog)
    assert len(lines) == 1, lines
    line = lines[0]
    assert line.startswith("CommandProvider.check: no update (rc=1): xxx")
    assert _KEY[: len(_KEY) // 2] not in line


@pytest.mark.asyncio
async def test_a_successful_apply_logs_the_end_of_its_output(
    caplog: pytest.LogCaptureFixture,
) -> None:
    provider = CommandProvider(
        apply_command=f"echo '{'y' * 400}'; echo 'installed 9.9.9, migrated 3 stores'"
    )
    with caplog.at_level(logging.INFO, logger=update_provider.__name__):
        assert await provider.apply() is True
    prefix = "CommandProvider.apply: succeeded; its output ends: "
    line = _info_lines(caplog)[-1]
    assert line.startswith(prefix + "y")
    assert line.endswith("installed 9.9.9, migrated 3 stores")
    assert len(line) == len(prefix) + _CUT


@pytest.mark.asyncio
async def test_a_bearer_value_the_apply_cut_would_orphan_is_not_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The excerpt starts exactly at the value, so a Bearer pass that ran only after
    # the cut would find no scheme in front of it.
    tail = " " + "y" * (_CUT - len(_OPAQUE) - 1)
    provider = CommandProvider(apply_command=f"echo 'fetched with Bearer {_OPAQUE}{tail}'")
    with caplog.at_level(logging.INFO, logger=update_provider.__name__):
        assert await provider.apply() is True
    line = _info_lines(caplog)[-1]
    assert line.startswith("CommandProvider.apply: succeeded; its output ends: ")
    assert _OPAQUE not in line


@pytest.mark.asyncio
async def test_an_apply_output_past_the_capture_cap_is_not_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    provider = CommandProvider(apply_command="yes FLOOD | head -c 70000")
    with caplog.at_level(logging.INFO, logger=update_provider.__name__):
        assert await provider.apply() is True
    assert _info_lines(caplog)[-1] == (
        "CommandProvider.apply: succeeded; its output reached 64 KiB and is not logged"
    )
