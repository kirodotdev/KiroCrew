"""What the end-mark tests of the dock terminal's Bash and zsh share: a tab fed by a
script through the real transport, and a tab with this host's real shell."""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from terminal_handler_helpers import _make_app

from kiro_crew.dashboard import terminal_run_output as tro
from kiro_crew.dashboard.handlers import terminal
from kiro_crew.dashboard.handlers.terminal_session import PASTE_OFF, PASTE_ON, _TerminalSession
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import async_wait_until, finished

ID = "c0ffee00" * 4


def _mark(status: int | None = 0, *, id_: str = ID) -> bytes:
    code = b"" if status is None else b"%d" % status
    return b"\x1b]133;D;%s;aid=%s\x07" % (code, id_.encode())


def _shown(script: str) -> bytes:
    """*script* as the shell writes it: ``{0}`` our mark with that status, ``{?}`` with
    none, ``{on}``/``{off}`` the line editor's paste marks."""
    out = b""
    for i, piece in enumerate(script.replace("\n", "\r\n").replace("}", "{").split("{")):
        if i % 2 == 0:
            out += piece.encode()
        elif piece in ("on", "off"):
            out += PASTE_ON if piece == "on" else PASTE_OFF
        elif piece == "?":
            out += _mark(None)
        else:
            out += _mark(int(piece))
    return out


def _instant(monkeypatch) -> None:
    """Every wait is zero, and the shell is in front reading as its paste marks say."""
    monkeypatch.setattr(tro, "platform_compat", SimpleNamespace(IS_POSIX=True))
    for name in ("_POLL_SECONDS", "_SLOW_POLL_SECONDS", "_QUIET_SECONDS", "WATCH_SECONDS"):
        monkeypatch.setattr(tro, name, 0)
    monkeypatch.setattr(tro, "_shell_in_front", lambda sess: True)


async def _tab(sent: str = "", shell: str = "/bin/bash", prompt: str = "me@host:~$ "):
    sess = _TerminalSession("t", 7, proc=SimpleNamespace(pid=UNALLOCATABLE_PID, returncode=None))
    sess.shell, sess.end_mark_token, sess.end_mark_id = shell, "t0k", ID
    sess.shell_ready = sess.end_mark_said = True
    await terminal._record_and_forward_terminal_output(sess, prompt.encode())
    if sent:
        await _send(sess, sent)
    return sess


async def _send(sess: _TerminalSession, text: str) -> None:
    ws = MagicMock()
    sess.ws = ws
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(terminal, "_write_all", lambda *_: None)
        assert await terminal._write_terminal_input(sess, ws, text.encode())
    sess.ws = None


async def _run(sess: _TerminalSession, command: str, monkeypatch) -> tro.RunOutput:
    # A line editor reads whenever the last thing the shell wrote is its prompt.
    monkeypatch.setattr(tro, "_run_editor_open", lambda s: s.scrollback.endswith(b"$ "))
    out = await tro.collect(sess, command=command, wait=0, still_running=lambda _: True)
    assert out is not None
    return out


class _Tab:
    """One terminal tab with a real login shell, through the real WebSocket route."""

    def __init__(self, ws, registry):
        self.ws, self.registry, self.seen = ws, registry, bytearray()

    @property
    def sess(self) -> _TerminalSession:
        return self.registry["t"]

    async def pump(self) -> None:
        async for msg in self.ws:
            if msg.type.name == "BINARY":
                self.seen.extend(msg.data)

    async def run(self, command: str, then: str = "") -> tro.RunOutput:
        await self.ws.send_bytes(command.encode() + b"\n")
        await async_wait_until(lambda: self.sess.run_output_from is not None)
        if then:
            await self.ws.send_bytes(then.encode())
        out = await finished(
            tro.collect(self.sess, command=command, still_running=lambda _: True), command
        )
        assert out is not None
        return out


def _real_tabs(monkeypatch, tmp_path, shell: str, start_file: str, prompt: str, before: str = ""):
    """Opens a tab with *shell*, whose user has *start_file* in an otherwise empty home."""
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"dashboard": {"terminal": {"enabled": True, "shell": shell}}}))
    monkeypatch.setattr(terminal, "config_path", lambda: cfg)
    monkeypatch.setattr(terminal, "_sel", lambda: MagicMock())
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("SHELL", shell)
    monkeypatch.delenv("PROMPT_COMMAND", raising=False)

    @asynccontextmanager
    async def open_tab(profile: str = ""):
        (tmp_path / start_file).write_text(f"{before}PS1='{prompt}'\n{profile}\n")
        registry: dict = {}
        async with TestClient(TestServer(_make_app(registry=registry))) as client:
            async with client.ws_connect("/api/ws/terminal/t") as ws:
                tab = _Tab(ws, registry)
                tab.client = client
                pump = asyncio.create_task(tab.pump())
                try:
                    await async_wait_until(lambda: registry.get("t") and registry["t"].shell_ready)
                    yield tab
                finally:
                    pump.cancel()
                    if (sess := registry.get("t")) is not None:
                        await terminal._kill_session(sess)

    return open_tab
