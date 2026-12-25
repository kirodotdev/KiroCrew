"""Which program holding the person's browser debugging port the start attaches
(``browser_harness/user_browser_proof.py``), through the supervisor's two start checks."""

from __future__ import annotations

import asyncio
import socket
import sys
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import cli_server_peer, platform_compat
from kiro_crew.browser_harness import supervisor
from kiro_crew.browser_harness.supervisor import HarnessSupervisor
from kiro_crew.testing.ids import UNALLOCATABLE_PID

try:
    from kiro_crew.browser_harness import user_browser_proof
except ImportError:  # prove.py's run with the fix reverted
    user_browser_proof = None  # type: ignore[assignment]


@pytest.mark.skipif(sys.platform != "linux", reason="the holder is placed by its user namespace")
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("relation", "wide", "attached"),
    [
        (platform_compat.UserNamespaceRelation.SAME, False, True),
        (platform_compat.UserNamespaceRelation.OUTSIDE, False, True),
        (platform_compat.UserNamespaceRelation.DESCENDANT, True, True),
        (platform_compat.UserNamespaceRelation.DESCENDANT, False, False),
        (platform_compat.UserNamespaceRelation.SAME_MAP, False, False),
        (None, False, False),
    ],
)
async def test_a_debugging_port_held_inside_the_agents_sandbox_is_never_attached(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    relation: Any,
    wide: bool,
    attached: bool,
) -> None:
    """Only a holder in the gateway's namespace, outside it, or in a container mapping more
    than one uid (no namespace below the one-uid sandbox can) is attached."""
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(8)
    port = listener.getsockname()[1]
    url = f"ws://127.0.0.1:{port}/devtools/browser/abc"
    (tmp_path / supervisor.DEVTOOLS_PORT_FILE).write_text(
        f"{port}\n/devtools/browser/abc\n", encoding="utf-8"
    )

    def placed(pid: int, *, pidfd: Any = None, proof: Any = None) -> Any:
        assert pid == UNALLOCATABLE_PID and proof is not None and proof(pid)
        return relation

    monkeypatch.setattr(platform_compat, "get_tcp_peer_pid", lambda **_kw: UNALLOCATABLE_PID)
    monkeypatch.setattr(platform_compat, "user_namespace_relation", placed)
    if user_browser_proof is not None:
        monkeypatch.setattr(user_browser_proof, "_maps_more_than_one_uid", lambda pid: wide)
    choice = supervisor.discover.BrowserChoice("user_chrome", None, False, tmp_path)
    auto = HarnessSupervisor(tmp_path / "a", config_reader=lambda: {"choice": "auto"})
    picked = HarnessSupervisor(tmp_path / "p", config_reader=lambda: {"choice": "user_chrome"})
    try:
        assert await auto._auto_falls_back(choice) is not attached
        if attached:
            assert await picked._user_browser_ws_url(choice) == url
        else:
            with pytest.raises(supervisor.BrowserUnavailable, match="not accepting debugging"):
                await picked._user_browser_ws_url(choice)
            assert picked._detail == "turn on Chrome's remote debugging"
    finally:
        listener.close()


@pytest.mark.skipif(sys.platform != "linux", reason="the holder is placed by its user namespace")
@pytest.mark.asyncio
async def test_a_port_that_drops_the_connection_before_its_holder_is_read_is_not_attached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A connection reset while its holder is looked up reads as remote debugging off."""
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(8)
    port = listener.getsockname()[1]
    (tmp_path / supervisor.DEVTOOLS_PORT_FILE).write_text(
        f"{port}\n/devtools/browser/abc\n", encoding="utf-8"
    )

    def reset(_sock: socket.socket) -> int | None:
        raise ConnectionResetError("the holder dropped the connection")

    monkeypatch.setattr(cli_server_peer, "_connected_tcp_peer_pid", reset)
    choice = supervisor.discover.BrowserChoice("user_chrome", None, False, tmp_path)
    auto = HarnessSupervisor(tmp_path / "a", config_reader=lambda: {"choice": "auto"})
    try:
        with caplog.at_level("INFO", logger="kiro_crew.browser_harness.supervisor"):
            assert await auto._auto_falls_back(choice) is True
    finally:
        listener.close()
    assert "debugging port is not attached: it did not accept a connection" in caplog.text


@pytest.mark.skipif(sys.platform != "linux", reason="the holder is placed by its user namespace")
@pytest.mark.asyncio
async def test_a_port_this_process_holds_is_attached_through_the_real_holder_lookup(
    tmp_path: Path,
) -> None:
    """Nothing stubbed: the holder is read through the socket and placed in this process's
    own namespace, so the port is attached."""
    held: list[asyncio.StreamWriter] = []

    async def hold(_reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        held.append(writer)

    server = await asyncio.start_server(hold, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    (tmp_path / supervisor.DEVTOOLS_PORT_FILE).write_text(
        f"{port}\n/devtools/browser/abc\n", encoding="utf-8"
    )
    choice = supervisor.discover.BrowserChoice("user_chrome", None, False, tmp_path)
    picked = HarnessSupervisor(tmp_path / "p", config_reader=lambda: {"choice": "user_chrome"})
    try:
        url = await picked._user_browser_ws_url(choice)
    finally:
        for writer in held:
            writer.close()
        server.close()
        await server.wait_closed()
    assert url == f"ws://127.0.0.1:{port}/devtools/browser/abc"
