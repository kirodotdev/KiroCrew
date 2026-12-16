"""A kept channel attachment carries the Windows internet-zone mark (#52052).

Off Windows, ``open("<path>:Zone.Identifier")`` names a sibling file, so the
same read proves the write on every host: an alternate stream on NTFS, a plain
file elsewhere. Both land under ``tmp_path``.
"""

from __future__ import annotations

import asyncio
import builtins
import os
import tempfile

import pytest

from kiro_crew.messaging import attachments
from kiro_crew.messaging.attachments import Attachment, cleanup, ingest_attachments


async def _write(url: str, dest: str) -> None:
    with open(dest, "wb") as fh:
        fh.write(b"placeholder")


def _ingest(name: str, mimetype: str):
    att = Attachment(name=name, mimetype=mimetype, url="https://example.invalid/f")
    return asyncio.run(ingest_attachments([att], download=_write, source="test"))


def _stream(path: str) -> str:
    try:
        with open(f"{path}:Zone.Identifier", encoding="ascii", newline="") as fh:
            return fh.read()
    except FileNotFoundError:
        pytest.fail(f"{path} has no Zone.Identifier stream")


@pytest.fixture
def temp_here(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    return tmp_path


@pytest.mark.parametrize(
    "name,mimetype",
    [
        ("invoice.docm", "application/vnd.ms-word.document.macroEnabled.12"),
        ("setup.exe", "application/octet-stream"),
        ("page.hta", "application/hta"),
        ("clip.mp4", "video/mp4"),
    ],
)
def test_kept_file_is_marked_internet_zone_on_windows(temp_here, monkeypatch, name, mimetype):
    monkeypatch.setattr(attachments, "IS_WINDOWS", True, raising=False)
    result = _ingest(name, mimetype)
    [kept] = result.file_paths
    try:
        assert os.path.splitext(kept)[1] == os.path.splitext(name)[1]
        assert _stream(kept) == "[ZoneTransfer]\r\nZoneId=3\r\n"
        with open(kept, "rb") as fh:
            assert fh.read() == b"placeholder"
    finally:
        cleanup(result.file_paths)


def test_no_mark_written_off_windows(temp_here, monkeypatch):
    monkeypatch.setattr(attachments, "IS_WINDOWS", False, raising=False)
    result = _ingest("setup.exe", "application/octet-stream")
    [kept] = result.file_paths
    try:
        assert not os.path.exists(f"{kept}:Zone.Identifier")
    finally:
        cleanup(result.file_paths)


def test_a_volume_without_streams_still_hands_the_file_over(temp_here, monkeypatch):
    real_open = builtins.open

    def _no_streams(file, *args, **kwargs):
        if str(file).endswith(":Zone.Identifier"):
            raise OSError("streams not supported")
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(attachments, "IS_WINDOWS", True, raising=False)
    monkeypatch.setattr(attachments, "open", _no_streams, raising=False)
    result = _ingest("setup.exe", "application/octet-stream")
    try:
        assert len(result.file_paths) == 1 and result.rejections == []
    finally:
        cleanup(result.file_paths)
