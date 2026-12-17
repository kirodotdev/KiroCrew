"""Telegram: a captionless photo, file or voice note queued mid-turn is named in its receipt.

A message with attachments never takes the steer path (``steer`` carries text only),
so every photo, document or voice note sent while a turn runs is queued and gets the
"⏳ Queued (N): …" receipt, which later flips to "▶ Now answering (N): …" or, after
``/stop``, to "🛑 Cancelled (N): …". Telegram stores and passes each message's own
text, which is empty for a captionless file; the receipt shows
``ATTACHMENT_PLACEHOLDER`` for it in every one of those states.
"""

from __future__ import annotations

import asyncio
from typing import Any

from telegram_helpers import _drop_live_config_snapshot  # noqa: F401
from telegram_helpers import _dispatcher, _prime_live

from kiro_crew.messaging.queue_receipt import ATTACHMENT_PLACEHOLDER
from kiro_crew.telegram.transport import TelegramInboundMessage

_KEY = "telegram:kirocrew:direct:7"
_VOICE = {"file_id": "v1", "file_name": "voice.ogg", "mime_type": "audio/ogg"}
_PHOTO = {"file_id": "p1", "file_name": "photo.jpg", "mime_type": "image/jpeg"}


def _dm(text: str, attachments: list[dict] | None = None, mid: int = 40) -> TelegramInboundMessage:
    return TelegramInboundMessage(
        channel_type="telegram",
        user_id="7",
        conversation_id="7",
        text=text,
        message_id=mid,
        attachments=list(attachments or []),
        person_origin=True,
    )


def _queue(d: Any, sess: Any, *msgs: TelegramInboundMessage, mode: str = "steer") -> None:
    """Send *msgs* while a turn runs. The default ``steer`` mode still queues a file;
    a burst that mixes in plain text uses ``queue`` so the text queues beside it."""
    d.cfg.messaging.queue_mode = mode
    _prime_live(d.cfg)

    async def _go() -> None:
        sess._busy = True  # a turn is running
        for msg in msgs:
            await d.handle_message(msg)

    asyncio.run(_go())
    assert len(sess.queued) == len(msgs), "precondition: every message was queued"


def _drain_without_running(d: Any, sess: Any, seen: list[Any] | None = None) -> None:
    """Drain the queue, recording each replayed message in *seen* instead of running it."""

    async def _spy(msg: Any, **kw: Any) -> None:
        if seen is not None:
            seen.append(msg)

    async def _go() -> None:
        sess._busy = False
        d.handle_message = _spy
        await d._drain_queue(_KEY)

    asyncio.run(_go())


class TestAQueuedAttachmentIsNamedInItsReceipt:
    def test_a_voice_note_queued_mid_turn_shows_the_placeholder(self) -> None:
        d, cli, sess = _dispatcher({7})
        _queue(d, sess, _dm("", [_VOICE]))
        receipts = [t for t, _ in cli.sent if "Queued" in t]
        assert receipts == [f"⏳ Queued (1): “{ATTACHMENT_PLACEHOLDER}”"], receipts

    def test_a_burst_of_three_photos_names_each_one(self) -> None:
        d, cli, sess = _dispatcher({7})
        photos = [_dm("", [_PHOTO], mid=40 + i) for i in range(3)]
        _queue(d, sess, *photos, mode="queue")
        _drain_without_running(d, sess)
        label = f"“{ATTACHMENT_PLACEHOLDER}”"
        flips = [t for _mid, t, _ in cli.edits if "Now answering" in t]
        assert len(flips) == 1, flips
        assert flips[0].endswith(f"(3): {label} · {label} · {label}"), flips

    def test_a_grown_receipt_names_the_photo_beside_the_text(self) -> None:
        d, cli, sess = _dispatcher({7})
        _queue(d, sess, _dm("", [_PHOTO], mid=40), _dm("what is in it?", mid=41), mode="queue")
        grows = [t for _mid, t, _ in cli.edits if "Queued" in t]
        assert grows[-1] == f"⏳ Queued (2): “{ATTACHMENT_PLACEHOLDER}” · “what is in it?”"

    def test_the_now_answering_flip_names_the_photo(self) -> None:
        d, cli, sess = _dispatcher({7})
        _queue(d, sess, _dm("", [_PHOTO], mid=40), _dm("what is in it?", mid=41), mode="queue")
        _drain_without_running(d, sess)
        flips = [t for _mid, t, _ in cli.edits if "Now answering" in t]
        assert flips == [
            f"▶️ Now answering (2): “{ATTACHMENT_PLACEHOLDER}” · “what is in it?”"
        ], flips

    def test_a_stopped_photo_is_named_in_the_cancelled_record(self) -> None:
        d, cli, sess = _dispatcher({7})
        _queue(d, sess, _dm("", [_PHOTO]))

        async def _stop() -> None:
            await d.handle_message(_dm("/stop", mid=41))

        asyncio.run(_stop())
        cancelled = [t for _mid, t, _ in cli.edits if "Cancelled" in t]
        assert cancelled == [f"🛑 Cancelled (1): “{ATTACHMENT_PLACEHOLDER}”"], cancelled

    # Controls: hold on the pinned commit and must keep holding.

    def test_a_captioned_photo_shows_its_caption(self) -> None:
        d, cli, sess = _dispatcher({7})
        _queue(d, sess, _dm("the chart", [_PHOTO]))
        assert [t for t, _ in cli.sent if "Queued" in t] == ["⏳ Queued (1): “the chart”"]

    def test_the_drained_turn_still_carries_no_placeholder_text(self) -> None:
        """The placeholder is display only: the replayed turn's text is the user's own."""
        d, _cli, sess = _dispatcher({7})
        _queue(d, sess, _dm("", [_PHOTO], mid=40), _dm("what is in it?", mid=41), mode="queue")
        seen: list[Any] = []
        _drain_without_running(d, sess, seen)
        assert len(seen) == 1
        assert ATTACHMENT_PLACEHOLDER not in seen[0].text
        assert seen[0].text == "\n\nwhat is in it?"
        assert len(seen[0].attachments) == 1
