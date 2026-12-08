"""A config write or command sent after a finished Stop must reach its answer.

``AcpClient.cancel_session`` arms ``_cancelled`` and the grace clock for the read
loop of the turn it cancels. The flag is cleared only when the next prompt starts,
so a request that waits for its answer between turns (``set_config_option``,
``send_command``) read through it and was ended by the cancelled turn's grace window.
"""

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from acp_client_helpers import _native_projection_for_fake_processes  # noqa: F401 - fixture
from acp_client_helpers import _pin_the_installed_kiro_cli_version  # noqa: F401 - fixture

from kiro_crew.acp import client_transport, client_turn_control
from kiro_crew.acp.client import AcpClient
from kiro_crew.testing.clock import ManualClock

# The session's options as the agent reports them after an effort write.
_ANSWERED_OPTIONS = [{"id": "effort", "category": "thought_level", "currentValue": "high"}]


def _client_with_fake_peer(tmp_path) -> AcpClient:
    """A client on a fake ACP peer: it streams one chunk for a prompt and ends the
    prompt ``cancelled`` when told to cancel; a config write is answered with
    ``_ANSWERED_OPTIONS`` and any other request with ``{}``."""
    stdout = asyncio.StreamReader()
    stdin = MagicMock()
    stdin.drain = AsyncMock()
    stdin.transport.get_write_buffer_size.return_value = 0
    prompt_ids: list[int] = []

    def _feed(frame: dict) -> None:
        stdout.feed_data(json.dumps({"jsonrpc": "2.0", **frame}).encode() + b"\n")

    def _write(data: bytes) -> None:
        frame = json.loads(data.decode())
        method = frame.get("method")
        if method == "session/cancel":
            for prompt_id in prompt_ids:
                _feed({"id": prompt_id, "result": {"stopReason": "cancelled"}})
        elif method == "session/prompt":
            prompt_ids.append(frame["id"])
            update = {"sessionUpdate": "agent_message_chunk", "content": {"text": "working"}}
            _feed({"method": "session/update", "params": {"sessionId": "s1", "update": update}})
        elif method == "session/set_config_option":
            _feed({"id": frame["id"], "result": {"configOptions": _ANSWERED_OPTIONS}})
        elif method and frame.get("id") is not None:
            _feed({"id": frame["id"], "result": {}})

    stdin.write = MagicMock(side_effect=_write)
    process = MagicMock()
    process.stdin = stdin
    process.stdout = stdout
    process.returncode = None
    client = AcpClient(work_dir=tmp_path)
    client._process = process
    client._session_id = "s1"
    client.ensure_ready = AsyncMock()
    return client


async def _stop_a_running_turn(client: AcpClient, monkeypatch) -> ManualClock:
    """Run a turn, press Stop while it streams, let it end ``cancelled``, then wait a minute."""
    clock = ManualClock()
    clock.install(monkeypatch, client_turn_control)
    clock.install(monkeypatch, client_transport)
    async for _chunk in client.send_message_stream("hello"):
        await client.cancel_session()
    assert client._last_stop_reason == "cancelled"
    clock.advance(60.0)
    return clock


@pytest.mark.asyncio
async def test_config_write_after_a_finished_stop_gets_its_answer(tmp_path, monkeypatch):
    client = _client_with_fake_peer(tmp_path)
    await _stop_a_running_turn(client, monkeypatch)

    await client.set_config_option("effort", "high")

    assert client._acp_config_options == _ANSWERED_OPTIONS


@pytest.mark.asyncio
async def test_command_after_a_finished_stop_gets_its_answer(tmp_path, monkeypatch):
    client = _client_with_fake_peer(tmp_path)
    await _stop_a_running_turn(client, monkeypatch)

    assert await client.send_command("/effort", args={"level": "high"}) == ""
