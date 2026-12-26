"""Telegram inbound attachment support — unit tests.

Covers:
- Client ``_dispatch`` extraction of photos, documents, audio, voice, video
- ``TelegramInbound.attachments`` population and ``caption`` fallback
- ``telegram/attachments.py`` — ``_to_attachment`` mapping + ``process_telegram_attachments``
- ``transport.receive()`` accepting attachment-only messages
- Capability flag ``files_inbound=True``
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from image_destination_helpers import md_image_dest
from telegram_helpers import _drop_live_config_snapshot  # noqa: F401
from telegram_helpers import _dispatcher

from kiro_crew.config import live
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.messaging.attachments import cleanup
from kiro_crew.messaging.transport import InboundMessage
from kiro_crew.telegram.attachments import (
    _to_attachment,
    append_attachment_context,
    process_telegram_attachments,
)
from kiro_crew.telegram.client import TelegramClient, TelegramInbound
from kiro_crew.telegram.transport import TELEGRAM_CAPABILITIES

# ── Capability declaration ─────────────────────────────────────────────────────


class TestCapabilityFlag:
    def test_files_inbound_enabled(self):
        assert TELEGRAM_CAPABILITIES.files_inbound is True

    def test_files_outbound_enabled(self):
        # Flipped in the same change that added the multipart upload path; the
        # declaration and the path move together. Which upload methods exist and
        # what the ceilings are is pinned in test_telegram_parity.py.
        assert TELEGRAM_CAPABILITIES.files_outbound is True


# ── Client _dispatch extracts attachments from Telegram updates ────────────────


class TestDispatchExtraction:
    """Test that _dispatch populates TelegramInbound.attachments correctly."""

    def _make_client(self) -> tuple[TelegramClient, list[TelegramInbound]]:
        """Build a client that captures dispatched inbound messages."""
        received: list[TelegramInbound] = []

        async def on_message(inbound: TelegramInbound) -> None:
            received.append(inbound)

        # The REAL constructor — see the note in test_telegram_album.py: a double
        # assembled from `__new__` breaks on every field the client gains, and the
        # failure reads as a production AttributeError rather than a test problem.
        client = TelegramClient(token="t:1")
        client._on_message = on_message
        return client, received

    def _run(self, client: TelegramClient, update: dict) -> None:
        """Dispatch one update and drain the created task."""
        async def _go():
            client._dispatch(update)
            tasks = list(client._handler_tasks)
            if tasks:
                await asyncio.gather(*tasks)
        asyncio.run(_go())

    def _base_update(self, **media: Any) -> dict:
        return {
            "message": {
                "message_id": 1,
                "chat": {"id": 100, "type": "private"},
                "from": {"id": 42, "username": "testuser"},
                **media,
            }
        }

    def test_photo_extracts_largest(self):
        client, received = self._make_client()
        update = self._base_update(
            caption="look at this",
            photo=[
                {"file_id": "small", "file_unique_id": "s1", "width": 90, "height": 90, "file_size": 1000},
                {"file_id": "medium", "file_unique_id": "m1", "width": 320, "height": 320, "file_size": 5000},
                {"file_id": "large", "file_unique_id": "l1", "width": 800, "height": 800, "file_size": 50000},
            ],
        )
        self._run(client, update)
        assert len(received) == 1
        inbound = received[0]
        assert inbound.text == "look at this"
        assert len(inbound.attachments) == 1
        assert inbound.attachments[0]["file_id"] == "large"
        assert inbound.attachments[0]["mime_type"] == "image/jpeg"
        assert inbound.attachments[0]["file_name"] == "photo.jpg"

    def test_document_extracted(self):
        client, received = self._make_client()
        update = self._base_update(
            text="here's the doc",
            document={
                "file_id": "doc1",
                "file_unique_id": "d1",
                "file_name": "report.pdf",
                "mime_type": "application/pdf",
                "file_size": 100000,
            },
        )
        self._run(client, update)
        assert len(received) == 1
        assert len(received[0].attachments) == 1
        assert received[0].attachments[0]["file_name"] == "report.pdf"

    def test_voice_extracted(self):
        client, received = self._make_client()
        update = self._base_update(
            voice={
                "file_id": "voice1",
                "file_unique_id": "v1",
                "mime_type": "audio/ogg",
                "file_size": 8000,
                "duration": 5,
            },
        )
        self._run(client, update)
        assert len(received) == 1
        # No text or caption → text is empty, but attachment is present
        assert received[0].text == ""
        assert len(received[0].attachments) == 1
        assert received[0].attachments[0]["mime_type"] == "audio/ogg"

    def test_caption_used_when_no_text(self):
        client, received = self._make_client()
        update = self._base_update(
            caption="my caption",
            document={"file_id": "f1", "file_unique_id": "u1", "file_name": "x.txt", "mime_type": "text/plain"},
        )
        self._run(client, update)
        assert received[0].text == "my caption"

    def test_sticker_not_extracted(self):
        client, received = self._make_client()
        update = self._base_update(
            sticker={"file_id": "stk1", "file_unique_id": "s1", "type": "regular"},
        )
        self._run(client, update)
        assert len(received) == 1
        # Sticker-only → no text AND no attachments
        assert received[0].text == ""
        assert received[0].attachments == []

    def test_video_extracted(self):
        client, received = self._make_client()
        update = self._base_update(
            caption="check this",
            video={
                "file_id": "vid1",
                "file_unique_id": "v1",
                "mime_type": "video/mp4",
                "file_size": 500000,
            },
        )
        self._run(client, update)
        assert len(received) == 1
        assert received[0].text == "check this"
        assert len(received[0].attachments) == 1
        assert received[0].attachments[0]["mime_type"] == "video/mp4"

    def test_gif_is_taken_once_as_the_animation(self):
        """The Bot API sets ``document`` beside ``animation`` for one GIF.

        Both describe the same file, so reading both downloads it twice and
        hands the agent the same file twice in one turn.
        """
        client, received = self._make_client()
        gif = {
            "file_id": "gif1",
            "file_unique_id": "g1",
            "file_name": "funny.gif.mp4",
            "mime_type": "video/mp4",
            "file_size": 20000,
        }
        update = self._base_update(caption="lol", animation=dict(gif), document=dict(gif))
        self._run(client, update)
        assert len(received) == 1
        assert [a["file_unique_id"] for a in received[0].attachments] == ["g1"]

    def test_document_without_animation_is_still_taken(self):
        client, received = self._make_client()
        update = self._base_update(
            document={"file_id": "d1", "file_unique_id": "u1", "file_name": "a.gif"},
        )
        self._run(client, update)
        assert [a["file_unique_id"] for a in received[0].attachments] == ["u1"]


# ── _to_attachment normalization ───────────────────────────────────────────────


class TestToAttachment:
    def test_maps_photo(self):
        raw = {
            "file_id": "abc123",
            "file_unique_id": "u1",
            "file_name": "photo.jpg",
            "mime_type": "image/jpeg",
            "file_size": 50000,
        }
        att = _to_attachment(raw)
        assert att.name == "photo.jpg"
        assert att.mimetype == "image/jpeg"
        assert att.size == 50000
        assert att.url == "abc123"  # file_id is the "url" for Telegram
        assert att.suffix_hint == "jpg"

    def test_maps_document_with_no_name(self):
        raw = {"file_id": "x", "file_unique_id": "u", "mime_type": "application/pdf"}
        att = _to_attachment(raw)
        # The synthesized fallback carries the mime-derived extension, so the
        # downloaded temp file is named for what it actually is -- doc_parser and
        # the transcription backend both key off the suffix.
        assert att.name == "file.pdf"
        assert att.mimetype == "application/pdf"

    def test_voice_without_file_name_gets_a_real_audio_suffix(self):
        """Voice/video notes carry no file_name -- the suffix must come from mime.

        A literal fallback produced a ".file" temp path, and the transcription
        backend keys off the extension, so the memo was downloaded and then
        rejected as an unknown format. Assert the SUFFIX the ingestion layer will
        actually put on the temp file, not just the synthesized name.
        """
        from kiro_crew.messaging.attachments import safe_suffix

        cases = {
            "audio/ogg": ".ogg",      # Telegram voice notes
            "video/mp4": ".mp4",      # video_note
            "audio/mpeg": ".mp3",
        }
        for mime, want in cases.items():
            att = _to_attachment(
                {"file_id": "x", "file_unique_id": "u", "mime_type": mime, "file_size": 10}
            )
            got = safe_suffix(att.suffix_hint or att.name.rsplit(".", 1)[-1])
            assert got == want, f"{mime}: temp file would be {got}, expected {want}"

    def test_unknown_mime_without_file_name_falls_back_to_bin(self):
        att = _to_attachment({"file_id": "x", "file_unique_id": "u"})
        assert att.name.endswith(".bin")

    def test_non_dict_returns_unknown(self):
        att = _to_attachment("not a dict")
        assert att.name == "unknown"

    def test_missing_size_defaults_zero(self):
        raw = {"file_id": "x", "file_unique_id": "u", "file_name": "a.txt", "mime_type": "text/plain"}
        att = _to_attachment(raw)
        assert att.size == 0


# ── process_telegram_attachments ───────────────────────────────────────────────


class TestProcessTelegramAttachments:
    @pytest.mark.asyncio
    async def test_image_downloaded(self):
        """An image attachment is downloaded and its path returned."""
        png_header = b"\x89PNG\r\n\x1a\n" + b"\x00" * 100
        client = MagicMock()

        async def fake_download(file_id: str, dest: str) -> None:
            with open(dest, "wb") as f:
                f.write(png_header)

        client.download_file = AsyncMock(side_effect=fake_download)

        attachments = [
            {
                "file_id": "photo_abc",
                "file_unique_id": "u1",
                "file_name": "photo.jpg",
                "mime_type": "image/jpeg",
                "file_size": len(png_header),
            }
        ]
        result = await process_telegram_attachments(client, attachments)
        assert len(result.image_paths) == 1
        assert os.path.exists(result.image_paths[0])
        for p in result.temp_paths:
            os.unlink(p)

    @pytest.mark.asyncio
    async def test_document_extracted(self):
        """A text document is read and injected as a text block."""
        client = MagicMock()

        async def fake_download(file_id: str, dest: str) -> None:
            with open(dest, "w") as f:
                f.write("hello world")

        client.download_file = AsyncMock(side_effect=fake_download)

        attachments = [
            {
                "file_id": "doc1",
                "file_unique_id": "u2",
                "file_name": "notes.txt",
                "mime_type": "text/plain",
                "file_size": 11,
            }
        ]
        result = await process_telegram_attachments(client, attachments)
        assert len(result.text_blocks) == 1
        assert "hello world" in result.text_blocks[0]
        assert result.image_paths == []

    @pytest.mark.asyncio
    async def test_video_preserved_as_opaque_file(self):
        """Video bytes are available to agent tools until caller cleanup."""
        payload = b"\x00\x00\x00\x18ftypmp42telegram video"
        client = MagicMock()

        async def fake_download(file_id: str, dest: str) -> None:
            with open(dest, "wb") as f:
                f.write(payload)

        client.download_file = AsyncMock(side_effect=fake_download)
        attachments = [
            {
                "file_id": "vid1",
                "file_unique_id": "u3",
                "file_name": "clip.mp4",
                "mime_type": "video/mp4",
                "file_size": len(payload),
            }
        ]
        result = await process_telegram_attachments(client, attachments)
        assert len(result.file_paths) == 1
        with open(result.file_paths[0], "rb") as f:
            assert f.read() == payload
        assert "[Attached file: clip.mp4]" in result.text_blocks[0]
        client.download_file.assert_awaited_once()
        cleanup(result.temp_paths)
        assert not any(os.path.exists(p) for p in result.temp_paths)

    @pytest.mark.asyncio
    async def test_voice_transcribed_when_available(self):
        """Voice attachments trigger transcription when STT is available."""
        ogg_data = b"OggS" + b"\x00" * 100  # fake OGG header
        client = MagicMock()

        async def fake_download(file_id: str, dest: str) -> None:
            with open(dest, "wb") as f:
                f.write(ogg_data)

        client.download_file = AsyncMock(side_effect=fake_download)

        attachments = [
            {
                "file_id": "voice1",
                "file_unique_id": "u4",
                "file_name": "file",
                "mime_type": "audio/ogg",
                "file_size": len(ogg_data),
            }
        ]
        with (
            patch("kiro_crew.transcribe.is_available", return_value=True),
            patch("kiro_crew.transcribe.batch_duration_cap_secs", return_value=None),
            patch("kiro_crew.transcribe.transcribe_audio", return_value="hello from voice"),
        ):
            result = await process_telegram_attachments(client, attachments)

        assert len(result.text_blocks) == 1
        assert "hello from voice" in result.text_blocks[0]
        assert "transcription" in result.text_blocks[0].lower()
        # ingest_attachments transfers ownership of the downloaded audio to the
        # caller (it stays in result.audio_paths for transcription), so the test
        # must delete it or every run leaves an orphan in TMPDIR.
        assert result.temp_paths, "the audio file should still be caller-owned"
        cleanup(result.temp_paths)
        assert not any(os.path.exists(p) for p in result.temp_paths)

    @pytest.mark.asyncio
    async def test_voice_rejected_when_stt_unavailable(self):
        """Voice attachments produce a rejection when STT is not available."""
        ogg_data = b"OggS" + b"\x00" * 100
        client = MagicMock()

        async def fake_download(file_id: str, dest: str) -> None:
            with open(dest, "wb") as f:
                f.write(ogg_data)

        client.download_file = AsyncMock(side_effect=fake_download)

        attachments = [
            {
                "file_id": "voice2",
                "file_unique_id": "u5",
                "file_name": "file",
                "mime_type": "audio/ogg",
                "file_size": len(ogg_data),
            }
        ]
        with patch("kiro_crew.transcribe.is_available", return_value=False):
            result = await process_telegram_attachments(client, attachments)

        assert len(result.rejections) == 1
        assert "unavailable" in result.rejections[0].lower()
        # Caller-owned even on the unavailable path: the file was downloaded
        # before the STT check, so it must still be cleaned up.
        assert result.temp_paths, "the audio file should still be caller-owned"
        cleanup(result.temp_paths)
        assert not any(os.path.exists(p) for p in result.temp_paths)


# ── append_attachment_context re-export ────────────────────────────────────────


class TestReExport:
    def test_telegram_exports_shared_function(self):
        from kiro_crew.messaging.attachments import append_attachment_context as shared_fn

        assert append_attachment_context is shared_fn

    def test_transcription_block_is_shared_not_duplicated(self):
        """Both channel adapters must call the SHARED transcription helper.

        Design Review flagged that Telegram's transcription block was a
        byte-for-byte copy of Discord's, so the transcript wording and the
        STT-unavailable handling could drift between channels. Guard the fix at
        the source level: neither adapter may re-implement the loop, and both
        must delegate to ``transcribe_audio_attachments``.
        """
        import inspect

        from kiro_crew.discord import attachments as discord_att
        from kiro_crew.telegram import attachments as tg_att

        cases = (
            (discord_att, discord_att.process_discord_attachments),
            (tg_att, tg_att.process_telegram_attachments),
        )
        for mod, fn in cases:
            # Scope the delegation check to the FUNCTION BODY, not the module:
            # the module always mentions the helper on its import line, so a
            # module-level substring check passes even when the call site is
            # gone (verified by mutation -- it did).
            fn_src = inspect.getsource(fn)
            assert (
                "transcribe_audio_attachments" in fn_src
            ), f"{mod.__name__}: the helper must be CALLED, not merely imported"
            # And the duplicated implementation's tell-tale strings must be
            # absent from the whole module.
            mod_src = inspect.getsource(mod)
            assert (
                "[End of transcription]" not in mod_src
            ), f"{mod.__name__} still inlines the transcript block"
            assert (
                "stt_available" not in mod_src
            ), f"{mod.__name__} still does its own STT-availability check"


# ── telegram.max_text_inject_kb ────────────────────────────────────────────────


class TestTextInjectLimit:
    @pytest.mark.parametrize(
        ("section", "kept_chars", "tail"),
        [
            ({}, 50 * 1024, "\n[… truncated: 51200 of 81920 characters of text shown]"),
            ({"max_text_inject_kb": 100}, 80 * 1024, ""),
            ({"max_text_inject_kb": 0}, 1024, "\n[… truncated: 1024 of 81920 characters of text shown]"),
        ],
        ids=["unset-keeps-50-kib", "set-to-100-kib", "zero-raised-to-1-kib"],
    )
    def test_the_key_sets_how_much_of_a_text_file_reaches_the_prompt(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, section, kept_chars, tail
    ) -> None:
        """An 80 KiB CSV is cut at 50 KiB by default, whole at 100, and at the 1 KiB floor for 0.

        A cut names the file that carries the whole text, after the marker."""
        body = ("2026-01-02,BUY,12.50\n" * 4000)[: 80 * 1024]
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        (tmp_path / "config.json").write_text(json.dumps({"telegram": section}), encoding="utf-8")
        d, cli, _sess = _dispatcher({7})
        live.reset_for_tests()
        live.watch().prime(KiroCrewConfig.load())

        async def _download(file_id: str, dest: str) -> None:
            Path(dest).write_text(body, encoding="utf-8")

        cli.download_file = AsyncMock(side_effect=_download)  # type: ignore[attr-defined]
        csv = {
            "file_id": "f1",
            "file_name": "tx.csv",
            "mime_type": "text/csv",
            "file_size": len(body),
        }
        asyncio.run(
            d.handle_message(
                InboundMessage(
                    channel_type="telegram",
                    user_id="7",
                    conversation_id="7",
                    text="totals?",
                    attachments=[csv],
                )
            )
        )

        prompt = d.ctx_builder.build_calls[-1]["text"]  # type: ignore[attr-defined]
        injected = prompt.split("[File: tx.csv]\n", 1)[1].split("\n[End of file]", 1)[0]
        inline, note, _ = injected.partition("\n[Its whole text is in ")
        assert inline == body[:kept_chars] + tail
        assert bool(note) == bool(tail)


# ── a picture outlives its turn ────────────────────────────────────────────────


class TestAPictureOutlivesTheTurn:
    @staticmethod
    def _photo_turn(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, log: Any
    ) -> tuple[Path, str, list[str], list[str]]:
        """Run one Telegram turn for a photo captioned "look" into *log*.

        Returns the transcript path, its user row ("" when none was written), the
        texts handed to the live dashboard window, and the downloaded temp paths.
        """
        from kiro_crew.dashboard import channel_slots

        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        (tmp_path / "config.json").write_text("{}", encoding="utf-8")
        d, cli, _sess = _dispatcher({7})
        live.reset_for_tests()
        live.watch().prime(KiroCrewConfig.load())
        d.conv_log = log
        downloaded: list[str] = []

        async def _download(file_id: str, dest: str) -> None:
            Path(dest).write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)
            downloaded.append(dest)

        cli.download_file = AsyncMock(side_effect=_download)  # type: ignore[attr-defined]
        projected: list[str] = []
        monkeypatch.setattr(
            channel_slots,
            "project_channel_turn_live",
            lambda _state, _key, user_text, *_a, **_k: projected.append(user_text),
        )
        photo = {"file_id": "p1", "file_name": "photo.jpg", "mime_type": "image/jpeg"}

        asyncio.run(
            d.handle_message(
                InboundMessage(
                    channel_type="telegram",
                    user_id="7",
                    conversation_id="7",
                    text="look",
                    attachments=[photo],
                )
            )
        )

        path = log._path(d._session_key(("direct", "7")))
        lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
        rows = [json.loads(line) for line in lines]
        user_text = next((row["content"] for row in rows if row.get("role") == "user"), "")
        return path, user_text, projected, downloaded

    def test_the_row_and_the_live_window_name_a_copy_kept_with_the_session(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The user row names a stored copy, not the temp file the turn deletes.

        The live dashboard window is handed the same text, because it rewrites the
        row from its own copy on every flush.
        """
        from kiro_crew.chat_attachments import attachments_dir
        from kiro_crew.history import ConversationLog

        log = ConversationLog(base_dir=tmp_path / "sessions")
        path, user_text, projected, downloaded = self._photo_turn(tmp_path, monkeypatch, log)

        store = attachments_dir(path.parent, path.stem)
        assert store.is_dir(), user_text
        (stored,) = store.iterdir()
        stored_dest = str(stored).replace(os.sep, "/")
        assert user_text.splitlines() == ["look", f"![image]({md_image_dest(stored_dest)})"]
        assert projected == [user_text]
        assert not os.path.exists(downloaded[0])

    def test_a_store_that_fails_still_writes_the_row(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Both writers get the text as it came in, so the turn is not lost."""
        from kiro_crew.history import ConversationLog, HistoryLockTimeout

        log = ConversationLog(base_dir=tmp_path / "sessions")

        def _timeout(*_a: Any) -> str:
            raise HistoryLockTimeout("held")

        monkeypatch.setattr(log, "store_ingested_images", _timeout)
        _path, user_text, projected, _downloaded = self._photo_turn(tmp_path, monkeypatch, log)

        assert projected == [user_text]
        assert user_text.startswith("look\n") and "until this turn ends" in user_text
