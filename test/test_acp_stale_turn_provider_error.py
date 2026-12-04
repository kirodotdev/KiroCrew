"""A stale turn the provider failed during ends as a transient provider error.

Antigravity retries a provider 503 ("No capacity available for model ...") inside
its own process and reports it only on stderr; without the stderr record the
stale-turn cutoff would end such a turn as an empty, successful completion.
"""

import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from acp_client_helpers import _native_projection_for_fake_processes  # noqa: F401 - fixture
from acp_client_helpers import _pin_the_installed_kiro_cli_version  # noqa: F401 - fixture

from kiro_crew.acp.client import AcpClient, AcpError
from kiro_crew.acp.liveness import VERDICT_UNKNOWN
from kiro_crew.acp.stderr_provider_errors import (
    ProviderErrorLog,
    is_provider_error_output,
    stale_turn_provider_error,
)
from kiro_crew.llm_helpers import acp_error_is_transient
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_AGY_503 = (
    "System step error (HTTP 503): Encountered retryable error from model provider: "
    'Agent execution terminated due to error. ("Error 503, Message: No capacity '
    "available for model gemini-4-neon-high on the server, Status: UNAVAILABLE"
)


@pytest.mark.parametrize(
    "line",
    [
        _AGY_503,
        "No capacity available for model gemini-4-neon-xhigh on the server",
        "grpc status RESOURCE_EXHAUSTED: quota",
        "System step error (HTTP 500): internal",
    ],
)
def test_provider_error_lines_match(line):
    assert is_provider_error_output(line)


@pytest.mark.parametrize(
    "line",
    ["mcp server ready", "wrote 503 bytes", "System step error (HTTP 400): bad request"],
)
def test_ordinary_lines_do_not_match(line):
    assert not is_provider_error_output(line)


def test_only_errors_after_the_last_frame_count():
    log = ProviderErrorLog()
    log.note(9.0, "old")
    assert stale_turn_provider_error(log, 10.0, 95) is None
    log.note(10.0, "same tick as the last frame")
    log.note(12.0, "x" * 400)
    assert log.since(10.0)[-1][1] == "x" * 300 + "…"  # bounded where it is kept
    err = stale_turn_provider_error(log, 10.0, 95)
    assert err is not None
    assert err.transient is True and acp_error_is_transient(err)
    assert "reported 2 provider error(s)" in str(err) and "95s" in str(err)
    assert "x" * 300 + "…" in str(err) and "x" * 301 not in str(err)


def test_a_full_ring_reports_its_count_as_a_lower_bound():
    log = ProviderErrorLog(maxlen=2)
    for when in (11.0, 12.0, 13.0):
        log.note(when, "503")
    assert "reported at least 2 provider error(s)" in str(stale_turn_provider_error(log, 10.0, 90))
    assert "reported 2 provider error(s)" in str(stale_turn_provider_error(log, 11.5, 90))


def _silent_client(tmp_path):
    client = AcpClient(work_dir=tmp_path)
    client._read_message = AsyncMock(return_value=None)
    client._is_process_alive = MagicMock(return_value=True)
    client._stale_eligible = True
    client._last_activity = time.monotonic()
    client._consult_liveness_model_wait = AsyncMock(
        return_value=(VERDICT_UNKNOWN, "platform_limited: backend subtree flat")
    )
    client._kill_process_ending_leftovers = AsyncMock()
    return client


@pytest.mark.asyncio
async def test_a_provider_error_in_the_silence_raises_instead_of_completing(tmp_path, caplog):
    client = _silent_client(tmp_path)
    client._session_id = "sess-503"

    async def read_after_a_503(*args, **kwargs):
        if client._read_message.await_count == 1:
            # Stamped a set second after now, so it is ordered after the
            # turn's last-frame stamp whatever the clock's resolution.
            client._provider_stderr_errors.note(time.monotonic() + 1.0, _AGY_503)
        return None

    client._read_message.side_effect = read_after_a_503
    with patch("kiro_crew.acp.client._STALE_TURN_TIMEOUT", 0.05):
        with caplog.at_level("WARNING", logger="kiro_crew.acp.client"):
            with pytest.raises(AcpError) as raised:
                async for _ in client._prompt_loop(req_id=6, timeout=FALLBACK_TIMEOUT_SECS):
                    pass

    assert raised.value.transient is True
    assert "No capacity available for model gemini-4-neon-high" in str(raised.value)
    assert "ended by a provider error" in caplog.text
    assert "Treating as complete" not in caplog.text
    client._kill_process_ending_leftovers.assert_awaited_once_with(force=True)
    # The retry reloads the same conversation instead of opening a new one.
    assert client._resume_session_id == "sess-503"


@pytest.mark.asyncio
async def test_a_provider_error_before_the_turn_keeps_the_normal_completion(tmp_path, caplog):
    client = _silent_client(tmp_path)
    client._provider_stderr_errors.note(time.monotonic() - 1.0, _AGY_503)

    with patch("kiro_crew.acp.client._STALE_TURN_TIMEOUT", 0.05):
        with caplog.at_level("WARNING", logger="kiro_crew.acp.client"):
            actions = [
                a async for a, _ in client._prompt_loop(req_id=7, timeout=FALLBACK_TIMEOUT_SECS)
            ]

    assert actions == []
    assert "Treating as complete" in caplog.text
    client._kill_process_ending_leftovers.assert_not_awaited()


class _Stderr:
    def __init__(self, lines):
        self._lines = [f"{ln}\n".encode() for ln in lines]

    async def readline(self):
        return self._lines.pop(0) if self._lines else b""


@pytest.mark.asyncio
@pytest.mark.parametrize(("mode", "noted"), [("persistent", 1), ("ephemeral", 0)])
async def test_the_stderr_drain_notes_provider_errors(tmp_path, mode, noted):
    # A session that keeps no stderr keeps no provider-error record either.
    client = AcpClient(work_dir=tmp_path)
    client.memory_mode = mode
    await client._drain_stderr(_Stderr(["mcp server ready", _AGY_503]))  # type: ignore[arg-type]

    events = client._provider_stderr_errors.since(0.0)
    assert [line for _, line in events] == [_AGY_503] * noted
