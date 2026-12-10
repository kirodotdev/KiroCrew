"""The dashboard file readers refuse a process's ``/proc/<pid>`` files.

Those files are a running process's state: ``environ`` is the gateway's whole
environment and ``cmdline`` its argv. Every reader that opens through the shared
open prefix, and the file watch, refuses them as a sensitive path, whichever
spelling or link names them. ``/proc/cpuinfo`` stays readable.
"""

from __future__ import annotations

import asyncio
import os
import threading
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dashboard_owner_helpers import as_owner

from kiro_crew.dashboard import handlers
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = pytest.mark.skipif(
    not os.path.isfile("/proc/self/environ"), reason="needs procfs at /proc"
)

# route -> (handler, refusal status, what the refusal body says)
_ROUTES = {
    "/api/file-read": (handlers.api_file_read, 400, "invalid or forbidden path"),
    "/api/file-raw": (handlers.api_file_raw, 403, "sensitive path blocked"),
    "/api/file-download": (handlers.api_file_download, 403, "sensitive path blocked"),
    "/api/file-stream": (handlers.api_file_stream, 403, "sensitive path blocked"),
    "/api/file-watch": (handlers.api_file_watch, 403, "sensitive path blocked"),
}


@pytest.fixture()
def mock_sel():
    with patch("kiro_crew.sel.sel") as sel:
        sel.return_value = MagicMock()
        yield sel.return_value


@pytest.fixture()
def thread_id():
    """The native id of a thread that stays alive for the test: ``/proc/<tid>`` opens."""
    started, done, ids = threading.Event(), threading.Event(), []

    def run() -> None:
        ids.append(threading.get_native_id())
        started.set()
        done.wait(FALLBACK_TIMEOUT_SECS)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    assert started.wait(FALLBACK_TIMEOUT_SECS)
    yield ids[0]
    done.set()
    thread.join(FALLBACK_TIMEOUT_SECS)


@pytest.fixture()
def link_loop(tmp_path: Path) -> Path:
    """A folder whose ``loop/../d`` names ``/proc/self``: ``loop`` is a link to itself."""
    (tmp_path / "loop").symlink_to("loop")
    (tmp_path / "d").symlink_to("/proc/self")
    return tmp_path


async def _get(route: str, path: str) -> tuple[int, str]:
    app = web.Application()
    app.router.add_get(route, _ROUTES[route][0])
    async with TestClient(TestServer(as_owner(app))) as client:
        async with client.get(route, params={"path": path}) as resp:
            if resp.content_type == "text/event-stream":
                return resp.status, ""  # an admitted watch streams until closed
            return resp.status, (await resp.read()).decode("utf-8", "replace")


@pytest.mark.asyncio
@pytest.mark.parametrize("route", sorted(_ROUTES))
@pytest.mark.parametrize(
    "spelling",
    [
        "/proc/self/environ",
        "/proc/thread-self/environ",
        "/proc/{tid}/environ",
        "{loop}/loop/../d/environ",
        "/proc/self/cmdline",
    ],
)
async def test_every_reader_refuses_a_process_file(
    mock_sel, thread_id: int, link_loop: Path, route: str, spelling: str
) -> None:
    path = spelling.format(tid=thread_id, loop=link_loop)
    assert os.path.isfile(os.path.realpath(path))

    status, body = await _get(route, path)

    assert (status, _ROUTES[route][2] in body) == (_ROUTES[route][1], True)


@pytest.mark.asyncio
async def test_the_watch_ends_when_a_poll_opens_a_process_file(mock_sel, tmp_path: Path) -> None:
    """A link swapped after the check before the stream: each poll checks what it opened."""
    note = tmp_path / "note.txt"
    note.write_text("hello")
    verdicts = iter([False, True])  # the check before the stream, then the first poll
    app = web.Application()
    app.router.add_get("/api/file-watch", handlers.api_file_watch)
    with patch(
        "kiro_crew.dashboard.handlers.files._is_process_file",
        side_effect=lambda fd, path: next(verdicts),
        create=True,
    ):
        async with TestClient(TestServer(as_owner(app))) as client:
            async with client.get("/api/file-watch", params={"path": str(note)}) as resp:
                assert resp.status == 200
                # The first frame, or b"" once the stream has ended.
                body = await asyncio.wait_for(resp.content.readany(), FALLBACK_TIMEOUT_SECS)

    assert body == b""
    outcomes = [c.kwargs.get("outcome") for c in mock_sel.log_tool_invocation.call_args_list]
    assert outcomes[-1] == "denied", outcomes


@pytest.mark.asyncio
async def test_cpuinfo_stays_readable(mock_sel) -> None:
    assert (await _get("/api/file-read", "/proc/cpuinfo"))[0] == 200
