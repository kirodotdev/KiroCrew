"""A session that cannot start on a harness release outside the tested range says so first.

The tested-range notice is a row on a session that started. A session that fails at
startup never gets that row, so the error it raises opens with a hint: which side of
the range the release is on and the command that installs the tested one. The
harness's own error stays after it.

These tests pin where the hint goes and who gets one, never its wording.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.acp import client_start, client_turn_control
from kiro_crew.acp.client import AcpAuthRequired, AcpClient, AcpError
from kiro_crew.acp.client_turn_control import (
    CLAUDE_ACP_TESTED_RANGE,
    CLAUDE_ACP_TESTED_VERSION,
    GOOSE_TESTED_RANGE,
)
from kiro_crew.agent_sdk import backends as sdk_backends

CLAUDE = sdk_backends.ACP_BACKEND_CLAUDE
GOOSE = sdk_backends.ACP_BACKEND_GOOSE
#: One release past the tested range's end and one before its start.
NEWER = ".".join(str(part) for part in (CLAUDE_ACP_TESTED_RANGE[1][0], 999, 0))
OLDER = "0.0.1"
#: What the harness answered, standing in for any startup refusal.
REFUSAL = "JSON-RPC error: {'code': -32603, 'message': 'Internal error: the cli did not start'}"


def _client_failing_at_session_new(
    error: Exception, handshake_version: str, *, backend: str = CLAUDE, session_key: str = ""
) -> AcpClient:
    """A client whose every start handshakes as *handshake_version* and then fails with
    *error*, the way ``session/new`` does after ``initialize`` answered."""
    client = AcpClient(acp_backend=backend, session_key=session_key or None)
    client._process = None
    client._session_id = None
    client._kill_process = AsyncMock()
    client._snapshot_process_tree = AsyncMock()

    async def _spawn() -> None:
        client._process = MagicMock()
        client._process.returncode = None

    async def _initialize_session() -> None:
        client._agent_version = handshake_version
        client._agent_version_read = True
        raise error

    def _reset_state() -> None:
        client._process = None
        client._session_id = None

    client._spawn = _spawn
    client._initialize_session = _initialize_session
    client._reset_state = _reset_state
    return client


def _hint(backend: str, version: str, *, scheduled: bool) -> str:
    """The hint for a harness that handshook as *version*."""
    handshook = SimpleNamespace(backend=backend, agent_version=version)
    return client_turn_control.untested_startup_hint(handshook, scheduled=scheduled)


@pytest.mark.parametrize("version", [NEWER, OLDER])
@pytest.mark.asyncio
async def test_the_hint_comes_first_and_the_harness_error_stays(version):
    client = _client_failing_at_session_new(AcpError(REFUSAL, code=-32603), version)

    with pytest.raises(AcpError) as raised:
        await client.ensure_ready()

    text = str(raised.value)
    assert not text.startswith(REFUSAL)
    assert text.startswith(_hint(CLAUDE, version, scheduled=False))
    assert text.endswith(REFUSAL)
    assert text.count(REFUSAL) == 1
    assert raised.value.code == -32603


@pytest.mark.asyncio
async def test_a_child_that_exits_during_the_start_gets_the_hint():
    child = SimpleNamespace(
        _process=SimpleNamespace(returncode=1),
        _kill_sent=None,
        _settle_stderr=AsyncMock(),
        memory_mode="persistent",
        _stderr_lines=["adapter failed"],
    )
    error = await client_start._start_exit_error(child, AcpError("EOF"), "session/new")
    assert error is not None
    details = str(error)
    client = _client_failing_at_session_new(error, NEWER)

    with pytest.raises(AcpError) as raised:
        await client.ensure_ready()

    text = str(raised.value)
    assert text.startswith(_hint(CLAUDE, NEWER, scheduled=False))
    assert text.endswith(details)
    assert raised.value.transient is False


@pytest.mark.parametrize("handshake_version", [CLAUDE_ACP_TESTED_VERSION, ""])
@pytest.mark.asyncio
async def test_a_failed_start_on_a_tested_or_unread_release_keeps_its_text(handshake_version):
    client = _client_failing_at_session_new(AcpError(REFUSAL, code=-32603), handshake_version)

    with pytest.raises(AcpError) as raised:
        await client.ensure_ready()

    assert str(raised.value) == REFUSAL


@pytest.mark.asyncio
async def test_a_sign_in_failure_keeps_its_text_on_an_untested_release():
    client = _client_failing_at_session_new(AcpAuthRequired("not logged in"), NEWER)

    with pytest.raises(AcpAuthRequired) as raised:
        await client.ensure_ready()

    assert str(raised.value) == "not logged in"


@pytest.mark.asyncio
async def test_a_backend_with_no_hint_name_keeps_its_text():
    """The hint is opt-in per backend: goose has a tested range and no name."""
    version = ".".join(str(part) for part in (GOOSE_TESTED_RANGE[1][0], 999, 0))
    assert _hint(GOOSE, version, scheduled=False) == ""
    client = _client_failing_at_session_new(AcpError(REFUSAL, code=-32603), version, backend=GOOSE)

    with pytest.raises(AcpError) as raised:
        await client.ensure_ready()

    assert str(raised.value) == REFUSAL


def test_newer_and_older_releases_get_different_hints():
    newer = _hint(CLAUDE, NEWER, scheduled=False)
    older = _hint(CLAUDE, OLDER, scheduled=False)
    assert newer and older
    assert newer.replace(NEWER, "") != older.replace(OLDER, "")


@pytest.mark.parametrize("session_key", ["cron:job-1", "cron_job-1"])
@pytest.mark.asyncio
async def test_a_scheduled_jobs_session_gets_the_job_hint(session_key):
    """A scheduled job has no chat to start again, so its hint ends another way."""
    chat = _hint(CLAUDE, NEWER, scheduled=False)
    job = _hint(CLAUDE, NEWER, scheduled=True)
    assert job and job != chat
    client = _client_failing_at_session_new(
        AcpError(REFUSAL, code=-32603), NEWER, session_key=session_key
    )

    with pytest.raises(AcpError) as raised:
        await client.ensure_ready()

    assert str(raised.value).startswith(job)


@pytest.mark.asyncio
async def test_a_chats_session_gets_the_chat_hint():
    chat = _hint(CLAUDE, NEWER, scheduled=False)
    client = _client_failing_at_session_new(
        AcpError(REFUSAL, code=-32603), NEWER, session_key="dashboard:chat-1"
    )

    with pytest.raises(AcpError) as raised:
        await client.ensure_ready()

    assert str(raised.value).startswith(chat)


#: What Claude Code 2.1.333 answers when the adapter's stdin settings meet a launcher's
#: own ``--settings``, as claude-agent-acp 0.114.0 relays it.
SETTINGS_CONFLICT = (
    "JSON-RPC error: {'code': -32603, 'message': 'Internal error: Error: "
    "--initialize-fields=settings cannot be used with --settings.', 'data': "
    "{'startupFailureReason': 'initialize_fields_not_delivered'}}"
)


@pytest.mark.parametrize("version", [NEWER, CLAUDE_ACP_TESTED_VERSION])
@pytest.mark.asyncio
async def test_a_settings_flag_conflict_is_named_as_that_not_as_the_release(version, monkeypatch):
    """The release is not what failed this start, so the hint does not blame it.

    The session already sends settings in the flag, so this refusal (settings past
    the argv budget, over stdin) gets no start again."""
    client = _client_failing_at_session_new(AcpError(SETTINGS_CONFLICT, code=-32603), version)
    client._claude_settings_in_flag = True

    with pytest.raises(AcpError) as raised:
        await client.ensure_ready()

    head, sep, details = str(raised.value).partition("\n\nDetails: ")
    assert sep and details == SETTINGS_CONFLICT
    assert "--settings" in head
    untested = _hint(CLAUDE, version, scheduled=False)
    assert not (untested and head == untested)


@pytest.mark.asyncio
async def test_a_refusal_crew_raised_itself_keeps_its_text():
    """It carries no error code and names its own fix, which is not the adapter."""
    refusal = "a claude session was composed in a way Crew does not start"
    client = _client_failing_at_session_new(AcpError(refusal), NEWER)

    with pytest.raises(AcpError) as raised:
        await client.ensure_ready()

    assert str(raised.value) == refusal


@pytest.mark.asyncio
async def test_a_retry_that_dies_before_its_handshake_names_no_release():
    """The first process handshook outside the range; its replacement never answered,
    so nothing says which release failed."""
    client = _client_failing_at_session_new(AcpError(REFUSAL, code=-32603), NEWER)
    first_start = client._initialize_session
    starts = 0

    async def _spawn() -> None:
        client._process = MagicMock()
        client._process.returncode = None
        client._agent_version_read = False  # as a claude launch does before each spawn

    async def _initialize_session() -> None:
        nonlocal starts
        starts += 1
        if starts == 1:
            await first_start()
        raise AcpError(REFUSAL, code=-32603)

    client._spawn = _spawn
    client._initialize_session = _initialize_session

    with pytest.raises(AcpError) as raised:
        await client.ensure_ready()

    assert starts == 2
    assert str(raised.value) == REFUSAL
