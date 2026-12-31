"""Build ACP ``session/prompt`` content blocks from a plain message string.

Channels hand the provider ONE string. When that string contains an absolute
path to a readable image, the image must travel as a real ACP image block --
a bare path is just text, and the model cannot see it. This module owns that
conversion so both prompt paths share one implementation:

* :meth:`kiro_crew.acp.session_handle.AcpSessionHandle.prompt` -- the live path
  for the public Kiro backend (``AcpProvider.start`` swaps ``AcpClient`` out for
  ``AcpSessionProvider``, so this is what actually reaches kiro-cli).
* :meth:`kiro_crew.acp.client.AcpClient._send_prompt` -- the direct-client path.

Keeping one builder matters: both paths need the same path-to-image
conversion, so a single implementation stops any channel from shipping an
image to the model as a bare path it cannot see.

Wire shape (per docs/reference/kiro-cli/acp.md):

.. code-block:: json

    {"sessionId": "...", "prompt": [
        {"type": "text",  "text": "look at this [image: shot.png] /tmp/shot.png"},
        {"type": "image", "data": "<base64>", "mimeType": "image/png"}
    ]}
"""

from __future__ import annotations

import base64
import bisect
import hashlib
import json
import logging
import os
import re
from collections.abc import Iterable
from pathlib import Path

from kiro_crew import model_registry
from kiro_crew.acp.sheet_digest import sheet_digests
from kiro_crew.hooks import (
    is_unc_shape,
    safe_read_file_bytes,
    safe_read_file_bytes_nolink,
    screen_windows_linked_ancestors,
    unc_probe_allowed,
)

# The path grammar and the history scrubber live in the LEAF module
# kiro_crew.image_refs for the same reason the Pillow machinery lives in
# kiro_crew.imaging: kiro_crew.context needs the scrubber and the
# agent-sdk-boundary gate forbids application code from importing
# kiro_crew.acp. The pattern names are re-exported because this module and
# its tests are where they have always been read from.
from kiro_crew.image_refs import (  # noqa: F401 -- re-exported, see comment
    _MASKED,
    _MAX_PATH_SCAN_CHARS,
    _PATH_RE,
    _POSIX_PATH_RE,
    _WINDOWS_PATH_RE,
    STRIPPED_IMAGE_MARKER,
    last_token_path_start,
    mask_literal_spans,
    mask_user_literal_text,
    strip_image_refs,
)

# The budget constants and Pillow machinery live in the LEAF module
# kiro_crew.imaging (shared with the gateway's tool-result rewrite, which must
# not import the ACP package). The two constants are re-exported because this
# module is where the prompt path's callers and tests import them from.
from kiro_crew.imaging import (  # noqa: F401 -- constants re-exported, see comment
    MAX_IMAGE_B64_BYTES,
    MAX_IMAGE_EDGE_PX,
    downscale_image_block,
)
from kiro_crew.messaging.raster import SNIFF_BYTES, sniff_raster_mime
from kiro_crew.platform_compat import is_link_or_junction
from kiro_crew.prompt_segments import SOURCE_USER, segments_of

logger = logging.getLogger(__name__)

#: Raster formats kiro-cli accepts as inline vision input. SVG is deliberately
#: absent: it is scriptable XML rather than a raster image, and a vision model
#: gains nothing from it.
IMAGE_MEDIA_TYPES: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
}

#: Raw bytes per image, checked BEFORE base64. Encoding inflates by 4/3 and the
#: whole request is serialized as a single newline-delimited JSON frame, so an
#: unbounded image becomes an unbounded write. Matches the Slack producer cap so
#: a file that passed ingestion is not silently dropped here.
MAX_IMAGE_BYTES = 10 * 1024 * 1024

#: Caps on what ONE prompt inlines, whatever its per-image sizes. The smallest
#: backend request-body ceiling measured so far lies between a replayed request
#: of 30.4 MB of base64 (accepted) and one of 33.8 MB (refused as improperly
#: formed): 32 MiB. Three quarters of it is the images' share of a replayed
#: request, the rest text, tool results and framing, and one prompt may inline
#: half of that share -- 12 MiB. Twenty is where the backend's many-image
#: dimension rule begins, and each replayed image costs about 1,600 tokens on
#: every later turn. Both caps bound this prompt alone; what a conversation's
#: replayed history carries in total is not measured here. A picture past either
#: cap stays a path in the text, like one over the per-image cap.
MAX_PROMPT_IMAGE_BLOCKS = 20
MAX_PROMPT_IMAGE_B64_BYTES = 12 * 1024 * 1024

#: Written after a readable picture's path when a cap kept it out of the
#: prompt, so neither the user nor the model takes the picture as seen.
PROMPT_LIMIT_NOTE = "[image not attached: prompt image limit]"
IMAGE_SIZE_NOTE = "[image not attached: image size limit]"
#: Written after a readable picture's path when the agent did not advertise
#: ``promptCapabilities.image``, so the picture is never sent and never taken
#: as seen.
IMAGE_UNSUPPORTED_NOTE = "[image not attached: this agent does not accept images]"
#: Written after a readable picture's path when the selected MODEL cannot read
#: images even though the harness can carry them (Amazon Ergo). The harness's
#: handshake flag alone would send a block the model rejects.
IMAGE_MODEL_UNSUPPORTED_NOTE = "[image not attached: this model does not accept images]"
#: Written after a picture's path when the session's conversation already holds
#: the same bytes, so the model knows it has the picture without a second copy.
ALREADY_SENT_NOTE = "[image not attached: already sent earlier in this conversation]"

#: Distinct pictures one session's record holds. It bounds what the record
#: retains, not what a conversation may be sent: what a conversation's replayed
#: history may carry in total is the backend's contract, not this builder's. A
#: picture committed past the bound reached the conversation but gets no row, so
#: naming it again inlines it again, as it would with no record; each commit that
#: leaves digests out logs how many, and a held digest is never evicted to make
#: room. A hundred replayed pictures are about 160,000 tokens of every request,
#: so a conversation that reaches this is near its window already.
MAX_RECORDED_IMAGES = 100


class SentImageLedger:
    """The pictures one ACP session's conversation already holds, by the sha256
    of their file bytes.

    The backend keeps every image block a session was sent and replays it on
    every later turn, so inlining the same bytes again only grows each request.
    Text that recurs every cycle (a work-ledger snapshot, a nudge body, a quoted
    reply) names the same path each time, and without this record each cycle
    adds one more full-size block until the backend refuses every request.

    :func:`build_prompt_blocks` reads the ledger, through one prompt's
    :class:`StagedImages`, to leave a held picture as its path and note, and
    stages the digests it inlined on that prompt's own staging. The owner of the
    session commits a prompt's staging once the backend has answered that
    prompt, so a prompt that never reached the conversation inlines its pictures
    again on the next try, and forgets every digest when the conversation stops
    carrying its pictures (a completed compaction, a clear, a new or
    reloaded session). Different bytes at the same path are a different picture
    and are inlined.
    """

    def __init__(self) -> None:
        self._sent: set[str] = set()
        # Bumped by every forget, so a staging taken before it cannot commit
        # pictures into the conversation that replaced the one it was built for.
        self._generation = 0

    def holds(self, digest: str) -> bool:
        """Whether the conversation already holds the picture with *digest*."""
        return digest in self._sent

    def staging(self) -> StagedImages:
        """A fresh record for ONE prompt's inlined pictures.

        Each prompt takes its own, so an abandoned build (a prompt cancelled
        while its images were still being encoded on a worker thread) can only
        ever write to the staging nobody will commit."""
        return StagedImages(self, self._generation)

    def forget(self) -> None:
        """The conversation has dropped its pictures: hold nothing, and let no
        staging taken before now commit."""
        self._sent = set()
        self._generation += 1

    def _record(self, digests: frozenset[str], generation: int) -> None:
        if generation != self._generation:
            return
        fresh = sorted(digests - self._sent)
        room = max(0, MAX_RECORDED_IMAGES - len(self._sent))
        if len(fresh) > room:
            # The record is full: these pictures reached the conversation but
            # are not held, so naming one again inlines it again. A held digest
            # is not evicted to make room, and the count left out is logged.
            logger.warning(
                "acp prompt: %d sent picture(s) not recorded, past the record's limit of %d",
                len(fresh) - room,
                MAX_RECORDED_IMAGES,
            )
            fresh = fresh[:room]
        self._sent.update(fresh)


class StagedImages:
    """The pictures one prompt inlined, waiting for the backend's answer to that
    prompt.

    The builder reads the session's ledger through it and stages what it inlined
    on it; only :meth:`commit`, called by the owner when the backend answers this
    same prompt, moves them into the ledger.
    """

    def __init__(self, ledger: SentImageLedger, generation: int) -> None:
        self._ledger = ledger
        self._generation = generation
        self._digests: frozenset[str] = frozenset()

    def holds(self, digest: str) -> bool:
        """Whether the session's conversation already holds *digest*."""
        return self._ledger.holds(digest)

    def stage(self, digests: Iterable[str]) -> None:
        """Record the digests this prompt inlined."""
        self._digests = frozenset(digests)

    def commit(self) -> None:
        """The backend answered this prompt: its pictures are now held, unless
        the conversation was compacted or cleared since this staging was taken."""
        self._ledger._record(self._digests, self._generation)
        self._digests = frozenset()


def command_drops_pictures(command: str, *, compacts_inline: bool) -> bool:
    """Whether the slash *command*, sent as prompt text, drops the
    conversation's pictures inside its own turn with no frame the client reads
    as a compaction: ``compact`` on a backend that compacts inside the turn
    (*compacts_inline*).

    ``clear`` is not here: no member of ``ACP_BACKENDS_SENT_IMAGE_RECORD`` runs it
    in its own prompt handler. kiro runs it over its command channel and
    reports it with a clear status, which forgets on arrival, and the dashboard
    answers it itself on kas, claude and codex (``ACP_BACKENDS_LOCAL_CLEAR``).
    goose, which does run it in its prompt handler, keeps no record. A command
    that drops nothing costs one more copy of a picture, never a lost one.
    """
    return command == "compact" and compacts_inline


#: A marker-shaped token the USER typed, in any case. Escaped before the builder
#: writes its own, so only a marker this function produced reads as an
#: attachment. The replay scrubber's "[image not carried ...]" is first-party
#: text and is left alone.
_TYPED_MARKER_RE = re.compile(r"\[image(?=:|\snot\sattached:)", re.IGNORECASE)


def build_prompt_blocks(
    message: str,
    *,
    allow_image: bool = True,
    agent_accepts_image: bool = True,
    model: str | None = None,
    max_image_bytes: int = MAX_IMAGE_BYTES,
    max_image_edge: int = MAX_IMAGE_EDGE_PX,
    max_image_b64_bytes: int = MAX_IMAGE_B64_BYTES,
    max_prompt_image_blocks: int = MAX_PROMPT_IMAGE_BLOCKS,
    max_prompt_image_b64_bytes: int = MAX_PROMPT_IMAGE_B64_BYTES,
    sent_images: StagedImages | None = None,
) -> list[dict]:
    """Return ACP prompt blocks for *message*.

    Each readable image path found in *message* becomes an ``image`` block and is
    replaced in the text by ``[image: <name>]`` followed by its path (absolute when
    the file sits directly in the uploads folder, as written otherwise) so the
    model still sees where the attachment sat in the sentence and where the file
    is saved. The marker lands only where the path grammar
    matched -- never inside a URL's own path or a longer local path that merely
    contains the same characters; a local path quoted as a URL query value
    (``?src=/tmp/a.png``) is a path to the grammar and is rewritten like any
    other. A second DISTINCT file with the same basename gets
    ``[image: <name> (2)]``, and so on; the same bytes under two names are one
    block, marked both places with the first name. Past ``max_prompt_image_blocks``
    blocks or ``max_prompt_image_b64_bytes`` of base64 in one prompt, a further
    picture stays a path in the text. A path written as literal text -- in
    fenced or inline code, on a 4-space-indented line that is not a list
    item's content, or inside escaped ``\\![x](...)`` markup -- is not a reference: it stays as written and attaches
    nothing (:func:`~kiro_crew.image_refs.mask_literal_spans`). Each user segment
    is judged on its own, so a fence that injected text in front of it leaves
    open cannot pair with the user's next fence line.

    Only the user's own segments are read (:mod:`kiro_crew.prompt_segments`).
    A :class:`~kiro_crew.prompt_segments.SegmentedPrompt` from ``build_message``
    marks memory, lessons, rules and the other injected context as
    ``SOURCE_INJECTED``, and that text is sent as written: no block is built from
    it and no path or rule in it is rewritten. A typed ``[image`` marker is
    escaped in every segment, since unescaped it claims an attachment. A plain
    string is one user segment.

    *sent_images* is this prompt's own staging on the session's record of the
    pictures its conversation already holds (:meth:`SentImageLedger.staging`).
    A picture whose bytes the conversation holds stays a path followed by
    :data:`ALREADY_SENT_NOTE` instead of becoming a second block, and the
    digests this call inlined are staged on it for the caller to commit once the
    backend has answered this prompt. ``None`` (a one-off prompt with no session
    record) inlines every readable picture.

    ``allow_image=False`` (the caller's text is ABOUT a session, not an
    attachment) leaves the path in the text untouched. ``agent_accepts_image=False``
    (the agent did not advertise ``promptCapabilities.image``) sends no image
    block either, but follows each readable picture's path with
    ``IMAGE_UNSUPPORTED_NOTE`` so the model knows it was not attached. *model*
    answers the separate per-model question: a harness can carry an image to a
    model that cannot read it (Amazon Ergo), and ``model_registry.supports_image``
    then turns ``agent_accepts_image`` off for this prompt and uses
    ``IMAGE_MODEL_UNSUPPORTED_NOTE``. The path stays in either case, so a
    tool-capable agent can still open the file. The result is always at least
    one text block, so a caller can pass it straight to ``session/prompt``.

    Inlined images are downscaled so their longest edge is at most
    ``max_image_edge`` px -- the server-side backstop for Anthropic's many-image
    dimension limit, applied for EVERY channel here regardless of any
    client-side resize that was skipped or bypassed -- and then shrunk further if
    needed so the base64 payload stays within ``max_image_b64_bytes``, the
    backend's per-image byte ceiling.
    """
    text = message
    images: list[dict] = []
    # INVARIANT: only the user's own segments are upgraded. Every extra block
    # (an image today; a file, PDF or resource_link later) is built from text in
    # a SOURCE_USER segment, and every SOURCE_INJECTED segment -- memory,
    # lessons, rules, steering, replay, ledger, notes -- goes out as written: no
    # path or rule is rewritten. The single exception is the backslash before a
    # typed ``[image`` marker, escaped in every segment because the model reads
    # an unescaped one as "a picture is attached to this request". A plain string
    # is one user segment. Pinned by test_injected_context_image_refs.TestTheInvariant.
    user_spans = _user_spans(message)
    # sha256 of each picture this call inlined, staged on *sent_images* below.
    inlined_digests: list[str] = []

    if not agent_accepts_image:
        unsupported_note = IMAGE_UNSUPPORTED_NOTE
    elif model_registry.supports_image(model or "") is False:
        # The harness can carry images, the selected model cannot read them.
        agent_accepts_image = False
        unsupported_note = IMAGE_MODEL_UNSUPPORTED_NOTE
    else:
        unsupported_note = IMAGE_UNSUPPORTED_NOTE

    if allow_image:
        seen: set[str] = set()
        # Every candidate the grammar matched, as ``(start, end, raw)`` in
        # *message*, repeats included; the one-pass substitution after the loop
        # rewrites exactly these spans.
        candidates: list[tuple[int, int, str]] = []
        # raw path -> the marker written for it, for every path this call
        # inlined (or recognised as the same bytes as one it inlined).
        markers: dict[str, str] = {}
        # raw path -> the note written after it, for every readable picture a
        # cap kept out of this prompt.
        notes: dict[str, str] = {}
        # sha256 of the file's bytes -> marker: the same bytes under a second
        # name are the picture already attached, before any cap is consulted.
        raw_digests: dict[str, str] = {}
        # Basename -> how many DISTINCT files with that name were inlined, so
        # the second one's marker can be told from the first.
        marker_count: dict[str, int] = {}
        prompt_b64_bytes = 0
        past_block_cap = 0
        # Literal text (code, indented code, escaped ``\![x](...)``) is ABOUT a
        # path, not an attachment: scan the view with it masked, the same view
        # strip_image_refs reads, so the text stays as written and no block is
        # attached. Offsets index straight into *message*. A fence the user
        # left open stays unmasked: a channel's own attachment lines follow
        # the user's text, and a dangling opener must not swallow them. Each
        # user segment is judged on its own (mask_user_literal_text), so injected
        # text ending inside an open fence cannot pair with the user's next
        # fence line.
        try:
            scan = mask_user_literal_text(message)
        except Exception:  # pragma: no cover - defensive: a scan must never break a turn
            logger.debug("acp prompt: literal-span mask failed", exc_info=True)
            scan = message
        # The grammar's matches in text order, as a stack of (start, end, the raw
        # of the span this one is the last token of, or None). A span's last
        # token is pushed while the span is read, so it is read next.
        # A picture written as a wrapped markdown destination (``![x](<...>)``)
        # is read whole, as every destination reader does, so a grammar match
        # inside one is only part of its name, never a reference of its own. A
        # grammar match cannot cross the wrap's ``<`` or ``>``, so one that
        # overlaps a wrap lies inside it.
        wrapped = _wrapped_destinations(scan)
        wrap_starts = [s for s, _ in wrapped]
        wrap_ends = [e for _, e in wrapped]

        def _in_wrap(offset: int) -> bool:
            i = bisect.bisect_right(wrap_starts, offset) - 1
            return i >= 0 and offset < wrap_ends[i]

        pending: list[tuple[int, int, str | None]] = sorted(
            [(start, end, None) for start, end in wrapped]
            + [
                (match.start(1), match.end(1), None)
                for match in _PATH_RE.finditer(scan)
                if not _in_wrap(match.start(1))
            ]
        )
        pending.reverse()
        # The spans that named a file this builder may read: the last token of
        # such a span is part of its name, not a reference of its own.
        read_whole: set[str] = set()
        while pending:
            span_start, span_end, whole = pending.pop()
            if whole in read_whole:
                continue
            group = scan[span_start:span_end]
            if _MASKED in group:
                # Only reachable through a Windows UNC host segment, whose
                # negated class admits the sentinel: a span touching literal
                # text is not a reference.
                continue
            written = group.strip()
            start = span_start + (len(group) - len(group.lstrip()))
            end = start + len(written)
            if not _inside(user_spans, start, end):
                continue
            target = wrapped.get((span_start, span_end))
            # Keyed apart from a bare match of the same text: the wrap names its
            # decoded path, which can differ.
            raw = written if target is None else f"<{written}>"
            candidates.append((start, end, raw))
            if target is None:
                target = written
                # Prose holding a path-like word can run into a picture's path as
                # one spaced span. The span's last token, when it is a path on its
                # own (the reference the replay scrubber takes from the same span),
                # is read next unless the span itself is read whole below: refused
                # by a probe gate or naming no file, it is not. A span skipped
                # above pushes no token.
                last = last_token_path_start(scan, start, end)
                if last is not None:
                    pending.append((last, end, raw))
            if raw in seen:
                continue
            seen.add(raw)
            # UNC-shaped candidates name a HOST on Windows: gate them before
            # any filesystem call, or is_file() below opens an SMB connection
            # to attacker-controlled text. POSIX has no such semantics (a
            # doubled leading slash is an ordinary local path), and _PATH_RE
            # is platform-gated anyway. See kiro_crew.hooks.unc_probe_allowed.
            if os.name == "nt" and is_unc_shape(target) and not unc_probe_allowed(target):
                continue
            path = Path(target)
            suffix = path.suffix.lower()
            suffix_mime = IMAGE_MEDIA_TYPES.get(suffix)
            if suffix_mime is None:
                # Unreachable for regex-produced candidates today (_PATH_RE's
                # suffix group and IMAGE_MEDIA_TYPES share one key set), kept
                # as the lexical backstop should the two ever drift.
                continue
            # A linked ANCESTOR defeats the lexical UNC screen above: the
            # candidate is not itself UNC-shaped -- only the link's target is
            # -- and is_file()/stat() below resolve every ancestor, so the
            # probe itself would traverse the link and open the SMB
            # connection. The shared screen rewrites a local linked prefix to
            # its vetted target and refuses UNC, device, drive-relative and
            # `..`-climbing targets; every probe below runs on the REWRITTEN
            # path. Windows-only for the same reason as the UNC gate: on
            # POSIX stat-ing through a symlink is harmless.
            if os.name == "nt":
                screened = screen_windows_linked_ancestors(path)
                if screened is None:
                    continue
                path = screened
            # The LEAF gets the junction-aware check the walk deliberately
            # excludes: is_file() below FOLLOWS a final-component link, so a
            # leaf symlink/junction targeting a UNC share is the same probe.
            # lstat-based, so the link itself is never followed.
            if os.name == "nt" and is_link_or_junction(path):
                continue
            # A long run of prose ending in an image suffix is not a path: a
            # component over 255 characters (past every common name limit) raises
            # ENAMETOOLONG (pathlib on 3.12 does not swallow it), and one raise
            # here fails the whole turn. Skip it, and treat any probe error as
            # "not a file" so the text still goes out.
            if any(len(part) > 255 for part in path.parts):
                continue
            try:
                if not path.is_file():
                    continue
            except OSError:
                continue
            read_whole.add(raw)
            if not agent_accepts_image:
                # Never inlined. A bounded sniff decides whether the note is
                # true, so the whole file is never read just to refuse it.
                if _sniffs_as_raster(path):
                    notes[raw] = unsupported_note
                continue
            try:
                size = path.stat().st_size
            except OSError:
                logger.debug("acp prompt: could not stat image %s", raw, exc_info=True)
                continue
            if size > max_image_bytes:
                # The path stays usable text, and the note says the picture
                # was not attached, so nobody takes it as seen. The note speaks
                # about an image, so only bytes that sniff as a raster earn it:
                # a bounded read through the same gate, never the whole file.
                if _sniffs_as_raster(path):
                    notes[raw] = IMAGE_SIZE_NOTE
                logger.warning(
                    "acp prompt: image %s is %d bytes (cap %d) - sending path, not inline",
                    path.name,
                    size,
                    max_image_bytes,
                )
                continue
            try:
                raw_bytes = safe_read_file_bytes(str(path))
            except Exception:
                logger.debug("acp prompt: could not read image %s", raw, exc_info=True)
                continue
            if raw_bytes is None:
                # Refused by the sensitive-path gate (or unreadable). The path
                # stays in the text; it is NOT inlined.
                logger.warning("acp prompt: image read refused for %s", path.name)
                continue
            raw_digest = hashlib.sha256(raw_bytes).hexdigest()
            if raw_digest in raw_digests:
                # The same picture under another name: one block, marked both
                # places -- a cap never turns a duplicate into a dropped picture.
                markers[raw] = raw_digests[raw_digest] + _marker_path_suffix(path, written)
                continue
            if sent_images is not None and sent_images.holds(raw_digest):
                # The conversation already holds these bytes and the backend
                # replays them on every turn, so a second block only adds their
                # full size to this and every later request.
                notes[raw] = ALREADY_SENT_NOTE
                continue
            # The suffix selects path CANDIDATES; the bytes decide what reaches
            # the wire. Require a complete sniff window so a truncated header
            # cannot become a pass-through image when Pillow is unavailable.
            mime = (
                sniff_raster_mime(raw_bytes[:SNIFF_BYTES])
                if len(raw_bytes) >= SNIFF_BYTES
                else None
            )
            if mime is None or mime not in IMAGE_MEDIA_TYPES.values():
                logger.warning(
                    "acp prompt: %s is not a supported raster by content - "
                    "sending path, not inline",
                    path.name,
                )
                continue
            if len(images) >= max_prompt_image_blocks:
                # The prompt is full: a further picture stays a path and says
                # so, and is not decoded to learn that.
                notes[raw] = PROMPT_LIMIT_NOTE
                past_block_cap += 1
                continue
            if mime != suffix_mime:
                logger.info(
                    "acp prompt: %s is %s by content, not %s by suffix; using content",
                    path.name,
                    mime,
                    suffix_mime,
                )
            downscaled = downscale_image_block(
                raw_bytes, mime, max_edge=max_image_edge, max_b64_bytes=max_image_b64_bytes
            )
            if downscaled is None:
                # No compliant rendition (decompression-bomb / undecodable /
                # truncated / over the decode-pixel ceiling / still over the
                # encoded ceiling at the minimum edge): leave the path as text
                # rather than inline a payload the backend rejects on this and
                # every later turn. A tool-capable agent can still open it.
                notes[raw] = IMAGE_SIZE_NOTE
                logger.warning(
                    "acp prompt: image %s could not be rendered within the "
                    "dimension and encoded-size caps - sending path, not inline",
                    path.name,
                )
                continue
            out_bytes, out_mime = downscaled
            data = base64.b64encode(out_bytes).decode("ascii")
            if prompt_b64_bytes + len(data) > max_prompt_image_b64_bytes:
                # Past what one prompt may carry: the path stays usable text
                # and says so, exactly as a picture over the per-image cap does.
                notes[raw] = PROMPT_LIMIT_NOTE
                logger.warning(
                    "acp prompt: image %s is past this prompt's limit of %d base64 bytes - "
                    "sending path, not inline",
                    path.name,
                    max_prompt_image_b64_bytes,
                )
                continue
            marker_count[path.name] = marker_count.get(path.name, 0) + 1
            nth = marker_count[path.name]
            marker = f"[image: {path.name}]" if nth == 1 else f"[image: {path.name} ({nth})]"
            images.append({"type": "image", "data": data, "mimeType": out_mime})
            markers[raw] = marker + _marker_path_suffix(path, written)
            raw_digests[raw_digest] = marker
            inlined_digests.append(raw_digest)
            prompt_b64_bytes += len(data)
        if past_block_cap:
            logger.warning(
                "acp prompt: %d image(s) past this prompt's limit of %d blocks - "
                "sending paths, not inline",
                past_block_cap,
                max_prompt_image_blocks,
            )
        text = _rewrite_text(message, candidates, markers, notes)
        # Off by default: a stored CSV or TSV gets a bounded digest, its typed markers escaped.
        text += _rewrite_text(sheet_digests(scan, user_spans), [], {}, {})
    else:
        # The path stays as written, but a typed marker must not claim an
        # attachment on a backend that takes none either.
        text = _rewrite_text(message, [], {}, {})

    if sent_images is not None:
        sent_images.stage(inlined_digests)
    return [{"type": "text", "text": str(text)}, *images]


def _marker_path_suffix(path: Path, raw: str) -> str:
    """`` <path>`` the marker keeps after it, so the agent can open the original.

    The marker alone hides the path, so the agent's file tools could not reach
    the file and a conductor could not hand it on to a worker by path. A picture
    stored directly in the uploads folder (one the person pasted) gets its
    absolute path; any other gets the path as the person wrote it. Either is text
    the person already sent, so this adds no read reach. A path the screen
    refuses gets nothing.
    """
    from kiro_crew.config.paths import data_home
    from kiro_crew.hooks import validate_file_path

    # Both through the house path screen, which refuses a UNC host (and a link to
    # one) before any probe, so neither canonicalization can reach an SMB share.
    real = validate_file_path(str(path))
    if real is None:
        return ""
    uploads = validate_file_path(str(data_home() / "uploads"))
    if uploads is not None and Path(real).parent == Path(uploads):
        return f" {real}"
    return f" {raw}"


def _user_spans(message: str) -> list[tuple[int, int]]:
    """``(start, end)`` of every user segment of *message*, in order."""
    spans: list[tuple[int, int]] = []
    pos = 0
    for source, segment in segments_of(message):
        if source == SOURCE_USER:
            spans.append((pos, pos + len(segment)))
        pos += len(segment)
    return spans


def _inside(spans: list[tuple[int, int]], start: int, end: int) -> bool:
    return any(s <= start and end <= e for s, e in spans)


def _sniffs_as_raster(path: Path) -> bool:
    """Whether the first bytes of *path* are a supported raster's, read through
    the gate and bounded to the sniff window, for a file too large to read whole.

    The bounded reader refuses a hardlinked file, so such a picture earns no
    note: a missing note is the fail-safe direction, a wrong claim is not.
    """
    try:
        head = safe_read_file_bytes_nolink(str(path), max_bytes=SNIFF_BYTES, allow_truncate=True)
    except Exception:
        return False
    if head is None or len(head) < SNIFF_BYTES:
        return False
    return sniff_raster_mime(head) in IMAGE_MEDIA_TYPES.values()


#: What may follow a path inside a markdown destination: an optional closing
#: angle bracket, an optional quoted title, then the parenthesis.
_DESTINATION_TAIL_RE = re.compile(r">?(?:[ \t]+\"[^\"\n]*\")?\)")


def _wrapped_destinations(scan: str) -> dict[tuple[int, int], str]:
    """Each local picture destination written in angle form (``![x](<...>)``) in
    *scan*, as ``(start, end)`` of the text inside the wrap -> the path it names.

    Inside the wrap the whole text is the path, percent-decoded once, as
    :func:`~kiro_crew.messaging.outbound_files.iter_image_destinations` reads it
    for the replay scrubber and every other destination reader: ``#``, ``?`` and
    ``%`` are name characters there (every writer wraps a path holding one),
    while the path grammar ends a token at each. Only an image opener counts,
    since the scrubber reads no other link, and only a wrap with no blank at
    either end, as every writer emits it. A destination with a URL scheme, a
    remote one, a relative one, or one that is not a picture's name is left to
    the grammar. A bare path holding these characters is still cut at them:
    outside a wrap nothing marks where such a path ends. An opener inside a
    wrap already kept is part of that path's name, so the spans never overlap.
    """
    # Deferred: see the IMPORT RULE in kiro_crew.image_refs.
    from kiro_crew.messaging.outbound_files import (
        angle_wrap_close,
        is_remote_destination,
        iter_image_destinations,
    )

    found: dict[tuple[int, int], str] = {}
    kept_end = 0
    for opener, dest, _ in iter_image_destinations(scan):
        inner = opener.end + 1
        if not dest or scan[opener.end : inner] != "<" or inner < kept_end:
            continue
        close = angle_wrap_close(scan, inner, min(len(scan), inner + _MAX_PATH_SCAN_CHARS + 1))
        if close == -1 or not _DESTINATION_TAIL_RE.match(scan, close):
            continue
        interior = scan[inner:close]
        if (
            interior
            and interior == interior.strip()
            and _MASKED not in interior
            and not is_remote_destination(dest)
            and os.path.isabs(dest)
            and Path(dest).suffix.lower() in IMAGE_MEDIA_TYPES
        ):
            found[(inner, close)] = dest
            kept_end = close
    return found


def _markdown_destination_close(message: str, start: int, end: int) -> int | None:
    """Index just past the ``)`` closing a markdown destination that holds
    ``message[start:end]``, or ``None`` when the span is not such a destination."""
    opened = message[start - 2 : start] == "](" or message[start - 3 : start] == "](<"
    if start < 2 or not opened:
        return None
    tail = _DESTINATION_TAIL_RE.match(message, end)
    if tail is None:
        return None
    return tail.end()


def _rewrite_text(
    message: str,
    candidates: list[tuple[int, int, str]],
    markers: dict[str, str],
    notes: dict[str, str],
) -> str:
    """*message* with inlined candidates replaced by their marker, kept-out
    pictures followed by their note, and typed marker-shaped tokens escaped.

    Inlining and notes land only inside a user span. The one edit made in every
    segment is the backslash before a typed ``[image`` token: wherever it sits, an
    unescaped one reads to the model as a picture attached to this request.

    One pass over the grammar's own match spans plus the typed-marker spans, in
    text order, so a marker lands exactly where a candidate the grammar
    recognised stood -- never inside a URL or another path that merely contains
    the same characters, which a whole-text ``str.replace`` would also rewrite.
    """
    edits: list[tuple[int, int, str]] = []
    for start, end, raw in candidates:
        marker = markers.get(raw)
        if marker is not None:
            edits.append((start, end, marker))
            continue
        note = notes.get(raw)
        if note is not None:
            close = _markdown_destination_close(message, start, end)
            if close is not None:
                # Inside a markdown destination the note would corrupt the link:
                # it follows the whole reference instead.
                edits.append((close, close, f" {note}"))
            else:
                edits.append((start, end, f"{raw} {note}"))
    edits.extend((m.start(), m.start(), "\\") for m in _TYPED_MARKER_RE.finditer(message))
    if not edits:
        return message
    out: list[str] = []
    pos = 0
    for start, end, replacement in sorted(edits):
        out.append(message[pos:start])
        out.append(replacement)
        pos = end
    out.append(message[pos:])
    return "".join(out)


#: Block ``type`` values that get a dedicated counter in the structure summary.
#: Anything else is folded into ``other`` so an unfamiliar shape still counts
#: toward the total without ever being named or copied.
_SUMMARY_KNOWN_TYPES = ("text", "image", "tool_use", "tool_result")


def summarize_prompt_structure(blocks: object) -> dict:
    """Return a CONTENT-FREE structural summary of an ACP prompt block list.

    The returned dict reports ONLY shape metrics -- never any message text,
    image bytes, tool arguments, or other content:

    * ``block_count`` -- total number of blocks.
    * ``type_counts`` -- a count per block ``type`` (``text`` / ``image`` /
      ``tool_use`` / ``tool_result`` / ``other`` for any unrecognised or
      typeless shape).
    * ``empty_text_blocks`` -- text blocks whose ``text`` is missing, blank, or
      whitespace-only (a structurally suspicious payload). A text block with no
      ``text`` key at all is as suspect as one whose ``text`` is a blank
      string, so both fold into this count.
    * ``tool_use`` / ``tool_result`` -- the two tool-block counts surfaced at
      the top level so a pairing imbalance (a ``tool_result`` with no matching
      ``tool_use``, or vice versa) is visible at a glance.
    * ``total_bytes`` -- length of ``json.dumps`` of the NORMALISED block list
      (``[]`` when the argument is not a list or tuple), the approximate
      serialized wire size of the outbound request. Measuring the normalised
      list keeps the size coherent with the counts: a non-list argument reports
      ``block_count: 0`` alongside ``total_bytes: 2`` (an empty ``[]``) rather
      than a size describing a payload the counts claim is empty.

    This summary is deliberately safe to log: it carries no content and
    therefore cannot leak credentials or user data. That is a hard
    requirement -- the kiro-cli data dir is fenced precisely because it holds
    SSO tokens, so the outbound-request diagnostics must expose counts, types,
    and sizes ONLY, never the bytes themselves.

    Defensive by contract: this is a diagnostics helper on the live prompt
    path, so it never raises. A malformed ``blocks`` argument (not a list,
    ``None`` entries, non-dict entries, unserialisable content) yields a
    partial/minimal summary instead of propagating an exception into the turn.
    """
    summary: dict = {
        "block_count": 0,
        "type_counts": {},
        "empty_text_blocks": 0,
        "tool_use": 0,
        "tool_result": 0,
        "total_bytes": 0,
    }
    try:
        block_list = list(blocks) if isinstance(blocks, (list, tuple)) else []
        summary["block_count"] = len(block_list)

        type_counts: dict[str, int] = {}
        empty_text = 0
        for block in block_list:
            if isinstance(block, dict):
                btype = block.get("type")
                key = btype if btype in _SUMMARY_KNOWN_TYPES else "other"
                if btype == "text":
                    text = block.get("text")
                    # A missing (or non-string) text key is as structurally
                    # suspect as a present-but-blank one, so fold both into the
                    # empty count.
                    if not isinstance(text, str) or not text.strip():
                        empty_text += 1
            else:
                key = "other"
            type_counts[key] = type_counts.get(key, 0) + 1

        summary["type_counts"] = type_counts
        summary["empty_text_blocks"] = empty_text
        summary["tool_use"] = type_counts.get("tool_use", 0)
        summary["tool_result"] = type_counts.get("tool_result", 0)

        try:
            summary["total_bytes"] = len(json.dumps(block_list, default=str))
        except (TypeError, ValueError):
            # Unserialisable content must not sink the whole summary: keep the
            # structural counts and report an unknown size rather than raising.
            summary["total_bytes"] = -1
    except Exception:
        logger.debug("acp prompt: structure summary failed", exc_info=True)

    return summary
