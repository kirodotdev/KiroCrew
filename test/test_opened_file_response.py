"""``OpenedFileResponse`` keeps what ``web.FileResponse`` gave the routes it replaces.

Ranges, validators, ``HEAD`` and the close, on a file opened by ``open_checked``.
The link-swap cases for each route are in ``test_served_file_link_swap.py``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_coro, make_mocked_request

from conftest import requires_symlinks
from kiro_crew import platform_compat
from kiro_crew.dashboard.opened_file_response import OpenedFileResponse, open_checked


def _writer() -> Mock:
    writer = Mock()
    writer.write_headers = make_mocked_coro(None)
    writer.write = make_mocked_coro(None)
    writer.write_eof = make_mocked_coro(None)
    writer.drain = make_mocked_coro(None)
    return writer


def _request(
    path: str, *, method: str = "GET", headers: dict[str, str] | None = None
) -> web.Request:
    return make_mocked_request(method, path, headers=headers, writer=_writer())


async def _served(resp: web.StreamResponse, req: web.Request) -> tuple[int, bytes]:
    await resp.prepare(req)
    writer = req._payload_writer
    body = b"".join(c.args[0] for c in writer.write.call_args_list if c.args)
    return resp.status, body


def _opened(tmp_path: Path, data: bytes) -> Any:
    path = tmp_path / "f.bin"
    path.write_bytes(data)
    fobj = open_checked(path, path.resolve())
    assert fobj is not None
    return fobj


@pytest.mark.asyncio
async def test_a_range_is_answered_206_with_its_bytes(tmp_path: Path) -> None:
    data = bytes(range(64))
    resp = OpenedFileResponse(_opened(tmp_path, data), headers={"Content-Type": "image/png"})
    status, body = await _served(resp, _request("/f", headers={"Range": "bytes=4-7"}))
    assert (status, body) == (206, data[4:8])
    assert resp.headers["Content-Range"] == "bytes 4-7/64"


@pytest.mark.asyncio
async def test_a_range_with_another_tag_gets_the_whole_file(tmp_path: Path) -> None:
    resp = OpenedFileResponse(_opened(tmp_path, b"abcdef"), headers={"Content-Type": "image/png"})
    headers = {"Range": "bytes=2-", "If-Range": '"another"'}
    assert await _served(resp, _request("/f", headers=headers)) == (200, b"abcdef")
    assert "Content-Range" not in resp.headers


@pytest.mark.asyncio
async def test_a_range_past_the_end_is_416(tmp_path: Path) -> None:
    resp = OpenedFileResponse(_opened(tmp_path, b"abc"), headers={"Content-Type": "image/png"})
    status, body = await _served(resp, _request("/f", headers={"Range": "bytes=9-"}))
    assert (status, body) == (416, b"")
    assert resp.headers["Content-Range"] == "bytes */3"


@pytest.mark.asyncio
async def test_a_matching_etag_is_304_without_a_body(tmp_path: Path) -> None:
    first = OpenedFileResponse(_opened(tmp_path, b"abc"), headers={"Content-Type": "image/png"})
    await _served(first, _request("/f"))
    etag = first.headers["ETag"]
    path = tmp_path / "f.bin"
    reopened = open_checked(path, path.resolve())
    assert reopened is not None
    again = OpenedFileResponse(reopened, headers={"Content-Type": "image/png"})
    status, body = await _served(again, _request("/f", headers={"If-None-Match": etag}))
    assert (status, body) == (304, b"")


@pytest.mark.asyncio
async def test_head_sends_the_length_without_a_body(tmp_path: Path) -> None:
    resp = OpenedFileResponse(_opened(tmp_path, b"abcdef"), headers={"Content-Type": "image/png"})
    req = _request("/f", method="HEAD")
    status, body = await _served(resp, req)
    assert (status, body) == (200, b"")
    assert resp.headers["Content-Length"] == "6"


@pytest.mark.asyncio
async def test_the_response_closes_the_file(tmp_path: Path) -> None:
    fobj = _opened(tmp_path, b"abc")
    await _served(OpenedFileResponse(fobj, headers={"Content-Type": "image/png"}), _request("/f"))
    assert fobj.closed


@requires_symlinks
def test_open_checked_refuses_a_link_at_the_name(tmp_path: Path) -> None:
    target = tmp_path / "target.bin"
    target.write_bytes(b"x")
    link = tmp_path / "link.bin"
    link.symlink_to(target)
    assert open_checked(link, target.resolve()) is None


def test_open_checked_refuses_a_file_that_is_not_the_checked_path(tmp_path: Path) -> None:
    (tmp_path / "a.bin").write_bytes(b"a")
    (tmp_path / "b.bin").write_bytes(b"b")
    assert open_checked(tmp_path / "a.bin", (tmp_path / "b.bin").resolve()) is None


def test_open_checked_allows_non_link_reparse_tags(tmp_path: Path) -> None:
    with patch.object(
        platform_compat, "open_file_no_reparse", wraps=platform_compat.open_file_no_reparse
    ) as opener:
        with _opened(tmp_path, b"abc") as fobj:
            assert fobj.read() == b"abc"
    opener.assert_called_once_with(tmp_path / "f.bin", nonblocking=True, links_only=True)


def test_open_checked_refuses_a_missing_name(tmp_path: Path) -> None:
    assert open_checked(tmp_path / "gone.bin", tmp_path / "gone.bin") is None
