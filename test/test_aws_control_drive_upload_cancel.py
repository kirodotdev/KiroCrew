"""A cancelled AWS Control drive upload leaves no ``kc-upload-*`` folder.

``_handle_drive_upload`` makes its spool folder and opens its spool file in two
worker-thread hops. Cancelling ``asyncio.to_thread`` does not stop the thread, so an
unshielded cancel inside a hop leaves the folder behind (the ``mkdtemp`` hop), or
runs the ``finally`` rmtree while the thread's file is still open, which Windows
cannot delete (the ``open`` hop). Each case blocks one point with a gate, cancels the
handler task there, releases the gate, and checks the temp dir and the spool handle.
Windows itself does not run here, so the open-hop case asserts the close directly.
"""

from __future__ import annotations

import asyncio
import tempfile
import threading
from unittest import mock

import pytest
from aws_control_routes_helpers import (
    ACCOUNT,
    _consent_ok,
    _drive_found,
    _enabled_owner_env,
    _registered,
    _request,
)

from kiro_crew.apps.builtins.aws_control.backend.routes_parts import drive_writes
from kiro_crew.testing.wait import await_until, default_timeout

_real_mkdtemp = tempfile.mkdtemp
_real_open = open


class _BlockedContent:
    """``request.content`` that yields one chunk, then parks until cancelled."""

    def __init__(self, reading: asyncio.Event):
        self._reading = reading

    async def iter_chunked(self, _size: int):
        yield b"hello"
        self._reading.set()
        await asyncio.Event().wait()


class _Hop:
    """A worker-thread wrapper that signals the loop on entry and waits on a gate."""

    def __init__(self, loop: asyncio.AbstractEventLoop, entered: asyncio.Event):
        self._loop = loop
        self._entered = entered
        self.gate = threading.Event()

    def park(self) -> None:
        self._loop.call_soon_threadsafe(self._entered.set)
        # Bounded (D8): the test releases the gate right after its cancel.
        self.gate.wait(default_timeout())


def _leftovers(root) -> list[str]:
    return sorted(p.name for p in root.iterdir() if p.name.startswith("kc-upload-"))


async def _cancel_at(tmp_path, block: str) -> list:
    """Run the upload, cancel it at *block*, release, and return the files it opened."""
    loop = asyncio.get_running_loop()
    entered = asyncio.Event()
    hop = _Hop(loop, entered)
    opened: list = []

    def mkdtemp(**kwargs):
        if block == "mkdtemp":
            hop.park()
        return _real_mkdtemp(dir=str(tmp_path), **kwargs)

    def spool_open(*args, **kwargs):
        sink = _real_open(*args, **kwargs)
        opened.append(sink)
        if block == "open":
            hop.park()
        return sink

    req = _request(
        "POST",
        f"/drive/{ACCOUNT}/upload?section=drive&key=f.bin",
        match_info={"account": ACCOUNT},
    )
    req._fake_content = _BlockedContent(entered)  # type: ignore[attr-defined]
    p1, p2, p3 = _enabled_owner_env()
    with (
        mock.patch.object(type(req), "content", new=property(lambda s: s._fake_content)),
        p1,
        p2,
        p3,
        _consent_ok(),
        _drive_found(),
        mock.patch.object(drive_writes.tempfile, "mkdtemp", mkdtemp),
        mock.patch.object(drive_writes, "open", spool_open, create=True),
        mock.patch.object(drive_writes.storage_mod, "put_file") as put,
    ):
        handler = _registered()[("POST", "/drive/{account}/upload")]
        task = asyncio.ensure_future(handler(req))  # type: ignore[operator]
        await await_until(entered, what=f"the upload reaching the {block} point")
        task.cancel()
        hop.gate.set()
        with pytest.raises(asyncio.CancelledError):
            await await_until(task, what="the cancelled upload settling")
    put.assert_not_called()
    return opened


@pytest.mark.parametrize("block", ["mkdtemp", "open", "body"])
def test_a_cancelled_upload_leaves_no_spool_folder(tmp_path, block):
    opened = asyncio.run(_cancel_at(tmp_path, block))
    assert _leftovers(tmp_path) == []
    if block != "mkdtemp":
        assert len(opened) == 1
        assert opened[0].closed
