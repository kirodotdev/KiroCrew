"""Layer 2b -- WeCom ``Renderer``.

Maps the channel-neutral ``OutputEvent`` stream (routed by the base
:class:`Renderer`'s ``dispatch``) onto WeCom AI-bot ``aibot_respond_msg`` WS
frames:

* ``on_turn_start`` -- a "🤔 …" placeholder stream frame.
* ``on_text_chunk`` -- throttled full-text stream frames (each frame REPLACES
  the bubble content), with a trailing ``[OPTIONS:]`` trailer shown as a
  numbered list (WeCom can't render tappable chips).
* ``on_tool_call`` -- a transient ``🔧 正在运行：{tool}…`` footer.
* ``on_prompt_choice`` -- no-op: WeCom has no interactive buttons, and the
  driver only dispatches this for INTERACTIVE + a decider; WeCom runs
  decider-less (deny-by-default), so this never fires.
* ``on_compaction`` -- logged only (a mid-turn out-of-band frame would pollute
  the single answer bubble; the dispatcher surfaces threshold notices).
* ``on_done`` -- the final ``finish=true`` frame (locks the bubble), falling
  back to a one-shot ``response_url`` POST if the WS stream is
  unavailable/expired. An inline local image reference (``![alt](/abs/path)``)
  is cut out of that frame and sent as a picture from ``close()``, after the
  answer's text.

Dependency direction is ``wecom -> messaging`` (allowed).
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from kiro_crew.constants import strip_control_comments
from kiro_crew.messaging.commands import empty_turn_notice_zh
from kiro_crew.messaging.display_safety import joins_to_a_credential, safe_split_offset
from kiro_crew.messaging.outbound_files import (
    ExtractLimits,
    OutboundFile,
    extract_local_refs_off_loop,
    upload_filename,
)
from kiro_crew.messaging.renderer import (
    CREDENTIAL_REDACTION_TAGS,
    Renderer,
    _default_redactor,
    count_redaction_tags,
    format_overflow,
    redaction_notice,
    split_options_trailer,
    take_back_buffered,
)
from kiro_crew.messaging.split import (
    bounded_for_delivery,
    rebalance_fenced_cuts,
    split_markdown_bytes,
    split_markdown_safe,
    truncate_utf8,
)
from kiro_crew.messaging.transport import TransportCapabilities
from kiro_crew.sel import sel
from kiro_crew.wecom.client import (
    WECOM_MAX_REPLY_BYTES,
    WECOM_SAFE_REPLY_CHARS,
    new_stream_id,
)
from kiro_crew.wecom.media_upload import MAX_BYTES_BY_TYPE
from kiro_crew.wecom.transport import WeComSendError

if TYPE_CHECKING:
    from kiro_crew.wecom.client import WeComClient

logger = logging.getLogger(__name__)

# WeCom meters a conversation at 30 messages/minute (and 1000/hour), shared
# between replies and proactive pushes, and every stream refresh spends that
# budget. 0.7s (~85/min) was ~3x over it on every streaming turn.
WECOM_QUOTA_PER_MIN = 30

# Frames that deliberately IGNORE the throttle, and therefore have to be reserved
# out of the budget rather than assumed free: the turn-start placeholder, the first
# tool footer of each bubble, the final sealing frame, and headroom for an overflow
# push. Pacing to the full quota and then adding these lands at ~33/minute, where
# the platform starts refusing — and a refusal on the FINAL frame leaves a partial
# answer delivered.
_UNTHROTTLED_FRAME_BUDGET = 6

# Min seconds between intermediate stream frames, DERIVED from what is left. Kept
# as arithmetic rather than a tuned literal so the two numbers above stay the
# things a reader has to check, and so a quota change cannot leave a stale pace
# behind. Currently 2.5s, which still reads as live typing.
_STREAM_THROTTLE_S = 60.0 / (WECOM_QUOTA_PER_MIN - _UNTHROTTLED_FRAME_BUDGET)

# WeCom ends a stream bubble ~10 minutes after its first frame and refuses later
# writes with errcode 846608. An agentic turn doing tool work routinely runs
# longer, so the bubble is rotated BEFORE the wall rather than after the refusal:
# a proactive roll costs one extra bubble, while learning from the refusal costs
# whatever the throttle was holding back. Tencent's own OpenClaw plugin caps a
# turn at 6 minutes for the same reason.
_STREAM_MAX_AGE_S = 8 * 60.0

# Placeholder shown immediately while the agent is still generating. The
# ``<think></think>`` wrapper is a WeCom-native affordance: the client renders
# what is inside it as a collapsed reasoning block rather than as the answer.
_THINKING = "<think>…</think>"

# Count bound on retained reasoning-seam candidates (``_shown_reasonings``). The
# per-item byte bound alone leaves the COUNT unbounded, which the AUTOSDE rule
# ``a-bound-bounds-every-field-it-retains`` forbids. The bound is kept SOUND by
# pairing it with a stop: once this many distinct reasoning frames have been sent
# to the current bubble, ``_push`` sends no further reasoning updates, so the
# bubble keeps showing a frame already retained and no un-retained frame can ever
# reach the screen — the seam coverage stays complete while retention is finite.
# A reasoning phase producing more than this many distinct throttled frames is
# already pathological (dozens of ~10-minute-spanning seconds of pure reasoning).
_MAX_REASONING_CANDIDATES = 64

# Per-reply budget for inline pictures. WeCom's ``file`` type has the largest
# ceiling any media type accepts (an image over the 2 MB image cap still goes out
# as a file), so a reference over it is refused here and keeps its path in the text.
# The reply's total is held to that one ceiling too: it bounds the bytes held until
# close() and how long close() spends sending.
_UPLOAD_LIMITS = ExtractLimits(
    max_file_bytes=MAX_BYTES_BY_TYPE["file"], max_total_bytes=MAX_BYTES_BY_TYPE["file"]
)

# Sent when an extracted picture could not be delivered: extraction already cut its
# reference out of the answer, so the path comes back as text instead.
_UPLOAD_FAILED_HEADER = "⚠️ 以下图片未能发送，文件仍在本机："

#: The transport's ``send_document(conversation_id, file)``: a non-empty marker on
#: a confirmed send, ``None`` on a failure.
SendDocument = Callable[[str, OutboundFile], Awaitable[str | None]]

#: The transport's ``send_message(conversation_id, content)``: rechecks the
#: allow-list and raises ``WeComSendError`` on a refusal or a failed push.
SendMessage = Callable[[str, str], Awaitable[str]]


def _render_options_as_text(text: str, *, hide_partial: bool = True) -> str:
    """Turn a trailing ``[OPTIONS: a | b | c]`` trailer into a numbered list.

    WeCom renders no tappable chips, and deleting the trailer outright would
    leave the user never learning the choices existed at all. A numbered list is
    the honest degradation: the user answers by typing, which is a plain message
    on every channel, so no reply parser is needed.

    ``format_overflow`` is the shared sink for exactly this, so the numbering,
    the display-form credential redaction and the mention defanging are not
    re-derived here -- a choice is LLM-authored text landing in a message body,
    where an ``@everyone`` would otherwise mass-notify.

    A still-streaming partial ``[OPTIONS…`` fragment (no closing ``]``) is hidden
    rather than rendered, so protocol markup never flashes as raw text mid-stream.
    The sealed frame passes ``hide_partial=False``: no frame follows it, so a
    fragment still there is the assistant's own text and is kept.

    The control-tag lines around the trailer are peeled on both sides, with the
    same *hide_partial*, as :func:`render_options_as_text` does.

    A live frame whose unterminated last line follows a control-tag line is
    rendered as if it ended before those tag lines. Every frame's delivery
    offset assumes later frames extend it, and the sealed frame drops tag lines
    that sit just before a trailer, so whatever that last line grows into, the
    tags must not show until a newline ends it. Its content is not inspected:
    any prefix of a trailer, wrapped or not, gets the same treatment.
    """
    text = strip_control_comments(text, hide_partial=hide_partial)
    if hide_partial:
        head = text[: text.rfind("\n") + 1].rstrip()
        if strip_control_comments(head) != head:
            text = strip_control_comments(head)
    body, choices = split_options_trailer(text, hide_partial=hide_partial)
    body = strip_control_comments(body, hide_partial=hide_partial)
    if not choices:
        return body
    listing = format_overflow(choices, start=0)
    return f"{body}\n\n{listing}" if body else listing


class WeComRenderer(Renderer):
    """Streams a turn to WeCom via WS ``aibot_respond_msg`` frames + fallback.

    Sends a "thinking" placeholder on ``on_turn_start``, throttled full-text
    updates (each frame carries the full accumulated text, replacing the
    bubble) on ``on_text_chunk``, and a final ``finish=true`` frame on
    ``on_done``. If the WS stream path is unavailable/expired it falls back to a
    single one-shot POST to the inbound message's ``response_url``.
    """

    channel_type = "wecom"

    def __init__(
        self,
        client: "WeComClient",
        req_id: str,
        response_url: str,
        capabilities: TransportCapabilities,
        *,
        session_key: str = "",
        chat_id: str = "",
        send_document: SendDocument | None = None,
        send_message: SendMessage | None = None,
    ) -> None:
        super().__init__(capabilities)
        self._client = client
        # Delivers an inline picture. ``None`` when this session may not ship local
        # files (the dispatcher's restricted-session ceiling), which keeps the path.
        self._send_document = send_document
        # Reports a picture that did not go out. The transport's authorized push,
        # not the raw client: a recipient revoked mid-upload gets nothing more.
        self._send_message = send_message
        # Unset until the dispatcher authorizes the provider's cwd
        # (``authorize_upload_root``); without it uploads stay off.
        self._upload_root = ""
        self._scratch_root = ""
        # Pictures cut out of the final frame, sent from close() after the text.
        self._pending_uploads: list[OutboundFile] = []
        self._req_id = req_id
        self._response_url = response_url
        self._session_key = session_key
        # The conversation to PUSH to when an answer outgrows one bubble. A stream
        # frame's acceptance cannot be confirmed (see _deliver_overflow), so the
        # tail rides aibot_send_msg instead.
        self._chat_id = chat_id
        # (stream_id, head) of a sealing frame put on the wire but not yet known
        # accepted. Re-checked at close(), see _recover_unconfirmed_seal.
        self._unconfirmed_seal: tuple[str, str] | None = None
        # Tail chunks held until close() knows whether the head landed, so a
        # recovered head cannot arrive after the text it precedes.
        self._pending_overflow: list[str] = []
        # Redaction placeholders in the assembled answer, tallied at on_done and
        # delivered as one notice from close(), where every delivery path ends.
        self._notice_creds = 0
        self._notice_urls = 0
        # Count of reasoning-preview updates suppressed once the retention cap was
        # reached (see _push). Announced once from close() so the overflow is said
        # out loud rather than silently dropped (AUTOSDE a-bound-bounds rule).
        self._suppressed_reasoning = 0
        self._stream_id = new_stream_id()
        self._buf: list[str] = []
        self._last_send = 0.0
        # Stream only if we have a req_id to correlate; else go straight to the
        # one-shot response_url fallback at on_done.
        self._stream_ok = bool(req_id)
        self._tool = ""
        self._started = False
        self._finalized = False
        # How much of the answer earlier bubbles already carry. A WeCom stream
        # frame REPLACES its bubble with the full text it is given, so after
        # rolling to a fresh bubble the continuation must send only what comes
        # after this offset — otherwise the reader sees the whole answer twice.
        self._carried = 0
        # Absolute answer lengths carried by the last two frames put on the wire.
        # Two, not one, because a refusal is only observed on a LATER push, so the
        # newest frame is the one that may have been rejected — see
        # ``_roll_if_sealed``.
        self._sent_abs = 0
        self._prev_sent_abs = 0
        # Reasoning chunks, rendered inside WeCom's native <think> block until the
        # answer itself starts arriving.
        self._reasoning: list[str] = []
        # Every reasoning frame sent to the CURRENT bubble that may still be what
        # the reader sees. A bubble can be sealed/aged on a reasoning frame — the
        # answer never started, so ``_carried`` is 0 and stays 0 across the roll —
        # yet the frozen bubble still displays reasoning, so it is part of the seam
        # a continuation is graded against: a key whose prefix ends the reasoning
        # and whose completion opens the answer would otherwise rejoin on screen.
        #
        # A LIST, not one or two fields, because WeCom is not documented to
        # acknowledge an accepted frame, and a rejection ACK can land LATE (after
        # the next frame's send, within the 2.5s throttle). So from the renderer we
        # cannot know which reasoning frame the reader actually sees, and there is
        # no positive signal that one was accepted: ``send_stream`` never waits for
        # the ACK and ``_track_stream`` retires an outstanding rejection the moment
        # the next frame is sent, so no candidate is ever provably superseded. Every
        # frame put on the socket is therefore kept (``_push`` appends deduped, never
        # evicting), and the continuation is graded against ALL of them. Grading
        # against a snapshot the reader does not see only redacts a fragment
        # (cosmetic); missing the one they do see leaks the key. Dedup bounds the
        # list against throttled re-sends, and a COUNT cap
        # (``_MAX_REASONING_CANDIDATES``) bounds it against distinct frames — kept
        # sound by ``_push`` STOPPING reasoning sends once the cap is reached rather
        # than evicting, so the bubble keeps showing a retained frame and no
        # un-retained text ever reaches the screen. Each retained string is itself
        # byte-bounded at the append.
        self._shown_reasonings: list[str] = []
        # The candidates captured at a roll from a bubble sealed on reasoning (no
        # answer delivered), each graded against the fresh bubble's answer head.
        self._reasoning_seams: list[str] = []
        # When the CURRENT bubble was opened, so it can be rotated before the
        # platform's ~10-minute stream lifetime seals it (see _STREAM_MAX_AGE_S).
        self._stream_opened_at = time.monotonic()
        # Whether this bubble has already shown a tool footer, so the first one is
        # immediate and the rest are paced (see on_tool_call).
        self._tool_shown = False

    # -- lifecycle ----------------------------------------------------------
    async def on_turn_start(self) -> None:
        if self._started:  # idempotent (dispatch + driver both call it)
            return
        self._started = True
        if self._stream_ok:
            self._stream_ok = await self._client.send_stream(
                self._req_id, self._stream_id, _THINKING, finish=False
            )
        self._last_send = time.monotonic()

    def localize_notice(self, notice: str) -> str:
        return empty_turn_notice_zh(notice)

    async def on_text_chunk(self, text: str) -> None:
        self._buf.append(text)
        self._tool = ""  # text resumed -> drop the transient tool footer
        self._reasoning.clear()  # the answer supersedes the reasoning preview
        await self._push(force=False)

    async def retract_text(self) -> None:
        """Drop the forming text, so the bubble's next frame carries the replay's.

        A stream frame REPLACES its bubble, so the replay's first frame, or the
        final one, takes the notices off screen, unless the bubble ages or is
        sealed before then: the rotation freezes it as it stands. No frame is sent from here: the
        per-minute quota is spent by ``_push`` and ``on_done``. The delivered
        offsets go back to zero with the text they index, or a later rotation
        would resume the replay's answer past text never sent. Only while the
        answer started in this bubble: once a rotation carried part of it, that
        part sits in a sealed bubble and stays.
        """
        if self._carried:
            return
        self._buf.clear()
        self._reasoning.clear()
        self._prev_sent_abs = self._sent_abs = 0

    async def on_refusal_hop(self, text: str) -> bool:
        """Drop the refused text, so the bubble's next frame shows the answer instead.

        Only while the answer started in this bubble, as :meth:`retract_text`: a
        rotation froze what it carried. The delivered offsets stop at the cut, as
        they index the text that is left.
        """
        if self._carried or not take_back_buffered(self._buf, text):
            return False
        left = len(self._buf[0])
        self._prev_sent_abs = min(self._prev_sent_abs, left)
        self._sent_abs = min(self._sent_abs, left)
        return True

    async def on_thinking(self, text: str) -> None:
        """Surface reasoning in WeCom's own collapsed ``<think>`` block.

        Unlike every sibling channel, WeCom has a NATIVE affordance for this: the
        client renders whatever sits inside ``<think></think>`` in ``stream.content``
        as a reasoning block, separate from the answer. So reasoning is neither
        dropped nor faked as body text, and it collapses once the answer starts.
        """
        if not text:
            return None
        self._reasoning.append(text)
        await self._push(force=False)
        return None

    async def on_tool_call(
        self, tool_call_id: str, title: str, tool_kind: str = "", tool_purpose: str = ""
    ) -> None:
        self._tool = title or tool_kind or "工具"
        # The FIRST tool footer of a bubble is forced, so a slow first tool shows
        # progress instead of the placeholder. Later ones are throttled: each forced
        # frame spends the conversation's 30-messages/minute budget.
        first = not self._tool_shown
        self._tool_shown = True
        await self._push(force=first)

    async def on_prompt_choice(
        self,
        options: list[dict[str, Any]],
        request_id: str | int,
        tool_title: str = "",
        tool_purpose: str = "",
        tool_input: str = "",
    ) -> None:
        # WeCom has no interactive buttons. The driver only dispatches
        # prompt_choice for INTERACTIVE + a decider, and WeCom runs decider-less
        # (deny-by-default), so this is never reached -- kept as a safe no-op to
        # satisfy the Renderer contract.
        logger.debug("WeCom: prompt_choice ignored (no interactive buttons)")

    async def on_compaction(self, context_usage_pct: float) -> None:
        # A mid-turn out-of-band frame would pollute the single answer bubble;
        # the dispatcher surfaces soft/hard threshold notices post-turn instead.
        logger.debug("WeCom: compaction status %.0f%%", context_usage_pct)

    async def on_done(self, stop_reason: str = "") -> None:
        if self._finalized:
            return
        self._finalized = True
        self._tool = ""  # never lock a tool footer into the final answer
        ok = stop_reason != "error"
        answer = self.text()
        # The final frame MUST land, so give it a live bubble: a sealed or expired
        # one delivers it nowhere. ``_roll_if_sealed`` checks both refused and aged
        # (a long tool call can outlive the bubble) and no-ops otherwise. Whether
        # anything is POSTED is decided by the remainder below, so a roll that
        # leaves nothing to say costs no message.
        self._roll_if_sealed()
        remainder = answer[self._carried :]
        # Tallied here, delivered from ``close()``: this channel's answer can
        # finish landing as late as the deferred-overflow release, and close()
        # is the one point every delivery path funnels through (drive_turn
        # calls it from its finally). Table rendering does not rewrite a
        # redaction placeholder, so the pre-render text is the right subject.
        self._notice_creds, self._notice_urls = count_redaction_tags(answer)
        if not answer:
            # Routed through _send_final_chunk like any other seal, so a refusal is
            # recovered rather than merely recorded. This is the branch that carries
            # the ERROR notice, and `drive_turn` swallows a provider failure — so if
            # this frame is refused and nothing recovers it, the user is told nothing
            # at all about a turn that failed, while the inbound msgid stays deduped
            # against WeCom's retry. That combination is what makes a lost message
            # look like silence.
            content = empty_turn_notice_zh(self.empty_turn_notice) or (
                "…" if ok else "⚠️ 出错了，请重试"
            )
            if not (self._stream_ok and await self._send_final_chunk(content)):
                await self._client.send_reply(self._response_url, content)
            return
        if not remainder:
            return
        if self._uploads_enabled():
            # Before the split, so one reference cannot straddle two chunks. Only
            # the remainder: an earlier bubble cannot be rewritten, so a reference
            # it already shows keeps printing its path. For the same reason live
            # frames keep the markup -- hiding it there would lose a reference a
            # rotation froze -- and this final frame replaces it.
            rewritten, self._pending_uploads = await self._extract_uploads(remainder)
            # A reply that was only a picture still seals its bubble.
            remainder = rewritten if rewritten.strip() else "…"
        # An answer longer than one bubble is split and DELIVERED, not truncated:
        # the client's byte guard would drop the tail while `drive_turn` persists
        # the full text. The split is fence-safe because WeCom renders markdown.
        #
        # Redact the WHOLE remainder BEFORE splitting it. ``on_done`` is terminal --
        # ``_carried`` was read once above and no later frame indexes the answer --
        # so redacting here leaves the offset coordinate space untouched, unlike the
        # streaming path. Doing it before the split closes the one gap
        # ``split_markdown_safe`` can open: a logical line longer than the cap is
        # hard-cut mid-line, which could sever a credential across two chunks that
        # are then each scrubbed alone. Redacted first, the credential is one marker
        # before any cut can reach it.
        remainder = self.redact_for_target(remainder)
        # A rotation that froze the earlier bubble inside a code fence leaves this
        # continuation mid-block: reopen it, or its code reads as prose and the
        # block's own closer opens a block that swallows the rest of the answer.
        reopen = self._fence_reopener(final=True)
        remainder = reopen + remainder
        # Re-bound: the splitter declines to cut when no budget is clean and
        # answers with the text whole, and this transport truncates a larger
        # payload after every scan has run, so the tail would go unseen.
        chunks = await asyncio.to_thread(
            split_markdown_safe,
            remainder,
            WECOM_SAFE_REPLY_CHARS,
            redactor=_default_redactor,
        )
        chunks = await asyncio.to_thread(
            bounded_for_delivery, chunks, WECOM_SAFE_REPLY_CHARS, _default_redactor
        ) or [remainder]
        # Tables convert per CHUNK, only now that the turn has sealed (a table still
        # arriving stayed raw in streaming frames). Done once here, so the sealing
        # frame, overflow pushes and late head recovery carry the same string.
        # `_render_slice` falls back to raw past the cap, so a chunk still fits.
        #
        # Only the FIRST chunk opens against the rotation seam: it seals or
        # continues the bubble sitting beside what earlier bubbles already show
        # (delivered answer prefix, plus a reasoning frame a seal caught before the
        # answer), which a seal has frozen. So it alone is graded in that seam's
        # context, closing a credential whose head is in the frozen bubble and whose
        # completion opens this chunk. Later chunks abut only each other, and
        # ``remainder`` was redacted whole above, so their joins are already clean.
        seams = self._seam_showing()

        def _render_final(i: int, c: str) -> str:
            if i or not reopen or not c.startswith(reopen):
                return self._render_slice(c, final=True, seams=seams if i == 0 else None)
            # The seam is graded on the continuation as the reader reads it across
            # the two bubbles; the reopener is only the earlier bubble's own line.
            return reopen + self._render_slice(c[len(reopen) :], final=True, seams=seams)

        chunks = [_render_final(i, c) for i, c in enumerate(chunks)]
        # Re-bound by the WIRE BYTE limit after the seam pass. The split above sized
        # chunks in CHARACTERS (``WECOM_SAFE_REPLY_CHARS`` = the byte cap // 4), which
        # has zero byte headroom only when a chunk is almost entirely 4-byte astral
        # characters — and the seam repair then prepends a ~22-byte redaction tag to
        # the first chunk's head while dropping fewer bytes, nudging it over the
        # 20480-byte cap. ``send_stream`` would ``truncate_utf8`` the overflow away
        # silently, losing the tail while ``drive_turn`` still persists it — history
        # and delivery disagreeing. Re-flow the over-byte tail into a following chunk
        # instead (delivered as overflow, never dropped). Safe to re-split here: the
        # chunks are already redacted whole, so the seam-straddle credential is a tag
        # at the head and a byte cut falls between tags, not through a key.
        rebounded: list[str] = []
        for chunk in chunks:
            rebounded.extend(split_markdown_bytes(chunk, WECOM_MAX_REPLY_BYTES))
        chunks = rebounded or chunks
        # Re-counted over the chunks that SHIP, AFTER the seam-render pass, as an
        # ADDITION rather than a replacement. The tally above read the whole answer
        # (so a placeholder in an already-delivered, rotated bubble is already in
        # the count); overwriting it with only this remainder's chunks would drop
        # those. Both a boundary repair and the seam grade can add a placeholder of
        # their OWN — a reply whose only redaction is the seam repair (a key that
        # straddled the rotation and nothing else) would announce none if counted
        # before this pass — so only the DIFFERENCE over the pre-redaction baseline
        # belongs here. The baseline is the PRE-redaction slice (``answer[_carried:]``):
        # measuring the redacted form instead subtracts the markers that the display
        # and seam passes introduced, which are exactly what the notice must announce.
        baseline = answer[self._carried :]
        shipped_creds, shipped_urls = count_redaction_tags("\n".join(chunks))
        before_creds, before_urls = count_redaction_tags(baseline)
        self._notice_creds += max(0, shipped_creds - before_creds)
        self._notice_urls += max(0, shipped_urls - before_urls)
        # The FIRST chunk seals the live bubble the user is already watching. Any
        # OVERFLOW goes out as a proactive push instead of another stream frame,
        # because a push mints its OWN unique req_id and its ACK is therefore
        # exactly correlatable — so acceptance can be CONFIRMED, which a stream
        # frame's cannot be (every frame of a turn replays the one inbound req_id,
        # so a waiter for one can be resolved by another's ACK). That is what makes
        # a long answer's tail either delivered or reported, never silently lost.
        head, overflow = chunks[0], chunks[1:]
        if not (self._stream_ok and await self._send_final_chunk(head)):
            # Stream never started or died mid-turn, so no bubble is showing this
            # text and a push is not a duplicate here -- unlike the sealed-bubble
            # path. Prefer it: its acceptance is CONFIRMED through its own req_id,
            # while the single-use ``response_url`` POST below is the last resort.
            delivered = False
            if self._chat_id:
                delivered = await self._client.send_proactive(self._chat_id, head)
            if not delivered:
                # No warm conversation (or the push was refused): the single-use
                # response_url is the last channel. `send_reply` reports the
                # platform's verdict, so a failed POST withholds the tail below.
                delivered = await self._client.send_reply(self._response_url, head)
            if overflow and not delivered:
                # A tail without its head is a fragment the reader cannot tell is
                # incomplete. Withheld and reported, matching how _deliver_overflow
                # stops on a refusal rather than pressing on.
                logger.warning(
                    "WeCom: the answer's head could not be delivered; withholding "
                    "%d tail chunk(s) rather than sending a headless fragment",
                    len(overflow),
                )
                return
            if overflow:
                await self._deliver_overflow(overflow)
            return
        # The head is on the wire but UNACKNOWLEDGED, so it may yet need re-delivery
        # (see _recover_unconfirmed_seal). Sending the tail now would put it ahead of
        # a head recovered later, and the reader would meet the answer's middle
        # before its beginning — with nothing to say the order was scrambled. Held
        # until close(), which recovers the head first and then releases this.
        self._pending_overflow = overflow

    async def _deliver_overflow(self, chunks: list[str]) -> None:
        """Deliver the answer's tail as CONFIRMED proactive pushes.

        Each push carries its own req_id, so ``send_proactive`` waits for the
        platform's verdict and a refusal is visible rather than assumed-delivered.
        Paced, because every message spends the conversation's 30/minute budget.

        No authorization check here: this is the tail of an answer to the person who
        just wrote, in their own conversation, already authorized by
        ``WeComTransport.receive``. The allow-list recheck in
        ``WeComTransport.send_message`` guards a different case — a PERSISTED mirror
        binding that can outlive the permission behind it.

        A chunk the platform refuses is logged with its position, so the operator
        can see exactly how much of the answer arrived. Nothing here can recover a
        refusal: the alternative is pretending the tail landed.
        """
        if not chunks:
            return
        if not self._chat_id:
            logger.warning(
                "WeCom: %d answer chunk(s) undeliverable — no conversation id to push to",
                len(chunks),
            )
            return
        for i, chunk in enumerate(chunks):
            await asyncio.sleep(_STREAM_THROTTLE_S)
            if not await self._client.send_proactive(self._chat_id, chunk):
                logger.warning(
                    "WeCom: answer chunk %d/%d was refused by the platform; "
                    "%d further chunk(s) not attempted",
                    i + 2,
                    len(chunks) + 1,
                    len(chunks) - i - 1,
                )
                return

    async def _send_final_chunk(self, chunk: str) -> bool:
        """Send one sealing frame.

        Its acceptance is NOT awaited, and that is a protocol limit rather than a
        choice: every stream frame of a turn replays the same inbound ``req_id``,
        which is the only correlation key an ACK carries. A waiter registered for
        the final frame can therefore be resolved by a still-outstanding
        intermediate frame's ACK, reporting success for a frame that was refused —
        worse than not asking, because it would suppress the recovery path.

        What covers the dominant failure instead is PROACTIVE rotation: the bubble
        is rolled before the platform's ~10-minute lifetime rather than after the
        refusal (see ``_roll_if_sealed`` and ``_STREAM_MAX_AGE_S``), so the frame
        that must land is written to a bubble known to be young. A refusal for any
        other reason still falls through to the ``response_url`` one-shot below.
        """
        sealed = await self._client.send_stream(self._req_id, self._stream_id, chunk, finish=True)
        if not sealed:
            return False
        # A stream frame's ACK cannot be WAITED on (every frame of a turn replays the
        # one inbound req_id, so a waiter for this frame could be resolved by
        # another's). But a terminal ACK that has ALREADY landed is observable, so
        # the one case that can be checked is checked: if the bubble is now known
        # dead, the seal went nowhere, and the chunk is re-delivered as a CONFIRMED
        # push. A strict improvement over assuming success; the window this cannot
        # see is what the proactive age rotation exists to keep small.
        if self._client.stream_is_dead(self._stream_id) and self._chat_id:
            logger.info("WeCom: the sealing frame was refused; re-delivering it as a push")
            return await self._client.send_proactive(self._chat_id, chunk)
        # No verdict yet. Remember the frame so ``close()`` can ask again once the
        # turn's remaining work has given the ACK time to arrive.
        self._unconfirmed_seal = (self._stream_id, chunk)
        return True

    async def close(self) -> None:
        """Idempotent teardown: finalize the turn if it never reached on_done."""
        if not self._finalized:
            await self.on_done(stop_reason="error")
        # Order matters: the head's verdict is checked and recovered FIRST, then the
        # tail it precedes is released.
        head_ok = await self._recover_unconfirmed_seal()
        await self._release_pending_overflow(head_ok=head_ok)
        # After the whole answer's text, so no picture lands between two chunks.
        # Sent even when that text could not be: a picture stands on its own.
        await self._send_uploads()
        # Post-answer redaction notice, after every delivery path has settled
        # (the tally is taken in on_done, where the assembled answer exists).
        # A CONFIRMED push when a conversation id exists, else the one-shot
        # response_url. Best-effort by the shared contract: the answer is out,
        # so a failed notice send is logged, never raised. Consumed on the
        # first call so a second close() cannot post the notice twice.
        creds, urls = self._notice_creds, self._notice_urls
        self._notice_creds = self._notice_urls = 0
        if creds or urls:
            try:
                notice = redaction_notice(creds, urls)
                delivered = False
                if self._chat_id:
                    delivered = await self._client.send_proactive(self._chat_id, notice)
                if not delivered:
                    delivered = await self._client.send_reply(self._response_url, notice)
                if not delivered:
                    logger.warning(
                        "WeCom: could not deliver the redaction notice (answer already sent)"
                    )
            except Exception:
                logger.warning(
                    "WeCom: could not deliver the redaction notice (answer already sent)",
                    exc_info=True,
                )
        # Reasoning-preview overflow notice. Once the retention cap stopped reasoning
        # updates, later reasoning frames were not shown; say so once rather than
        # letting the preview silently freeze (AUTOSDE a-bound-bounds rule: overflow
        # is counted AND announced). Consumed here so a second close() cannot repost
        # it. Best-effort, same contract as the redaction notice — the answer is out.
        suppressed = self._suppressed_reasoning
        self._suppressed_reasoning = 0
        if suppressed:
            try:
                note = f"ℹ️ 推理过程较长，已省略 {suppressed} 次推理预览更新（回答不受影响）。"
                delivered = False
                if self._chat_id:
                    delivered = await self._client.send_proactive(self._chat_id, note)
                if not delivered:
                    delivered = await self._client.send_reply(self._response_url, note)
                if not delivered:
                    logger.warning(
                        "WeCom: could not deliver the reasoning-overflow notice "
                        "(answer already sent)"
                    )
            except Exception:
                logger.warning(
                    "WeCom: could not deliver the reasoning-overflow notice "
                    "(answer already sent)",
                    exc_info=True,
                )

    async def _recover_unconfirmed_seal(self) -> bool:
        """Ask once more whether the sealing frame was accepted, and recover if not.

        ``_send_final_chunk`` can only check for a verdict that has ALREADY landed,
        and it checks microseconds after putting the frame on the wire, so the
        common case is that no ACK has arrived yet. This second look is free:
        ``drive_turn`` calls ``close()`` in its ``finally``, after persistence and
        the post-turn notice, so the ACK has had that work's length to arrive. A
        sleep-and-poll would add latency to every turn and could not exit early,
        since WeCom is not documented to acknowledge an accepted frame.

        Recovery is a CONFIRMED push (its own req_id), so this either delivers or
        reports. Consumed on the first call so a second ``close()`` cannot post the
        answer twice.

        Returns whether the head is in the reader's hands: True when nothing needed
        recovering or the recovery push was accepted, False when it was refused or
        there was no conversation to push into. The caller gates the TAIL on it — a
        tail without its head is a fragment nothing marks as incomplete.
        """
        pending, self._unconfirmed_seal = self._unconfirmed_seal, None
        if pending is None:
            return True
        stream_id, chunk = pending
        if not (
            self._client.stream_is_dead(stream_id) or self._client.stream_had_rejection(stream_id)
        ):
            return True
        if not self._chat_id:
            # Refused, and no warm conversation to recover through. Reported so the
            # caller withholds the tail rather than shipping a headless fragment.
            logger.warning(
                "WeCom: the sealing frame was refused and there is no conversation id "
                "to re-deliver it with"
            )
            return False
        logger.info(
            "WeCom: the sealing frame was refused (verdict arrived after the turn); "
            "re-delivering the answer as a confirmed push"
        )
        return await self._client.send_proactive(self._chat_id, chunk)

    async def _release_pending_overflow(self, *, head_ok: bool = True) -> None:
        """Deliver the tail chunks held back by :meth:`on_done`.

        Deferred so the head's late verdict is acted on first; otherwise a refused
        sealing frame would show the tail before the beginning. The cost: a crash
        between persistence and this send leaves history holding an answer the
        reader only partly received, a narrower risk than misordering.
        """
        chunks, self._pending_overflow = self._pending_overflow, []
        if not chunks:
            return
        if not head_ok:
            # The head was refused and not recovered, so the tail would be a fragment
            # the reader cannot tell is incomplete. Withheld and reported, as in the
            # no-stream fallback.
            logger.warning(
                "WeCom: the answer's head could not be delivered; withholding %d tail "
                "chunk(s) rather than sending a headless fragment",
                len(chunks),
            )
            return
        await self._deliver_overflow(chunks)

    def authorize_upload_root(self, root: str, scratch_root: str = "") -> None:
        """Authorize the provider's resolved cwd as the upload root.

        A non-absolute root leaves uploads off rather than widening to the whole
        filesystem. *scratch_root* (the session's ``$KIROCREW_SCRATCH``) counts only
        beside a valid cwd; extraction re-checks it is one allocation.
        """
        self._upload_root = root if os.path.isabs(root) else ""
        self._scratch_root = (
            scratch_root if self._upload_root and os.path.isabs(scratch_root) else ""
        )

    def _uploads_enabled(self) -> bool:
        """Whether a local image reference in the reply is sent as a picture."""
        return bool(
            self.capabilities.files_outbound
            and self._send_document
            and self._send_message
            and self._upload_root
            and self._chat_id
        )

    async def _extract_uploads(self, text: str) -> tuple[str, list[OutboundFile]]:
        """Pull local image references out of *text*; fail-soft, off-loop.

        A failure costs the pictures, never the answer. A refused reference keeps
        its markup in the text, so its path stays visible.
        """
        try:
            result = await extract_local_refs_off_loop(
                text,
                within_root=self._upload_root,
                limits=_UPLOAD_LIMITS,
                scratch_root=self._scratch_root,
            )
        except Exception:
            logger.warning("WeCom: outbound image extraction failed", exc_info=True)
            return text, []
        if result.rejections:
            sel().log_api_access(
                caller=self._session_key or "wecom",
                operation="wecom_renderer.upload_files",
                outcome="denied",
                source="wecom",
                resources=f"{len(result.rejections)} rejection(s)",
                error=",".join(sorted({r.reason for r in result.rejections})),
            )
        if result.files:
            sel().log_api_access(
                caller=self._session_key or "wecom",
                operation="wecom_renderer.upload_files",
                outcome="allowed",
                source="wecom",
                resources=f"{len(result.files)} file(s)",
            )
        return result.rewritten_text, list(result.files)

    async def _send_uploads(self) -> None:
        """Send the pictures ``on_done`` extracted, one message each.

        Through the transport's ``send_document``, which picks WeCom's image type
        for a JPG/PNG within its cap and a file otherwise. The sent name is derived
        from the sniffed type, never the model-written path. A failure puts the
        path back as text, so the reader is never left with neither. That text goes
        through the transport's ``send_message``, which rechecks the allow-list, so
        a recipient removed during the upload is not sent the paths either. Paced
        like the overflow pushes: every message spends the conversation's quota.
        Consumed on the first call so a second ``close()`` cannot resend.
        """
        files, self._pending_uploads = self._pending_uploads, []
        if not files or self._send_document is None or self._send_message is None:
            return
        failed: list[str] = []
        for index, item in enumerate(files):
            await asyncio.sleep(_STREAM_THROTTLE_S)
            named = replace(item, path=upload_filename(item, index))
            if not await self._send_document(self._chat_id, named):
                failed.append(item.path)
        if failed:
            lines = [_UPLOAD_FAILED_HEADER, *(f"- `{path}`" for path in failed)]
            try:
                await self._send_message(self._chat_id, self.redact_for_target("\n".join(lines)))
            except WeComSendError:
                logger.warning("WeCom: could not report %d undelivered picture(s)", len(failed))

    # -- helpers ------------------------------------------------------------
    def text(self) -> str:
        """The turn's visible answer so far (OPTIONS as a numbered list, no tool footer).

        Used both for the final frame and to persist the reply to history. Once
        ``on_done`` seals the turn no frame follows, so an unclosed ``[OPTIONS:``
        tail is kept as text rather than held back.
        """
        return _render_options_as_text("".join(self._buf).strip(), hide_partial=not self._finalized)

    def _render_slice(self, body: str, *, final: bool, seams: list[str] | None = None) -> str:
        """Render tables in ONE outgoing slice, never in the whole answer.

        Table conversion changes the string's length, and ``_carried`` /
        ``_sent_abs`` are offsets into the RAW answer (``text()``), so converting
        the whole answer and slicing the result would index a different string —
        dropping or repeating text at every bubble rotation. Converting only the
        slice that is about to be sent keeps one coordinate space for the
        arithmetic and makes the conversion what it actually is: a display
        transform at the send boundary.

        If the conversion alone pushes an otherwise deliverable slice past the cap,
        the raw form wins: losing tail rows to a blind truncation is worse than an
        unconverted table, and ``safe_raw_table_fallback`` is the display-safe way
        to say so. Its ``None`` means "no safe raw candidate", which is why the
        unconverted ``body`` is the last resort rather than the converted overflow.

        The slice is scrubbed render-aware at this one return before it ships.
        WeCom renders the slice as markdown, and the channel-neutral stream pass
        upstream is a literal byte scan, so a credential split by emphasis
        (``AKIA**REST``) or a link survives it and is reassembled on screen -- the
        same hazard the ``<think>`` block is guarded against, on the same renderer.
        Redacting here is offset-safe: the slice was already cut in raw
        coordinates, and ``_push`` records progress from that raw slice, so the
        substitution cannot shift ``_carried`` / ``_sent_abs``.

        ``seams`` closes the credential that a rotation SEAM otherwise severs
        across two bubbles. It is a LIST of frozen prefixes this slice's head is
        graded against, because a sealed bubble can never be rewritten so the
        completion is redacted here or nowhere. Two cases supply it (see
        ``_seam_showing``): when the answer has advanced (``_carried > 0``) the one
        seam is the visible tail of what earlier bubbles already delivered; when no
        answer has been delivered yet (``_carried == 0``) the seams are the
        reasoning candidates a reasoning-only bubble was sealed on — one per frame
        still possibly on screen, since WeCom does not say which was displayed. A
        credential whose head sits in any such frozen prefix and whose completion
        sits at the head of this slice matches neither bubble alone, and the
        reader's client renders them side by side and rejoins them. Each seam is
        graded in turn through :meth:`_repair_continuous_seam`, which grades the
        VERBATIM join (boundary whitespace preserved, because WeCom shows one
        continuous answer across the two bubbles) and gives up the span at the head
        of this slice that finishes such a key — so the key never finishes on screen
        while every character after it is delivered as written.
        """
        converted = self.render_tables_for_target(body, final=final)
        cap = self.capabilities.max_message_chars
        if cap > 0 and len(converted) > cap:
            safe_raw = self.safe_raw_table_fallback(body, final=final)
            converted = safe_raw if safe_raw is not None and len(safe_raw) <= cap else body
        scrubbed = self.redact_for_target(converted)
        if not seams:
            return scrubbed
        # Grade this slice's head against the WHOLE of each candidate seam, not a
        # windowed tail: a fixed window is the unsound "hand-written character
        # class" ``joins_to_a_credential`` exists to avoid — a long link target
        # could push the credential's start out of a bounded window and the grade
        # would pass vacuously. ``_repair_continuous_seam`` takes the full seam,
        # steps back exponentially, and gives up only the completing span, keeping
        # the rest. Offset-safe: the slice was cut in raw coordinates upstream and
        # this only rewrites bytes WITHIN it, so ``_carried`` / ``_sent_abs`` do not
        # shift.
        #
        # Each candidate is graded in turn because the reader may see any one of
        # them (unconfirmed reasoning frames) and each repair only gives up MORE of
        # the head — applying them in sequence converges on the span that clears
        # every candidate, never reopening one an earlier repair already closed.
        #
        # The VERBATIM join is the right grade for WeCom, NOT the stripped
        # ``repaired_after_a_sent_tail`` the separate-message channels use. That
        # helper strips the boundary whitespace because Telegram and WhatsApp put
        # the two halves in SEPARATE messages, where the platform drops the boundary
        # space so a leading space separates nothing on screen. A WeCom rotation
        # cuts ONE continuous answer across two bubbles, so the boundary space is
        # real answer text the reader sees (``…AKIAIOSF`` then `` ODNN7…`` reads as
        # ``AKIAIOSF ODNN7…`` — two tokens, no key). Grading through the stripped
        # helper would join across a space the reader actually sees and redact
        # harmless prose that merely mentions example-key fragments. So grade the
        # verbatim join only.
        for seam in seams:
            if not seam:
                continue
            scrubbed = self._repair_continuous_seam(seam, scrubbed)
        return scrubbed

    def _repair_continuous_seam(self, seam: str, slice_text: str) -> str:
        """Give up the head span of *slice_text* that finishes a key across a
        WHITESPACE-preserving seam, keeping everything after it.

        ``repaired_after_a_sent_tail`` strips the boundary whitespace because its
        callers deliver the two halves as separate messages, where the platform
        drops it. A WeCom rotation cuts one continuous answer, so a boundary space
        is visible answer text — ``…Bearer`` then `` abc…`` reads ``Bearer abc…``.
        This grades the VERBATIM join (no strip) with the same exponential
        step-back the shared helper uses, so the cost stays logarithmic and no
        fixed character window is introduced.
        """
        if not slice_text or not joins_to_a_credential(seam, slice_text, _default_redactor):
            return slice_text
        offset, step = 1, 1
        while offset < len(slice_text):
            if not joins_to_a_credential(seam, slice_text[offset:], _default_redactor):
                break
            step *= 2
            offset = min(len(slice_text), step)
        return CREDENTIAL_REDACTION_TAGS[0] + slice_text[offset:]

    def _roll_if_sealed(self) -> None:
        """Move to a fresh bubble when WeCom has sealed the current one.

        A bubble stops accepting writes after the platform's 10-minute stream
        lifetime (errcode 846608), or if its req_id becomes unroutable (846605).
        The refusal is asynchronous (``send_stream`` reports only that the frame
        reached the socket), so without this a long turn keeps writing into a
        sealed bubble and the rest of the answer is never seen. Rolling keeps what
        the sealed bubble shows and continues in a new one.

        A refusal is only observed on a later push, so the newest frame may be the
        rejected one. The continuation resumes from the frame BEFORE it: one
        frame's text may repeat, which beats a silent hole in the answer.
        """
        sealed = self._client.stream_is_dead(self._stream_id)
        aged = time.monotonic() - self._stream_opened_at >= _STREAM_MAX_AGE_S
        if not sealed and not aged:
            return
        # An aged roll normally has nothing refused, so it resumes exactly after the
        # last frame; replaying one on every aged rotation would duplicate text.
        # The exception is a NON-TERMINAL refusal of the newest frame: with no
        # successor frame to supersede it, it was never delivered.
        # ``stream_had_rejection`` reports that, so the conservative resume follows
        # evidence.
        unconfirmed = sealed or self._client.stream_had_rejection(self._stream_id)
        self._carried = self._prev_sent_abs if unconfirmed else self._sent_abs
        # Both offsets belong to the ABANDONED bubble, so rebase them on the new
        # bubble's start. 846605 refuses every replacement too, and a stale
        # `_prev_sent_abs` would make the next roll resume PAST undelivered text.
        self._prev_sent_abs = self._sent_abs = self._carried
        # If the bubble being abandoned was sealed on a REASONING frame (no answer
        # delivered on it, so ``_carried`` is 0), it still shows that reasoning for
        # good. Carry it as the seam the fresh bubble's answer head is graded
        # against — a key whose prefix ends the reasoning and whose completion opens
        # the answer would otherwise rejoin on screen. When answer was already
        # delivered (``_carried`` > 0) the abandoned bubble shows the answer, not
        # reasoning, so there is no reasoning seam to carry.
        #
        # WeCom is not documented to ACK an accepted frame and a rejection ACK can
        # land late, so a single boolean cannot say WHICH reasoning frame is on
        # screen. ``_shown_reasonings`` therefore carries every candidate still
        # possibly visible (``_push`` never collapses it to the newest), and all of
        # them become seams — over-grading one the reader does not see is cosmetic,
        # missing the one they do see leaks the key.
        #
        # UNION, not replace: a reasoning-only bubble can seal, roll to a fresh
        # bubble that is ALSO refused before any answer (846605 refuses every
        # replacement), and roll AGAIN — still at ``_carried == 0``. The first
        # roll's frozen reasoning is still on screen above both later bubbles, so it
        # is still a seam; replacing ``_reasoning_seams`` with the (now empty, since
        # the roll reset ``_shown_reasonings``) current set would drop it and let
        # the straddling credential through. Accumulate instead, deduped — every
        # candidate is a prefix-extension of its predecessors, so the distinct set
        # stays small and no frozen prefix is ever lost while the answer is empty.
        if self._carried == 0:
            deduped: list[str] = []
            for candidate in (*self._reasoning_seams, *self._shown_reasonings):
                if candidate not in deduped:
                    deduped.append(candidate)
            # No slice here. The SHARED send-stop in ``_push`` counts
            # ``_reasoning_seams`` + ``_shown_reasonings`` against the cap and stops
            # sending reasoning before the combined total can exceed it, so this
            # union is already within bound. Slicing it would be unsound: ``[:cap]``
            # drops the NEWEST frozen prefix, which is the bubble that sealed last
            # and sits immediately above the continuation — exactly the seam a key
            # joins to (nothing follows it, so it is not covered as a prefix of a
            # later frame). The bound is enforced by not sending, never by dropping
            # a retained seam.
            self._reasoning_seams = deduped
        else:
            self._reasoning_seams = []
        self._shown_reasonings = []
        self._stream_id = new_stream_id()
        self._stream_opened_at = time.monotonic()
        self._tool_shown = False
        logger.info(
            "WeCom: continuing the answer in a new bubble (%s)",
            "sealed by the platform" if sealed else "approaching the stream lifetime",
        )

    async def _push(self, *, force: bool) -> None:
        if not self._stream_ok:
            return
        now = time.monotonic()
        if not force and now - self._last_send < _STREAM_THROTTLE_S:
            return
        self._roll_if_sealed()
        # Compose from the answer slice EXPLICITLY, so the answer characters this
        # frame carries are known; recording the full length while sending a capped
        # frame would make a later rotation resume past undelivered text.
        answer = self.text()
        body = answer[self._carried :]
        if not body and self._reasoning:
            if (
                len(self._reasoning_seams) + len(self._shown_reasonings)
                >= _MAX_REASONING_CANDIDATES
            ):
                # The SHARED retention bound (carried seams from prior rolls PLUS
                # this bubble's candidates) is reached. Sending another reasoning
                # frame would either put un-retained text on screen (unsound — the
                # seam grade could then miss the displayed prefix) or force a slice
                # (also unsound — the rotation union would then drop the NEWEST
                # frozen prefix, the one sitting immediately above the continuation,
                # which is exactly the seam a key joins to). So stop sending
                # reasoning updates before any retained seam can be sliced away: the
                # bubble keeps showing the last retained frame, which is still
                # graded, and the finite set stays complete coverage. Nothing of the
                # answer is delivered here, so no progress is recorded; the pace is
                # unaffected. The suppression is COUNTED so ``close()`` can announce
                # it once — the AUTOSDE bound rule requires overflow said out loud,
                # not silently dropped.
                self._suppressed_reasoning += 1
                self._last_send = now
                return
            # Reasoning shows only while the answer is still empty; once real text
            # arrives the answer is what the bubble is for. Nothing of the answer
            # is delivered by this frame, so no progress is recorded for it.
            # Redacted on the JOINED text, not per chunk. The driver already
            # redacts each thinking chunk, but with a plain per-chunk pass rather
            # than the rolling ``StreamRedactor`` it uses for the answer — so a
            # credential split across two chunks survives both halves and is
            # reconstituted right here by the join. Redacting the assembled string
            # at the send boundary closes that, and also covers a credential that
            # was never split. Same placement, and the same reason, as Slack's
            # ``_thinking_text``.
            #
            # The scrub is render-aware (``redact_for_target``), not the literal
            # byte pair: WeCom renders this ``<think>`` block as markdown, so a key
            # split by emphasis (``AKIA**REST**``) or a link would pass a literal
            # scan and be reassembled on screen — the same hazard the answer body
            # is guarded against, on the same renderer.
            reasoning = "".join(self._reasoning)
            reasoning = self.redact_for_target(reasoning)
            reasoning_wrapped = f"<think>{reasoning}</think>"
            self._stream_ok = await self._client.send_stream(
                self._req_id, self._stream_id, reasoning_wrapped, finish=False
            )
            if self._stream_ok:
                # This frame reached the socket, so the reader MAY now see it —
                # record it as a candidate. Store the DISPLAYED form: the wire
                # applies a byte cut (``truncate_utf8`` to ``WECOM_MAX_REPLY_BYTES``)
                # that the renderer's char cap does not reach on this branch, so the
                # untruncated text would grade a seam the reader never sees. Recover
                # the shown reasoning by truncating the wrapped frame exactly as the
                # wire does, then stripping the wrapper the ``<think>`` block hides.
                shown = truncate_utf8(reasoning_wrapped, WECOM_MAX_REPLY_BYTES)
                shown = shown.removeprefix("<think>").removesuffix("</think>")
                # Every frame put on the socket is RETAINED as a candidate — there
                # is no safe point to drop an earlier one, so the list only grows
                # (deduped) within a bubble. The tempting optimisation — collapse to
                # the newest once the stream shows no outstanding rejection, since an
                # accepted frame supersedes the rest on screen — is UNSOUND here:
                # ``send_stream`` never waits for the per-frame ACK (every frame of a
                # turn replays the one inbound req_id, so an ACK cannot be attributed
                # to the frame that drew it), and ``_track_stream`` RETIRES any
                # outstanding non-terminal rejection the instant the next frame is
                # sent. So right after sending frame B, ``stream_had_rejection`` is
                # false for the ordinary case — not because B was accepted, but
                # because nothing has reported on B yet — and B's own rejection ACK
                # can still land late (the comment at ``_roll_if_sealed`` concedes
                # exactly this). Collapsing to ``[B]`` there would discard the
                # earlier frame A that is still what the reader sees when B is then
                # refused, and the rotation seam would grade only B (ending in
                # prose) and pass vacuously while A's credential prefix rejoins the
                # answer on screen. No positive acceptance signal exists, so no
                # candidate is ever provably superseded; keep them all and grade
                # against each. Dedup keeps throttled re-sends of identical reasoning
                # from growing the list, and the COUNT cap checked at the top of
                # this branch bounds distinct frames — by STOPPING further sends, not
                # evicting, so no retained-and-displayed prefix is ever dropped.
                if shown not in self._shown_reasonings:
                    self._shown_reasonings.append(shown)
            self._last_send = now
            return
        footer = f"🔧 正在运行：{self._tool}…" if self._tool else ""
        # Reopens a code fence an earlier, frozen bubble was cut inside.
        reopen = self._fence_reopener() if body else ""
        cap = self.capabilities.max_message_chars
        if cap > 0:
            # The footer is transient decoration; the answer is the payload, so the
            # budget is spent on the answer and the footer only rides along when it
            # fits beside it.
            room = max(0, cap - len(footer) - 2) if footer else cap
            room = max(0, room - len(reopen))
            # Cut where the READER cannot rejoin the halves, rather than at whatever raw
            # character the budget happens to land on. The cap is applied to RAW text
            # while the reader sees the CANONICAL rendering of each piece, so a key the
            # model split with markup is severed by a blind cut: each piece is scrubbed
            # on its own and matches nothing, and the reader's client renders the markup
            # away and rejoins the halves on screen. Nothing after this offset has been
            # delivered, so the next frame of this bubble carries the remainder.
            body = body[: safe_split_offset(body, room, _default_redactor)]
        # Progress is recorded from the RAW slice, before any table conversion: the
        # offsets index ``text()``, and a converted string has a different length.
        sent_abs = self._carried + len(body)
        # Display transform, applied to the slice actually going out. When this
        # slice opens a fresh bubble (``_carried`` advanced past a rotation, or a
        # reasoning-only bubble was sealed before the answer began), grade its head
        # against what the frozen prior bubble still shows — the delivered answer
        # prefix AND any reasoning that bubble was sealed on — so a credential
        # straddling the seam is closed. The sealed bubble cannot be rewritten, so
        # the completion is redacted here or nowhere.
        seams = self._seam_showing()

        def _render(raw: str) -> str:
            # The seam grade runs the display-redaction battery over each frozen
            # prefix, which after a rotation repeats every throttled frame. Offload
            # it so it does not block the event loop — the same reason ``on_done``
            # threads its splits and both sibling channels thread this helper.
            rendered = self._render_slice(raw, final=False, seams=seams)
            return reopen + rendered if rendered else rendered

        body = await asyncio.to_thread(_render, body)
        content = f"{body}\n\n{footer}" if body and footer else (body or footer)
        # The slice was cut in CHARACTERS, but the wire caps BYTES, and the seam
        # repair can prepend a redaction tag that pushes a near-astral slice over
        # 20480 bytes. ``send_stream`` would then ``truncate_utf8`` the overflow away
        # SILENTLY while returning True, yet ``sent_abs`` was fixed from the raw slice
        # and would advance over the dropped suffix — an aged rotation then resumes
        # PAST text the reader never saw. So if the rendered content is over the byte
        # cap, shrink the RAW slice and re-render until it fits, and derive
        # ``sent_abs`` from that shorter raw slice. The remainder rides the next
        # frame of this bubble, exactly as the character cut already intends. (The
        # ``on_done`` path solves the same hazard by re-flowing chunks in byte space.)
        raw = answer[self._carried : sent_abs]
        while content and len(content.encode("utf-8")) > WECOM_MAX_REPLY_BYTES and len(raw) > 1:
            # Scale the raw length down by how far the RENDERED bytes overshot, and
            # always make progress so an awkward ratio cannot spin.
            overshoot = len(content.encode("utf-8"))
            raw = raw[: max(1, min(len(raw) - 1, len(raw) * WECOM_MAX_REPLY_BYTES // overshoot))]
            sent_abs = self._carried + len(raw)
            body = await asyncio.to_thread(_render, raw)
            content = f"{body}\n\n{footer}" if body and footer else (body or footer)
        if not content:
            return
        self._stream_ok = await self._client.send_stream(
            self._req_id, self._stream_id, content, finish=False
        )
        if self._stream_ok:
            self._prev_sent_abs, self._sent_abs = self._sent_abs, sent_abs
        self._last_send = now

    def _fence_reopener(self, *, final: bool = False) -> str:
        """The opener line of a code fence the frozen bubbles leave open, or "".

        A rotation cuts the answer at ``_carried``, wherever the last frame ended,
        so the cut can sit inside a fenced block. The continuation then opens with
        that block's own opener line, the repair ``rebalance_fenced_cuts`` makes at
        every other cut. Display only: the offsets index ``text()`` and never this.

        A cut inside a line is judged with that line whole once it has ended, so a
        cut through a fence's opener line still reopens the block, and a cut through
        its closer line does not reopen a block that line closes. With *final* the
        answer is complete, so its last line has ended too. A cut through an opener
        line shows that line's tail again as the block's first line: cosmetic, and
        the code still reads as code.
        """
        if not self._carried:
            return ""
        text = self.text()
        cut = self._carried
        judged = text[:cut]
        if cut > text.rfind("\n", 0, cut) + 1:
            end = text.find("\n", cut)
            if end >= 0:
                judged = text[: end + 1]
            elif final:
                judged = text + "\n"
        reopen = rebalance_fenced_cuts([judged, ""])[-1]
        return self.redact_for_target(reopen) if reopen else ""

    def _seam_showing(self) -> list[str]:
        """Every frozen prefix a continuation must be graded against, as a list.

        A bubble can be sealed on either kind of content: the answer prefix already
        delivered (``answer[:_carried]``), or — when a seal caught a reasoning-only
        bubble before any answer — the reasoning it still shows. The reasoning side
        is a LIST of candidates (``_reasoning_seams``): WeCom does not confirm which
        reasoning frame the reader sees, so each possibly-visible one is graded. A
        credential whose prefix ends any frozen prefix and whose completion opens
        the continuation would rejoin on screen otherwise, since a sealed frame
        cannot be rewritten.
        """
        answer = self.text()
        delivered = answer[: self._carried] if self._carried else ""
        seams = list(self._reasoning_seams)
        if delivered:
            seams.append(delivered)
        return seams
