"""``AcpClient.new_conversation`` on the base client (``acp/client_new_conversation_base.py``).

A client in ``ACP_BACKENDS_CLIENT_NEW_CONVERSATION`` opens a fresh session on its live
process, ends the old one with its harness's teardown verb and deletes the ended
session's transcript. A failure on the way ends the process. The process and the
wire are stubbed on the instance; nothing is spawned.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.acp import client_new_conversation_base as base
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.harness import harness_for
from kiro_crew.acp.transport_errors import AcpError
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS, ACP_BACKEND_KIRO


def _idle_client(monkeypatch: pytest.MonkeyPatch, tmp_path) -> AcpClient:
    client = AcpClient(acp_backend=ACP_BACKEND_KIRO, work_dir=tmp_path)
    client._session_id = "old-sid"
    client._turn_done.set()
    monkeypatch.setattr(AcpClient, "is_ready", property(lambda _self: True))

    async def _new_session(*, new_session_only: bool) -> None:
        assert new_session_only is True
        client._session_id = "new-sid"

    client._initialize_session = _new_session  # type: ignore[method-assign]
    client._send_request = AsyncMock(return_value=7)  # type: ignore[method-assign]
    client._wait_for_response = AsyncMock(return_value={})  # type: ignore[method-assign]
    client._forget_sent_images = MagicMock()  # type: ignore[method-assign]
    client._cleanup_failed_live_spawn = AsyncMock()  # type: ignore[method-assign]
    client._reset_state = MagicMock()  # type: ignore[method-assign]
    return client


@pytest.mark.asyncio
async def test_a_backend_outside_the_set_names_itself_and_touches_nothing(tmp_path):
    client = AcpClient(acp_backend=ACP_BACKEND_KAS, work_dir=tmp_path)
    client._session_id = "old-sid"
    with pytest.raises(NotImplementedError, match="'kas' backend has no fresh-conversation"):
        await base.new_conversation(client)
    assert client._session_id == "old-sid"


@pytest.mark.asyncio
async def test_a_client_with_no_idle_session_is_refused(monkeypatch, tmp_path):
    client = _idle_client(monkeypatch, tmp_path)
    client._turn_done.clear()
    with pytest.raises(AcpError, match="no idle session to replace"):
        await base.new_conversation(client)
    assert client._session_id == "old-sid"


@pytest.mark.asyncio
async def test_the_old_session_is_ended_and_its_transcript_deleted(monkeypatch, tmp_path):
    client = _idle_client(monkeypatch, tmp_path)
    client._between_turn_credits = 3.0
    client.prompt_unanswered = True
    deleted: list[str] = []
    monkeypatch.setattr(
        "kiro_crew.acp.session_handle_lifecycle.cleanup_transcript_files", deleted.append
    )
    await base.new_conversation(client)
    assert client._session_id == "new-sid"
    teardown = harness_for(ACP_BACKEND_KIRO).teardown
    client._send_request.assert_awaited_once_with(teardown.method, {"sessionId": "old-sid"})
    client._wait_for_response.assert_awaited_once()
    assert deleted == ["old-sid"]
    assert not client.prompt_unanswered
    assert client._between_turn_credits == 0.0
    client._forget_sent_images.assert_called_once_with()
    client._cleanup_failed_live_spawn.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_failed_teardown_ends_the_process_and_keeps_the_transcript(monkeypatch, tmp_path):
    client = _idle_client(monkeypatch, tmp_path)
    client._wait_for_response = AsyncMock(side_effect=AcpError("no answer"))  # type: ignore[method-assign]
    deleted: list[str] = []
    monkeypatch.setattr(
        "kiro_crew.acp.session_handle_lifecycle.cleanup_transcript_files", deleted.append
    )
    with pytest.raises(AcpError, match="no answer"):
        await base.new_conversation(client)
    client._cleanup_failed_live_spawn.assert_awaited_once_with()
    client._reset_state.assert_called_once_with()
    assert deleted == []
