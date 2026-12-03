"""A prompt's ``[MCP SERVERS]`` block is brought up to date when the prompt is written.

The block is built with the turn's context and the prompt is written later. A
server that connects in between must not reach the model as still starting:
the model would announce a wait for a server it can already use. Both
transports read the block again right before the write
(``acp.mcp_block_refresh``); each wiring test fails when its call is removed.
"""

from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from acp_client_helpers import _native_projection_for_fake_processes  # noqa: F401 - fixture
from acp_client_helpers import _pin_the_installed_kiro_cli_version  # noqa: F401 - fixture
from test_update_provider import _UNALLOCATABLE_PID

from kiro_crew.acp import mcp_block_refresh
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.mcp_session_report import McpSessionReport
from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.types import METHOD_KAS_MCP_STATUS, JsonRpcMessage
from kiro_crew.agent_sdk.mcp_problems import TurnMcpStatesReader
from kiro_crew.context import ContextBuilder
from kiro_crew.context_assembly.mcp_servers import MCP_SERVERS_HEADER
from kiro_crew.memory import MemoryStore
from kiro_crew.testing.wait import finished

pytestmark = pytest.mark.usefixtures("ample_host_resources")

SESSION = "dashboard:tab-1"
_BUILT = "[the block as it was built]\n\n"
_FRESH = "[the block as it is now]\n\n"
#: A server name nothing else in a built prompt spells.
_SERVER = "zeta-tools"


def _session(built: str = _BUILT, again: Any = None) -> Any:
    """A transport session whose report holds *built* and the call that builds it again."""
    report = McpSessionReport()
    report.begin_session([])
    if again is not None:
        report.note_turn_block(built, again)
    return MagicMock(_mcp_report=report)


def _text(text: str) -> dict[str, Any]:
    return {"type": "text", "text": text}


class TestRefresh:
    @pytest.mark.asyncio
    async def test_the_block_built_again_takes_the_old_ones_place(self):
        image = {"type": "image", "data": "aGk=", "mimeType": "image/png"}
        blocks = [_text(f"context\n{_BUILT}the request"), image]

        await mcp_block_refresh.refresh(_session(again=lambda: _FRESH), blocks)

        assert blocks == [_text(f"context\n{_FRESH}the request"), image]

    @pytest.mark.asyncio
    async def test_no_block_is_left_when_every_server_it_named_has_connected(self):
        blocks = [_text(f"context\n{_BUILT}the request")]

        await mcp_block_refresh.refresh(_session(again=lambda: ""), blocks)

        assert blocks == [_text("context\nthe request")]

    @pytest.mark.asyncio
    async def test_a_prompt_that_does_not_carry_the_block_is_not_built_again(self):
        """A command, a side question, a prompt built before a newer block."""
        again = MagicMock(return_value=_FRESH)
        blocks = [_text("a prompt with no block")]

        await mcp_block_refresh.refresh(_session(again=again), blocks)

        assert blocks == [_text("a prompt with no block")]
        again.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_session_that_holds_no_block_costs_its_prompt_nothing(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        """Most prompts: no thread is asked to build a block nobody built."""
        hop = MagicMock()
        monkeypatch.setattr(mcp_block_refresh.asyncio, "to_thread", hop)
        blocks = [_text(f"context\n{_BUILT}the request")]

        await mcp_block_refresh.refresh(_session(), blocks)
        await mcp_block_refresh.refresh(MagicMock(spec=[]), blocks)

        assert blocks == [_text(f"context\n{_BUILT}the request")]
        hop.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_block_that_cannot_be_built_again_is_sent_as_built(self):
        def _fails() -> str:
            raise RuntimeError("the session is gone")

        blocks = [_text(f"context\n{_BUILT}the request")]

        await mcp_block_refresh.refresh(_session(again=_fails), blocks)

        assert blocks == [_text(f"context\n{_BUILT}the request")]


# -- both transports: built while a server was starting, written after it connected --


def _status(**servers: str) -> JsonRpcMessage:
    return JsonRpcMessage(
        method=METHOD_KAS_MCP_STATUS,
        params={
            "sessionId": "s",
            "servers": [{"name": n, "status": s} for n, s in servers.items()],
        },
    )


class _Sessions:
    """The gateway's session lookup: every key answers the one transport session."""

    def __init__(self, session: Any) -> None:
        self._session = session

    def get_provider(self, key: str) -> Any:
        return self._session


def _built_while_starting(tmp_path: Path, session: Any, *, then: str) -> str:
    """The turn's prompt, built while ``_SERVER`` was starting; the host reports it *then* after."""
    report: McpSessionReport = session.mcp_session_report()
    report.begin_session([])
    report.fold_frame(_status(**{_SERVER: "connecting"}))
    builder = ContextBuilder(memory=MemoryStore(workspace=tmp_path / "ws"))
    builder.mcp_states_for_session = TurnMcpStatesReader(_Sessions(session))
    message, _ = builder.build_message("use it", is_new_session=True, session_key=SESSION)
    assert message.count(_SERVER) == 1
    assert _SERVER in message[message.index(MCP_SERVERS_HEADER) :]
    report.fold_frame(_status(**{_SERVER: then}))
    return message


def _sent_text(params: dict[str, Any]) -> str:
    return "".join(block["text"] for block in params["prompt"] if block["type"] == "text")


@pytest.mark.asyncio
async def test_a_client_prompt_no_longer_names_a_server_that_connected_since(tmp_path: Path):
    client = AcpClient(work_dir=tmp_path)
    client._session_id = "sid"
    client._send_request = AsyncMock(return_value=3)
    message = _built_while_starting(tmp_path, client, then="connected")

    await client._send_prompt(message)

    sent = _sent_text(client._send_request.call_args.args[1])
    assert MCP_SERVERS_HEADER not in sent and _SERVER not in sent
    assert "use it" in sent


@pytest.mark.asyncio
async def test_a_client_prompt_still_names_a_server_that_is_still_starting(tmp_path: Path):
    client = AcpClient(work_dir=tmp_path)
    client._session_id = "sid"
    client._send_request = AsyncMock(return_value=3)
    message = _built_while_starting(tmp_path, client, then="connecting")

    await client._send_prompt(message)

    sent = _sent_text(client._send_request.call_args.args[1])
    assert _SERVER in sent[sent.index(MCP_SERVERS_HEADER) :]


@pytest.mark.asyncio
async def test_a_message_written_twice_is_brought_up_to_date_both_times(tmp_path: Path):
    """A second write of the same built message (a retry) still finds its block:
    the session keeps the text the message carries, not the text it last sent."""
    other = "eta-tools"
    client = AcpClient(work_dir=tmp_path)
    client._session_id = "sid"
    client._send_request = AsyncMock(return_value=3)
    report = client.mcp_session_report()
    report.begin_session([])
    report.fold_frame(_status(**{_SERVER: "connecting", other: "connecting"}))
    builder = ContextBuilder(memory=MemoryStore(workspace=tmp_path / "ws"))
    builder.mcp_states_for_session = TurnMcpStatesReader(_Sessions(client))
    message, _ = builder.build_message("use it", is_new_session=True, session_key=SESSION)
    report.fold_frame(_status(**{_SERVER: "connected", other: "connecting"}))

    await client._send_prompt(message)
    await client._send_prompt(message)

    for call in client._send_request.call_args_list:
        sent = _sent_text(call.args[1])
        assert _SERVER not in sent
        assert other in sent[sent.index(MCP_SERVERS_HEADER) :]


def _handle(tmp_path: Path) -> AcpSessionHandle:
    rt = AcpRuntime(work_dir=str(tmp_path))
    proc = MagicMock()
    proc.stdout = asyncio.StreamReader()
    proc.stdin = MagicMock()
    proc.stdin.write = MagicMock()
    proc.stdin.drain = AsyncMock()
    proc.returncode = None
    proc.pid = _UNALLOCATABLE_PID
    rt._process = proc
    rt._pid = _UNALLOCATABLE_PID
    rt._initialized = True
    queue: asyncio.Queue = asyncio.Queue()
    rt._session_queues["sA"] = queue
    return AcpSessionHandle("sA", queue, rt)


async def _written_by(handle: AcpSessionHandle, message: str) -> str:
    """The text of the prompt *handle* writes for *message*; the turn is then dropped."""
    written: dict[str, Any] = {}
    sent = asyncio.Event()

    async def _send(_method: str, params: dict[str, Any], **_kwargs: Any) -> int:
        written.update(params)
        sent.set()
        return 7

    handle._runtime.send_request = _send  # type: ignore[method-assign]
    gen = handle.prompt(message)
    turn = asyncio.ensure_future(gen.__anext__())
    await finished(sent.wait(), "the prompt's send")
    turn.cancel()
    with contextlib.suppress(asyncio.CancelledError, StopAsyncIteration):
        await turn
    await gen.aclose()
    return _sent_text(written)


@pytest.mark.asyncio
async def test_a_handle_prompt_no_longer_names_a_server_that_connected_since(tmp_path: Path):
    handle = _handle(tmp_path)
    message = _built_while_starting(tmp_path, handle, then="connected")

    sent = await _written_by(handle, message)

    assert MCP_SERVERS_HEADER not in sent and _SERVER not in sent
    assert "use it" in sent


@pytest.mark.asyncio
async def test_a_handle_prompt_still_names_a_server_that_is_still_starting(tmp_path: Path):
    handle = _handle(tmp_path)
    message = _built_while_starting(tmp_path, handle, then="connecting")

    sent = await _written_by(handle, message)

    assert _SERVER in sent[sent.index(MCP_SERVERS_HEADER) :]
