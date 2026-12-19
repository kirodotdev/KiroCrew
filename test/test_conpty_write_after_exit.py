"""A key typed after a Windows shell exits is dropped, and the tab still closes.

pywinpty's ``PtyProcess.write`` raises ``EOFError`` once the shell has exited,
and its native write raises ``WinptyError`` when the shell exits after that check.
``WindowsPty.write`` drops such input and reports it written, the way ``read``
turns ``EOFError`` into ``b""``, so the WebSocket input loop keeps its socket and
the reader's end of stream sends the exit frame and the shell-exited close. A
write that fails while ``isalive`` answers True still raises, and one whose
liveness check fails too is dropped, as a failed check reads as an exited shell.
``PtyProcess`` is faked and ``object.__new__`` skips the Windows-only ``__init__``,
so this module runs on every platform.
"""

from __future__ import annotations

import json
import logging
import threading
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from terminal_handler_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _clear_enabled_cache,
    _make_app,
    _make_session,
    _recv_control,
)
from test_conpty_wrapper import _wrapper_over

from kiro_crew.dashboard.handlers import terminal
from kiro_crew.testing.wait import async_wait_until, await_until, default_timeout


class _Shell:
    """Stand-in for pywinpty's ``PtyProcess``: a shell the test ends.

    ``exit()`` ends the shell, after which ``write`` raises ``EOFError`` as
    pywinpty does. ``read`` reaches end of stream only at ``end_stream()``, so a
    test can type into the gap between the two.
    """

    pid = 0  # no process tree for _kill_session to signal

    def __init__(self) -> None:
        self.writes: list[str] = []
        self.exitstatus: int | None = None
        self._exited = threading.Event()
        self._stream_ended = threading.Event()

    def exit(self) -> None:
        self.exitstatus = 0
        self._exited.set()

    def end_stream(self) -> None:
        self._stream_ended.set()

    def isalive(self) -> bool:
        return not self._exited.is_set()

    def read(self, size: int) -> str:
        self._stream_ended.wait(default_timeout())
        raise EOFError("Pty is closed")

    def write(self, text: str) -> int:
        if self._exited.is_set():
            raise EOFError("Pty is closed")
        self.writes.append(text)
        return len(text)

    def terminate(self, force: bool = True) -> None:
        self.exit()
        self.end_stream()


class _WinptyError(Exception):
    """Stand-in for the binding's ``WinptyError``, which derives from ``Exception``."""


def test_a_write_after_the_shell_exits_is_dropped() -> None:
    shell = _Shell()
    shell.exit()

    assert _wrapper_over(shell).write(b"a") == 1
    assert shell.writes == []


def test_a_write_to_a_live_shell_reaches_it_unchanged() -> None:
    shell = _Shell()
    data = "café\r".encode()

    assert _wrapper_over(shell).write(data) == len(data)
    assert shell.writes == ["café\r"]


def test_a_shell_exiting_mid_write_drops_the_input(monkeypatch) -> None:
    shell = _Shell()

    def write(text: str) -> int:
        shell.exit()  # after pywinpty's liveness check, before its native write
        raise _WinptyError("The pipe is being closed.")

    monkeypatch.setattr(shell, "write", write)

    assert _wrapper_over(shell).write(b"a") == 1


def test_a_write_that_fails_on_a_live_shell_still_raises(monkeypatch) -> None:
    shell = _Shell()
    failing = MagicMock(side_effect=_WinptyError("The handle is invalid."))
    monkeypatch.setattr(shell, "write", failing)

    with pytest.raises(_WinptyError):
        _wrapper_over(shell).write(b"a")


def test_a_write_whose_liveness_check_also_fails_is_dropped(monkeypatch, caplog) -> None:
    shell = _Shell()
    error = _WinptyError("The handle is invalid.")
    monkeypatch.setattr(shell, "write", MagicMock(side_effect=error))
    monkeypatch.setattr(shell, "isalive", MagicMock(side_effect=error))

    with caplog.at_level(logging.DEBUG, logger="kiro_crew.conpty"):
        assert _wrapper_over(shell).write(b"a") == 1
    assert [r.exc_info[1] for r in caplog.records if r.name == "kiro_crew.conpty"] == [error]


@pytest.mark.asyncio
async def test_a_key_typed_after_the_exit_still_closes_the_tab(monkeypatch) -> None:
    shell = _Shell()
    sess = _make_session(session_id="win-exit")
    sess.winpty = _wrapper_over(shell)
    registry = {"win-exit": sess}
    monkeypatch.setattr(terminal, "_get_config", lambda _req: {"enabled": True, "max_sessions": 3})
    monkeypatch.setattr(terminal, "_sel", MagicMock())
    try:
        async with TestClient(TestServer(_make_app(registry=registry))) as client:
            async with client.ws_connect("/api/ws/terminal/win-exit") as ws:
                await async_wait_until(
                    lambda: sess.ws is not None and sess.reader_task is not None,
                    describe=lambda: "the socket attaching to the shell",
                )
                reader = sess.reader_task
                shell.exit()
                await ws.send_bytes(b"a")
                # The loop answers a ping only if it outlived the write above.
                await ws.send_str(json.dumps({"type": "ping"}))
                await _recv_control(ws, "pong", timeout=default_timeout())
                assert sess.ws is not None

                shell.end_stream()
                assert await _recv_control(ws, "exit", timeout=default_timeout()) == {
                    "type": "exit",
                    "status": 0,
                }
                closing = await ws.receive(timeout=default_timeout())
                assert closing.type is web.WSMsgType.CLOSE
                assert ws.close_code == terminal._TERMINAL_WS_CLOSE_SHELL_EXITED
                await await_until(reader, what="the terminal reader ending")
    finally:
        shell.end_stream()
        leftover = registry.get("win-exit")
        if leftover is not None:
            await terminal._kill_session(leftover)

    assert "win-exit" not in registry
    assert shell.writes == []
