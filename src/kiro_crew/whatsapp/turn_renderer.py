"""Turn rendering for the WhatsApp channel.

The reply STREAMS: the first bubble is sent as soon as there is something worth
reading, then edited in place as more text arrives, and a new bubble is opened
when the text outgrows one message. The Web protocol does expose an edit (the
Business Cloud API does not), which is why this channel can do what iMessage and
Weixin cannot.

Two things bound it, and both are about the operator's own phone number rather
than about looking tidy:

- **A throttle, not a per-token edit.** Every edit is a full end-to-end encrypted
  send to every device of every participant. neonize's own example edits once per
  character; doing that from a personal account is exactly the traffic pattern
  that gets a number rate-limited or banned. Edits are coalesced to at most one
  per :data:`_EDIT_INTERVAL_S`, single-flight, keeping only the newest pending
  text: a burst of chunks costs one edit, not one each.
- **The edit window.** WhatsApp accepts an edit for ``client.EDIT_WINDOW_S``
  after the original send and then refuses. A turn that runs longer stops editing
  and seals, so a long agent run degrades to sequential bubbles instead of
  silently dropping its own progress.

While the turn runs it also holds the "composing" presence.

Channel-specific twists:

- Delivery goes through ``WhatsAppTransport.send_message`` rather than the raw
  client, so every sent chunk's ID lands in the echo tracker atomically.
- An unprompted rules-mode group turn whose entire answer is the silence
  sentinel (``group_gate.SILENCE_SENTINEL``) is suppressed: nothing is
  delivered, and ``suppressed`` tells the dispatcher not to start the group
  cooldown.

Dependency direction is ``whatsapp -> messaging`` (allowed).
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import TYPE_CHECKING, Any, Callable

from kiro_crew.agent_sdk.drivers.acp_vocab import (
    STOP_CLASS_CANCELLED,
    STOP_CLASS_SUCCEEDED,
    classify_stop_reason,
)
from kiro_crew.constants import (
    MARKER_WRAPPERS,
    OPTIONS_RE_TRAILER,
    relocate_glued_tail_marker,
    split_trailing_protocol_suffix,
    strip_control_comments,
)
from kiro_crew.messaging.approval import (
    INPUT_HIDDEN,
    TIMEOUT_NOTICE,
    abandon_approval,
    approval_input_lines,
    build_approval_prompt,
    open_approval,
)
from kiro_crew.messaging.display_safety import joins_to_a_credential
from kiro_crew.messaging.markup import (
    _TABLE_ROW_RE,
    _TABLE_SEP_CHARS,
    INLINE_CODE_RE,
    _is_separator,
    open_table_start,
    open_thinking_start,
    strip_thinking_tags,
)
from kiro_crew.messaging.outbound_files import (
    Rejection,
    hide_complete_local_refs,
    hide_local_refs,
    open_ref_start,
    protected_ref_spans,
)
from kiro_crew.messaging.renderer import (
    Renderer,
    count_redaction_tags,
    redaction_notice,
    repaired_after_a_sent_tail,
    take_back_buffered,
)
from kiro_crew.messaging.split import close_open_fence, iter_fence_spans
from kiro_crew.messaging.transport import TransportCapabilities
from kiro_crew.whatsapp import client as wa_client
from kiro_crew.whatsapp.files import (
    REASON_UPLOAD_FAILED,
    plan_uploads_off_loop,
    rejection_note,
)
from kiro_crew.whatsapp.group_gate import SILENCE_SENTINEL
from kiro_crew.whatsapp.renderer import (
    _redact_all,
    display_safe_text,
    open_diagram_start,
    render_chunks,
    render_chunks_off_loop,
    screened_text,
)

if TYPE_CHECKING:
    from kiro_crew.whatsapp.client import WhatsAppClient
    from kiro_crew.whatsapp.transport import WhatsAppTransport

logger = logging.getLogger(__name__)

#: Refresh cadence for the composing indicator. No presence TTL is documented,
#: so this is a chosen cadence, frequent enough that the indicator does not
#: visibly lapse; the state is always cleared explicitly when the turn ends.
_TYPING_REFRESH_S = 8.0

#: Minimum seconds between edits of the live bubble. Chosen for send-rate safety
#: on a personal account, not for smoothness: each edit is a full E2E send fanned
#: out to every device of every participant.
_EDIT_INTERVAL_S = 2.5

#: Don't open a bubble for a couple of characters. A turn that answers in one
#: short sentence should arrive as one message, not as a stub that is then edited.
_MIN_FIRST_FLUSH_CHARS = 24

_ERROR_TEXT = "Something went wrong on my side. Please try again."
#: The stop classes a turn reads as done on; every other class closes as failed.
_ENDED_WELL = frozenset({STOP_CLASS_SUCCEEDED, STOP_CLASS_CANCELLED})


def _strip_options(text: str) -> str:
    """Drop the dashboard-only [OPTIONS: ...] trailer (no buttons here)."""
    return OPTIONS_RE_TRAILER.sub("", relocate_glued_tail_marker(text)).strip()


def _hold_tags_above_unfinished_trailer(text: str) -> str:
    """Cut the control-tag lines an unfinished ``[OPTIONS`` last line follows.

    :func:`strip_control_comments` reads only tags that end the text, so a last line
    still arriving (``[``, ``[OP``, ``**[OP``) leaves the tag above it showing. Past
    the edit window that frame is never edited again. A reply with no tag above that
    line is returned unchanged.
    """
    head, newline, last = text.rpartition("\n")
    last = last.strip()
    opener = last.lstrip(MARKER_WRAPPERS)
    # A line of only backticks may open a code fence.
    if not newline or not (opener or "`" not in last) or not "[OPTIONS".startswith(opener):
        return text
    head = head.rstrip()
    stripped = strip_control_comments(head)
    return stripped if stripped != head else text


def _image_cut_start(text: str) -> int | None:
    """Where a frame's image cut starts hiding the rest of *text*, else ``None``.

    An opener that never closed hides the rest, from the start of any reference
    around it (``![a](/p "t ![1") ...`` from ``![a]``), as :func:`hide_local_refs`
    joins overlapping cuts.
    """
    if open_ref_start(text) is None:
        return None
    begin, reach = len(text), -1
    for start, stop in protected_ref_spans(text):
        if start > reach:
            begin = start
        reach = max(reach, stop)
    return begin


#: Emphasis marks, which a line break can keep from converting.
_MARKS = str.maketrans("", "", "*_~`")


def _shown(chunks: list[str]) -> str:
    """The text *chunks* show, apart from whitespace and emphasis marks."""
    return "".join("".join(chunks).translate(_MARKS).split())


def _reads_apart_as_whole(whole: str, above: str, below: str) -> bool:
    """Whether *above* and *below*, read apart, keep the words *whole* keeps, in order.

    Blocking: run it off the loop.
    """
    return _kept_words(whole) == _kept_words(above) + _kept_words(below)


def _open_construct_start(text: str) -> int:
    """Where the first construct still open at the end of *text* starts, else its length.

    An image reference, a thinking block, a code fence, a protocol trailer such as
    ``[OPTIONS: ...`` or a control tag, each read by the helper that renders it, so
    this cannot disagree with what a frame hides or closes.
    """
    starts = [len(text), len(split_trailing_protocol_suffix(text)[0])]
    starts.append(len(strip_control_comments(text, hide_partial=True)))
    for opener in (_image_cut_start(text), open_thinking_start(text)):
        if opener is not None:
            starts.append(opener)
    if close_open_fence(text) != text:
        starts.append(list(iter_fence_spans(text))[-1][0])
    return min(starts)


def _kept_words(text: str) -> str:
    """The words *text* keeps as the finished reply, apart from whitespace.

    Complete local references cut, then screened (:func:`screened_text`) and
    reasoning cut, read as ``to_whatsapp_text`` reads it (``strip_thinking_tags``
    with ``hide_partial``), and no markup
    converted: a marker, a link or a table cut at a seam changes how a line looks,
    while these two decide which words show.
    """
    shown, _ = strip_thinking_tags(
        screened_text(hide_complete_local_refs(text)), strip_whitespace=False, hide_partial=True
    )
    return "".join(shown.split())


def _is_table_line(line: str) -> bool:
    """Whether *line*, finished or still arriving (no closing pipe yet), may be a table row.

    :func:`_table_start_across` asks for the separator row too, as the reduction does.
    """
    return line.lstrip().startswith("|")


def _table_start_across(head: str, tail: str) -> int | None:
    """Where a pipe table with rows on both sides of the seam ``head|tail`` starts, else ``None``.

    ``flatten_pipe_tables`` reads a table whole, its header labelling every row, so rows
    on each side of a seam convert apart. A row still arriving counts. The header is the
    first line of the run of pipe lines that a separator row follows, as the reduction reads.
    """
    start = head.rfind("\n") + 1
    rest = tail.split("\n", 2)
    if start < len(head):  # the seam is inside a line or at its end
        run = [head[start:] + rest[0]]
        if not _is_table_line(run[0]):
            return None
        if not rest[0] and (len(rest) < 2 or not _is_table_line(rest[1])):
            return None  # the seam ends the last row: the table is above it whole
        run += rest[1:2]  # a header cut by the seam: its separator is below it
    elif start and _is_table_line(rest[0]):
        run = [rest[0]]
    else:
        return None
    while start:
        above = head.rfind("\n", 0, start - 1) + 1
        if not _is_table_line(head[above : start - 1]):
            break
        run.insert(0, head[above : start - 1])
        start = above
    for index in range(len(run) - 1):
        if _is_separator(run[index + 1]):
            return start + sum(len(row) + 1 for row in run[:index])
    return None


def _header_awaits_separator(head: str, tail: str) -> bool:
    """Whether the pipe row the seam ``head|tail`` cuts or ends may still get a separator row.

    Until then :func:`_table_start_across` cannot tell a header, so the seal waits.
    """
    above = head.rfind("\n", 0, len(head) - 1) + 1  # the line the seam cuts or ends
    line, *after = (head[above:] + tail).split("\n", 2)
    if not after:
        return bool(_TABLE_ROW_RE.fullmatch(line.rstrip() + " |"))
    if len(after) > 1 or not _TABLE_ROW_RE.fullmatch(line):
        return False
    return set(after[0].strip()) <= _TABLE_SEP_CHARS


def _clean_cut(text: str, following: str, *, final: bool = False, tables: bool = True) -> int:
    """The latest offset in *text* where a fold may seal it without splitting anything.

    *following* is the text after it, "" when none follows; a word counts as
    finished only when whitespace follows it or nothing does. With *final* the
    turn is over, so the cut's line counts as known though no newline ends it.
    Without *tables* a cut inside a pipe table stays at its row.

    Before any construct still open at the end (:func:`_open_construct_start`);
    then back past a word still arriving, so neither a half word nor half a key is
    left in the sealed bubble; then to the first line of a pipe table that has rows
    on both sides of the cut (:func:`_table_start_across`), since its header labels
    every row, when text that shows precedes it and that line start is clear
    of every construct; or to the start of the line when an inline code
    span on it runs across the cut, or, while the line is still arriving, a
    backtick before the cut pairs with nothing yet, since a span cut in two reads
    as prose on both sides, a thinking tag in it included. Only to a line start
    that is clear of every construct, so a fence's closing line or a closer of a
    block that began on an earlier line stays above the fold; when the span's line
    cannot move, no cut is left (0), so nothing is sealed.
    """
    cut = _open_construct_start(text)
    if not (text[cut:] + following)[:1].isspace() and not (cut == len(text) and not following):
        # A walk, not a ``\S*\Z`` search: that is tried at every offset of the run,
        # so a long base64 blob or URL before the cut would cost its square.
        while cut > 0 and not text[cut - 1].isspace():
            cut -= 1
    table = _table_start_across(text[:cut], text[cut:] + following) if tables else None
    if (
        table is not None
        and _kept_words(text[:table])
        and _open_construct_start(text[:table]) == table
    ):
        # Not when only blank or hidden text precedes the table: nothing would be
        # sealed, and the answer is better below the receipt with the table split
        # than edited in above it.
        return table
    line = text.rfind("\n", 0, cut) + 1
    rest = (text[cut:] + following).split("\n", 1)
    if final or len(rest) > 1 or not rest[0]:
        spans = INLINE_CODE_RE.finditer(text[line:cut] + rest[0])
        split = any(span.start() < cut - line < span.end() for span in spans)
    else:
        split = "`" in INLINE_CODE_RE.sub("", text[line:cut])
    if split:
        return line if _open_construct_start(text[:line]) == line else 0
    return cut


def _settled_end(text: str) -> int:
    """How much of *text*, a run of finished lines, converts the same whatever follows.

    All of it but a construct a later line still rewrites: a pipe table waiting
    for its first data row, or a diagram fence still open, each read by the helper
    beside the code that converts it. Read on the raw lines; a rewrite that reaches
    back over the whole text (the screen rejoining a key that markup split, a
    credential pattern spanning lines) is not covered here.
    """
    starts = [len(text), open_table_start(text), open_diagram_start(text)]
    return min(start for start in starts if start is not None)


def _trailing_off(chunk: str, limit: int) -> str:
    """*chunk* ending in "..." for a bubble sealed with the answer continuing below.

    A fold can stop the bubble mid-sentence, so the dots say the text goes on. They
    take a line of their own after a code fence, which they would otherwise break,
    and replace a full stop rather than follow it, inside any closing emphasis
    marks (``*Done.*`` becomes ``*Done*...``). A chunk the dots would push
    past the message limit keeps its text: the bubble is already on screen and
    splitting it again would show a stub.
    """
    head = chunk.rstrip()
    if head.endswith("```"):
        marked = head + "\n..."
    else:
        body = head.rstrip("*_~")
        marked = body.rstrip(".…") + head[len(body) :] + "..."
    return marked if len(marked) <= limit else chunk


def _with_hidden_text_on_its_own_line(text: str) -> str | None:
    """*text* finished and screened whole, then what every frame hid put on a new line.

    Screened before the line break goes in, so a credential is read in the same
    context as on any other reply. Inline markup does not cross a line, so the
    result converts what the frames showed as they did. A thinking block their
    conversion saw still open there is closed before the new line and opened again
    on it, so the line outlives the block's removal. ``None`` when the frames'
    text does not open the finished one, which leaves no place for the break.
    """
    shown = screened_text(hide_local_refs(text))
    finished = screened_text(hide_complete_local_refs(text))
    if not finished.startswith(shown):
        return None
    seam = "\n" if open_thinking_start(shown) is None else "</thinking>\n<thinking>"
    return shown + seam + finished[len(shown) :]


def _is_silence(body: str) -> bool:
    """Whether an unprompted reply chose silence, read as the group would see it.

    The reasoning block is dropped first, as delivery drops it, and code,
    emphasis or strike marks and a closing full stop around the sentinel are ignored:
    a model that wraps ``[[NO_REPLY]]`` still meant to stay quiet, and an exact
    match posted that bare marker into the group.
    """
    visible, _ = strip_thinking_tags(body, strip_whitespace=True, hide_partial=True)
    bare = visible.strip().strip("`*_~. ")
    return not bare or bare == SILENCE_SENTINEL


def _approval_prompt(title: str, purpose: str, identity: tuple[str, str], tool_input: str) -> str:
    """The screened approval prompt, its input block kept only as the send delivers it.

    The send converts and screens the whole prompt again (``render_chunks``), and a
    rewrite there (a key the whole text shows, or a reduction) can reach the block,
    which the approver reads as exactly what the tool gets. So the block stays only
    when the one chunk WhatsApp receives carries it unchanged and holds no other
    triple backtick, which WhatsApp would pair with a fence even mid-line (a title or
    purpose can carry one); otherwise :data:`INPUT_HIDDEN` takes its place.
    Blocking: run it off the loop.
    """
    block = approval_input_lines(tool_input)
    prompt = display_safe_text(build_approval_prompt(title, purpose, identity, block))
    if block.startswith("```"):
        sent = render_chunks(prompt)
        whole = len(sent) == 1 and f"\n{block}\n" in f"\n{sent[0]}\n"
        if not whole or sent[0].count("```") != 2:
            prompt = display_safe_text(
                build_approval_prompt(title, purpose, identity, INPUT_HIDDEN)
            )
    return prompt


class WhatsAppRenderer(Renderer):
    """Streams a turn into edited bubbles (see module docstring)."""

    channel_type = "whatsapp"

    def __init__(
        self,
        transport: "WhatsAppTransport",
        client: "WhatsAppClient",
        chat_jid: str,
        capabilities: TransportCapabilities,
        *,
        unprompted: bool = False,
        session_key: str = "",
        approval_session_key: str | None = None,
        upload_root: "Callable[[], str] | None" = None,
        scratch_root: "Callable[[], str] | None" = None,
    ) -> None:
        super().__init__(capabilities)
        self._transport = transport
        self._client = client
        self._chat = chat_jid
        self._unprompted = unprompted
        self._session_key = session_key
        #: Set only when the dispatcher built a decider for this turn, i.e. the
        #: sender may approve. ``None`` keeps ``on_prompt_choice`` silent rather
        #: than posting a prompt nobody present is allowed to answer.
        self._approval_session_key = approval_session_key
        #: Resolves the only tree an outbound file reference may name: the
        #: provider's own cwd. A CALLABLE because the shared pipeline owns the
        #: provider and acquires it inside the turn, so the root is not knowable
        #: when this renderer is constructed. Absent or non-absolute disables
        #: uploads: reply text is untrusted (a prompt-injected agent chooses what
        #: it writes), and an unbounded root would let it name any host file.
        self._upload_root = upload_root
        #: Resolves the session's own ``$KIROCREW_SCRATCH`` directory, admitted
        #: beside the cwd root only (``outbound_files.session_scratch_root``
        #: re-checks it is one allocation under the managed scratch root).
        self._scratch_root = scratch_root
        self._last_tool = ""
        self._last_purpose = ""
        self._buf: list[str] = []
        self._started = False
        self._finalized = False
        self._typing_task: asyncio.Task[None] | None = None
        #: True when a rules-mode turn chose silence; the dispatcher reads it
        #: to skip cooldown recording and history persistence of the sentinel.
        self.suppressed = False
        #: True once a reply actually reached the chat. The group cooldown is
        #: gated on THIS rather than on ``not suppressed``: a muted conversation
        #: runs ``SilentRenderer`` instead, so ``suppressed`` stays False here and
        #: would start a cooldown for a reply nobody received.
        self.delivered = False
        #: True when the turn ended on an error. NOT the complement of
        #: ``delivered``: an errored turn delivers the apology notice. Only this
        #: renderer sees the stop reason, so the phase reaction reads it here.
        self.failed = False
        #: Index of the earliest chunk a STREAMING send failed to place, or None.
        #: The count still advances past a failure so the flush loop terminates: a
        #: chunk that cannot be sent must not be retried on every later flush,
        #: which would spin for the rest of the turn. That makes "counted" stop
        #: implying "delivered", so the final pass reopens from HERE rather than
        #: from the count, and a transient failure costs a repeated bubble instead
        #: of a silently missing one.
        self._undelivered_from: int | None = None
        #: The live bubble being edited: its platform id and when it was sent
        #: (monotonic), because the edit window is measured from the send.
        self._live_id = ""
        self._live_sent_at = 0.0
        #: What the live bubble currently shows, so an edit is skipped when the
        #: rendered text has not actually changed.
        self._live_text = ""
        #: How many rendered chunks are already delivered and final. A COUNT,
        #: deliberately not a character offset: the buffer holds raw markdown while
        #: the delivered text is dialect-converted, and conversion changes length
        #: (``**x**`` becomes ``*x*``), so slicing raw text by a converted length
        #: drifts and re-sends what the reader already has. The shared splitter is
        #: prefix-stable on the converted text (a chunk with another after it never
        #: changes as text is added) and settled lines (``_settled_end``, which names
        #: what it does not cover) convert the same whatever follows, so a chunk the
        #: settled lines alone cut, with more of them after it, is final. That is
        #: what makes a count sufficient (``_render_live`` seals no other).
        self._sealed_count = 0
        #: The last chunk SHOWN, stripped as the reader sees it. A boundary graded
        #: when a chunk sealed says nothing about text that arrives afterwards, and
        #: a sent message cannot be recalled, so the next thing shown is graded
        #: against this. Bounded by one message: only the message a new one sits
        #: under can rejoin anything with it.
        self._sent_tail = ""
        self._flush_task: asyncio.Task[None] | None = None
        #: True once the flush is past its throttle wait and may be inside a send.
        self._flush_sending = False
        self._last_edit_at = 0.0
        #: The approval prompt's own message id, kept so a timeout can resolve the
        #: bubble the operator is still looking at instead of leaving it answerable.
        self._prompt_id = ""
        #: Where the live segment starts, as a character offset into the joined
        #: ``_buf``. A folded follow-up seals the text before it, so the answer to
        #: the follow-up opens below the follow-up instead of being edited into the
        #: bubble above it. Chunks and ``_sealed_count`` are counted per segment.
        self._segment_start = 0
        #: Where a fold the dispatcher reported cuts the joined ``_buf``, until the
        #: next placement seals the text before it (``note_message_below``).
        self._fold_at: int | None = None
        self._fold_waits = False  # the seal waits to read a table header's separator row
        #: The chunks earlier segments delivered, for the redaction tally.
        self._sealed_segments: list[str] = []

    def note_message_below(self) -> None:
        """A folded follow-up and its receipt now sit below the live bubble.

        Called by the dispatcher before it posts its fold receipt (``FOLD_NOTE``):
        an edit does not move a message, so once a bubble shows part of this reply
        the rest must arrive as a new message below the receipt. The cut is
        recorded here and sealed by this renderer's own next placement, so it
        never races a flush. The driver's STEER_CONSUMED is not the signal: the
        host's own deny notices are steers too and post nothing into the chat. An
        unprompted group turn streams nothing and stays buffered to the end.
        """
        if self._finalized or self._unprompted or self._fold_at is not None:
            return
        # A flush past its throttle counts as open: its first bubble may already
        # be on the wire, landing above the receipt with an id not known yet.
        task = self._flush_task
        flushing = self._flush_sending and task is not None and not task.done()
        if self._live_id or self._sealed_count or flushing:
            self._fold_at = sum(map(len, self._buf))

    async def _seal_before_fold(self, *, final: bool = False) -> None:
        """Deliver the text before a reported fold as it stands and close its bubble.

        The cut is moved back to a clean seam first, so a word, a key or a
        construct the fold landed inside goes below whole, and the bubble is edited
        down to what precedes it. When no clean seam is left in the live bubble,
        or a credential still reads across it, nothing is sealed: the bubble stays
        live and takes the answer, rather than freezing half a key on screen.
        """
        fold = self._fold_at
        if fold is None:
            return
        raw = "".join(self._buf)
        if fold == len(raw) and not final:
            return  # nothing follows the fold yet: a fast path of the blank-text wait
        segment = raw[self._segment_start : fold]
        self._fold_waits = not final and _header_awaits_separator(segment, raw[fold:])
        if self._fold_waits:
            return  # whether the seam cuts a table header is not known yet
        # Off the loop: the construct reads scan the whole segment.
        end = self._segment_start + await asyncio.to_thread(
            _clean_cut, segment, raw[fold:], final=final
        )
        if len(await self._rendered_chunks(end=end)) <= self._sealed_count:
            # A table that began in a message already sealed: moving the cut to
            # its header leaves this bubble nothing to seal, so it stays at the row.
            end = self._segment_start + await asyncio.to_thread(
                _clean_cut, segment, raw[fold:], final=final, tables=False
            )
        # Read as it will be shown: by a frame while the turn runs, so a control tag
        # still arriving is not text, and as the finished reply at the end.
        if final:
            below = await self._finished_chunks(start=end)
        else:
            below = await self._rendered_chunks(start=end, live=True)
        forward = "".join(chunk.strip() for chunk in below)
        if not forward and not final:
            # Only blank or hidden text follows yet, so whether the answer goes on
            # below is not known, and sealing now would leave off the "...".
            return
        self._fold_at = None
        chunks = await self._rendered_chunks(end=end)
        if len(chunks) <= self._sealed_count:
            return  # the cut is not inside the live bubble
        head = chunks[-1].strip()
        joined = bool(forward) and await asyncio.to_thread(
            joins_to_a_credential, head, forward, _redact_all
        )
        if joined:
            return  # a key reads across the seam: the bubble stays live instead
        start = self._sealed_count
        if self._undelivered_from is not None:
            start = min(start, self._undelivered_from)
        try:
            shipped = await self._ship(chunks[start:], close_last=True, trail_off=bool(forward))
        except Exception:  # noqa: BLE001: the final pass reopens from here
            await self._close_live()
            if self._undelivered_from is None:
                self._undelivered_from = self._sealed_count
            logger.debug("whatsapp: sealing the text before a fold failed", exc_info=True)
            return
        self._sealed_segments += chunks[:start] + shipped
        self._segment_start = end
        self._sealed_count = 0
        self._undelivered_from = None

    async def _ship(
        self, chunks: list[str], *, close_last: bool, trail_off: bool = False
    ) -> list[str]:
        """Show each chunk as its own message, repaired against the one above it.

        Returns what shipped as it was left on screen, repair included, for the
        redaction tally. The count
        advances only after ``_show``, which is what knows whether a chunk landed.
        A send that fails raises; the caller decides what that means. With
        *trail_off* the last chunk ends in "..." (``_show_trailing_off``), added
        after the repair so no unrepaired text is ever placed; it goes with
        *close_last*, since a later edit of a bubble left live would drop the dots.
        """
        shipped: list[str] = []
        for index, chunk in enumerate(chunks):
            repaired = await asyncio.to_thread(
                repaired_after_a_sent_tail, self._sent_tail, chunk, _redact_all
            )
            chunk = repaired if repaired is not None else chunk
            # Graded without the dots: they are this renderer's, not the reply's.
            graded = chunk.strip()
            if trail_off and index == len(chunks) - 1:
                chunk = await self._show_trailing_off(chunk)
            else:
                await self._show(chunk)
            if close_last or index < len(chunks) - 1:
                await self._close_live()
            self._sealed_count += 1
            self._sent_tail = graded
            shipped.append(chunk)
        return shipped

    async def _show_trailing_off(self, chunk: str) -> str:
        """Place *chunk* ending in "...", and return the text left on screen.

        When the live bubble already shows *chunk*, only the dots are new, so an
        edit that is refused or past the edit window leaves the bubble as it is:
        posting it again below the receipt would be worse than losing the dots.
        Any other placement goes through ``_show`` like every chunk.
        """
        dotted = _trailing_off(chunk, self.capabilities.max_message_chars)
        if self._live_id and self._live_text == chunk:
            if not self._edit_window_closed():
                await self._edit_live(dotted)  # a refusal closes the bubble
                if self._live_id:
                    return dotted
            await self._close_live()
            return chunk
        await self._show(dotted)
        return dotted

    async def on_turn_start(self) -> None:
        if self._started:  # idempotent (dispatch + driver both call it)
            return
        self._started = True
        self._resume_typing()

    async def on_text_chunk(self, text: str) -> None:
        self._buf.append(text)
        # The agent is producing again, so the indicator is true again. Restarted
        # lazily HERE rather than by the approval path because nothing tells this
        # renderer when a decision landed: the driver dispatches PROMPT_CHOICE and
        # only then awaits the decider, so the next event is the first news of it.
        self._resume_typing()
        self._schedule_flush()

    async def retract_text(self) -> None:
        """Drop the forming text; the live bubble, if open, is edited into the replay's.

        Every placement renders the live segment from the joined ``_buf``, so the
        next flush or the final pass rewrites an open bubble with the replay's
        text in place of the notices. Only while nothing is final: a sealed chunk
        or a fold cannot be taken back, and their offsets index this buffer.
        shortcut: a reply already past its first seal keeps the notices; a
        notice-only attempt never reaches one (they are far shorter than a message).
        A bubble whose edit is refused, or whose edit window closed before the
        replay writes, is closed by ``_show`` and keeps them too.
        """
        if self._sealed_count or self._sealed_segments or self._segment_start:
            return
        if self._fold_at is not None:
            return
        self._buf.clear()

    async def on_refusal_hop(self, text: str) -> bool:
        """Drop the refused text; the open bubble is edited into what is left.

        Only while nothing is final, as :meth:`retract_text`: a sealed chunk or a
        fold cannot be taken back, and their offsets index this buffer. A flush in
        flight settles first, so the guards read what it sealed.
        """
        await self._cancel_flush()
        taken = (
            not (self._sealed_count or self._sealed_segments or self._segment_start)
            and self._fold_at is None
            and take_back_buffered(self._buf, text)
        )
        self._schedule_flush()
        return taken

    def _schedule_flush(self) -> None:
        """Arm one coalescing flush. Single-flight by construction.

        A live task is left alone rather than replaced: it picks up whatever the
        buffer holds when its throttle elapses, so a burst of chunks costs one
        edit instead of one each.
        """
        if self._finalized or self._unprompted:
            # An unprompted group turn may end up choosing silence, and a
            # streamed prefix cannot be unsent. It stays buffered to the end.
            return
        if self._flush_task is not None and not self._flush_task.done():
            return
        self._flush_sending = False
        self._flush_task = asyncio.create_task(self._flush_after_throttle())

    async def _flush_after_throttle(self) -> None:
        wait = self._last_edit_at + _EDIT_INTERVAL_S - asyncio.get_running_loop().time()
        if wait > 0:
            await asyncio.sleep(wait)
        self._flush_sending = True
        try:
            await self._render_live()
        except Exception:  # noqa: BLE001: progress rendering must not fail a turn
            logger.debug("whatsapp: streaming flush failed", exc_info=True)

    async def _render_live(self) -> None:
        """Show the newest text, opening or editing exactly one bubble.

        Splitting decides where a bubble ENDS. A chunk the segment's settled
        lines cut on their own, with more of them after it, is final: those are
        sealed as their own messages and only the first chunk after them stays
        editable. It never edits a bubble down to less than it already shows.
        """
        if self._finalized:
            return
        await self._seal_before_fold()
        if self._fold_waits:
            return  # meanwhile no text after the fold goes above its receipt
        chunks = await self._rendered_chunks(live=True)
        if not chunks or self._sealed_count >= len(chunks):
            return
        # A chunk the settled lines cut, with more of them after it, is final: the
        # splitter is prefix-stable and those lines convert the same whatever
        # follows, so later text can never revise one. What that cannot promise is
        # that the BOUNDARY is safe, so each one is graded against everything that follows
        # before the chunk is counted final -- a key whose halves land either side
        # reads whole down the screen, and a sealed message cannot be taken back.
        # A chunk that does not pass is NOT shown: this returns before the tail is
        # placed, and the stable split pins the same boundary on every later frame,
        # so the reply waits for the final pass rather than being revised live.
        #
        # Graded on the RENDERED text, every chunk's edges stripped, for the reason
        # the splitter's own predicate strips them: a platform drops the whitespace
        # at a message's edges, so a tail beginning with a tab separates nothing
        # once the two messages sit on screen. Asking about the characters as
        # stored approves exactly that pair. Leading whitespace is never stripped by
        # the splitter and a hard cut can leave a remainder starting with one, so
        # the case is reachable rather than theoretical.
        rendered = [chunk.strip() for chunk in chunks]
        finished: list[str] | None = None
        while self._sealed_count < len(chunks) - 1:
            index = self._sealed_count
            # Markup converts line by line, so a span still open on the line being
            # written converts once its closer arrives (``**b`` shows as typed,
            # ``**b**`` as ``*b*``, ``[u](u`` as typed, ``[u](u)`` as ``u``), which
            # moves every boundary after it. A chunk stays the live bubble until the
            # settled lines alone cut it the same way AND run past it: their last
            # chunk ends only because they do, and the line being written can still
            # shrink back into it.
            if finished is None:
                finished = await self._finished_line_chunks()
            if index >= len(finished) - 1 or finished[index] != chunks[index]:
                break
            forward = "".join(rendered[index + 1 :])
            # Off the loop: the grade redacts and rescans the whole reply, and one
            # loop carries every channel and the liveness heartbeat.
            if await asyncio.to_thread(
                joins_to_a_credential, rendered[index], forward, _redact_all
            ):
                return
            # The forward grade above asks whether THIS chunk severs a key. It says
            # nothing about the message already sent: an earlier chunk sealed while
            # its tail was only a credential prefix, matching nothing, and the
            # characters completing it are in this chunk. So this chunk is repaired
            # against that message before it goes, and what is recorded is what was
            # actually sealed -- recording the original would grade the next chunk
            # against text no reader ever saw.
            repaired = await asyncio.to_thread(
                repaired_after_a_sent_tail, self._sent_tail, chunks[index], _redact_all
            )
            sealed = repaired if repaired is not None else chunks[index]
            await self._seal_chunk(sealed)
            self._sent_tail = sealed.strip()
        tail = chunks[self._sealed_count]
        if not self._live_id and len(tail) < _MIN_FIRST_FLUSH_CHARS and not self._sealed_count:
            return  # too early to be worth a bubble
        # The tail is NOT final -- later text can still revise it -- so this is
        # the one placement that does not advance the count. ``_show`` owns every
        # question about which bubble it lands in.
        #
        # It still sits under the message sealed before it, and that message's own
        # grade saw only the text present when it sealed: a chunk ending in a
        # credential PREFIX matches nothing, so it sealed, and the characters
        # completing the key arrived afterwards. The sealed half cannot be recalled,
        # so this half gives up exactly the span that completes it.
        repaired = await asyncio.to_thread(
            repaired_after_a_sent_tail, self._sent_tail, tail, _redact_all
        )
        shown = repaired if repaired is not None else tail
        held = bool(self._live_id) and self._sealed_count < len(chunks) - 1
        if held and len(shown) < len(self._live_text):
            # The loop stopped at a chunk it cannot seal yet, so the text after it
            # has no bubble this frame. One already showing more than that chunk
            # keeps it: editing it down would take back text the reader has, and
            # the seal, once the line is finished, places the rest below. Unless
            # this frame screens what the bubble does not: a key whose last
            # characters arrived since reads redacted now, and the prefix on screen
            # gives way with the rest.
            remainder = "".join(rendered[self._sealed_count :])
            if count_redaction_tags(remainder)[0] <= count_redaction_tags(self._live_text)[0]:
                return
        await self._show(shown)

    async def _finished_line_chunks(self) -> list[str]:
        """The live segment's chunks as its settled lines alone cut them.

        Settled: finished, and outside any construct a later line still rewrites
        (``_settled_end``).
        """
        raw = "".join(self._buf)
        end = raw.rfind("\n", self._segment_start)
        if end < 0:
            return []
        # Off the loop: both reads scan the whole segment.
        end = self._segment_start + await asyncio.to_thread(
            _settled_end, raw[self._segment_start : end]
        )
        return await self._rendered_chunks(live=True, end=end)

    async def _rendered_chunks(
        self,
        *,
        live: bool = False,
        final: bool = False,
        start: int | None = None,
        end: int | None = None,
    ) -> list[str]:
        """The live segment's text as the chunks that would actually be delivered.

        The WHOLE segment is converted and split, never just the unsealed
        remainder: the remainder is only addressable as a raw-text offset, and the
        delivered text is dialect-converted, so mixing the two drifts. A segment
        runs from the last fold's seal (or *start*) to *end*, offsets into the joined
        ``_buf``, or to the end.

        ``hide_local_refs`` rather than extraction: a live frame must not show
        ``![chart](/tmp/chart.png)`` markup the final send replaces with the
        picture, and it cannot afford extraction's filesystem work per frame. It
        covers a half-arrived reference too, so a path cannot surface for one frame
        while its closing paren is still streaming.

        **The protocol suffix is detached, and that is what keeps this
        MONOTONIC.** ``_strip_options`` only removes a COMPLETE trailer, so a
        still-arriving ``[OPTIONS: yes | n`` renders raw into the live bubble --
        and then vanishes, taking its length with it. That is not only a flicker:
        4,089 visible characters plus that fragment is two chunks, while the
        completed ``[OPTIONS: yes | no]`` strips back to one, so a flush landing in
        that window leaves ``_sealed_count`` permanently above ``len(chunks)``.
        Every later flush then returns at ``_render_live``'s guard and ``on_done``
        computes an empty pending slice: the fragment stays on screen and the rest
        of the reply is dropped. Discord and Telegram detach the same suffix at the
        same point, for the first half of that reason. A *live* frame also holds a
        control-tag line still arriving (``<!-- keep-vis``), as Discord does.

        *final* reads the text as the finished reply shows it, cutting only
        complete references (``_final_chunks``).
        """
        visible = self._visible(live=live, start=start, end=end)
        cut = hide_complete_local_refs if final else hide_local_refs
        return await self._chunks(await asyncio.to_thread(cut, visible))

    def _visible(
        self, *, live: bool = False, start: int | None = None, end: int | None = None
    ) -> str:
        """The segment's text as a reader would see it, image markup still in."""
        begin = self._segment_start if start is None else start
        text = _strip_options("".join(self._buf)[begin:end].strip())
        if live:
            text = strip_control_comments(text, hide_partial=True)
            text = _hold_tags_above_unfinished_trailer(text)
        return split_trailing_protocol_suffix(text)[0]

    async def _chunks(self, body: str) -> list[str]:
        if not body:
            return []
        return await render_chunks_off_loop(body, self.capabilities.max_message_chars, stable=True)

    async def _finished_chunks(self, start: int | None = None) -> list[str]:
        """The segment from *start* as the finished reply shows it, cutting only
        complete references.

        Below a fold the segment is read apart from the text above it. Unless the
        whole turn read the same way keeps the words of the text above and then
        this segment's (:func:`_reads_apart_as_whole`; a block opened above whose
        closer went with a picture hides the rest), it is read as the frames read
        it instead.
        """
        chunks = await self._rendered_chunks(final=True, start=start)
        begin = self._segment_start if start is None else start
        if not begin or await asyncio.to_thread(open_ref_start, self._visible(start=start)) is None:
            return chunks
        whole = self._visible(start=0)
        above = self._visible(start=0, end=begin)
        if await asyncio.to_thread(_reads_apart_as_whole, whole, above, self._visible(start=start)):
            return chunks
        return await self._rendered_chunks(start=start)

    async def _final_chunks(self, sent: int) -> list[str]:
        """The finished segment's chunks, the first *sent* as the frames sent them.

        A frame hides an image opener that has not closed, with all that follows it,
        because its path may still be arriving. After the last frame nothing does, so
        an opener left open (``news![1]``) is prose or malformed markup: the reply
        keeps it and the words after it, cutting only complete references. That text
        can close a span the frames read as open (``**b`` before it, ``y**`` after
        it) and so move a boundary under a message already sent. Then the text they
        hid starts a line of its own, which no inline span crosses, in the reply
        screened as one, so no character is lost or sent twice and a credential is
        read in its context.
        """
        visible = self._visible()
        opened = await asyncio.to_thread(open_ref_start, visible)
        chunks = await self._finished_chunks()
        if opened is None:
            return chunks
        framed = await self._rendered_chunks()
        if not chunks:
            # A reply with nothing to show goes out as its raw text instead, which
            # reads none of this cut: keep the frames' one.
            return framed
        if not sent or chunks[:sent] == framed[:sent]:
            return chunks
        seamed = await asyncio.to_thread(_with_hidden_text_on_its_own_line, visible)
        if seamed is not None:
            split = await self._chunks(seamed)
            # The break may only keep markup from converting, never show other text.
            if split[:sent] == framed[:sent] and _shown(split) == _shown(chunks):
                return split
        # A construct across lines still moves one: the reply ends as the frames
        # left it, as it did before the hidden text was shown.
        return framed

    def _edit_window_closed(self) -> bool:
        if not self._live_sent_at:
            return False
        elapsed = asyncio.get_running_loop().time() - self._live_sent_at
        return elapsed >= wa_client.EDIT_WINDOW_S

    async def _open_live(self, text: str) -> None:
        # *text* is a chunk ``_rendered_chunks`` already converted, so it goes out
        # as it is (``edit_text`` does the same).
        message_id = await self._transport.send_rendered(self._chat, text)
        now = asyncio.get_running_loop().time()
        self._live_id = message_id
        self._live_sent_at = now
        self._last_edit_at = now
        self._live_text = text
        self.delivered = True

    async def _edit_live(self, text: str) -> None:
        if text == self._live_text:
            return
        ok = await self._transport.edit_text(self._chat, self._live_id, text)
        self._last_edit_at = asyncio.get_running_loop().time()
        if ok:
            self._live_text = text
            return
        # A refused edit must not be retried forever against the same bubble, so
        # the bubble is closed and an empty ``_live_id`` reports to ``_show`` that
        # the text never landed. Placing it elsewhere is NOT decided here: this
        # method answers one question, and every caller that has to know whether
        # the text is on screen goes through ``_show``.
        await self._close_live()

    async def _show(self, text: str) -> bool:
        """Leave *text* on screen, and report whether it actually got there.

        THE answer to "is this visible", and the only thing a caller may advance
        ``_sealed_count`` on. An edit can be refused, and a refusal closes the
        bubble; a caller deciding delivery from its own branch would count a chunk
        that never arrived, so the question is answered once, here.

        Three placements, in order of preference: edit the live bubble; past the
        edit window, or after a refusal, open a fresh one. A fresh bubble repeats
        whatever prefix the old one still shows, which is the right trade -- a
        duplicated sentence is visible and recoverable, a silently missing one is
        neither.

        Returns True when *text* is on screen, and for blank text, where there is
        nothing to place and nothing to lose. A send that FAILS raises rather than
        returning False: the callers disagree about what a failure means (a
        streaming flush must not retry forever, a final send must fail the turn),
        so that decision stays with them.
        """
        if not text.strip():
            return True
        if self._live_id and not self._edit_window_closed():
            await self._edit_live(text)
            if self._live_id:
                return True
        elif self._live_id:
            # Past the window every edit is refused, so stop asking. The fresh
            # bubble's own window starts at its send (``_open_live`` restamps it).
            await self._close_live()
        await self._open_live(text)
        return True

    async def _seal_chunk(self, text: str) -> None:
        """Deliver one chunk as its own message and count it final.

        The count advances unconditionally, INCLUDING when the send raised: a
        chunk that could not be delivered must not be retried on every later
        flush, which would loop for the rest of the turn. What it must never
        advance over is a chunk nobody finished trying to place, which is why the
        placement is ``_show``'s and not this method's.
        """
        index = self._sealed_count
        try:
            await self._show(text)
        except Exception:
            # Counted but NOT delivered. Remembered so the final pass can reopen
            # from here; re-raised so the flush wrapper still logs it.
            if self._undelivered_from is None:
                self._undelivered_from = index
            raise
        finally:
            await self._close_live()
            self._sealed_count += 1

    async def _close_live(self) -> None:
        """Stop editing the current bubble, leaving its text as delivered."""
        self._live_id = ""
        self._live_sent_at = 0.0
        self._live_text = ""

    async def on_thinking(self, text: str) -> None:
        return None  # one bubble per turn; reasoning would double the noise

    async def on_tool_call(
        self, tool_call_id: str, title: str, tool_kind: str = "", tool_purpose: str = ""
    ) -> None:
        """Remember the tool so an approval prompt can name it.

        Nothing is SENT here: one bubble per turn is the channel's shape, and a
        per-tool message on a phone is noise. These values are the FALLBACK only:
        ``PROMPT_CHOICE`` carries its own ``tool_title`` and ``tool_purpose``, and
        ``on_prompt_choice`` prefers those, because a remembered name belongs to
        whichever tool call came last and a permission request not immediately
        preceded by its own titled call would otherwise name a different tool.
        """
        self._last_tool = title or self._last_tool
        self._last_purpose = tool_purpose or ""
        # A tool call is the agent working, so the indicator is honest again after
        # an approval paused it. See ``on_text_chunk``.
        self._resume_typing()

    async def on_prompt_choice(
        self,
        options: list[dict[str, Any]],
        request_id: str | int,
        tool_title: str = "",
        tool_purpose: str = "",
        tool_input: str = "",
    ) -> None:
        """Ask for approval as a numbered message the operator answers by typing.

        Only reached when the dispatcher supplied a decider, which it does only
        for a sender allowed to approve -- so this never renders a prompt whose
        answer would be refused. The entry is opened HERE because the driver
        dispatches this event before it awaits the decider; ``open_approval`` is
        idempotent so the decider then waits on this same request.

        The event's own ``tool_title`` wins over the remembered one, and the title
        and purpose are taken as a PAIR: a permission is not always preceded by its
        own titled tool call, so a remembered name can be the previous tool's, and
        pairing a supplied title with a remembered purpose would describe two
        different tools in one prompt. ``tool_input`` is always the event's own.

        The prompt's own message id is KEPT, because the ball is now in the
        operator's court and this channel declares ``edit=True``: on a timeout the
        bubble they are looking at is edited into its resolved form rather than
        left looking answerable. The wait is the decider's, so the notice is
        delivered through the entry's ``on_timeout`` hook.
        """
        if self._approval_session_key is None:
            logger.debug("whatsapp: prompt_choice with no approval route; ignoring")
            return
        title = tool_title or self._last_tool
        purpose = tool_purpose if tool_title else self._last_purpose
        open_approval(
            self._approval_session_key,
            request_id,
            tool_title=title,
            conversation_id=self._chat,
            on_timeout=self._announce_approval_timeout,
        )
        try:
            # Screened, not sent through ``_send``: the tool title, purpose and input
            # are model-authored and reach the chat with no scan of their own, but this
            # is a prompt rather than the reply, so it must not set ``delivered``
            # and start a group cooldown for an answer nobody has given yet.
            # Off-loop: the input's screen can read a whole large write.
            prompt = await asyncio.to_thread(
                _approval_prompt, title, purpose, self.prompt_mcp_identity, tool_input
            )
            self._prompt_id = await self._transport.send_message(self._chat, prompt)
            # The agent is now waiting on the OPERATOR, so "composing" asserts the
            # opposite of the truth -- and for the whole 300-second window, since the
            # refresh loop is otherwise only stopped by ``on_done``. Nothing reports a
            # decision back to a renderer, so it restarts on the next event instead.
            await self._pause_typing()
        except BaseException:
            # The entry is opened before the send because the send is what can
            # fail. Leaving it behind would let the NEXT message the operator
            # types answer a prompt they never saw, for a turn that has already
            # unwound. Drop it, then let the failure fail the turn as before.
            # A cancel (the client disconnecting) too: the decider, which closes
            # the entry otherwise, never runs then.
            abandon_approval(self._approval_session_key, request_id)
            raise

    async def on_person_wait(self) -> None:
        # The text goes out by the throttled flush already armed for it.
        await self._pause_typing()

    async def _announce_approval_timeout(self) -> None:
        """Resolve the prompt in place when the window closed with no answer.

        Editing beats posting: the stale prompt is what the operator would answer,
        and a "1" typed after the window finds no open entry. A refused or
        window-closed edit falls back to a fresh message, because the notice
        matters more than where it appears.
        """
        notice = display_safe_text(TIMEOUT_NOTICE)
        if self._prompt_id and await self._transport.edit_text(self._chat, self._prompt_id, notice):
            self._prompt_id = ""
            return
        self._prompt_id = ""
        try:
            await self._transport.send_message(self._chat, notice)
        except Exception:  # noqa: BLE001: the tool is already denied
            logger.warning("whatsapp: could not deliver the approval timeout", exc_info=True)

    async def on_compaction(self, context_usage_pct: float) -> None:
        logger.debug("whatsapp: compaction status %.0f%%", context_usage_pct)

    async def on_done(self, stop_reason: str = "") -> None:
        if self._finalized:
            return
        # Set BEFORE the final render so a flush that is still parked on its
        # throttle returns without touching a bubble this method is finishing.
        self._finalized = True
        # ``close`` skips a finalized turn, so a cancel landing mid-send (the
        # client disconnecting) waits for the send instead of dropping the rest of
        # the reply. ``WhatsAppClient.disconnect`` waits at most
        # ``_DISCONNECT_DRAIN_GRACE_S`` for it; past that the SDK client stops and
        # any unsent part fails.
        delivery = asyncio.ensure_future(self._finish(stop_reason))
        try:
            await asyncio.shield(delivery)
        except asyncio.CancelledError:
            try:
                await delivery
            except Exception:
                logger.warning(
                    "whatsapp: the reply failed while its turn was cancelled", exc_info=True
                )
            raise

    async def _finish(self, stop_reason: str) -> None:
        await self._cancel_flush()
        await self._stop_typing()
        # Only a succeeded or cancelled stop reads as done. Every other class is a
        # failure: the ``error:`` family the ACP layer synthesises (a tool stall,
        # a pipe death), a refusal, the limit and timeout stops, and the bare
        # ``error`` this renderer's own teardown passes.
        ok = classify_stop_reason(stop_reason).name in _ENDED_WELL
        self.failed = not ok
        body = self.text()
        if self._unprompted and _is_silence(body):
            # The model chose silence (or produced nothing): deliver nothing.
            # Nothing was streamed either: _schedule_flush never arms for an
            # unprompted turn.
            self.suppressed = True
            logger.debug("whatsapp: unprompted group turn suppressed")
            return
        if not body:
            body = self.empty_turn_notice or ("..." if ok else _ERROR_TEXT)

        # Deliver only what streaming has not already shown, counted in the same
        # chunks it delivered. Re-sending the whole body would repeat every word
        # the reader watched arrive, and measuring the raw body against converted
        # output is the drift a count exists to avoid.
        # The fallback is screened rather than raw: a body that yields no chunks
        # never passed through ``to_whatsapp_text``, so it never met the display
        # screen either, and this branch would put the one form of the reply that
        # was scanned only as literal bytes into the chat. It is CONVERTED here as
        # well, because ``_show`` sends a chunk as it is: a thinking-only body
        # renders to nothing, so nothing of its scratchpad is posted.
        # Only the live segment is left to deliver: a part sealed at a fold is
        # already on screen, so an empty last segment sends nothing more.
        await self._seal_before_fold(final=True)
        # Not the count: a streaming send that raised advanced it without landing,
        # and this is the last pass, so starting at the count would drop that
        # chunk for good. Re-sending from the earliest unlanded one can repeat a
        # later chunk that did land, which is the trade this module takes
        # everywhere: a duplicated sentence is visible and recoverable.
        start = self._sealed_count
        if self._undelivered_from is not None:
            start = min(start, self._undelivered_from)
        chunks = await self._final_chunks(start)
        if not chunks and not self._sealed_segments:
            chunks = await render_chunks_off_loop(
                display_safe_text(body), self.capabilities.max_message_chars, stable=True
            )
        pending = chunks[start:]
        # The seal loop refuses a chunk whose boundary is not clean, so a reply can
        # arrive here with that boundary still pending. This is the last pass and
        # every chunk must go, so each one is graded against the text ALREADY SENT
        # and gives up only the span that completes a key across that seam. The
        # chunks are never reassembled: sealing trims the whitespace that ended a
        # chunk and a fence spanning a seam contributes a synthetic closer and
        # reopener, so their concatenation is not the reply.
        shipped = await self._ship(pending, close_last=False)
        # The notice counts the text that SHIPPED, repair included: a repair
        # introduces a placeholder of its own, and a reply whose only redaction came
        # from one would otherwise announce none.
        chunks = self._sealed_segments + chunks[:start] + shipped
        if not self.delivered and body.strip():
            # Nothing reached the chat at all: the whole reply still has to.
            await self._send(body)
        await self._deliver_uploads()
        # Redaction notice, counted over the converted chunks that shipped
        # (including chunks[:start], streamed by earlier flushes). Best-effort:
        # ``_send`` raises so the dispatcher can fail an undelivered TURN, but
        # the answer is out, so the raise is caught here.
        cred_count, url_count = count_redaction_tags("\n".join(chunks))
        if cred_count or url_count:
            try:
                await self._send(redaction_notice(cred_count, url_count))
            except Exception:
                logger.warning(
                    "whatsapp: could not deliver the redaction notice (answer already sent)",
                    exc_info=True,
                )

    async def _deliver_uploads(self) -> None:
        """Send the pictures the reply referenced, then name any it could not.

        Runs AFTER the text, so the caption-bearing image lands next to the words
        that introduced it. Extraction is deliberately not done per streamed
        frame: it reads and decodes files, and the streaming path only ever hides
        the markup (see ``_render_live``).

        A silently dropped picture is worse than a sentence saying why, so a
        refusal is reported rather than swallowed.
        """
        if not self.capabilities.files_outbound or self._upload_root is None:
            return
        try:
            root = self._upload_root()
        except Exception:  # noqa: BLE001: no root means no uploads, never a failure
            logger.debug("whatsapp: could not resolve the upload root", exc_info=True)
            return
        if not root or not os.path.isabs(root):
            # Mirrors the sibling channel: a relative root would be resolved
            # against the gateway's cwd, which is not the agent's workspace.
            return
        scratch = ""
        if self._scratch_root is not None:
            try:
                scratch = self._scratch_root()
            except Exception:  # noqa: BLE001: no scratch means the cwd root alone
                logger.debug("whatsapp: could not resolve the scratch root", exc_info=True)
        plan = await plan_uploads_off_loop(
            self.text(),
            within_root=root,
            scratch_root=scratch if isinstance(scratch, str) and os.path.isabs(scratch) else "",
        )
        rejections = list(plan.rejections)
        for outbound in plan.files:
            try:
                # The caption is the reference's markdown alt text, so it is
                # model-authored and lands in the chat where WhatsApp collapses
                # markup exactly as it does in a body. Discord screens the same
                # field for the same reason.
                await self._transport.send_image(
                    self._chat, outbound.data, display_safe_text(outbound.alt or "")
                )
            except Exception:  # noqa: BLE001: the words already landed
                # A failed upload becomes a REJECTION, not just a log line.
                # Extraction has already removed the markdown reference from the
                # delivered text, so staying quiet here leaves the user with
                # neither the picture nor the path nor any hint one existed: the
                # agent silently answered a question about an image it never sent.
                logger.warning("whatsapp: image upload failed", exc_info=True)
                rejections.append(
                    Rejection(outbound.path, REASON_UPLOAD_FAILED, "the upload to WhatsApp failed")
                )
        note = rejection_note(rejections)
        if note:
            await self._send(note)

    async def _cancel_flush(self) -> None:
        task = self._flush_task
        self._flush_task = None
        if task is None or task.done():
            return
        if self._flush_sending:
            # Past its throttle the flush may be inside a send, and cancelling the
            # await cannot recall a message the platform already has: the bubble
            # would stay on screen with its id lost here, and the final pass would
            # open the reply a second time. Let this frame finish; ``_finalized``
            # keeps any later one from starting.
            await asyncio.gather(task, return_exceptions=True)
            return
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass

    async def close(self) -> None:
        """Idempotent teardown from the dispatcher's ``finally``; a delivery
        failure here is logged, not raised (the turn is already unwinding)."""
        if not self._finalized:
            try:
                await self.on_done(stop_reason="error")
            except Exception:
                logger.warning("whatsapp: final send failed during teardown", exc_info=True)
        await self._stop_typing()

    def text(self) -> str:
        """The turn's visible answer (OPTIONS stripped); also persisted."""
        return _strip_options("".join(self._buf).strip())

    async def _send(self, body: str) -> None:
        """Deliver via the transport (echo-tracked). Raises on failure so the
        dispatcher records a failed turn instead of persisting an undelivered
        reply as success; ``close()`` is the suppressing teardown path.

        Screened here because this is the sink for text that did NOT come from
        ``render_chunks``: the whole-reply fallback and a file-rejection note. A
        screen on the chunk path alone leaves those two as the bypass, and a note
        must keep its dialect, which is why it is the screen without the
        conversion.
        """
        try:
            await self._transport.send_message(self._chat, display_safe_text(body))
        except Exception:
            logger.warning("whatsapp: send failed, failing the turn", exc_info=True)
            raise
        self.delivered = True

    async def _hold_typing(self) -> None:
        try:
            while True:
                await self._client.send_typing(self._chat, True)
                await asyncio.sleep(_TYPING_REFRESH_S)

        except asyncio.CancelledError:
            raise
        except Exception:
            logger.debug("whatsapp: typing loop ended", exc_info=True)

    def _resume_typing(self) -> None:
        """Arm the refresh loop if it is not already running. Idempotent.

        Called from every event that means the agent is working again, because an
        approval pause has no completion signal of its own to restart on.
        """
        if self._finalized or self._unprompted:
            # An unprompted group turn may end up choosing silence, and "composing"
            # is a mark the whole group sees: it stays invisible until it speaks,
            # as it does for the reaction (``_react``) and the streamed bubble
            # (``_schedule_flush``).
            return
        if self._typing_task is not None and not self._typing_task.done():
            return
        self._typing_task = asyncio.create_task(self._hold_typing())

    async def _pause_typing(self) -> None:
        """Drop the indicator, keeping the turn alive. The waiting-on-you state.

        Same teardown as :meth:`_stop_typing`; this one is expected to be
        followed by ``_resume_typing``.
        """
        await self._stop_typing()

    async def _stop_typing(self) -> None:
        task = self._typing_task
        self._typing_task = None
        if task is not None:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        if self._unprompted:
            # Nothing was shown, so there is nothing to clear.
            return
        await self._client.send_typing(self._chat, False)
