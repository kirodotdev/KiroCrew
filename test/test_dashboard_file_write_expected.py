"""/api/file-write refuses a save whose ``expected`` text differs from the disk."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dashboard_owner_helpers import as_owner

from kiro_crew.dashboard.handlers import api_file_write

OPENED = "opened\r\ntext é\n"


@pytest.fixture
def opened(tmp_path):
    """A file as the editor read it, under a tmp_path treated as $HOME."""
    f = tmp_path / "notes.md"
    f.write_bytes(OPENED.encode())
    with (
        patch("kiro_crew.sel.sel", return_value=MagicMock()),
        patch("os.path.expanduser", side_effect=lambda p: p.replace("~", str(tmp_path))),
        patch("pathlib.Path.home", return_value=tmp_path),
    ):
        yield f


async def _save(f, on_disk: bytes, **extra) -> int:
    f.write_bytes(on_disk)
    app = web.Application()
    app.router.add_post("/api/file-write", api_file_write)
    async with TestClient(TestServer(as_owner(app))) as client:
        body = {"path": str(f), "content": "mine", **extra}
        resp = await client.post("/api/file-write", json=body)
        if resp.status == 409:
            assert (await resp.json())["code"] == "file_changed"
        return resp.status


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "on_disk, extra, status",
    [
        (OPENED.encode(), {"expected": OPENED}, 200),
        # The browser's text decode drops a leading BOM from the tab's baseline.
        (b"\xef\xbb\xbf" + OPENED.encode(), {"expected": OPENED}, 200),
        # A new length, a same-length edit and a line-ending change.
        (b"agent wrote this", {"expected": OPENED}, 409),
        ("opened\r\ntext è\n".encode(), {"expected": OPENED}, 409),
        (b"opened\ntext \xc3\xa9\n", {"expected": OPENED}, 409),
        # An older client, or an explicit overwrite, sends no baseline.
        (b"agent wrote this", {}, 200),
        (OPENED.encode(), {"expected": 3}, 400),
        # A lone surrogate has no UTF-8 form, even against its surrogatepass bytes.
        (OPENED.encode(), {"expected": "\ud800"}, 409),
        (b"\xed\xa0\x80", {"expected": "\ud800"}, 409),
        # An empty file.
        (b"", {"expected": ""}, 200),
    ],
)
async def test_save_checks_the_baseline(opened, on_disk, extra, status):
    assert await _save(opened, on_disk, **extra) == status
    assert opened.read_bytes() == (b"mine" if status == 200 else on_disk)


@pytest.mark.parametrize("on_disk, holds", [(OPENED, True), ("other", False)])
def test_holds_text_by_name(opened, on_disk, holds):
    """The branch with no pinned descriptor (Windows) reads the file by name."""
    from kiro_crew.dashboard.handlers.files import _holds_text

    opened.write_bytes(on_disk.encode())
    assert _holds_text(str(opened), None, opened.stat().st_size, OPENED) is holds
