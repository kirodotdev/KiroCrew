"""Serve a file from the descriptor its check opened, never by reopening its name.

A route that checks a resolved path and then hands that path to
``web.FileResponse`` opens the file a second time, following links: a name swapped
for a symlink between the check and that open is served from wherever the link
points. The routes here serve files under the data home, where an agent shell
can write, so the gap is reachable.

:func:`open_checked` opens the final name without following a link
and keeps the descriptor only when it
is a regular file with one name whose real path, read off the descriptor
(``pinned_fs.fd_real_path``), is the path the caller resolved and checked. A
parent swapped for a link after the check lands somewhere else, so its real path
differs and the open is refused. A hard link to a file outside the root is the
same inode under a second name, so it is refused by the one-name rule.

:class:`OpenedFileResponse` then sends that descriptor with what ``FileResponse``
gave these routes: ``ETag``/``Last-Modified`` with the ``304``/``412`` they decide,
one byte range (``206``/``416``), ``HEAD`` and ``Content-Length``. Reads and the
close run off the event loop, on the default executor as ``FileResponse``'s did.
"""

from __future__ import annotations

import asyncio
import os
import stat
from email.utils import formatdate
from pathlib import Path
from typing import IO

from aiohttp import hdrs, web
from aiohttp.abc import AbstractStreamWriter

from kiro_crew import platform_compat
from kiro_crew.dashboard.dist_file_response import _conditional_status, _selected_range
from kiro_crew.pinned_fs import fd_names_path

# Bytes read per hop; ``write`` waits for the client, so one chunk per connection.
_CHUNK_SIZE = 256 * 1024


def open_checked(path: Path, expected_real: Path) -> IO[bytes] | None:
    """*path* opened for reading, or ``None`` when it is not the checked file.

    *expected_real* is the resolved path the caller's containment check approved.
    Blocking (open, ``fstat``, the real-path read): call it with ``asyncio.to_thread``.
    """
    fd = None
    try:
        fd = platform_compat.open_file_no_reparse(path, nonblocking=True, links_only=True)
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1:
            return None
        if not fd_names_path(fd, str(expected_real)):
            return None
        if getattr(os, "O_NONBLOCK", 0):
            os.set_blocking(fd, True)
        fobj = os.fdopen(fd, "rb")
        fd = None  # The file object now owns the descriptor.
        return fobj
    except (OSError, ValueError):
        return None
    finally:
        if fd is not None:
            os.close(fd)


class OpenedFileResponse(web.StreamResponse):
    """Stream an already-open, already-checked file; the response closes it.

    The caller sets ``Content-Type`` in *headers*. If the response is never
    prepared the file object still closes when it is collected.
    """

    def __init__(self, fobj: IO[bytes], *, headers: dict[str, str]) -> None:
        super().__init__(status=200, headers=headers)
        self._fobj = fobj

    async def prepare(self, request: web.BaseRequest) -> AbstractStreamWriter | None:
        if self.prepared:
            return await super().prepare(request)
        try:
            return await self._send(request)
        finally:
            await asyncio.to_thread(self._fobj.close)

    async def _send(self, request: web.BaseRequest) -> AbstractStreamWriter | None:
        st = await asyncio.to_thread(os.fstat, self._fobj.fileno())
        etag = f"{st.st_mtime_ns:x}-{st.st_size:x}"
        self.headers[hdrs.ETAG] = f'"{etag}"'
        self.headers[hdrs.LAST_MODIFIED] = formatdate(st.st_mtime, usegmt=True)
        self.headers[hdrs.ACCEPT_RANGES] = "bytes"
        conditional = _conditional_status(request, etag, st.st_mtime)
        if conditional is not None:
            self.set_status(conditional)
            return await super().prepare(request)
        selected = _selected_range(request, st.st_size, etag, st.st_mtime)
        if selected is None:
            self.headers[hdrs.CONTENT_RANGE] = f"bytes */{st.st_size}"
            self.set_status(416)
            return await super().prepare(request)
        offset, count, partial = selected
        if partial:
            self.set_status(206)
            self.headers[hdrs.CONTENT_RANGE] = f"bytes {offset}-{offset + count - 1}/{st.st_size}"
        self.content_length = count
        writer = await super().prepare(request)
        if request.method != hdrs.METH_HEAD:
            if offset:
                await asyncio.to_thread(self._fobj.seek, offset)
            remaining = count
            while remaining > 0:
                chunk = await asyncio.to_thread(self._fobj.read, min(_CHUNK_SIZE, remaining))
                if not chunk:
                    # Shrank while being sent: the body is shorter than declared,
                    # so this connection cannot carry another response.
                    self.force_close()
                    break
                await self.write(chunk)
                remaining -= len(chunk)
        await self.write_eof()
        return writer
