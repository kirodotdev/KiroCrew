"""A staged start for the first-stage tests: a real stage on a real loopback listener.

:func:`opened` opens a :class:`~kiro_crew.dashboard.first_stage.FirstStage` in a home of its
own, with a build of a few files, and asks it as a browser would (:class:`Stage`).
:func:`whole_answers` then runs the real ``start_dashboard`` on it, through the
``test_dashboard_server_startup_coverage`` harness.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import socket
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, NamedTuple

import test_dashboard_server_startup_coverage as harness

from kiro_crew.config import KiroCrewConfig
from kiro_crew.dashboard import first_stage, page_files
from kiro_crew.dashboard import server as srv
from kiro_crew.dashboard.token_auth_tokens import generate_token, owner_mint_extra
from kiro_crew.testing.wait import async_wait_until, finished

OWNER = "local-startup"
SHELL = "<html>the page</html>"
BUILD = {
    "index.html": SHELL,
    "assets/app-1a2b3c4d.js": "app()",
    "vendor/react.mjs": "react()",
    "fonts/face.woff2": "face",
    "sw.js": "worker()",
    "manifest.json": "{}",
}


class Answer(NamedTuple):
    status: int
    headers: dict[str, str]
    #: The cookies it sets, each with what it is set for and without what it holds.
    cookies: tuple[str, ...]
    body: bytes


class Stage:
    """The open stage of a test, and a client on its listener."""

    def __init__(self, stage: first_stage.FirstStage, home: Path) -> None:
        self.stage, self.home = stage, home

    async def ask(
        self,
        path: str,
        *,
        method: str = "GET",
        cookie: str = "",
        headers: dict[str, str] | None = None,
        host: str = "",
        version: str = "1.1",
        body: bytes = b"",
    ) -> Answer:
        """One request on a connection of its own, spelled as given."""
        port = self.stage.served_port
        lines = [f"{method} {path} HTTP/{version}", f"Host: {host or f'localhost:{port}'}"]
        lines += [f"{name}: {value}" for name, value in (headers or {}).items()]
        if cookie:
            lines.append(f"Cookie: {cookie}")
        if body:
            lines.append(f"Content-Length: {len(body)}")
        lines += ["Connection: close", "", ""]
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        try:
            writer.write("\r\n".join(lines).encode() + body)
            await writer.drain()
            said = await finished(reader.read(), f"the answer to {path}")
        finally:
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()
        return _parsed(said)

    def cookie(self, user: str = OWNER, **how: Any) -> str:
        """A signed-in browser's cookie for this listener."""
        how.setdefault("extra", owner_mint_extra())
        token = generate_token(user, session=True, **how)
        return f"mc_token_{self.stage.served_port}={token}"

    async def waits(self, *args: Any, **kwargs: Any) -> asyncio.Task[Answer]:
        """Send a request this stage leaves to the whole application, and see it wait."""
        moved = self.stage.runner._moved
        before = len(moved._waiters)
        asked = asyncio.create_task(self.ask(*args, **kwargs))
        await async_wait_until(lambda: asked.done() or len(moved._waiters) > before)
        assert not asked.done(), asked.result()
        return asked


def _parsed(said: bytes) -> Answer:
    head, _, body = said.partition(b"\r\n\r\n")
    first, *rest = head.decode("latin-1").split("\r\n")
    pairs = [line.split(": ", 1) for line in rest]
    headers = {name.lower(): value for name, value in pairs if name.lower() != "set-cookie"}
    cookies = tuple(_kept_as(value) for name, value in pairs if name.lower() == "set-cookie")
    return Answer(int(first.split()[1]), headers, cookies, body)


def _kept_as(cookie: str) -> str:
    held, *attributes = cookie.split("; ")
    # A lifetime counts down in whole seconds, so it differs between two asks: its name is kept.
    kept = ("Max-Age" if a[:8] == "Max-Age=" and a != "Max-Age=0" else a for a in attributes)
    return "; ".join([held.partition("=")[0], *(a for a in kept if a[:7] != "expires")])


def build_page(tmp_path: Path, monkeypatch: Any) -> Path:
    """A build of the page, in place of the package's own on every path that reads one."""
    dist = tmp_path / "static" / "dist"
    for name, text in BUILD.items():
        (dist / name).parent.mkdir(parents=True, exist_ok=True)
        (dist / name).write_text(text, encoding="utf-8")
    for icon in ("icon-192.png",):
        (dist / icon).write_bytes(b"\x89PNG")
    monkeypatch.setattr(page_files, "_DIST_DIR", dist)
    monkeypatch.setattr(page_files, "_DIST_INDEX", dist / "index.html")
    monkeypatch.setattr(page_files, "_INDEX_HTML_CACHE", None)
    monkeypatch.setattr(srv, "_DIST_DIR", dist)
    return dist


def home_of(tmp_path: Path, monkeypatch: Any) -> Path:
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    # ``_export_reserved_bind_evidence`` writes both past monkeypatch.
    for name in ("KIROCREW_BOUND_PORT", "KIROCREW_BOUND_HOST"):
        monkeypatch.setenv(name, os.environ.get(name, ""))
    return home


@contextlib.asynccontextmanager
async def opened(
    tmp_path: Path,
    monkeypatch: Any,
    *,
    cfg: KiroCrewConfig | None = None,
    port: int | None = 0,
    no_open: bool = True,
    began: float | None = None,
) -> AsyncIterator[Stage]:
    home = home_of(tmp_path, monkeypatch)
    stage = first_stage.FirstStage(
        cfg or KiroCrewConfig(),
        port=port,
        no_open=no_open,
        began=time.monotonic() if began is None else began,
    )
    try:
        await finished(stage.begin(), "the first stage")
        yield Stage(stage, home)
    finally:
        await stage.close()
        await harness._cancel_stray_tasks()


@contextlib.asynccontextmanager
async def whole_answers(at: Stage, monkeypatch: Any, **kwargs: Any) -> AsyncIterator[Any]:
    """Run the rest of the start on *at*'s listener; its dashboard state."""
    if not at.stage._chats_open.is_set():
        await finished(at.stage.open_chats(), "the first chats")
    kwargs.setdefault("dashboard_url", at.stage._cfg.dashboard.url)
    kwargs.setdefault("configured_host", at.stage.configured_host)
    _runner, state, _spies = await finished(
        harness._start_dashboard(
            at.home, monkeypatch, real_listener=True, listener=at.stage, **kwargs
        ),
        "the dashboard start",
    )
    try:
        yield state
    finally:
        await at.stage.runner.cleanup()
        await harness._cancel_stray_tasks()
        harness._release_process_handles(state)


def is_bound(port: int) -> bool:
    with socket.socket() as probe:
        return probe.connect_ex(("127.0.0.1", port)) == 0


def body_of(answer: Answer) -> Any:
    return json.loads(answer.body)
