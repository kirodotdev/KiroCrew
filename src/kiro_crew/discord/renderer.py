"""Layer 2b -- Discord ``Renderer`` + interactive approval decider.

``DiscordRenderer`` maps the channel-neutral ``OutputEvent`` stream (routed by
the base :class:`Renderer`'s ``dispatch``) onto Discord's REST API:

* ``on_turn_start`` -- typing indicator loop (Discord's lasts ~10s per trigger)
  plus the status ladder's first reaction on the user's own message.
* ``on_text_chunk`` -- throttled in-place ``edit_message`` streaming, with any
  trailing ``[OPTIONS:]`` markup held back from the visible stream. The bubble
  being streamed carries a ⏹ Stop button (``x:<nonce>``); every seal and the
  final edit replace it, and ``on_done`` retires its nonce.
* ``on_thinking`` -- a ``-# 💭`` subtext note, only when ``discord.show_thinking``
  is on; off (the default) reasoning is never accumulated.
* ``on_tool_call`` -- a transient ``🔧 {tool}…`` footer on live frames.
* ``on_prompt_choice`` -- Approve/Deny buttons as a SEPARATE message (so
  streaming edits don't clobber them).
* ``on_compaction`` -- a lightweight "compacting…" note.
* ``on_done`` -- the final edit, splitting long output at the capability's
  char cap, attaching the ``[OPTIONS:]`` button rows to the last chunk, and
  closing with the one-line ``-#`` turn footer (elapsed + context usage).

Progress reactions are the shared ladder from
:mod:`kiro_crew.messaging.status_reactions`, driven through a sink bound to the
user's message: this renderer owns the emoji vocabulary and the REST route,
never the phase machine. ``discord.reactions_enabled`` turns the whole ladder
off.

Discord renders standard Markdown natively, so unlike Telegram there is no
HTML translation pass -- the final seal sends the markdown as-is. Steer
rotation (sealing the pre-steer segment and opening a fresh message headed by
a "↪️ steered" chip) mirrors the Telegram renderer.

Length splitting belongs to :func:`kiro_crew.messaging.split.split_markdown_safe`,
the shared fence-safe splitter. This renderer owns no fence grammar: it consumes
the splitter's streaming contract, which is that every chunk but the last is
sealed (a cut inside a fence carries a synthetic closer and the next chunk
reopens the original opener line) while the final chunk is deliberately left
OPEN. So each sealed chunk is posted verbatim and the final one is retained as
the live buffer, with nothing to append and nothing to undo.

``DiscordApprovalDecider`` is the interactive ladder's awaiter: ``__call__``
registers a Future keyed by ``session:request_id`` and awaits a button press,
denying by default on timeout; the interaction handler resolves it via
``resolve_global``.

Dependency direction is ``discord -> messaging`` (allowed).

``DiscordRenderer`` is composed from owners: the text transforms applied to model output
(``renderer_text``), button rows (``renderer_components``), ``DiscordApprovalDecider``
(``renderer_approval``), typing, reactions and the footers (``renderer_status``) and
chunk intake (``renderer_live``). An owner function whose first parameter is ``self`` is
bound as the class attribute of the same name. This module keeps the renderer's state
and construction, the display-form redaction pass, the throttled live frame, rotation,
the seam grade, outbound images, every sealing path, the reasoning note, the approval
prompt and finalization, and stays the only import path and patch surface:
:mod:`kiro_crew._facade_mirror` carries a patch of one of its names to every owner that
reads it. Which owner takes new work is recorded in
``docs/system-specs/modules/messaging.md`` (Discord's renderer and client composition).
"""

from __future__ import annotations

import asyncio
import importlib as _importlib
import logging
import os
import re
import sys as _sys
import time
import urllib.parse
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

from kiro_crew import _facade_mirror
from kiro_crew.agent_sdk.drivers.acp_vocab import (
    STOP_CLASS_CANCELLED,
    STOP_CLASS_SUCCEEDED,
    classify_stop_reason,
)
from kiro_crew.constants import (
    DENY_CAUSE_APPROVAL_TIMEOUT,
    split_trailing_protocol_suffix,
    strip_control_comments,
)
from kiro_crew.discord import renderer_live as _renderer_live
from kiro_crew.discord import renderer_status as _renderer_status
from kiro_crew.discord.client import (
    DISCORD_MAX_FILE_BYTES,
    DISCORD_MAX_FILES_PER_MESSAGE,
    DISCORD_MAX_TEXT,
    DISCORD_MAX_TOTAL_UPLOAD_BYTES,
    DISCORD_TRANSIENT,
    EDIT_GONE,
    EDIT_OK,
)
from kiro_crew.discord.renderer_approval import DiscordApprovalDecider, approval_prompt_text
from kiro_crew.discord.renderer_components import (
    _STYLE_DANGER,
    _STYLE_SUCCESS,
    build_option_rows,
    build_stop_components,
    register_stop_turn,
    retire_option_selects,
    retire_stop_turn,
)
from kiro_crew.discord.renderer_text import (
    _as_subtext,
    _delivered_form,
    _extract_options,
    _fit_platform_cap,
    _neutralize_md,
    _strip_steering,
)
from kiro_crew.messaging.approval import APPROVAL_TIMEOUT_S
from kiro_crew.messaging.display_safety import (
    redact_for_display,
    safe_split_offset,
    severs_a_credential,
)
from kiro_crew.messaging.outbound_files import (
    ExtractLimits,
    OutboundFile,
    Rejection,
    extract_local_refs_off_loop,
    hide_local_refs,
    protected_ref_spans,
    seam_carries_markup_debt,
)
from kiro_crew.messaging.renderer import (
    Renderer,
    apply_options_cap,
    chunk_text,
    count_redaction_tags,
    new_approval_nonce,
    nonce_eq,
    redaction_notice,
    repaired_after_a_sent_tail,
    session_provenance_tag,
    split_options_trailer,
)
from kiro_crew.messaging.split import (
    bounded_for_delivery,
    fence_line_safe_offset,
    rebalance_fenced_cuts,
    split_markdown_safe,
    split_markdown_safe_with_tier,
)
from kiro_crew.messaging.status_reactions import (
    PHASE_QUEUED,
    PHASE_THINKING,
    PhaseReactionLadder,
    StallEmojis,
    format_turn_status,
    phase_for_tool_title,
)
from kiro_crew.messaging.tables import TABLE_POLICY_CARDS
from kiro_crew.messaging.transport import TransportCapabilities
from kiro_crew.security import redact_credentials, redact_exfiltration_urls
from kiro_crew.sel import sel

if TYPE_CHECKING:
    from kiro_crew.discord.client import DiscordClient
    from kiro_crew.providers.base import LLMProvider

logger = logging.getLogger("kiro_crew.discord.renderer")

#: Sent in place of a length-rotation part that could not be delivered, so the
#: parts on either side of the gap do not read as one continuous answer.
LOST_PART_NOTICE = "Part of this reply may not have been delivered."
#: The stop classes a turn reads as done on; every other class closes as failed.
_ENDED_WELL = frozenset({STOP_CLASS_SUCCEEDED, STOP_CLASS_CANCELLED})

_UPLOAD_LIMITS = ExtractLimits(
    max_files=DISCORD_MAX_FILES_PER_MESSAGE,
    max_total_bytes=DISCORD_MAX_TOTAL_UPLOAD_BYTES,
    max_file_bytes=DISCORD_MAX_FILE_BYTES,
)

_MAX_REJECTION_LINES = 3
_DISCORD_MENTION_AT_RE = re.compile(r"(?:(?<=<)@(?=[!&]?\d+>)|(?<!\w)@(?=(?i:everyone|here)\b))")


def _redact_all(text: str) -> str:
    text, _ = redact_exfiltration_urls(text)
    return redact_credentials(text)[0]


def _redact_transformed(text: str) -> str:
    text, _ = redact_for_display(text, _redact_all)
    return _DISCORD_MENTION_AT_RE.sub("@\u200b", text)


# Min seconds between live streaming edits to one message. Discord rate-limits
# message edits (~5/5s per channel), so we coalesce chunks and edit in place at
# most this often. The final edit always lands regardless of throttle.
_EDIT_THROTTLE_S = 1.2

#: Max reasoning surfaced when ``discord.show_thinking`` is on. Subtext is grey
#: and unscannable in bulk, so the note is a preview: the full reasoning stays in
#: the dashboard Activity panel.
_THINKING_PREVIEW_CHARS = 600


class DiscordRenderer(Renderer):
    """Streams a turn to Discord via in-place message edits + button rows."""

    channel_type = "discord"

    def __init__(
        self,
        client: "DiscordClient",
        channel_id: str,
        capabilities: TransportCapabilities,
        *,
        session_key: str = "",
        uploads_allowed: bool = False,
        upload_root: str = "",
        react_message_id: str = "",
        reactions_enabled: bool = True,
        show_thinking: bool = False,
        show_timing_footer: bool = True,
        now: Callable[[], float] | None = None,
    ) -> None:
        super().__init__(capabilities)
        self._client = client
        self._channel_id = channel_id
        self._session_key = session_key
        # Monotonic clock seam: injectable so the turn footer and the edit
        # throttle are deterministic in tests.
        self._now = now or time.monotonic
        # The user's own message, which the status ladder reacts on. Empty (a
        # caller with no message to mark, e.g. an injected turn) means no ladder.
        self._react_message_id = react_message_id
        self._reactions_enabled = reactions_enabled
        self._ladder: PhaseReactionLadder | None = None
        # Set while the turn waits on a human approval, so the stall watchdog
        # does not mark a turn that is behaving correctly.
        self._ladder_paused = False
        # Set while the agent is done for now and the turn waits for an open card.
        self._person_wait = False
        # When discord.show_thinking is on, reasoning is surfaced as its own
        # subtext note. Off (the default) it is never accumulated at all.
        self._show_thinking = show_thinking
        # discord.show_timing_footer: off, the "-# Finished in …" line is left
        # off the final message and nothing else about the reply changes.
        self._show_timing_footer = show_timing_footer
        self._thinking = ""
        self._thinking_posted = False
        # Read at turn end for the footer's context chip; unbound until the
        # dispatcher hands over the session's provider.
        self._context_source: "LLMProvider | None" = None
        # Turn clock for the footer. Started at construction rather than at
        # on_turn_start because the renderer is built at the head of the turn and
        # the cold start (spawning/handshaking a session) is time the user waited.
        self._t0 = self._now()
        self._upload_root = upload_root if os.path.isabs(upload_root) else ""
        # The session's own scratch directory, set only by the dispatcher beside
        # a valid root (``authorize_upload_root``).
        self._scratch_root = ""
        self._uploads_allowed = uploads_allowed
        self._buf: list[str] = []
        self._segment_uploads_safe = True
        # Delivery transforms never enter the canonical protocol buffer. A
        # snapshot exists only when outbound presentation differs from source.
        self._delivery_text: str | None = None
        self._last_tool = ""
        # Transient tool-activity footer ("🔧 {tool}…") shown ONLY on live
        # streaming frames — never stored in _buf, so seals/finals stay clean.
        self._tool = ""
        self._finalized = False
        self._closed = False
        self._typing_task: "asyncio.Task[None] | None" = None
        # Live edit-streaming state (mirrors the Telegram renderer): the
        # message being edited (None -> next render sends a new one), the last
        # text pushed (skip no-op edits), and the edit throttle timestamp.
        self._stream_mid: str | None = None
        # The turn's Stop button: the nonce its custom_id carries (minted with the
        # first streamed bubble, retired when the turn finalizes) and the one
        # message whose last confirmed state still shows it.
        self._stop_nonce = ""
        self._stop_mid: str | None = None
        self._shown = ""
        # The message the reader last saw, whole, so the next thing shown can be
        # graded against it. A rotation seals a bubble whose tail is a credential
        # PREFIX -- matching nothing, so every scan passes it -- and the characters
        # completing the key arrive in the next bubble, where the reader scrolling
        # the two reads it whole while neither message holds it. Written only once
        # a delivery confirms, in ``_record_sent``.
        self._sent_tail = ""
        # The message that sat ABOVE the currently-open live bubble at the moment
        # that bubble was first sent -- the bubble's own predecessor on screen.
        # ``_sent_tail`` cannot serve this: the fresh send records the bubble's OWN
        # frame into ``_sent_tail`` (so the NEXT fresh message grades against what
        # the reader last saw), which erases the message above. But an EDIT or a
        # SEAL of that same open bubble still lands where the reader already sees
        # it, directly below this predecessor, so its seam must be graded against
        # THIS field -- unchanged by ``_record_sent`` -- not against the bubble's
        # own frame (which would read the bubble as adjacent to itself). Captured
        # when a fresh live send opens the bubble; cleared when the bubble seals or
        # a new one opens.
        self._bubble_above = ""
        # A reasoning note posted BELOW a still-live answer bubble. It is not the
        # predecessor of an edit to that bubble (the bubble is above it), so it is
        # NOT written to ``_sent_tail`` there. But if that edit fails and falls
        # through to a fresh send, that send lands BELOW the note and the note IS
        # its predecessor -- so ``_land_sealed`` grades the fallback send against
        # this before it goes out. Cleared once consumed or once a normal seal
        # records a real predecessor.
        self._pending_note_tail = ""
        # Delivery accounting for `delivery_failed`: how many seals were tried
        # and how many actually reached Discord.
        self._seals_attempted = 0
        self._seals_landed = 0
        # Redaction placeholders in text that actually LANDED, tallied per
        # delivered message's final state (streaming edits supersede each other,
        # so only the sealed form counts). Feeds the post-answer notice.
        self._redacted_creds = 0
        self._redacted_urls = 0
        self._last_edit = 0.0
        # A valid table at the end of a stream may still receive rows. While it
        # is pending, keep it in the buffer instead of freezing a partial card
        # or splitting raw pipes across messages; the final pass converts it.
        self._table_pending = False
        self._seal_count = 0  # rotations so far == index into _steer_texts
        # Chip pending from the last rotation, NOT yet in _buf (materializes
        # only when real post-steer text arrives — see the Telegram renderer).
        self._pending_chip = ""
        # User's own mid-turn steer texts (in order), recorded via note_steer.
        self._steer_texts: list[str] = []
        # A person's steered follow-up sits below the live bubble; set by note_steer.
        self._message_below = False

    async def on_steer_consumed(self, summary: str = "") -> None:
        """Seal the pre-steer segment at the driver's structured boundary."""
        self._materialize_chip()
        # Protocol is recognized only in canonical output. A delivery transform
        # may create marker-shaped text, but that remains ordinary content.
        opts = self._take_canonical_options(hide_partial=True)
        # This segment is terminal, so a trailing table cannot grow.
        await self._convert_tables(final=True)
        await self._rotate_on_length()
        body_text, opts = apply_options_cap(self._segment_text(), opts, self.capabilities)
        self._buf = []
        self._delivery_text = body_text
        # apply_options_cap may EXPAND the body (numbered overflow lines), and
        # the rotation above ran before that expansion -- re-check, or a
        # near-limit answer with over-cap options seals past the transport cap.
        await self._rotate_on_length()
        components = (
            build_option_rows(opts, session_provenance_tag(self._session_key)) if opts else None
        )
        sealed = bool(self._segment_text().strip()) or components is not None
        await self._seal_rotated_part(components=components, extract_uploads=True)
        clean_summary = _neutralize_md(summary)
        if clean_summary:
            chip: str | None = "> ↪️ " + clean_summary
        else:
            chip = self._chip_for_seal(self._seal_count)
        self._seal_count += 1
        self._pending_chip = chip or ""
        self._buf = []
        self._segment_uploads_safe = True
        self._delivery_text = None
        # A bubble that sealed nothing is left only when the person's follow-up was posted
        # below it; a host's own steer posts nothing, so its answer stays in that bubble.
        if sealed or self._message_below:
            mid = self._stream_mid
            if not sealed and mid is not None and self._shown.endswith("…"):
                # The tool line stays above the follow-up as the call's record, so its
                # live "…" goes, and the Stop with it.
                settled = self._seam_against(self._bubble_above, self._shown[:-1])
                if await self._client.edit_message(self._channel_id, mid, settled, components=[]):
                    self._record_sent(settled)
                    if self._stop_mid == mid:
                        self._stop_mid = None
            self._open_new_message()

    async def _rotate_on_length(self) -> None:
        """Rotate overlong output while retaining local refs for semantic seals."""
        limit = self._limit()
        delivery_text = self._delivery_text
        presentation_only = delivery_text is not None
        candidate = delivery_text if delivery_text is not None else "".join(self._buf)
        if len(candidate) <= limit:
            return
        if presentation_only:
            # Terminal table presentation has no future source chunks to map
            # back onto. Splitting it here seals the chunks verbatim with
            # extraction disabled, so the fast path is only correct while the
            # presented text carries nothing to extract -- which is not implied
            # by it being a transform, since a card can preserve a ref that a
            # verbatim seal would then ship as a literal path. When something IS
            # extractable, leave the segment whole: the semantic seal extracts
            # once from complete context and bounds the result itself.
            if self._uploads_enabled() and self._segment_uploads_safe:
                if await asyncio.to_thread(protected_ref_spans, candidate):
                    return
            chunks = await asyncio.to_thread(
                split_markdown_safe, candidate, limit, redactor=_redact_all
            )
            # Card text is model text, and this branch cuts it on the same length
            # budget, so its boundaries carry the same hazard as the source path's.
            # A presentation snapshot reaches the reader without protocol handling,
            # but the splitter still rstrips each chunk and the sink trims what it
            # sends, so the boundary is graded through the same delivered form the
            # source path uses. Modelling trimming a path may not perform only makes
            # the grade stricter, and ONE rule across the sites is what stops the
            # next one being added with a weaker transform.
            if await asyncio.to_thread(severs_a_credential, chunks, _redact_all, _delivered_form):
                # Carve until the REMAINDER fits the budget, not once. This branch
                # is terminal: its last piece is parked as ``_delivery_text`` with
                # no further rotation ahead of it, so the only thing that bounds an
                # over-budget piece is ``_seal_current``'s own re-split -- and that
                # cut is made on length alone, with no credential grade. Taking a
                # single graded offset would therefore buy ONE safe boundary by
                # handing every later boundary in the same text to an ungraded cut,
                # which is the leak this gate exists to close. Each step grades its
                # head against the whole remainder, which is exactly the
                # per-boundary reading ``severs_a_credential`` applies to the
                # finished list. The cost is confined to text that already severs:
                # a candidate the splitter cut safely never reaches this loop.
                graded: list[str] = []
                rest = candidate
                while len(rest) > limit:
                    offset = await asyncio.to_thread(
                        safe_split_offset, rest, limit, _redact_all, _delivered_form
                    )
                    offset = fence_line_safe_offset(rest, offset)
                    if not offset:
                        return
                    graded.append(rest[:offset])
                    rest = rest[offset:]
                # A piece cut inside an open fence is closed and the next reopened;
                # the repaired pieces are what the whole-sequence grade below reads.
                chunks = rebalance_fenced_cuts([*graded, rest])
                if any(len(chunk) > limit for chunk in chunks):
                    return
                # As on the source path: these boundaries are not the ones any
                # tier analysis read, so nothing of this segment is uploaded.
                self._segment_uploads_safe = False
                # The per-step grades are pairwise, and the whole-sequence reading
                # -- every piece redacted alone, then joined -- is not implied by
                # them: canonicalising DROPS a link target, so markup spanning a
                # middle piece can collapse two distant pieces together in a way no
                # single boundary check sees. Ask for that reading once and deliver
                # nothing rather than a list it rejects.
                if await asyncio.to_thread(
                    severs_a_credential, chunks, _redact_all, _delivered_form
                ):
                    return
            for chunk in chunks[:-1]:
                self._buf = []
                self._delivery_text = chunk
                await self._seal_rotated_part()
                self._open_new_message()
            tail = chunks[-1] if chunks else ""
            self._buf = []
            self._delivery_text = tail
            return
        raw, protocol_suffix = split_trailing_protocol_suffix("".join(self._buf))
        # Keep the first complete/still-arriving local image and its suffix in
        # the live tail; splitter-produced chunks are never extraction inputs.
        spans = await asyncio.to_thread(protected_ref_spans, raw)
        if spans:
            hold_at = spans[0][0]
            if hold_at == 0:
                self._buf = [raw + protocol_suffix]
                self._delivery_text = None
                return
            split_source, tail = raw[:hold_at], raw[hold_at:]
            chunks = await asyncio.to_thread(
                split_markdown_safe, split_source, limit, redactor=_redact_all
            )
            sealed = chunks
        else:
            split_source = raw
            chunks, degraded = await asyncio.to_thread(
                split_markdown_safe_with_tier, split_source, limit
            )
            sealed, tail = chunks[:-1], chunks[-1] if chunks else ""
            if not degraded and len(chunks) > 1:
                # No synthetic probe: re-derive the split-tier signal from the
                # split output. A clean line cut still moves a reference across a
                # literalness boundary two ways: a chunk scanned alone carries a
                # span the full text never had (an opener orphaned into the
                # tail), or the sealed prefix leaves markup debt that flips how
                # the live tail's own first marker classifies at the semantic
                # seal.
                for chunk in chunks:
                    if await asyncio.to_thread(protected_ref_spans, chunk):
                        degraded = True
                        break
                if not degraded:
                    # ONE seam-aware check for all markup-debt families. The
                    # tail is later scanned ALONE by the extraction reader, so a
                    # leak is exactly a marker on the tail's first line that the
                    # reader classifies differently with the sealed prefix
                    # present than without it -- an unclosed inline-code run, an
                    # odd backslash escape, an open fence, or a four-wide indent
                    # opened in the sealed prefix (full literal, tail real -> a
                    # source-literal file uploaded), or a mid-line cut leaving
                    # the tail tab-led (full real, tail literal -> the raw local
                    # path shipped as text). ``seam_carries_markup_debt`` asks
                    # the extraction reader itself at a probe marker placed where
                    # the tail's first content sits, so every family -- and any
                    # future one -- is judged with the reader's own segmentation
                    # rather than re-derived per opener kind at the seam.
                    #
                    # Only meaningful when the tail is the source's own
                    # remainder (``split_source.endswith(tail)``). When a fenced
                    # block crosses the limit the splitter builds
                    # ``tail = reopener + remainder`` with a synthetic
                    # ``"```lang\n"`` the source never had, so ``source_head +
                    # tail`` is not the real source and the concatenation's fence
                    # structure is fabricated; that seam sits inside an open
                    # fence, literal in BOTH readings, and the fence-aware
                    # per-chunk span scan above already owns it -- so skip the
                    # seam check when the tail carries a reopener.
                    if split_source.endswith(tail):
                        source_head = split_source[: len(split_source) - len(tail)]
                        if await asyncio.to_thread(seam_carries_markup_debt, source_head, tail):
                            degraded = True
            if degraded:
                self._segment_uploads_safe = False
        # The splitter cuts the RAW buffer on a length budget and each chunk is
        # redacted alone, so a key written with markup through the cut matches
        # nothing in any one chunk while the reader's client renders the markup away
        # and reads them as one key down the screen. The retained tail is graded with
        # the sealed chunks because the splitter never sees the pair: ``tail`` is the
        # remainder this rotation keeps, not one of the chunks it produced. Grade
        # what would actually be DELIVERED, through the SAME transform the offset
        # search below uses -- this gate decides whether that search runs at all, so
        # a gate reading a weaker form than the search hides exactly the boundaries
        # the search exists to move. Trimming can only reveal more severs, never
        # fewer.
        if await asyncio.to_thread(
            severs_a_credential, [*sealed, tail], _redact_all, _delivered_form
        ):
            # Cut where the reader cannot rejoin rather than where the budget lands.
            # The head and the retained remainder are SOURCE slices: splitter output
            # does not concatenate back to its input (a chunk is rstripped, a fence
            # is closed and reopened), so rejoining chunks would hand the user text
            # the model never wrote. The search grades the DELIVERED form, so its
            # answer is one this caller can take -- grading raw and re-checking after
            # would deadlock the segment, since a deterministic search returns the
            # same rejected answer every rotation.
            #
            # A cut inside an open fence is closed on the head and reopened on the
            # tail, the same repair the splitter makes; the budget shrinks by what
            # that repair adds so the sealed head still fits.
            budget = limit
            while True:
                offset = await asyncio.to_thread(
                    safe_split_offset, split_source, budget, _redact_all, _delivered_form
                )
                offset = fence_line_safe_offset(split_source, offset)
                head_len = len(rebalance_fenced_cuts([split_source[:offset], "x"])[0])
                if not offset or head_len <= limit or budget <= 1:
                    break
                budget -= head_len - limit
            # The search grades pairs of ``split_source`` alone, but what ships is
            # ``split_source[offset:]`` with the HELD remainder glued on -- the image
            # reference this rotation keeps out of the splitter. So its answer is a
            # candidate, never a verdict, and two ways it can be the rejected pair
            # again: ``split_source`` already fits the budget (an image starting at
            # or before it) makes the search take its ``limit >= len(text)`` early
            # return, so ``offset`` is the whole string and the re-assignment
            # reproduces the byte-identical pair the gate above just refused; and for
            # a longer source the pair it graded ends at ``split_source``, not at the
            # held tail. Re-grade what is actually delivered and withhold when it
            # still severs, exactly as the presentation branch does.
            candidate_head, candidate_tail = rebalance_fenced_cuts(
                [split_source[:offset], split_source[offset:] + raw[len(split_source) :]]
            )
            candidate_sealed = [candidate_head]
            if offset and len(candidate_sealed[0]) > limit:
                offset = 0
            if offset and await asyncio.to_thread(
                severs_a_credential,
                [*candidate_sealed, candidate_tail],
                _redact_all,
                _delivered_form,
            ):
                offset = 0
            if not offset:
                # Deliver NOTHING: withheld text rides the next rotation, and the
                # final seal redacts the whole segment as one string.
                self._buf = [raw + protocol_suffix]
                self._delivery_text = None
                return
            sealed = candidate_sealed
            tail = candidate_tail
            # The tier analysis that set ``_segment_uploads_safe`` read the
            # splitter's boundary, not this one: a fenced reference the cut now
            # crosses can read as real in the tail. Extract nothing from it.
            self._segment_uploads_safe = False
        for ch in sealed:
            self._buf = [ch]
            self._delivery_text = None
            await self._seal_rotated_part()
            self._open_new_message()
        self._buf = [tail + protocol_suffix]
        self._delivery_text = None

    async def _seal_rotated_part(
        self, *, components: list[dict] | None = None, extract_uploads: bool = False
    ) -> None:
        """Seal one part whose text is dropped next, and mark its place when it never landed.

        A length rotation and a steer boundary both drop the part's text once it is
        sealed and move on, so a part whose every send failed is gone for good while
        the parts after it still go out. Without a mark the reader sees the parts on
        either side of the gap as one continuous answer. The final seal drops its part
        too, as the turn ends, and a lost last part leaves the parts above it, or a
        live bubble stopped mid-sentence, reading as the whole answer. A part with
        nothing to send attempts nothing and gets no mark; a part whose fallback send
        landed is delivered and gets none. ``components`` and ``extract_uploads`` pass
        through to :meth:`_seal_current`; a steer seal and the final seal are
        semantic, so they extract.

        The notice is not counted as a delivery: ``delivery_failed`` stays about
        whether any of the reply reached the reader.
        """
        attempted = self._seals_attempted
        if await self._seal_current(components=components, extract_uploads=extract_uploads):
            return
        if self._seals_attempted == attempted:
            return
        logger.warning("discord: a reply part could not be delivered; marking its place")
        try:
            mid = await self._client.send_message(self._channel_id, LOST_PART_NOTICE)
        except Exception:
            logger.warning("discord: the notice for a lost reply part failed", exc_info=True)
            return
        if mid is not None:
            # The notice is now the last message the reader sees, so the next
            # part's seam is graded against it, and it lands below a held note.
            self._record_sent(LOST_PART_NOTICE)
            self._pending_note_tail = ""

    async def _stream_live(self, *, force: bool = False) -> None:
        """Throttled in-place edit of the current segment. Sends the message on
        first render. The transient ``🔧 {tool}…`` footer is appended ONLY here
        (live frames) — seals and the final render never carry it. ``force``
        bypasses the throttle so a tool-call event surfaces immediately."""
        if self._table_pending:
            return
        now = self._now()
        if not force and now - self._last_edit < _EDIT_THROTTLE_S:
            return
        # Hold back trailing [OPTIONS:] markup only when canonical source owns
        # it. Running the parser on presentation alone could hide authored card
        # text that merely resembles an incomplete directive.
        visible = self._segment_text()
        canonical = _strip_steering("".join(self._buf))
        canonical_body, _ = _extract_options(canonical)
        # Same rule for a control-tag line still arriving (``<!-- keep-vis``):
        # hidden from the live frame like a partial ``[OPTIONS``, and only when
        # the canonical source owns it.
        canonical_body = strip_control_comments(canonical_body, hide_partial=True)
        if canonical_body != canonical:
            body, _ = _extract_options(visible)
            body = strip_control_comments(body, hide_partial=True)
        else:
            body = visible
        if self._uploads_enabled() and self._segment_uploads_safe:
            # Keep image markup off live frames only while a later seal can
            # actually turn it into an attachment.
            body = await asyncio.to_thread(hide_local_refs, body)
        # Unconditional: display-form redaction is a floor, not a side effect of
        # the upload path. Gating it on ``_uploads_enabled()`` meant a restricted
        # session, an unset upload root, or a channel with ``files_outbound``
        # off streamed model text to Discord with only the LITERAL-form redaction
        # ``TurnDriver`` applies — and the display pass exists precisely for the
        # credential that is invisible until Discord renders the markdown away.
        body = _redact_transformed(body)
        footer = f"-# 🔧 {self._tool}…" if self._tool else ""
        if footer:
            room = self._limit() - len(footer) - 2
            text = f"{body[:room]}\n\n{footer}".strip() if room > 0 else footer
        else:
            text = body[: self._limit()]
        if not text or text == self._shown:
            return
        self._last_edit = now
        if self._stream_mid is None:
            # A fresh live bubble is a second sink, not the same message: after a
            # rotation seals a bubble ending in a credential prefix, this frame is
            # where the completing characters first reach the reader, so grade it
            # against the predecessor. The predecessor here is what the reader last
            # saw (``_seam_safe`` reads ``_sent_tail``/note); capture it into
            # ``_bubble_above`` BEFORE ``_record_sent`` overwrites ``_sent_tail``
            # with this frame, so every later EDIT and the SEAL of this same bubble
            # can grade against the message actually above it rather than against
            # the bubble's own frame.
            predecessor = self._seam_predecessor()
            graded = self._seam_safe(text)
            self._shown = graded
            # The Stop button rides on the bubble being streamed, and only on it:
            # later live edits pass no components, which keeps it, and every seal
            # or finalize edit replaces it.
            stop = await self._stop_components()
            mid = await self._client.send_message(self._channel_id, graded, components=stop)
            if mid is not None:
                self._stream_mid = mid
                if stop is not None:
                    self._stop_mid = mid
                # The delivered frame is the predecessor the NEXT fresh message
                # grades against, so record ``graded`` -- not the note -- and then
                # clear the hold. Recording the note would leave ``_sent_tail``
                # naming a bubble two above the frame, so a fallback repost reached
                # by a transient edit failure would grade against the wrong
                # predecessor and could seat a credential's halves in adjacent
                # bubbles. ``_bubble_above`` keeps the message ABOVE this bubble so
                # edits/seals of it grade correctly (see ``_bubble_above``).
                self._bubble_above = predecessor
                self._record_sent(graded)
                self._pending_note_tail = ""
        else:
            # An EDIT rewrites the open bubble in place, below the SAME predecessor
            # it opened under. Grade against ``_bubble_above`` -- NOT ``_sent_tail``
            # (now this bubble's own frame, which would read it as adjacent to
            # itself). Without this the edit ships ungraded text, restoring the
            # credential span the fresh-send grade repaired and delivering the key
            # across the predecessor + this bubble.
            graded = self._seam_against(self._bubble_above, text)
            edited = await self._client.edit_message(self._channel_id, self._stream_mid, graded)
            # Record the edited frame as ``_sent_tail`` -- the message now ON SCREEN,
            # which a later delivery BELOW this bubble grades against -- ONLY when the
            # edit CONFIRMS. ``edit_message`` returns False for any failure (a
            # transient 429/5xx included), and ``_record_sent``'s contract is "called
            # only after a send or edit reports success": recording an unsent frame
            # would make ``_sent_tail`` a message no reader ever saw, so a failed
            # final seal-edit's fallback POST would grade against that phantom
            # predecessor and could seat a credential across two bubbles. On failure
            # leave ``_shown``/``_sent_tail`` on the frame still on screen.
            if edited:
                self._shown = graded
                self._record_sent(graded)

    def authorize_upload_root(self, root: str, scratch_root: str = "") -> None:
        """Authorize the provider's resolved cwd; invalid roots disable uploads.

        *scratch_root* is the session's own ``$KIROCREW_SCRATCH`` directory. It
        is admitted only beside a valid cwd, and extraction re-checks that it is
        one allocation under the managed scratch root
        (``outbound_files.session_scratch_root``) before it counts.
        """
        self._upload_root = root if os.path.isabs(root) else ""
        self._scratch_root = (
            scratch_root if self._upload_root and os.path.isabs(scratch_root) else ""
        )

    def _uploads_enabled(self) -> bool:
        """Require transport capability, an unrestricted session, and a trusted root."""
        return (
            bool(self.capabilities.files_outbound)
            and self._uploads_allowed
            and bool(self._upload_root)
        )

    async def _extract_uploads(self, text: str) -> tuple[str, list[OutboundFile]]:
        """Extract each sealed segment once, off-loop and fail-soft."""
        try:
            result = await extract_local_refs_off_loop(
                text,
                within_root=self._upload_root,
                limits=_UPLOAD_LIMITS,
                scratch_root=self._scratch_root,
            )
        except Exception:
            logger.warning("discord: outbound file extraction failed", exc_info=True)
            return text, []
        if result.rejections:
            sel().log_api_access(
                caller=self._session_key or "discord",
                operation="discord_renderer.upload_files",
                outcome="denied",
                source="discord",
                resources=f"{len(result.rejections)} rejection(s)",
                error=",".join(sorted({item.reason for item in result.rejections})),
            )
        body = result.rewritten_text.strip()
        if not body and not result.files:
            body = text
        if result.rejections:
            body = self._append_rejections(body, result.rejections)
        body = _redact_transformed(body)
        if result.files:
            sel().log_api_access(
                caller=self._session_key or "discord",
                operation="discord_renderer.upload_files",
                outcome="allowed",
                source="discord",
                resources=f"{len(result.files)} file(s)",
            )
        return body, result.files

    def _append_rejections(self, body: str, rejections: list[Rejection]) -> str:
        """Append refusal reasons only when the answer budget permits."""
        for rejection in rejections:
            logger.info("discord: local image not uploaded (%s)", rejection.reason)
        lines = [f"-# ⚠️ {rejection}" for rejection in rejections[:_MAX_REJECTION_LINES]]
        if len(rejections) > _MAX_REJECTION_LINES:
            lines.append(f"-# ⚠️ …and {len(rejections) - _MAX_REJECTION_LINES} more")
        note = "\n".join(lines)
        if len(body) + len(note) + 2 > self._limit():
            return body
        return f"{body}\n\n{note}"

    def _tally_redactions(self, text: str) -> None:
        """Record the redaction placeholders in one LANDED message's final text."""
        cred_count, url_count = count_redaction_tags(text)
        self._redacted_creds += cred_count
        self._redacted_urls += url_count

    async def _maybe_send_redaction_notice(self) -> None:
        """One best-effort notice for the whole turn, after its answer landed.

        Best-effort by the shared contract: the answer is already out, so a
        failed notice send is logged, never raised — losing the notice is a
        degraded warning, failing the turn would discard a delivered reply.
        """
        if not (self._redacted_creds or self._redacted_urls):
            return
        try:
            await self._client.send_message(
                self._channel_id,
                redaction_notice(self._redacted_creds, self._redacted_urls),
            )
        except Exception:
            logger.warning(
                "discord: could not deliver the redaction notice (answer already sent)",
                exc_info=True,
            )

    def _seam_predecessor(self) -> str:
        """The message a FRESH send would land directly below.

        Normally ``_sent_tail`` (the last message delivered). The one exception: a
        reasoning note held at ``_pending_note_tail`` sits BELOW a still-open live
        bubble, so while ``_stream_mid`` is set the note is not the predecessor of
        an EDIT to that bubble -- but the moment the text will be a FRESH message
        (``_stream_mid is None``), it lands below the note and the note is its
        predecessor.
        """
        if self._pending_note_tail and self._stream_mid is None:
            return self._pending_note_tail
        return self._sent_tail

    @staticmethod
    def _seam_against(predecessor: str, text: str) -> str:
        """*text* with its seam to an EXPLICIT *predecessor* repaired.

        The primitive under every grade. An edit, a seal of an open bubble, and a
        fallback repost each know the exact message they land under and pass it in;
        the fresh-send/seal path passes ``_seam_predecessor()``. Grading against the
        wrong predecessor (a bubble's own frame, the message two above it) either
        misses a real cross-message credential seam or eats a leading span of valid
        text -- so the predecessor is always named by the caller, never assumed.
        """
        repaired = repaired_after_a_sent_tail(predecessor, text, _redact_all)
        return repaired if repaired is not None else text

    def _seam_safe(self, text: str) -> str:
        """*text* with its seam to the message above repaired, for a FRESH send.

        The one grader for text that will be SENT as a new message. Callers only
        show text; none of them carries a seam rule of its own, which is what keeps
        a new sealing or streaming path from shipping an open seam. The predecessor
        is ``_seam_predecessor()`` (the last message delivered, or a note held below
        a live bubble once this text will land fresh below it). An EDIT or a SEAL of
        an already-open bubble does NOT use this -- it lands under the message the
        bubble opened beneath (``_bubble_above``), not under the reader's latest
        frame -- so those paths call ``_seam_against(self._bubble_above, ...)``.

        The note is not consumed here (this text is not sent yet and the send can
        fail); ``_land_sealed`` consumes it once a fresh send lands.

        It does NOT record the predecessor. What the next thing shown must be graded
        against is the message the reader can SEE, and text this returns has not been
        sent yet: every send and edit path below can fail, and recording here would
        make unsent text the predecessor, after which the next delivered message
        gives up a leading span for a key nobody ever read. ``_record_sent`` is
        called once a delivery path confirms.
        """
        return self._seam_against(self._seam_predecessor(), text)

    def _record_sent(self, text: str) -> None:
        """Remember *text* as the message the next seam is graded against.

        Called only after a send or edit reports success, and with the text that
        actually went out -- which is not always the text ``_seam_safe`` returned: a
        payload over the platform cap is cut again after that point, so the last
        piece shown is what the reader is looking at.
        """
        self._sent_tail = text

    async def _stop_components(self) -> list[dict] | None:
        """The Stop row for a fresh live bubble, or ``None`` when it gets none.

        Only a turn that holds its session gets one: ``bind_context_source`` runs
        once the session is acquired, so a hook auto-reply (which acquires nothing
        and may stream beside another turn on the same key) never offers a Stop that
        would cancel that other turn. The nonce is minted once per turn; a
        finalized turn mints nothing.

        A bubble still showing Stop is cleared before a new one gets it, so at most
        one message carries the button: that bubble's seal edit failed and its text
        went out as a fresh send instead, or settling its tool line at a steer failed.
        """
        if self._finalized or self._context_source is None or not self._session_key:
            return None
        if not self._stop_nonce:
            # The driver streams in the task that claimed the session, so this is
            # the task the session manager names as the turn's holder.
            self._stop_nonce = register_stop_turn(
                self._session_key, self._channel_id, asyncio.current_task()
            )
        await self._clear_stop_button()
        return build_stop_components(self._stop_nonce)

    async def _clear_stop_button(self) -> None:
        """Best-effort: take the Stop button off the message still showing it.

        Only reached for a bubble whose seal, finalize or steer-settle edit did not
        land, since a landed one replaced the button. Harmless when it fails too: the
        nonce is retired at turn end, so a press on a leftover button stops nothing.
        """
        mid, self._stop_mid = self._stop_mid, None
        if mid is None:
            return
        try:
            await self._client.edit_message_components(self._channel_id, mid, [])
        except Exception:
            logger.debug("discord: clearing a leftover Stop button failed", exc_info=True)

    async def _land_sealed(
        self,
        text: str,
        files: list[OutboundFile],
        components: list[dict] | None,
    ) -> bool:
        """Edit first, then send; fail softly so recovery can restore markup.

        A fresh send that Discord refused with a 429 is sent once more after the
        hold the client recorded for it; no other failure is re-sent here.
        """
        self._seals_attempted += 1
        try:
            edit_outcome = EDIT_OK
            if self._stream_mid is not None:
                # An EDIT rewrites the open bubble in place, below the SAME message
                # it opened beneath (``_bubble_above``). Grade against that -- not
                # ``_sent_tail`` (this bubble's own frame). ``_seal_current`` no
                # longer grades the edit path (it cannot, ``_sent_tail`` names the
                # wrong predecessor there), so this is the one grade the sealed edit
                # gets; without it the seal ships ungraded text and restores the
                # credential span the fresh-send grade repaired.
                edited = self._seam_against(self._bubble_above, text)
                # A sealed bubble has stopped streaming, so its components are
                # REPLACED -- the options, or ``[]`` -- never left as they were:
                # ``None`` would keep the live Stop button, and adding a Stop row
                # beside five option rows would have Discord refuse the whole edit.
                edit_outcome = await self._client.edit_message_with_files_outcome(
                    self._channel_id,
                    self._stream_mid,
                    edited,
                    files,
                    components=[] if components is None else components,
                )
                if edit_outcome == EDIT_OK:
                    if self._stop_mid == self._stream_mid:
                        self._stop_mid = None
                    self._seals_landed += 1
                    self._tally_redactions(edited)
                    self._record_sent(edited)
                    return True
                if edit_outcome == EDIT_GONE and self._stop_mid == self._stream_mid:
                    # Deleted, so nothing is left to clear.
                    self._stop_mid = None
                # The edit did not land: fall through to a fresh send.
                self._stream_mid = None
            # Any fresh send lands BELOW the message the reader currently sees --
            # the first chunk of a finalized answer with a trailing note above it, a
            # chunk whose sibling edited that bubble, or an edit that FAILED. The
            # predecessor depends on WHY the edit failed. A note held above the
            # bubble wins whenever it is the last visible message. Otherwise:
            #   * EDIT_GONE -- the bubble was DELETED (a moderator/automod 404), so
            #     the message now on screen is the one that was ABOVE it,
            #     ``_bubble_above``; grading against the deleted frame (``_sent_tail``)
            #     would leave the seam to the visible neighbour ungraded and could
            #     reconstruct a credential across two visible messages.
            #   * EDIT_FAILED / no edit attempted -- a transient failure leaves the
            #     bubble ON SCREEN, so this POST lands below that frame, ``_sent_tail``.
            # ``_seal_current`` grades only the FIRST fresh chunk (via ``_seam_safe``),
            # and an edit that fell through was never graded there, so this is where
            # the fallback send is repaired. The note is NOT cleared until the send
            # LANDS: a failed send discards nothing.
            visible_predecessor = (
                self._bubble_above if edit_outcome == EDIT_GONE else self._sent_tail
            )
            fallback_predecessor = self._pending_note_tail or visible_predecessor
            if fallback_predecessor:
                regraded = self._seam_against(fallback_predecessor, text)
                text = regraded
            result = await self._client.send_message_result(
                self._channel_id, text, files=files, components=components
            )
            if result.outcome == DISCORD_TRANSIENT and result.status == 429:
                # The client serves at most ``_MAX_RETRY_AFTER_SECS`` of a 429
                # inside one call and then gives up with the route still held for
                # what Discord asked. A 429 certifies the create did not land, so
                # this one re-drive cannot post the part twice; its pre-call wait
                # serves that hold first. Every other failure (a timeout or 5xx
                # that may have landed included) is not sent again.
                result = await self._client.send_message_result(
                    self._channel_id, text, files=files, components=components
                )
            landed = bool(result)
            if landed:
                self._seals_landed += 1
                self._tally_redactions(text)
                self._record_sent(text)
                # Consumed only now: only the first fresh send that ACTUALLY landed
                # below the note owns that seam; later ones grade against the chunk
                # before them via ``_record_sent``.
                self._pending_note_tail = ""
            return landed
        except Exception:
            logger.warning("discord: sealing the segment failed", exc_info=True)
            return False

    @property
    def delivery_failed(self) -> bool:
        """True when this renderer tried to land output and NOTHING arrived.

        The dispatcher records a turn's outcome from what the provider produced,
        which says nothing about whether the user ever saw it: a revoked token or
        a lost network makes every send fail while the turn still returns its
        accumulated text, and the turn is then filed as a success with no reply
        anywhere. This is the observable that distinguishes the two.

        Deliberately "attempted and none landed" rather than "any failed": a
        single failed length-rotation whose retry succeeded still reached the
        user, and treating that as a failed turn would trade a silent success for
        a false alarm.
        """
        return self._seals_attempted > 0 and self._seals_landed == 0

    async def _seal_current(
        self,
        *,
        components: list[dict] | None = None,
        extract_uploads: bool = True,
    ) -> bool:
        """Land one segment; only semantic seals may extract local images.

        Returns True when the segment (or its markup-recovery) reached the
        channel, False when there was nothing to land or every send failed. A
        caller that discards ``_buf`` after sealing must gate that on this, so a
        segment that never reached the reader is retried rather than dropped.

        Length rotations pass ``extract_uploads=False`` and seal shared-splitter
        chunks verbatim. Semantic steer/final seals extract once from complete
        source context, then split the transformed text. Every payload is bounded
        again for the shared splitter's documented scaffolding exception.
        """
        source = self._segment_text()
        files: list[OutboundFile] = []
        if extract_uploads and source and self._uploads_enabled() and self._segment_uploads_safe:
            # ``_extract_uploads`` applies the display sink itself, on the text it
            # rewrote — the removal of image markup is one of the transforms that
            # can reassemble a credential, so it has to be redacted after.
            text, files = await self._extract_uploads(source)
        else:
            # Every other route to this sink — a length rotation, a restricted
            # session, an unset upload root — carries model text too, and the
            # display pass is a floor rather than a consequence of extracting
            # files. Skipping it here let a markdown-split credential reach a
            # guild thread that only the literal-form redactor had seen.
            text = _redact_transformed(source)
        if not text.strip() and not files:
            if components is None:
                return False
            text = "…"

        # Graded against the message above, but ONLY when this seal will SEND the
        # text as a new message (``_stream_mid is None``). When the live bubble is
        # still open, ``_land_sealed`` EDITS it in place, and grading against
        # ``_sent_tail`` -- that same bubble's own earlier frame -- would read the
        # bubble as adjacent to itself and replace valid leading text with a
        # redaction marker. An edit replaces the bubble whole, so its seam with the
        # message above was already graded on the fresh send that opened it. This
        # sink is still the one place a shown SEND's text is decided, so the fresh
        # path grades here; the edit path carries no new seam to grade.
        if self._stream_mid is None:
            text = await asyncio.to_thread(self._seam_safe, text)
        chunks = [text]
        if len(text) > DISCORD_MAX_TEXT:
            chunks = await asyncio.to_thread(
                split_markdown_safe, text, DISCORD_MAX_TEXT, redactor=_redact_all
            )
        # Bounded and graded rather than flattened blind: the credential-aware cut
        # above can DECLINE to cut and answer with the text whole, and this cap
        # truncates a larger payload after every scan has run. ``_fit_platform_cap``
        # is handed in as the cutter because it is the last resort for exactly the
        # chunk the fence-aware splitter cannot get under the cap, and the grade
        # then covers the boundaries that blind cut creates.
        chunks = await asyncio.to_thread(
            bounded_for_delivery, chunks, DISCORD_MAX_TEXT, _redact_all, _fit_platform_cap
        )
        all_landed = True
        for index, chunk in enumerate(chunks):
            part_files = files if index == 0 else []
            final = index == len(chunks) - 1
            if not await self._land_sealed(chunk, part_files, components if final else None):
                if part_files:
                    break
                # A non-file chunk failed to land: skip it, but the segment is NOT
                # fully delivered, so the seal must report False. A caller that
                # discards ``_buf`` on a True would otherwise drop this chunk from
                # any later delivery with no retry and no ``delivery_failed``.
                all_landed = False
                continue
            if not final:
                self._open_new_message()
        else:
            return all_landed

        # Multipart is all-or-nothing. Restore the source markup, but redact its
        # DISPLAY form before any fallback split/send so formatting cannot hide
        # a credential that Discord reconstructs for the reader.
        logger.warning(
            "discord: upload of %d file(s) failed; re-posting the segment with its markup",
            len(files),
        )
        try:
            source = _redact_transformed(source)
            # Graded like every other shown text, and for the reason this branch
            # exists: it is reached when the files-bearing chunk fails to land, an
            # ordinary transient, and what it posts sits under a message already
            # sealed. Without this the recovery ships the un-repaired suffix of a
            # credential whose prefix is in that sealed message, and the record
            # below then makes the recovery chunk the next seam's predecessor as
            # though it had been graded.
            source = await asyncio.to_thread(self._seam_safe, source)
            recovery = [source]
            if len(source) > DISCORD_MAX_TEXT:
                recovery = await asyncio.to_thread(
                    split_markdown_safe, source, DISCORD_MAX_TEXT, redactor=_redact_all
                )
            recovery = await asyncio.to_thread(
                bounded_for_delivery, recovery, DISCORD_MAX_TEXT, _redact_all, _fit_platform_cap
            )
            landed_any = False
            for index, chunk in enumerate(recovery):
                # The recovery lands below a note still held above the bubble whose
                # upload failed, so the note is the predecessor of the FIRST
                # recovery chunk. Grade it against the note, and consume the note
                # once a recovery send lands so a later segment grades against the
                # recovery tail, not the stale note.
                if self._pending_note_tail:
                    regraded = repaired_after_a_sent_tail(
                        self._pending_note_tail, chunk, _redact_all
                    )
                    if regraded is not None:
                        chunk = regraded
                if await self._client.send_message(
                    self._channel_id,
                    chunk,
                    components=components if index == len(recovery) - 1 else None,
                ):
                    landed_any = True
                    self._tally_redactions(chunk)
                    self._record_sent(chunk)
                    self._pending_note_tail = ""
            if landed_any:
                # This recovery IS a delivery, so it has to answer to
                # `delivery_failed`. Only the LANDED count moves: the seal that
                # sent us here already counted its attempt, and counting a second
                # one would make a recovered turn look like two failures. Without
                # this the reply reaches the user while the turn reports
                # undelivered, and the cron leg then re-alerts over Slack and
                # refuses to advance its dedup hash -- a duplicate for a message
                # that arrived.
                self._seals_landed += 1
            return landed_any
        except Exception:
            logger.warning("discord: markup fallback after a failed upload failed", exc_info=True)
            return False

    async def _flush_thinking(self, *, from_on_done: bool = False) -> None:
        """Post the accumulated reasoning once, as its own subtext message.

        Its own message rather than the answer bubble: the answer is edited in
        place for the whole turn, so reasoning parked there would be overwritten
        by the next frame. ``show_thinking`` is not re-checked here: ``on_thinking``
        is the single gate, and it accumulates nothing while the toggle is off.

        ``from_on_done`` is set by the finalize call: there the answer segment must
        NOT be sealed here, because ``on_done`` still has to run its own
        finalization over it (canonical ``[OPTIONS:]`` -> button rows, final table
        conversion, the turn footer). Sealing it early would ship the answer
        un-finalized and leave ``on_done`` an empty segment that posts a spurious
        placeholder. The note is still posted -- a reasoning-only turn wants it --
        but the buffer is left for ``on_done`` to finalize and land.
        """
        if self._thinking_posted:
            return
        reasoning, self._thinking = self._thinking.strip(), ""
        if not reasoning:
            return
        self._thinking_posted = True
        # Redact BEFORE the preview cut: trimming first can leave a fragment the
        # credential matchers do not recognise.
        body = _redact_transformed(reasoning)
        if len(body) > _THINKING_PREVIEW_CHARS:
            body = body[:_THINKING_PREVIEW_CHARS].rstrip() + "…"
        # Seal any answer already streamed into the live bubble BEFORE the note is
        # posted, so the reasoning reads below a finished answer segment. Sealing
        # consumes ``_buf`` and clears ``_stream_mid``, which is what keeps the next
        # send from RE-POSTING the text the live bubble already shows (``_buf`` still
        # holds that segment here, since ``on_text_chunk`` flushes reasoning before
        # appending the new chunk) and keeps the seam record correct (a fresh
        # message below the note is what the next delivery grades against, not the
        # bubble above it).
        #
        # Guarded to the ONE state this seal is sound for -- a live bubble mid-turn
        # with an ordinary text segment:
        #   * NOT from ``on_done`` -- finalize seals with its own markers/footer;
        #   * NOT while a table is mid-stream (``_table_pending``) -- that would
        #     sever the table and strand header-less continuation rows, the same
        #     state ``_stream_live`` refuses and ``on_text_chunk`` skips length rotation for;
        #   * NOT when the segment carries a protected local-image ref -- the seal
        #     with ``extract_uploads=False`` would ship the raw absolute path and
        #     lose the upload, the hold every other landing path applies.
        # And ``_buf`` is discarded ONLY when the seal actually LANDED: ``_seal_current``
        # swallows a failed send, so an unconditional clear would drop a segment the
        # reader never saw with no retry and no ``delivery_failed``.
        tool_line_mid: str | None = None
        if (
            not from_on_done
            and self._stream_mid is not None
            and not self._table_pending
            and not await asyncio.to_thread(protected_ref_spans, self._segment_text())
        ):
            if await self._seal_current(extract_uploads=False):
                self._buf = []
                self._delivery_text = None
                self._open_new_message()
            elif not self._segment_text().strip():
                # Nothing sealed because the bubble shows only the tool line: the note
                # replaces that line, and once that edit lands the answer opens below it.
                tool_line_mid = self._stream_mid
        note = _as_subtext(f"💭 {body}")
        try:
            posted: str | None = None
            if tool_line_mid is not None and await self._client.edit_message(
                self._channel_id, tool_line_mid, note, components=[]
            ):
                posted = tool_line_mid
                self._open_new_message()
                if self._stop_mid == tool_line_mid:
                    self._stop_mid = None
            if posted is None:
                posted = await self._client.send_message(self._channel_id, note)
        except Exception:
            logger.debug("discord: thinking note send failed", exc_info=True)
            return
        if posted is None:
            return
        # Counted only once the note landed: the turn's redaction notice must not
        # report a redaction in text the reader never received.
        self._tally_redactions(body)
        # Record the note as the seam predecessor ONLY when the next thing shown
        # will land BELOW it -- i.e. no live bubble is still open above it
        # (``_stream_mid is None``). Then the note is genuinely the last message on
        # screen, and grading the next delivery against it is correct: a preview
        # tail ending in a credential prefix, completed by that delivery's leading
        # characters across two messages, is the leak this record guards.
        #
        # But when ``_stream_mid`` is STILL set -- the ``from_on_done`` path skips
        # the seal, and a declined seal or a failed tool-line edit leaves it too -- the
        # next thing shown is an EDIT of the bubble ABOVE the note, not a message
        # below it. Recording the note as that edit's predecessor would grade the
        # older bubble's own text against the note and, when the two join into a
        # key, replace a leading span of VALID answer text with a redaction tag.
        # So leave ``_sent_tail`` alone here; the finalize path records the bubble
        # it actually lands.
        #
        # Not graded on the way in, deliberately: ``💭 `` is unconditional and
        # survives rendering, so it separates this text from the message above in
        # the only form the reader sees; grading ``body`` would model an adjacency
        # that does not exist and give up a leading span for a key the emoji broke.
        if self._stream_mid is None:
            self._record_sent(note)
        else:
            # A live bubble is still open ABOVE the note, so the note is not the
            # predecessor of that bubble's next EDIT. But should that edit fail and
            # fall through to a fresh send, that send lands BELOW the note -- hold
            # the note so ``_land_sealed`` can grade the fallback against it. See
            # ``_pending_note_tail``.
            self._pending_note_tail = note

    async def on_prompt_choice(
        self,
        options: list[dict[str, Any]],
        request_id: str | int,
        tool_title: str = "",
        tool_purpose: str = "",
        tool_input: str = "",
    ) -> None:
        # Approve/Deny as a SEPARATE message so ongoing streaming edits to the
        # answer bubble don't clobber the buttons. custom_id carries a
        # per-prompt nonce (a:<request_id>:<nonce>:<1|0>, well under Discord's
        # 100-char cap) so a stale button from a reused request ID can never
        # resolve a later prompt; the interaction handler validates it via
        # ``resolve_global``.
        rid = str(request_id)
        key = DiscordApprovalDecider.key(self._session_key, rid)
        nonce = DiscordApprovalDecider.register_nonce(key)
        components = [
            {
                "type": 1,
                "components": [
                    {
                        "type": 2,
                        "style": _STYLE_SUCCESS,
                        "label": "✅ Approve",
                        "custom_id": f"a:{rid}:{nonce}:1",
                    },
                    {
                        "type": 2,
                        "style": _STYLE_DANGER,
                        "label": "🚫 Deny",
                        "custom_id": f"a:{rid}:{nonce}:0",
                    },
                ],
            }
        ]
        # The title, purpose and input are LLM-authored and Discord renders the
        # message as markdown, so each goes through the same display-form scan as
        # streamed text, off the loop. The driver's byte-level pass sees `AKIA**…**`
        # as broken while the rendered prompt shows it whole -- the reason
        # _redact_transformed exists.
        # The request's OWN title only. No tool call id reaches this prompt, so the
        # last tool_call seen (`_last_tool`) cannot be tied to the request and is
        # never used: an untitled request reads `this tool` (approval_prompt_text).
        try:
            content = await asyncio.to_thread(
                approval_prompt_text,
                tool_title,
                tool_purpose,
                tool_input,
                _redact_transformed,
                _redact_all,
                self.prompt_mcp_identity,
            )
            # A turn parked on a human is not a stalled turn: hold the watchdog until
            # the next real activity (``_note_progress``) resumes it, so waiting for
            # an approval never earns the "gone quiet" mark.
            if self._ladder is not None and not self._ladder_paused:
                self._ladder_paused = True
                self._ladder.pause_stall_watchdog()
            posted = await self._client.send_message(
                self._channel_id, content, components=components
            )
            if not posted:
                # This client reports a failed send by RETURNING no message id
                # rather than by raising -- a revoked token, a channel it cannot
                # write to, a deleted thread, a rate limit or 5xx past its
                # retries -- so the ``except`` below does not cover it. Nothing is
                # on screen to press, and the driver awaits the decision next, so
                # record the refusal on the reservation it is about to adopt: it
                # denies at once instead of spending the whole window on a prompt
                # nobody can see and reporting that as an expiry.
                DiscordApprovalDecider.refuse_undelivered(key)
                logger.warning(
                    "Discord: the approval prompt for %s was not accepted by the "
                    "channel; refusing the request rather than waiting it out",
                    rid,
                )
        except BaseException:
            # The prompt never reached the channel, so nothing can be pressed and
            # no wait will run the ``finally`` that normally closes this window.
            # Retire it here instead of leaving a live nonce and reservation for a
            # prompt nobody saw. Raised on, so the turn fails with the send's own
            # error.
            DiscordApprovalDecider.retire(key)
            raise

    async def on_compaction(self, context_usage_pct: float) -> None:
        try:
            await self._client.send_message(self._channel_id, "🗜️ Compacting context…")
        except Exception:
            logger.debug("Discord: compaction notice send failed", exc_info=True)

    async def on_done(self, stop_reason: str = "") -> None:
        if self._finalized:
            return
        self._finalized = True
        # The turn is over, so its Stop button stops nothing from here on -- least
        # of all the next turn on this session, which can start once the dispatcher
        # releases it after ``close()``. Retired before the first await, so no
        # raise or cancellation in the finalization below can skip it.
        retire_stop_turn(self._stop_nonce)
        self._stop_typing()
        # Only a succeeded or cancelled stop reads as done. Every other class is a
        # failure: the ``error:`` family the ACP layer synthesises (a tool stall,
        # a pipe death), a refusal, the limit and timeout stops, and the bare
        # ``error`` this renderer's own teardown passes.
        ok = classify_stop_reason(stop_reason).name in _ENDED_WELL
        if self._ladder is not None:
            self._ladder.finalize(error=not ok)
        # Reasoning that arrived without any answer text still belongs to the
        # user (no-op when show_thinking is off or it already landed). from_on_done
        # posts the note but does NOT seal the answer segment -- on_done finalizes
        # it below (options -> buttons, final tables, footer) and lands it itself.
        await self._flush_thinking(from_on_done=True)
        # Flush any trailing rotation, then finalize the current segment with
        # the [OPTIONS:] button rows attached to the last chunk.
        await self._rotate_at_markers()
        self._materialize_chip()
        # Consume protocol before table cards can join cells into marker-shaped
        # display text. Presentation output is never reinterpreted as control.
        opts = self._take_canonical_options(hide_partial=False)
        # The stream is over, so a trailing table run is complete.
        await self._convert_tables(final=True)
        body_text, opts = apply_options_cap(self._segment_text(), opts, self.capabilities)
        self._buf = []
        self._delivery_text = body_text
        components = (
            build_option_rows(opts, session_provenance_tag(self._session_key)) if opts else None
        )
        # No-rotation fallback: steers were injected but no marker rotated —
        # prepend one summary chip so they're still shown. The chip is the USER's
        # words, so it is kept apart from the body test below: a turn whose only
        # content is the chip produced no reply, and must take the placeholder
        # path (with the chip riding on it) rather than close on the chip alone
        # under a "Finished in" footer.
        steer_summary = ""
        if self._seal_count == 0 and self._steer_texts:
            quoted = [q for q in (_neutralize_md(t) for t in self._steer_texts) if q]
            if quoted:
                steer_summary = "> " + " · ".join(quoted)
                body = self._segment_text().strip()
                if body:
                    self._delivery_text = steer_summary + "\n\n" + body
        await self._rotate_on_length()
        if not self._segment_text().strip():
            # Nothing to post. Earlier rotated segments carried the turn ->
            # stay silent; otherwise show a placeholder. An extracted button
            # row (options-only body) must ALWAYS reach the user. A seal count
            # alone does not prove a segment carried anything: an acked steer
            # rotates the pre-steer segment even when it was empty, and
            # `_seal_current` posts nothing for it. The driver's verdict is the
            # authority on "the whole turn had no text" -- when it holds one,
            # this is the only chance to say so, and the dispatcher is about to
            # record the notice as posted. A turn that failed (an ``error:`` stop
            # such as a tool stall included) is not carried: the live bubble its
            # `🔧 {tool}…` frame opened gets the failure text below.
            carried = self._seal_count > 0 and components is None and not self.empty_turn_notice
            if carried and ok:
                await self._maybe_send_redaction_notice()
                return
            # The driver's verdict first: a turn that CLOSED with no text is
            # told so in words, never handed the same "…" the live frame showed
            # while it was running -- under a "Finished in" footer that glyph
            # reads as a finished reply. The bare ellipsis remains only for a
            # close the driver did not judge (a cancel); a close after an
            # exception keeps the explicit error placeholder.
            placeholder = self.empty_turn_notice or ("…" if ok else "⚠️ Error — please try again")
            if steer_summary:
                # The chip is the USER's typed words, and this path hands them to
                # the client directly rather than through `_seal_current`, so the
                # display-form redaction every other route to the sink applies is
                # applied HERE: under a shared DM scope the steer can be another
                # person's, and a credential in it must not land in this thread.
                # Redacted before the bound below, since a placeholder tag can be
                # longer than the bytes it replaces.
                steer_summary = _redact_transformed(steer_summary)
                # The chip rides on the placeholder instead of going through the
                # length rotation, and the client cuts one payload at the platform
                # cap, so the chip is bounded HERE: each steer is already capped by
                # ``_neutralize_md``, but a burst of them can outgrow one message,
                # and a cut that ate the notice would hand the user their own
                # quoted words as the whole reply -- the exact unexplained close
                # this path exists to end. ``_limit`` holds back the footer's room.
                room = self._limit() - len(placeholder) - 2
                if room <= 1:
                    steer_summary = ""
                elif len(steer_summary) > room:
                    steer_summary = steer_summary[: room - 1].rstrip() + "…"
                if steer_summary:
                    placeholder = f"{steer_summary}\n\n{placeholder}"
            placeholder = self._with_turn_footer(placeholder)
            # Counted, because when no earlier segment sealed, this placeholder
            # (or an options-only button row, which IS the payload) is the turn's
            # ENTIRE delivery. Leaving it unaccounted let a turn whose only output
            # failed to send report as delivered, which is the exact
            # succeeded-with-no-reply case `delivery_failed` exists to catch.
            self._seals_attempted += 1
            # ``[]`` without options: ``None`` would keep the live Stop button.
            landed = self._stream_mid is not None and await self._client.edit_message(
                self._channel_id,
                self._stream_mid,
                placeholder,
                components=[] if components is None else components,
            )
            if landed and self._stop_mid == self._stream_mid:
                self._stop_mid = None
            # An edit that did not land falls through to a fresh send, as
            # `_land_sealed` does: otherwise the live "🔧 tool…" frame is the
            # turn's last word and the notice or option buttons never appear.
            if not landed and await self._client.send_message(
                self._channel_id, placeholder, components=components
            ):
                landed = True
            if landed:
                self._seals_landed += 1
                self._tally_redactions(placeholder)
            await self._maybe_send_redaction_notice()
            return
        # The footer rides on the final segment rather than as its own message:
        # one turn, one bubble, and Discord charges rate budget per message.
        # Appended AFTER the length rotation so it always lands on the LAST
        # chunk, and after the empty-body check so a silent turn stays silent.
        # Written to the DELIVERY snapshot, not to `_buf`: the snapshot is what
        # `_segment_text` answers with once set, and `on_done` sets it above -- so a
        # footer appended to the buffer is simply not what ships. Presentation-only
        # by construction, which is what this snapshot is for; the canonical text
        # history and the transcript read is untouched.
        self._delivery_text = self._with_turn_footer(self._segment_text())
        await self._seal_rotated_part(components=components, extract_uploads=True)
        await self._maybe_send_redaction_notice()

    def bind_context_source(self, provider: "LLMProvider | None") -> None:
        """Authorize the session provider the turn footer reads usage from.

        Bound by the dispatcher once the session exists; read at turn END, so
        the chip reports the window as the user leaves it, not as it started.

        Bound once the turn holds the session, which is also when this turn
        supersedes the choice menus the session's last answer offered: a turn
        that waited for the session retires menus the turn before it posted.
        """
        self._context_source = provider
        retire_option_selects(session_provenance_tag(self._session_key))

    def _limit(self) -> int:
        # Leave headroom below the 2000-char cap for the chip/footer overhead
        # so a chunk can never overflow and get cut mid-word by the API.
        cap = self.capabilities.max_message_chars or 1900
        return max(500, cap - 100)

    async def close(self) -> None:
        """Idempotent teardown: stop the typing indicator, finalize the turn if
        it never reached on_done, take off a Stop button no finalize edit
        replaced, and drain the status ladder.

        The ladder is closed LAST and awaited: its debounce and stall timers are
        loop callbacks and its emoji edits are tasks, so a turn torn down by an
        exception would otherwise leave both running against a finished turn.
        """
        self._stop_typing()
        try:
            if not self._finalized:
                await self.on_done(stop_reason="error")
        finally:
            # Every finalize edit that landed replaced the Stop button; this takes
            # it off a bubble whose edit did not, or that a silent close or a
            # raising finalize left in place. Its nonce is already retired.
            await self._clear_stop_button()
        ladder, self._ladder = self._ladder, None
        if ladder is not None:
            await ladder.close()

    # Bound from renderer_status: typing, reactions, footers.
    on_turn_start = _renderer_status.on_turn_start
    on_person_wait = _renderer_status.on_person_wait
    _ensure_ladder = _renderer_status._ensure_ladder
    _set_phase = _renderer_status._set_phase
    _note_progress = _renderer_status._note_progress
    _typing_loop = _renderer_status._typing_loop
    _stop_typing = _renderer_status._stop_typing
    on_thinking = _renderer_status.on_thinking
    on_tool_call = _renderer_status.on_tool_call
    _context_pct = _renderer_status._context_pct
    _with_turn_footer = _renderer_status._with_turn_footer

    # Bound from renderer_live: chunk intake.
    on_text_chunk = _renderer_live.on_text_chunk
    on_refusal_hop = _renderer_live.on_refusal_hop
    _render_tables_for_delivery = _renderer_live._render_tables_for_delivery
    _convert_tables = _renderer_live._convert_tables
    _take_canonical_options = _renderer_live._take_canonical_options
    _materialize_chip = _renderer_live._materialize_chip
    _rotate_at_markers = _renderer_live._rotate_at_markers
    _open_new_message = _renderer_live._open_new_message
    _segment_text = _renderer_live._segment_text
    note_steer = _renderer_live.note_steer
    _chip_for_seal = _renderer_live._chip_for_seal


#: BASE imports this module binds for its importers and for the patches the mirror
#: routes through it, though its own code does not read them.
_BOUND_FOR_IMPORTERS = (
    APPROVAL_TIMEOUT_S,
    DENY_CAUSE_APPROVAL_TIMEOUT,
    PHASE_QUEUED,
    PHASE_THINKING,
    Sequence,
    StallEmojis,
    TABLE_POLICY_CARDS,
    chunk_text,
    format_turn_status,
    new_approval_nonce,
    nonce_eq,
    phase_for_tool_title,
    split_options_trailer,
    urllib,
)
#: Owner modules, lowest layer first: the first holder of a name answers its reads.
_OWNERS = (
    "kiro_crew.discord.renderer_text",
    "kiro_crew.discord.renderer_components",
    "kiro_crew.discord.renderer_approval",
    "kiro_crew.discord.renderer_status",
    "kiro_crew.discord.renderer_live",
)
for _owner in _OWNERS:
    _importlib.import_module(_owner)
#: Name this module serves but does not bind -> the owner that answers a read of it.
_EXPORTS: dict[str, str] = {}
#: The unsplit module's names: everything the family binds except the methods the class
#: binds from its owners, which were never module names.
_SURFACE = frozenset().union(globals(), *(vars(_sys.modules[o]) for o in _OWNERS)) - {
    n for n, m in vars(DiscordRenderer).items() if getattr(m, "__module__", "") in _OWNERS
}
_EXPORTS.update(
    _facade_mirror.install(_sys.modules[__name__], _OWNERS, excluded=(), surface=_SURFACE).served
)
_sys.modules[__name__].__class__ = _facade_mirror.MirroredModule
#: What a star import binds: every public name of the unsplit module's namespace.
__all__ = sorted(n for n in set(globals()) | set(_EXPORTS) if not n.startswith("_"))
if TYPE_CHECKING:  # every owner-defined name in _EXPORTS, for type checkers and IDEs
    from kiro_crew.discord.renderer_approval import (  # noqa: F401
        _APPROVAL_TIMEOUT_S,
        _ASCII,
        _CUT_MARKER,
        _HIDDEN,
        _INPUT_CHARS,
        _LINE_CHARS,
        _LINE_MAX,
        _NAME_MAX,
        _break_backtick_pairs,
        _cut,
        _inline,
        _literal_scan,
        _Scan,
        _shown,
        _tag_spans,
    )
    from kiro_crew.discord.renderer_components import (  # noqa: F401
        _BUTTON_LABEL_CHARS,
        _BUTTONS_PER_ROW,
        _BUTTONS_WITH_SELECT,
        _FULL_CHOICE_MAX_CHARS,
        _FULL_CHOICES,
        _FULL_CHOICES_LOCK,
        _FULL_CHOICES_MAX,
        _MAX_ACTION_ROWS,
        _MAX_BUTTONS,
        _OPTION_SELECTS,
        _OPTION_SELECTS_LOCK,
        _OPTION_SELECTS_MAX,
        _SELECT_LABEL_CHARS,
        _SELECT_OPTIONS_MAX,
        _STOP_TURNS,
        _STOP_TURNS_LOCK,
        _STOP_TURNS_MAX,
        _STYLE_PRIMARY,
        _STYLE_SECONDARY,
        MAX_OPTION_CHOICES,
        SELECT_ANSWERED,
        SELECT_INVALID,
        SELECT_PREFIX,
        SELECT_STALE,
        STOP_PREFIX,
        _choice_ref,
        _OptionSelect,
        _register_option_select,
        _remember_full_choice,
        _select_label,
        build_model_components,
        build_option_components,
        full_choice_text,
        stop_turn_target,
        take_option_select,
    )
    from kiro_crew.discord.renderer_status import (  # noqa: F401
        _TYPING_REFRESH_S,
        DISCORD_PHASE_EMOJIS,
        DISCORD_STALL_EMOJIS,
        _MessageReactionSink,
        _own_reaction_route,
    )
    from kiro_crew.discord.renderer_text import (  # noqa: F401
        _redact_steer,
        _transform_buries_refs,
    )
