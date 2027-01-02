"""Channel-neutral inbound attachment ingestion.

Every chat channel receives files in its own envelope shape and fetches them with
its own auth, but what happens *after* the bytes land is identical: classify,
enforce limits, convert to something the model can actually consume, redact,
audit, and clean up. This module owns that shared half so each channel only
supplies metadata plus a download callback.

Terminal form per class -- there is no single pipe, because each class reaches
the model differently:

===========  =========================================================
class        becomes
===========  =========================================================
IMAGE        a local path the ACP prompt path inlines as an image block
             (see :mod:`kiro_crew.acp.prompt_blocks`)
TEXT         redacted, truncated text inlined into the prompt; when cut,
             also the whole redacted text as a temporary ``.txt`` path
DOCUMENT     text extracted via :mod:`kiro_crew.doc_parser`, then as TEXT
AUDIO        a local path for the caller to transcribe (opt-in)
VIDEO        complete temporary file + path metadata for agent tools
OTHER        complete temporary file + path metadata for agent tools
===========  =========================================================

**Why rejections are returned rather than swallowed.** Silently dropping an
attachment is the original defect this module exists to fix: a user posts a file
and the reply simply ignores it, with no explanation. Callers are expected to
surface :attr:`IngestResult.rejections` to the user.

**Deliberately NOT here: the fetch itself.** Host allowlisting and auth are
channel-specific -- Slack needs a bearer token against ``files.slack.com``,
Discord needs no auth but signed ``cdn.discordapp.com`` URLs. The callback owns
that; this module owns everything after the bytes arrive.
"""

from __future__ import annotations

import asyncio
import codecs
import io
import logging
import mimetypes
import os
import re
import tempfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from kiro_crew import transcribe
from kiro_crew.context_assembly.markers import neutralize_attachment_frame
from kiro_crew.doc_parser import extract_text, is_parseable_document
from kiro_crew.live_temp_dir import live_temp_dir
from kiro_crew.messaging.raster import SNIFF_BYTES, sniff_raster_mime
from kiro_crew.messaging.split import close_open_fence
from kiro_crew.platform_compat_native import IS_WINDOWS
from kiro_crew.security import redact_credentials, redact_exfiltration_urls
from kiro_crew.sel import sel

logger = logging.getLogger(__name__)

# ── Classes ──
IMAGE = "image"
TEXT = "text"
DOCUMENT = "document"
AUDIO = "audio"
VIDEO = "video"
OTHER = "other"

#: Raster types that :func:`kiro_crew.acp.prompt_blocks.build_prompt_blocks` can
#: inline. Keep in step with ``IMAGE_MEDIA_TYPES`` there -- a type accepted here
#: but unknown to the encoder would download and then be ignored.
IMAGE_MIMETYPES = {
    "image/png",
    "image/jpeg",
    "image/gif",
    "image/webp",
    "image/bmp",
}

#: The picture type an untyped file's extension names. Channels that type a file
#: from its name read the HOST's ``mimetypes`` table, and CPython 3.12 on a host
#: with no ``/etc/mime.types`` has no ``.webp`` row, so the same upload was a
#: picture on one host and an unknown file on another. A fixed table makes it a
#: picture everywhere; it is only a hint, since the IMAGE branch sniffs the bytes
#: and refuses a file that is not a picture.
_IMAGE_MIME_BY_SUFFIX = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
}

_TEXT_PREFIXES = ("text/",)
_TEXT_EXACT = {"application/json", "application/xml", "application/javascript"}
_AUDIO_PREFIXES = ("audio/",)
_VIDEO_PREFIXES = ("video/",)

_SAFE_SUFFIX_RE = re.compile(r"[^a-zA-Z0-9]")
#: Longest extension a temp file is given. A real one is a few characters; the
#: bound keeps a hostile or mistaken hint from making the temp path too long to
#: create.
_SUFFIX_MAX = 16
#: Mimetypes whose stdlib extension a downstream reader rejects: Python maps
#: ``audio/ogg`` to ``.oga``, which AWS Transcribe refuses, so it is ``.ogg`` as
#: the Telegram and WhatsApp adapters already pin it.
_PINNED_MIME_SUFFIX = {"audio/ogg": ".ogg"}

#: Platform-supplied attachment kinds are echoed back to the sender, so they are
#: reduced to a word first. Brackets and dashes are what a rejection line is
#: made of, so leaving them in would let a crafted ``message_type`` forge a
#: second segment inside the reply.
_REJECTION_KIND_RE = re.compile(r"[^a-zA-Z0-9_]")
_REJECTION_KIND_MAX = 32

#: Async ``(url, dest_path) -> None``. Must raise on failure.
DownloadFn = Callable[[str, str], Awaitable[None]]


@dataclass
class IngestLimits:
    """Caps applied per attachment. Defaults match Slack's shipped behaviour."""

    max_image_bytes: int = 10 * 1024 * 1024
    max_text_bytes: int = 512 * 1024
    max_document_bytes: int = 20 * 1024 * 1024
    max_audio_bytes: int = 25 * 1024 * 1024
    max_opaque_bytes: int = 50 * 1024 * 1024
    #: Characters of extracted text injected into the prompt.
    max_text_inject: int = 50 * 1024
    #: Per-message attachment cap. Slack had none, so a single message could
    #: trigger unbounded downloads.
    max_attachments: int = 10


@dataclass
class Attachment:
    """One inbound file, normalized away from any channel's envelope shape."""

    name: str
    mimetype: str = ""
    size: int = 0
    url: str = ""
    #: Extension hint (Slack's ``filetype``, or a filename suffix). Sanitized
    #: before use -- never trusted as a path component.
    suffix_hint: str = ""


@dataclass
class IngestResult:
    #: Local paths to downloaded images. **The caller must delete these** once
    #: the turn has consumed them.
    image_paths: list[str] = field(default_factory=list)
    #: Local paths to downloaded audio, for the caller to transcribe. Caller
    #: deletes.
    audio_paths: list[str] = field(default_factory=list)
    #: Prompt-ready text fragments (already redacted and truncated).
    text_blocks: list[str] = field(default_factory=list)
    #: Human-readable reasons an attachment was not ingested. Surface these.
    rejections: list[str] = field(default_factory=list)
    #: Byte-identical opaque files, and the whole redacted text of a TEXT or
    #: DOCUMENT attachment the prompt cut, for agent tools. Caller deletes after
    #: the turn.
    file_paths: list[str] = field(default_factory=list)

    @property
    def temp_paths(self) -> list[str]:
        """Every path the caller is responsible for cleaning up."""
        return [*self.image_paths, *self.audio_paths, *self.file_paths]


def channel_reads_no_attachments(kind: str = "") -> str:
    """The rejection for a message a channel cannot read at all.

    A message with no text and nothing :func:`ingest` can fetch (a sticker, a
    card) never reaches it, so it has no ``IngestResult`` to carry a reason and
    nothing surfaces the defect this module exists to prevent -- the sender is
    left unable to tell a refused message from a broken bot. This is the reason
    the channel sends instead, in the same shape and register as the ones
    :func:`ingest` produces.

    *kind* is the platform's own word for what arrived (Feishu's
    ``message_type``: ``sticker``, ``interactive``, ``post``...). It is
    included when known because "your sticker" is answerable and "your
    attachment" invites a second attempt with a different file. Untrusted
    input: platform-supplied, so it is length-capped and stripped of the
    characters that would let it forge a second bracketed segment. The reason
    names the kind of message, never the channel: a channel that reads images
    still cannot read a sticker.

    ``post`` is Feishu's rich-text message, not a file, so it is named "rich
    text" and the trailer says nothing in it could be read rather than that a
    "file" was not opened -- a wrong reason tells the sender the wrong thing.
    """
    clean = _REJECTION_KIND_RE.sub("", kind or "")[:_REJECTION_KIND_MAX]
    if clean == "post":
        return "[Rich text — nothing in this message can be read here]"
    subject = f"Attachment ({clean})" if clean else "Attachment"
    return f"[{subject} — this kind of message cannot be read here; it was not opened]"


def safe_suffix(hint: str, default: str = "bin") -> str:
    """A filesystem-safe extension derived from *hint*.

    Strips everything non-alphanumeric so an attachment name can never steer the
    destination path (``../``, absolute paths, NUL bytes).
    """
    clean = _SAFE_SUFFIX_RE.sub("", hint or "")[:_SUFFIX_MAX]
    return "." + (clean or default)


def attachment_suffix(name: str, mimetype: str = "") -> str:
    """The temp-file extension for an attachment called *name*.

    The name's own extension when it has one (``report.pdf``), else the one the
    mimetype implies (``video/mp4`` -> ``.mp4``), else ``.bin``. A name with no
    dot, or one that only starts with a dot (``.env``), carries no extension, so
    its whole text is never taken for one.
    """
    stem, dot, ext = (name or "").rpartition(".")
    own = _SAFE_SUFFIX_RE.sub("", ext) if dot and stem else ""
    if own and len(own) <= _SUFFIX_MAX:
        return "." + own
    base = (mimetype or "").split(";", 1)[0].strip().lower()
    implied = _PINNED_MIME_SUFFIX.get(base) or (mimetypes.guess_extension(base) if base else None)
    return safe_suffix(implied or "")


def classify(
    mimetype: str, name: str = "", audio_mimetypes: tuple[str, ...] = (), suffix_hint: str = ""
) -> str:
    """Map a mimetype (with filename as a fallback signal) to a class.

    ``audio_mimetypes`` lets a channel declare prefixes it treats as audio even
    though they are not ``audio/*``. This is not hypothetical: Slack ships voice
    memos as ``video/webm``, and its transcription path already encodes that
    (``slack/events_voice.py``). Without the override the same file classifies as
    VIDEO here and a "video is not supported" note lands beside the transcript.
    The knowledge belongs to the channel, so the channel supplies it rather than
    this module accumulating per-channel special cases.

    Parameters after ``;`` are dropped first (see :func:`base_mimetype`). An
    untyped file whose name's extension or the channel's ``suffix_hint``
    (Teams' ``fileType``) names a picture is typed from
    :data:`_IMAGE_MIME_BY_SUFFIX`.
    """
    mt = (
        base_mimetype(mimetype)
        or _IMAGE_MIME_BY_SUFFIX.get(os.path.splitext(name or "")[1].lower())
        or _IMAGE_MIME_BY_SUFFIX.get("." + suffix_hint.lstrip(".").lower(), "")
    )
    if mt in IMAGE_MIMETYPES:
        return IMAGE
    if any(mt.startswith(p) for p in (*audio_mimetypes, *_AUDIO_PREFIXES)):
        return AUDIO
    if any(mt.startswith(p) for p in _VIDEO_PREFIXES):
        return VIDEO
    if any(mt.startswith(p) for p in _TEXT_PREFIXES) or mt in _TEXT_EXACT:
        return TEXT
    if is_parseable_document(mimetype=mt, filename=name):
        return DOCUMENT
    return OTHER


def base_mimetype(mimetype: str) -> str:
    """*mimetype* lowercased with any ``;`` parameters dropped.

    Discord sends a JSON file as ``application/json; charset=utf-8``: the type is
    the part before the parameters. :func:`classify` and the document parser read
    this same value, so a type the classifier admits is one the parser can match.
    """
    return (mimetype or "").split(";", 1)[0].strip().lower()


def sniff_image_mime(path: str) -> str | None:
    """The image type *path* actually is, by leading bytes, or ``None``.

    Metadata and filenames are attacker-controlled; bytes are not. Returning the
    detected type (rather than merely accepting/rejecting the declared one) does
    double duty:

    * a file that matches NO known image signature is not an image at all and is
      rejected -- that is the CWE-434 case, e.g. a script declared ``image/png``
    * a genuine JPEG that the channel mislabelled ``image/png`` still works, and
      the temp file gets the correct suffix, so the ACP encoder -- which derives
      ``mimeType`` from the suffix -- puts truthful metadata on the wire
    """
    try:
        with open(path, "rb") as fh:
            head = fh.read(SNIFF_BYTES)
    except OSError:
        return None
    return sniff_raster_mime(head)


#: Canonical suffix per image mimetype, so a downloaded file is renamed to match
#: what it actually is.
_MIME_SUFFIX = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "image/bmp": ".bmp",
}

#: Suffixes the ACP encoder inlines as an image, deriving mimeType from the
#: suffix alone. An opaque file must never keep one: the sender picks name and
#: mimetype independently, so ``photo.png`` declared ``application/octet-stream``
#: would reach the image sink without passing :func:`sniff_image_mime`. Kept in
#: sync with ``acp.prompt_blocks.IMAGE_MEDIA_TYPES`` by a contract test rather
#: than an import, so this module's dependency surface stays unchanged.
_INLINEABLE_IMAGE_SUFFIXES = frozenset(_IMAGE_MIME_BY_SUFFIX)
#: Public name for readers outside this module: a downloaded file that keeps
#: one of these suffixes was sniffed as that picture type.
INLINEABLE_IMAGE_SUFFIXES = _INLINEABLE_IMAGE_SUFFIXES


#: The signature of an OLE2 compound file: every Word, Excel and PowerPoint
#: 97-2003 file starts with it.
_OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


def _is_ole2(path: str) -> bool:
    """Whether *path* starts with the OLE2 signature (blocking; call offloaded).

    ``doc_parser`` maps ``application/msword`` and ``application/vnd.ms-powerpoint``
    onto its .docx/.pptx ZIP readers so a mislabelled .docx still parses, but a
    real Word or PowerPoint 97-2003 file is an OLE2 compound file no parser here
    reads. Such a file is an unknown format, kept whole like an ``.xls``, rather
    than refused as a document with no text. Any other unparseable document is
    still refused: its bytes may be text the redacting parse never saw.
    """
    try:
        with open(path, "rb") as fh:
            return fh.read(len(_OLE2_MAGIC)) == _OLE2_MAGIC
    except OSError:
        return False


def _audit(source: str, operation: str, outcome: str, name: str, error: str = "") -> None:
    sel().log_api_access(
        caller="attachment_ingest",
        operation=operation,
        outcome=outcome,
        source=source,
        resources=name,
        error=error,
    )


def _make_temp(suffix: str) -> str:
    """Create an empty temp file and return its path (blocking; call offloaded).

    ``mkstemp`` and its ``close`` are paired here deliberately so ONE executor
    hop covers both. ``mkstemp`` is the expensive half -- directory lookups plus
    an ``O_CREAT|O_EXCL`` open, retried on name collision -- while the ``close``
    releases a descriptor whose file has no dirty pages, because nothing has been
    written to it yet. Offloading only the ``close`` would move a temp-directory
    stall up one line rather than removing it.
    """
    live_temp_dir()
    fd, dest = tempfile.mkstemp(suffix=suffix)
    os.close(fd)
    return dest


def _mark_from_internet(path: str) -> None:
    """Give a kept file the Windows internet-zone stream (blocking; call offloaded).

    ``Zone.Identifier`` with ``ZoneId=3`` is the mark a browser download carries;
    Explorer, SmartScreen and Office read it to warn before opening the file or
    to open it in Protected View. Best-effort: a volume without alternate
    streams (FAT, exFAT, some shares) refuses the write, and the file is still
    handed over. This module's own readers open the main stream only.
    """
    if not IS_WINDOWS:
        return
    try:
        with open(f"{path}:Zone.Identifier", "w", encoding="ascii", newline="") as fh:
            fh.write("[ZoneTransfer]\r\nZoneId=3\r\n")
    except OSError:
        logger.debug("could not write Zone.Identifier on %s", path, exc_info=True)


async def _fetch(download: DownloadFn, url: str, suffix: str) -> str:
    """Download to a fresh temp file and return its path. Raises on failure."""
    # Offloaded: this runs on the gateway event loop, and TMPDIR is not
    # guaranteed to be local (a network- or FUSE-backed temp dir can stall),
    # which would freeze every other session until the watchdog intervened.
    dest = await asyncio.to_thread(_make_temp, suffix)
    try:
        await download(url, dest)
    except BaseException:
        unlink_temp(dest)
        raise
    return dest


def _read_text_file(path: str, limit: int) -> tuple[str, str]:
    """Read a text attachment and redact+truncate it (blocking; call offloaded).

    A file that starts with a UTF-16 byte-order mark (what Windows PowerShell
    5.1's ``>`` and ``Out-File`` and Notepad's "Unicode" save) is decoded as
    UTF-16, any other file as UTF-8, both with ``errors="replace"`` and the
    newline translation of a text-mode ``open``. A whole leading UTF-8 mark
    (what Notepad's "UTF-8 with BOM" writes) is skipped; a file that only starts
    like one is decoded from its first byte, so its bytes are replaced, not
    dropped. One handle serves the sniff and the read, so the bytes sniffed are
    the bytes decoded.

    Returns what :func:`_clean_text` returns."""
    with open(path, "rb") as raw:
        head = raw.read(3)
        utf16 = head[:2] in (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)
        raw.seek(3 if head == codecs.BOM_UTF8 else 0)
        encoding = "utf-16" if utf16 else "utf-8"
        with io.TextIOWrapper(raw, encoding=encoding, errors="replace") as fh:
            return _clean_text(fh.read(), limit)


def _truncate(content: str, limit: int) -> tuple[str, str]:
    if len(content) > limit:
        return (
            content[:limit],
            f"\n[… truncated: {limit} of {len(content)} characters of text shown]",
        )
    return content, ""


def _clean_text(content: str, limit: int) -> tuple[str, str]:
    """Redact then truncate. Redaction runs FIRST so a secret cannot survive by
    sitting past the truncation point. The shown part then loses any look-alike
    frame closer, so the text cannot end the frame it is placed in.

    Returns the prompt text and, when it was cut, the whole redacted text for
    :func:`_hand_over_whole_text` (``""`` when nothing was cut)."""
    content, _ = redact_exfiltration_urls(content)
    content, _ = redact_credentials(content)
    body, tail = _truncate(content, limit)
    return neutralize_attachment_frame(body) + tail, content if tail else ""


def _write_whole_text(text: str) -> str:
    """Write *text* to a new temporary ``.txt`` and return its path (blocking;
    call offloaded).

    The write goes through the descriptor ``mkstemp`` opened with
    ``O_CREAT|O_EXCL``, so no path another process could swap for a link is
    ever opened for writing.
    """
    live_temp_dir()
    fd, path = tempfile.mkstemp(suffix=".txt")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
    except BaseException:
        unlink_temp(path)
        raise
    return path


def _delete_unclaimed_copy(write: asyncio.Future[str]) -> None:
    """Delete the copy a cancelled hand-over's worker went on to make, off the
    loop unless the executor is gone (the rule :func:`cleanup_offloaded` keeps)."""
    if write.cancelled() or write.exception() is not None:
        return
    try:
        write.get_loop().run_in_executor(None, cleanup, [write.result()])
    except RuntimeError:
        cleanup([write.result()])


async def _hand_over_whole_text(out: IngestResult, body: str, whole: str) -> str:
    """Give the agent's tools the whole text of an attachment the prompt cut.

    The copy is *whole*, the REDACTED text, so it hides exactly what the inline
    part hides, in a new ``.txt``, which no image sink claims and every read
    tool opens (a PDF's copy is its extracted text), owned by *out* like an
    opaque file. The raw download is never kept: the caller's ``finally``
    deletes it like any text attachment. Returns the block body; any failure
    leaves it with its size marker alone, never a lost attachment.
    """
    if not whole:
        return body
    try:
        write = asyncio.get_running_loop().run_in_executor(None, _write_whole_text, whole)
        # Shielded: a cancel cannot stop the worker, so the copy it still makes
        # is deleted when it lands instead of outliving the turn unowned.
        kept = await asyncio.shield(write)
    except asyncio.CancelledError:
        write.add_done_callback(_delete_unclaimed_copy)
        raise
    except Exception:
        logger.warning("could not keep the whole text of a cut attachment", exc_info=True)
        return body
    out.file_paths.append(kept)
    return f"{body}\n[Its whole text is in {kept} until this turn ends]"


async def ingest_attachments(
    attachments: list[Attachment],
    *,
    download: DownloadFn,
    source: str,
    limits: IngestLimits | None = None,
    handle_audio: bool = False,
    audio_mimetypes: tuple[str, ...] = (),
) -> IngestResult:
    """Download and convert *attachments* into prompt-ready material.

    ``handle_audio=False`` skips audio entirely, for channels that transcribe it
    on a separate upstream path (Slack). ``True`` downloads it and returns the
    paths in :attr:`IngestResult.audio_paths` for the caller to transcribe.

    ``audio_mimetypes`` declares channel-specific types to treat as audio (see
    :func:`classify`) -- Slack's ``video/webm`` voice memos being the real case.

    Never raises for a single bad attachment: each failure becomes a rejection so
    one unreadable file cannot lose the rest of the message.
    """
    lim = limits or IngestLimits()
    out = IngestResult()

    # A CANCELLATION mid-batch (gateway shutdown) must not orphan the files
    # already written. ``except Exception`` inside the loop deliberately keeps one
    # bad attachment from losing the message, but it does not catch
    # ``CancelledError`` -- so ``out`` was discarded with its completed temp paths
    # still on disk, and for an encrypting channel those are the user's DECRYPTED
    # bytes. The caller owns cleanup on the success path; this owns it on the one
    # path where the caller never receives the result.
    try:
        for att in attachments[: lim.max_attachments]:
            kind = classify(att.mimetype, att.name, audio_mimetypes, att.suffix_hint)
            # Name and type as the prompt shows them: one line, no frame closer.
            shown_name = neutralize_attachment_frame(" ".join(att.name.splitlines()))
            shown_type = neutralize_attachment_frame(
                " ".join((att.mimetype or "unknown").splitlines())
            )

            if kind == AUDIO and not handle_audio:
                continue  # transcribed upstream

            if not att.url:
                out.rejections.append(f"[Attachment {shown_name} — no download URL]")
                _audit(source, f"{source}.attachment_skip", "skipped", att.name, "no url")
                continue

            cap = {
                IMAGE: lim.max_image_bytes,
                TEXT: lim.max_text_bytes,
                DOCUMENT: lim.max_document_bytes,
                AUDIO: lim.max_audio_bytes,
                VIDEO: lim.max_opaque_bytes,
                OTHER: lim.max_opaque_bytes,
            }[kind]

            # Pre-download check on channel-reported size. Cheap, but advisory only:
            # the value is attacker-influenced and defaults to 0 when absent, which
            # is exactly how Slack's cap could be bypassed. The post-download check
            # below is the one that actually holds.
            if att.size and att.size > cap:
                out.rejections.append(
                    f"[Attachment {shown_name} ({att.size} bytes) — too large, limit {cap}]"
                )
                _audit(
                    source,
                    f"{source}.attachment_skip",
                    "skipped",
                    att.name,
                    f"too large: {att.size}",
                )
                continue

            try:
                dest = await _fetch(
                    download,
                    att.url,
                    (
                        safe_suffix(att.suffix_hint)
                        if att.suffix_hint
                        else attachment_suffix(att.name, att.mimetype)
                    ),
                )
            except ValueError as exc:
                # A ValueError is the downloader's OWN refusal, and its message is
                # the reason -- "quarantined as malware", "still being scanned,
                # re-send shortly", "could not be scanned". Flattening those to
                # "download failed" tells a user whose file was refused for cause to
                # keep retrying, and hides a malware verdict from the one person who
                # can act on it. Only the reason is surfaced; the downloader is
                # responsible for keeping URLs and tokens out of it.
                reason = str(exc).strip() or "download failed"
                logger.warning("%s: refused attachment %s: %s", source, att.name, reason)
                out.rejections.append(f"[Attachment {shown_name} — {reason}]")
                _audit(source, f"{source}.attachment_download", "error", att.name, reason)
                continue
            except Exception:
                logger.exception("%s: failed to download attachment %s", source, att.name)
                out.rejections.append(f"[Attachment {shown_name} — download failed]")
                _audit(
                    source, f"{source}.attachment_download", "error", att.name, "download_failed"
                )
                continue

            try:
                # Authoritative size check: metadata may have lied or been absent.
                actual = await asyncio.to_thread(os.path.getsize, dest)
                if actual > cap:
                    out.rejections.append(
                        f"[Attachment {shown_name} ({actual} bytes) — too large, limit {cap}]"
                    )
                    _audit(
                        source,
                        f"{source}.attachment_skip",
                        "skipped",
                        att.name,
                        f"too large after download: {actual}",
                    )
                    continue

                if kind == DOCUMENT and await asyncio.to_thread(_is_ole2, dest):
                    kind = OTHER  # kept whole for the agent's tools, as an .xls is

                if kind == IMAGE:
                    # Offloaded: opens and reads the file header.
                    actual_mime = await asyncio.to_thread(sniff_image_mime, dest)
                    if actual_mime is None:
                        out.rejections.append(
                            f"[Attachment {shown_name} — not a readable image "
                            f"(declared {shown_type})]"
                        )
                        _audit(
                            source,
                            f"{source}.attachment_skip",
                            "skipped",
                            att.name,
                            "content_signature_mismatch",
                        )
                        continue
                    # Rename to the TRUE type's suffix: the ACP encoder derives
                    # mimeType from the suffix, so a mislabelled file would otherwise
                    # travel with wrong metadata. REPLACE the declared suffix rather
                    # than appending, so the name does not claim two types at once.
                    want = _MIME_SUFFIX.get(actual_mime, "")
                    if want and os.path.splitext(dest)[1].lower() != want:
                        renamed = os.path.splitext(dest)[0] + want
                        try:
                            os.replace(dest, renamed)
                            dest = renamed
                        except OSError:
                            logger.debug("%s: could not retype %s", source, dest, exc_info=True)
                    out.image_paths.append(dest)
                    dest = ""  # ownership transferred to the caller
                    _audit(source, f"{source}.attachment_download", "success", att.name)

                elif kind == AUDIO:
                    out.audio_paths.append(dest)
                    dest = ""
                    _audit(source, f"{source}.attachment_download", "success", att.name)

                elif kind in (VIDEO, OTHER):
                    # Strip an inlineable image suffix: the ACP encoder types a path
                    # by suffix alone, so keeping it would route unvalidated bytes to
                    # the image sink under a sender-supplied mimeType. Fail CLOSED --
                    # emitting the original path when the rename did not happen would
                    # leave exactly the hole this guards, so drop the attachment and
                    # let the finally below unlink it.
                    if os.path.splitext(dest)[1].lower() in _INLINEABLE_IMAGE_SUFFIXES:
                        neutral = os.path.splitext(dest)[0] + ".bin"
                        try:
                            os.replace(dest, neutral)
                        except OSError:
                            logger.debug("%s: could not retype %s", source, dest, exc_info=True)
                            out.rejections.append(
                                f"[Attachment {shown_name} — could not be stored safely]"
                            )
                            _audit(
                                source,
                                f"{source}.attachment_skip",
                                "skipped",
                                att.name,
                                "suffix_neutralize_failed",
                            )
                            continue
                        dest = neutral
                    # Kept under the sender's own extension, so Windows must know
                    # it came from outside. Offloaded: it opens a file.
                    await asyncio.to_thread(_mark_from_internet, dest)
                    out.file_paths.append(dest)
                    # Scrubbed whole: its own ] can complete a closer the name left open.
                    header = neutralize_attachment_frame(f"[Attached file: {shown_name}]")
                    out.text_blocks.append(
                        f"{header}\n"
                        f"Type: {shown_type}\n"
                        f"Size: {actual} bytes\n"
                        "[End of attached file]"
                    )
                    dest = ""
                    _audit(source, f"{source}.attachment_download", "success", att.name)

                elif kind == TEXT:
                    # Offloaded for the same reason as the DOCUMENT branch below:
                    # this reads file CONTENT (up to max_text_bytes) on the gateway
                    # event loop. Leaving plain text inline while offloading PDF
                    # parsing would be an arbitrary split -- both are blocking reads.
                    body, whole = await asyncio.to_thread(
                        _read_text_file, dest, lim.max_text_inject
                    )
                    body = await _hand_over_whole_text(out, body, whole)
                    header = neutralize_attachment_frame(f"[File: {shown_name}]")
                    out.text_blocks.append(f"{header}\n{body}\n[End of file]")
                    _audit(source, f"{source}.attachment_download", "success", att.name)

                else:  # DOCUMENT
                    # Parsing a PDF/docx is synchronous CPU work on inputs up to
                    # max_document_bytes. This runs inside the gateway's event loop
                    # task (Socket Mode -> _route_message -> process_slack_files),
                    # so doing it inline stalls EVERY other session's streaming for
                    # the duration. Offload to a worker thread.
                    #
                    # Deliberately asyncio.to_thread rather than subprocess_executor():
                    # that pool is reserved for subprocess/PTY teardown and orphan
                    # reaping, and its own docstring notes those workers must stay
                    # free to recover from a wedged kernel resource. Parking a slow
                    # document parse there would undermine that isolation.
                    raw = await asyncio.to_thread(
                        extract_text, dest, mimetype=base_mimetype(att.mimetype), filename=att.name
                    )
                    if not raw:
                        out.rejections.append(
                            f"[Attached document: {shown_name} — could not extract text]"
                        )
                        _audit(
                            source,
                            f"{source}.attachment_parse",
                            "error",
                            att.name,
                            "no_text_extracted",
                        )
                        continue
                    # A parsed document can yield megabytes of text, so it is
                    # redacted in a worker thread, as the TEXT branch's is.
                    body, whole = await asyncio.to_thread(_clean_text, raw, lim.max_text_inject)
                    body = await _hand_over_whole_text(out, body, whole)
                    header = neutralize_attachment_frame(f"[Document: {shown_name}]")
                    out.text_blocks.append(f"{header}\n{body}\n[End of document]")
                    _audit(source, f"{source}.attachment_download", "success", att.name)
            except Exception:
                logger.exception("%s: failed to process attachment %s", source, att.name)
                out.rejections.append(f"[Attachment {shown_name} — could not be processed]")
                _audit(source, f"{source}.attachment_parse", "error", att.name, "process_failed")
            finally:
                # Anything not handed to the caller is deleted here.
                if dest:
                    unlink_temp(dest)
    except BaseException:
        await cleanup_offloaded(out.temp_paths)
        raise

    if len(attachments) > lim.max_attachments:
        dropped = len(attachments) - lim.max_attachments
        out.rejections.append(
            f"[{dropped} more attachment(s) ignored — limit {lim.max_attachments} per message]"
        )

    return out


def unlink_temp(path: str) -> None:
    """Delete one attachment temp file; a refused delete leaves one warning.

    A missing file is silent. Any other ``OSError`` (a Windows scanner holding
    the file, a read-only folder) leaves the file and logs its error class,
    ``errno`` and ``winerror`` -- never the path: the file is the user's upload.
    """
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    except OSError as exc:
        logger.warning(
            "could not delete an attachment temp file: %s errno=%s winerror=%s",
            type(exc).__name__,
            exc.errno,
            getattr(exc, "winerror", None),
        )


def cleanup(paths: list[str]) -> None:
    """Best-effort deletion of temp paths handed back by :func:`ingest_attachments`."""
    for p in paths:
        unlink_temp(p)


async def cleanup_offloaded(paths: list[str]) -> None:
    """Delete *paths* without blocking the loop, on a path that is already failing.

    ``os.unlink`` is a blocking syscall and TMPDIR is not always local (a
    network- or FUSE-backed temp dir makes each unlink a round trip), so the
    deletes go to a worker thread like every other cleanup on this path.

    Submitting the work is what makes the deletion durable, not awaiting it:
    the callers are ``except BaseException`` handlers, so a second cancellation
    can interrupt this await — but the thread is already queued and the
    executor still runs it, including through ``shutdown_default_executor``.

    A ``CancelledError`` from the await is therefore NOT a reason to delete
    inline: ``to_thread`` submits to the executor before it awaits, so by the time
    cancellation can be observed the worker already owns the deletion. Cleaning up
    again here would both repeat the work and put the blocking syscalls back on the
    loop, on the very path (a cancel arriving during shutdown) where the stall
    would be worst.

    ``RuntimeError`` is the opposite case and the only one that falls back: the
    loop refused the work outright (already closed, executor shut down), so no
    worker owns it. Blocking a loop that is finished costs nothing, whereas
    skipping the delete would leave a user's DECRYPTED attachment readable on disk
    — the whole reason these handlers exist.

    Both return normally rather than re-raising: the caller is about to ``raise``
    the exception it was already handling, and surfacing this one instead would
    replace the real reason the turn ended.
    """
    if not paths:
        return
    try:
        await asyncio.to_thread(cleanup, paths)
    except asyncio.CancelledError:
        pass
    except RuntimeError:
        cleanup(paths)


async def transcribe_audio_attachments(result: IngestResult, source: str) -> IngestResult:
    """Transcribe every audio path on *result* in place, then return it.

    Channel-neutral second half of audio ingestion: :func:`ingest_attachments`
    (with ``handle_audio=True``) downloads audio and hands back
    :attr:`IngestResult.audio_paths`; this turns those paths into prompt-ready
    transcript blocks, or into visible rejections when speech-to-text is
    unavailable or fails.

    Lives here rather than in each channel adapter so the transcript wording and
    the STT-unavailable handling cannot drift between channels — Discord and
    Telegram would otherwise each carry a byte-identical copy of this block.

    ``source`` names the channel for log lines only; it does not change behaviour.
    """
    if not result.audio_paths:
        return result

    try:
        try:
            available = await asyncio.to_thread(transcribe.is_available)
        except Exception:
            logger.exception("%s: failed to check speech-to-text availability", source)
            available = False

        if not available:
            result.rejections.extend(
                "[Audio attachment — transcription is unavailable]" for _ in result.audio_paths
            )
            return result

        for path in result.audio_paths:
            try:
                stt_config = await asyncio.to_thread(transcribe.load_stt_config)
                duration_cap = transcribe.batch_duration_cap_secs(stt_config)
                if duration_cap is not None:
                    exceeds = await transcribe.audio_exceeds_secs(
                        path, duration_cap, timeout_secs=stt_config.timeout_secs
                    )
                    if exceeds is not False:
                        reason = "duration could not be verified"
                        if exceeds:
                            reason = f"exceeds the {duration_cap // 60}-minute transcription limit"
                        result.rejections.append(f"[Audio attachment — {reason}]")
                        continue
                transcript = await transcribe.transcribe_audio(path, stt_config)
            except Exception:
                logger.exception("%s: audio transcription raised", source)
                transcript = None
            if transcript:
                result.text_blocks.append(
                    f"[Voice memo transcription]\n{transcript}\n[End of transcription]"
                )
            else:
                result.rejections.append("[Audio attachment — transcription failed]")

        return result
    except BaseException:
        await cleanup_offloaded(result.temp_paths)
        raise


def image_location_note(path: str) -> str:
    """Tell the agent where an inlined image is saved.

    ``build_prompt_blocks`` keeps an inlined image's path after its
    ``[image: <name>]`` marker; this note adds that a channel's saved copy lasts
    only until the turn ends. It names the folder and the file SEPARATELY: a
    whole path ending in an image suffix would be rewritten to the marker again,
    while a folder alone matches no image path. Every messaging channel adds it;
    a dashboard turn needs none, since the path the user wrote stays.
    """
    folder, name = os.path.split(path)
    return (
        f"[Image {name} is saved in the folder {folder}{os.sep} until this turn ends; "
        "join the two to open the original file]"
    )


def append_attachment_context(text: str, result: IngestResult) -> str:
    """Append prompt-ready attachment material to the user's message text.

    Image, opaque-file and whole-text paths are appended as bare lines. The ACP encoder
    inlines recognized image paths as image content blocks; every other path remains
    text for agent file tools. Text, metadata and rejection blocks follow, separated
    by blank lines for prompt readability. Each image also gets an
    :func:`image_location_note`, because the encoder hides its path.

    Channel-neutral: every transport that ingests attachments uses this same
    layout, so the model sees a consistent attachment presentation regardless
    of whether the user sent from Slack, Discord, or Telegram.
    """
    paths = [*result.image_paths, *result.file_paths]
    if paths:
        paths_text = "\n".join(paths)
        # A fence the user left open ends before the paths, so a delimiter in
        # an attached file's body cannot close it after them and make them code.
        text = f"{close_open_fence(text)}\n{paths_text}" if text else paths_text

    locations = [image_location_note(p) for p in result.image_paths]
    blocks = [*result.text_blocks, *locations, *result.rejections]
    if blocks:
        blocks_text = "\n\n".join(blocks)
        text = f"{text}\n\n{blocks_text}" if text else blocks_text
    return text
