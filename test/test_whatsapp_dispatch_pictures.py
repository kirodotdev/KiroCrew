"""A picture someone sends on WhatsApp is kept with the session, so its row outlives the turn.

The real transport ``receive`` ingests the picture (only the media download is
faked, returning a real PNG) and hands it to the real dispatcher, whose turn runs
on the dispatcher tests' fakes and writes to a real ``ConversationLog``.
"""

from __future__ import annotations

import base64

import pytest
from image_destination_helpers import md_image_dest
from test_whatsapp_dispatch import _make
from test_whatsapp_transport import OWN_JID, FakeClient, event

from kiro_crew.whatsapp.transport import WhatsAppTransport

#: A real 2x2 PNG: the shared ingest sniffs an image's leading bytes.
_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAAEElEQVR4nGP8zwACTGCSAQANHQEDgslx/wAAAABJRU5ErkJggg=="
)


class _MediaClient(FakeClient):
    async def download_media(self, _message: object) -> bytes:
        return _PNG

    async def react(self, *_a: object) -> str:
        return ""

    async def send_text(self, jid: str, text: str, on_sent=None, *, rendered: bool = False):
        # The reply goes out through ``send_rendered``, which passes ``rendered``.
        return await super().send_text(jid, text, on_sent)


@pytest.mark.asyncio
async def test_a_picture_row_names_a_copy_kept_with_the_session(tmp_path, monkeypatch):
    """The user row names a stored copy, not the temp file the turn deletes."""
    from kiro_crew.chat_attachments import attachments_dir
    from kiro_crew.history import ConversationLog

    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    d, _client, _sessions, _transport = _make()
    d.transport = WhatsAppTransport(_MediaClient(), d.handle_message)
    log = ConversationLog(base_dir=tmp_path / "sessions")
    d.conv_log = log
    picture = event(chat=OWN_JID, sender=OWN_JID, from_me=True, text="look", image=True)
    picture.Message.imageMessage.mimetype = "image/png"
    picture.Message.imageMessage.fileLength = len(_PNG)

    await d.transport.receive(picture)

    key = d._session_key(OWN_JID)
    path = log._path(key)
    user_text = next(r["content"] for r in log.read_messages(key) if r.get("role") == "user")
    store = attachments_dir(path.parent, path.stem)
    assert store.is_dir(), user_text
    (stored,) = store.iterdir()
    assert user_text.splitlines() == ["look", f"![image]({md_image_dest(stored)})"], user_text
