"""The reply text a ``SlackRenderer`` turn still holds.

What shows before the end of the turn (``_show_early``) and what a turn that
dies sends (``release_held_text``). Composed into ``SlackRenderer``
(``kiro_crew.slack.renderer``), which owns the text and the stream both read.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Awaitable, Callable

from kiro_crew.slack.no_stream_reply import markdown_blocks
from kiro_crew.slack.reply_pieces import (
    _EARLY_SEND_GAP_SECS,
    _NARRATION_MAX_CHARS,
    _append_pieces,
    _early_cut,
)

logger = logging.getLogger("kiro_crew.slack.renderer")


class HeldReply:
    """Sends held reply text: a long reply's paragraphs early, a dying turn's rest."""

    slack: Any
    channel: str
    thread_ts: str | None
    _accumulated: str
    _last_segment: str
    _delivered: str
    _finalized: bool
    _stream_debt: bool
    _stream_ts: str | None
    _text_since_step: bool
    _use_slack_stream: bool
    _t0: float
    _now: Callable[[], float]
    _ensure_stream: Callable[[], Awaitable[str | None]]
    _shown: Callable[[str], Awaitable[str]]
    _append_stream: Callable[[str], Awaitable[bool]]
    _split_for_slack: Callable[..., Awaitable[list[str]]]
    #: The ledger's length after the last early send, and when one was last tried.
    _early_len: int = 0
    _early_at: float = 0.0
    #: The stream message early text is on, and that text.
    _early_shown: tuple[str | None, str] = (None, "")

    def _early_here(self) -> str:
        """The early text on the message the reply now goes to: an edit replaces it."""
        ts, text = self._early_shown
        return text if ts == self._stream_ts else ""

    async def _show_early(self, *, at_step: bool = False) -> None:
        """Send the whole paragraphs of long held text now, as reply text.

        Past ``_NARRATION_MAX_CHARS`` a step cannot show the text whole, so it
        is the reply, and the reader need not wait for the end of the turn to
        see it. The text up to ``_early_cut`` goes out, ``_EARLY_SEND_GAP_SECS``
        after the turn began or the last try at the soonest (a tool call,
        *at_step*, does not wait); the rest stays held.

        Nothing goes out while the display pipeline would change any of the
        held text (markup the seal removes, a redaction): that text waits for
        the seal's one scan, as all of it did before. With the characters
        ``_early_cut`` keeps in hand, a piece scanned alone then reads as the
        whole scanned once. A reply with no stream to append to is held too.
        """
        if not (self.thread_ts and self._use_slack_stream) or (
            len(self._accumulated) <= _NARRATION_MAX_CHARS
            and not (at_step and self._text_since_step)
        ):
            return
        now = self._now()
        if now - max(self._early_at, self._t0) < (0.0 if at_step else _EARLY_SEND_GAP_SECS):
            return
        self._early_at = now
        # Off-loop: the cut walks the fences of text of any length.
        cut = await asyncio.to_thread(_early_cut, self._accumulated)
        if not cut or await self._shown(self._accumulated) != self._accumulated:
            return
        await self._ensure_stream()
        if not self._use_slack_stream:
            return
        debt = self._stream_debt
        for piece in _append_pieces(self._accumulated[:cut]):
            if not await self._append_stream(piece):
                # Slack refused it: the text stays held for the end of the turn,
                # so it is no debt, and this turn tries no more early text.
                self._stream_debt, self._early_at = debt, float("inf")
                return
            self._accumulated = self._accumulated[len(piece) :]
            self._early_len = len(self._delivered)
            self._early_shown = (self._stream_ts, self._early_here() + piece)

    async def release_held_text(self) -> None:
        """Send the text the turn was holding when it dies before ``on_done``.

        The reply is held until the end of the turn (``on_text_chunk``), and a
        turn that DIES mid-stream never reaches it. Its last text is then the
        nearest thing to a reply it has, and it was on screen as it streamed
        before replies were held, so it goes out here rather than vanishing.
        That matters beyond the screen: the dispatcher's partial-progress rescue
        persists ``delivered_text``, so call this BEFORE reading that ledger.
        Narration already folded into a step stays there.

        Best-effort and idempotent, like ``close()``: it runs on an exception
        path, so it must not replace the real error with a bookkeeping one. On
        the no-stream fallback it only edits the placeholder and never posts a
        second copy of an answer ``on_done``'s post may have delivered; that edit
        cannot be confirmed, so the ledger stays silent about it.
        """
        if len(self._delivered) > self._early_len or self._finalized:
            return  # ``on_done`` already delivered (some of) the reply
        # After an early send only the unsent rest is still held, and it goes out.
        raw = self._accumulated if self._accumulated.strip() else self._last_segment
        self._accumulated = self._last_segment = ""
        if not raw.strip():
            return
        try:
            if self._stream_ts is None and self.thread_ts:
                await self._ensure_stream()
            shown = await self._shown(raw.lstrip("\n"))
            if self._use_slack_stream and self._stream_ts:
                for piece in _append_pieces(shown):
                    await self._append_stream(piece)
            elif self._stream_ts and shown.strip():
                # The edit replaces the message, early text included.
                first = (await self._split_for_slack(self._early_here() + shown))[0]
                await self.slack.update_message(
                    self.channel, self._stream_ts, first, markdown_blocks(first)
                )
        except Exception:
            logger.warning("Slack: releasing the held reply failed", exc_info=True)
