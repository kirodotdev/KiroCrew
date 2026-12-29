"""A Telegram round video message (``video_note``) reaches the Bot as a video.

The Bot API's ``VideoNote`` object carries ``file_id``, ``file_unique_id``,
``length``, ``duration``, an optional ``thumbnail`` and an optional
``file_size``: no ``file_name`` and no ``mime_type`` (unlike ``Voice``, which
carries ``mime_type``). A video note is always an MPEG-4 file. These cases build
the update exactly as Telegram sends it, normalize it through the real
``TelegramClient._build_inbound`` and ``TelegramTransport.receive``, ingest it
through the real ``process_telegram_attachments`` with only the download faked,
and check what the agent is told the file is.
"""

from __future__ import annotations

import os

import pytest

from kiro_crew.messaging.attachments import cleanup
from kiro_crew.telegram.attachments import process_telegram_attachments
from kiro_crew.telegram.client import TelegramClient
from kiro_crew.telegram.transport import TelegramTransport

OWNER = 4242
# The first bytes of an MPEG-4 file (an ``ftyp`` box), as a video note's are.
MP4_BYTES = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"\x00" * 64


def _update(media_key: str, media: dict) -> dict:
    return {
        "message_id": 77,
        "date": 1_700_000_000,
        "chat": {"id": OWNER, "type": "private"},
        "from": {"id": OWNER, "is_bot": False, "first_name": "Ann", "username": "ann_dev"},
        media_key: media,
    }


# Field sets as the Bot API documents them for each object.
VIDEO_NOTE = {
    "file_id": "DQACAgIAAxkBAAIBvideonote",
    "file_unique_id": "AgADvideonote",
    "length": 384,
    "duration": 7,
    "file_size": len(MP4_BYTES),
}
VIDEO_NO_NAME = {
    "file_id": "BAACAgIAAxkBAAIBvideo",
    "file_unique_id": "AgADvideo",
    "width": 640,
    "height": 360,
    "duration": 7,
    "mime_type": "video/mp4",
    "file_size": len(MP4_BYTES),
}


async def _ingest(update: dict):
    """Normalize *update* through the client and transport, then ingest it."""
    inbound = TelegramClient._build_inbound(update)
    seen = []

    async def dispatch(msg):
        seen.append(msg)

    transport = TelegramTransport(
        TelegramClient.__new__(TelegramClient), allowed_user_ids=[OWNER], dispatch=dispatch
    )
    await transport.receive(inbound)
    assert len(seen) == 1, "the attachment-only message must reach the dispatcher"

    downloads: list[str] = []

    class _FakeBotApi:
        async def download_file(self, file_id: str, dest: str) -> None:
            downloads.append(file_id)
            with open(dest, "wb") as fh:
                fh.write(MP4_BYTES)

    result = await process_telegram_attachments(_FakeBotApi(), seen[0].attachments)
    return downloads, result


@pytest.mark.asyncio
async def test_a_video_note_is_described_as_an_mp4_video():
    downloads, result = await _ingest(_update("video_note", dict(VIDEO_NOTE)))
    try:
        assert downloads == [VIDEO_NOTE["file_id"]]
        assert len(result.file_paths) == 1
        blocks = "\n".join(result.text_blocks)
        # On the pin the agent is told "[Attached file: file.bin] / Type: unknown".
        assert "Type: video/mp4" in blocks, blocks
        assert "file.bin" not in blocks, blocks
        assert os.path.splitext(result.file_paths[0])[1] == ".mp4", result.file_paths
    finally:
        cleanup([*result.file_paths, *result.image_paths, *result.audio_paths])


@pytest.mark.asyncio
async def test_a_video_without_a_file_name_keeps_its_type():
    """Control: a ``video`` carries its own mime_type, and already reads as a video."""
    downloads, result = await _ingest(_update("video", dict(VIDEO_NO_NAME)))
    try:
        assert downloads == [VIDEO_NO_NAME["file_id"]]
        blocks = "\n".join(result.text_blocks)
        assert "Type: video/mp4" in blocks, blocks
        assert os.path.splitext(result.file_paths[0])[1] == ".mp4", result.file_paths
    finally:
        cleanup([*result.file_paths, *result.image_paths, *result.audio_paths])


def test_a_sender_supplied_video_note_mime_type_is_kept():
    """A relay or a future Bot API that does send a mime_type is not overridden."""
    note = dict(VIDEO_NOTE, mime_type="video/quicktime")
    inbound = TelegramClient._build_inbound(_update("video_note", note))
    assert [a.get("mime_type") for a in inbound.attachments] == ["video/quicktime"]
