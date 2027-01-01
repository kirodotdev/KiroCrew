"""One chat's history search window: find older messages without loading them.

``GET /api/chat/slots/{slot}/history/search`` walks the slot's transcript from the
newest row back, one indexed page at a time (``read_messages_chained_page``), and
lists the user and assistant messages that match the text query, the date range
and the attachment kind. Each reply scans at most ``SCAN_BUDGET_ROWS`` rows and
says where it stopped (``next_before``), so a long history is searched in steps;
only a page that reaches a rotated chat's archived rows, or any page while the
archived row count is not known, reads its corpus whole, as slot detail's full
reader does.

``GET /api/chat/slots/{slot}/history/around`` reads one bounded range of the same
rows, prepared for display the way the slot detail read prepares them, so the
dashboard can preview a hit with the messages around it without touching the
chat's own loaded window.

The rows are the ones slot detail pages, at the same indexes: the routes page
every chat through ``archived_prefix.page_reader``, which puts each member's
archived rows (the oldest rows a size rotation moved) before its live rows.

Both are per-slot routes: the slot-ownership checkpoint decides an app caller
(owner app only), and the dashboard's own auth admits the person.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import hashlib
import json
import logging
import os
import posixpath
import re
import stat
from collections.abc import Callable
from datetime import datetime
from typing import Any, TypeVar

from aiohttp import web

from kiro_crew import history_search
from kiro_crew.dashboard import archived_prefix
from kiro_crew.dashboard.chat_pins import slot_pins
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.chat_utils_display import _prepare_messages, _redact_meta_for_role
from kiro_crew.dashboard.decision_card_face import chosen_label
from kiro_crew.dashboard.display_floor import _hidden_row_count, clip_to_floor, read_display_floor
from kiro_crew.dashboard.handlers.files import _ALLOWED_VIDEO_EXT
from kiro_crew.dashboard.handlers.sessions import message_hits, message_query
from kiro_crew.dashboard.slot_ownership import (
    deny_app_slot_access,
    is_member_thread,
    slot_not_found,
)
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.dashboard.system_notices import is_speech_row
from kiro_crew.dashboard.transcript_snapshot import SNAPSHOT_ATTEMPTS
from kiro_crew.history import SEARCH_MIN_CHARS
from kiro_crew.history_projection import TranscriptRevisionChanged
from kiro_crew.hooks import safe_read_prefix
from kiro_crew.imessage.plaintext import _grapheme_boundary
from kiro_crew.jsonl_util import UnreadableRecord
from kiro_crew.messaging.outbound_files import (
    is_remote_destination,
    iter_local_refs,
    local_destination,
    local_path,
    strip_url_syntax,
)
from kiro_crew.messaging.steer_ack import strip_steering_acks
from kiro_crew.search_shown_text import WITHHELD, installed_text, rules_added, shown_text
from kiro_crew.security import redact
from kiro_crew.span_rewrite import rewrite_spans
from kiro_crew.url_token_end import url_runs
from kiro_crew.validation import sanitize_string
from kiro_crew.widget_parse import is_markdown_widget_body, parse_widgets

logger = logging.getLogger(__name__)

#: Rows decoded per indexed page read while the search walks back.
SCAN_PAGE_ROWS = 200
#: Most rows one search reply looks at; ``next_before`` resumes the walk.
SCAN_BUDGET_ROWS = 4000
#: Most rows one ``counts`` reply looks at, the whole of almost any chat; past
#: it the reply says ``complete: false``.
COUNT_BUDGET_ROWS = 100_000
#: Hits per reply, by default and at most.
DEFAULT_HITS = 30
MAX_HITS = 50
#: Most rows one ``around`` read returns.
MAX_AROUND_ROWS = 80
#: Characters of a filter-only hit's excerpt (no text query to anchor on).
PLAIN_SNIPPET_MAX = 200
#: Thumbnail paths listed per hit; ``image_count`` still counts them all.
MAX_THUMBS = 4
#: Names listed per hit for each of its videos, PDFs, HTML files and widgets;
#: the ``*_count`` fields still count them all.
MAX_NAMES = 4
#: The user-row ``meta`` fields a hit keeps, so search names a sender the way the transcript does.
_SENDER_META = ("author", "turnActor", "appLabel")
#: Saved-artifact links classified per message; each costs one ``kind_of`` read.
#: shortcut: a link past this many in one reply is not classified; raise it if
#: replies with longer link lists become common.
MAX_ARTIFACT_LINKS = 64
#: Characters kept of each listed name or title; a longer one is cut with an ellipsis.
MAX_LABEL_CHARS = 120
#: A thumbnail path longer than this is left out rather than cut (a cut path names another file).
MAX_THUMB_PATH_CHARS = 1024
#: The roles a person reads as messages; tool and system rows never match.
_ROLES = frozenset({"user", "assistant"})
#: ``kind`` values: every message, one with an attached file, one with a picture,
#: one with a web link, a video, a PDF, an HTML file, or a widget.
KINDS = ("", "files", "images", "links", "videos", "pdfs", "html", "widgets", "pinned")
#: The video containers the chat accepts at its upload boundary, the one list.
_VIDEO_EXTS = frozenset(_ALLOWED_VIDEO_EXT)
_HTML_EXTS = frozenset({".html", ".htm"})
#: How a saved artifact appears in chat text (``mcp_core._artifact_ref_link``).
_ARTIFACT_LINK = "](/artifacts/"
#: Characters read after ``_ARTIFACT_LINK`` for a slug: the store's longest is 80.
_ARTIFACT_SLUG_SCAN = 81
_ATTACHED_FILE_RE = re.compile(r"\[attached_file \d+\] (\S+)")
_IMAGE_EXT_RE = re.compile(r"\.(png|jpe?g|gif|webp|bmp|svg)$", re.IGNORECASE)
#: Picture types that can move. The chat plays a moving one, so a person looks
#: for it under Videos.
_ANIMATABLE_EXTS = frozenset({".webp", ".gif"})
#: Bytes read from the start of a picture to tell whether it moves.
ANIMATION_READ_BYTES = 64 * 1024
#: GIF application extensions that mark a looping animation.
_LOOP_APPS = (b"NETSCAPE2.0", b"ANIMEXTS1.0")
#: A markdown link to an absolute local file (``[name](/abs/x.webm)``), which the
#: chat draws as a link that opens the file. ``(?<!!)`` leaves pictures out. The
#: destination is angle-wrapped (``</a b.pdf>``, spaces allowed) or bare with one
#: level of balanced parentheses (``/notes(1).pdf``); each alternative starts on
#: its own character, so the scan stays linear.
_LOCAL_DEST_START = r"(?:/(?!/)|~/|[A-Za-z]:[\\/])"
_LOCAL_LINK_RE = re.compile(
    r"(?<!!)\[[^\[\]\n]*\]\("
    rf"(?:<({_LOCAL_DEST_START}[^<>\n]*)>"
    rf"|({_LOCAL_DEST_START}(?:[^\s<>()]|\([^\s<>()]*\))+))\)"
)
_URL_RE = re.compile(r"https?://[^\s<>()\[\]|`]+")
#: The label and the URL both stop at ``[``, the one character a match starts
#: at, so a run of ``[`` or of ``[a](https://`` is scanned once, not once per ``[``.
_MD_LINK_RE = re.compile(r"\[([^\[\]\n]*)\]\((https?://[^\s()\[\]]+)\)")
#: Markdown punctuation a snippet drops: table pipes and rules, headings,
#: emphasis, list markers, quote markers and code fences. Linear on any input:
#: the line-start blanks are ``[ \t]*`` (one line, read once), and a table rule
#: starts only at a pipe or at the first dash of a run (``(?<!-)``), so no
#: whitespace or dash run is re-read from each of its characters.
_MD_NOISE_RE = re.compile(
    r"(?m)^[ \t]*(?:#{1,6}\s+|>\s?|[-*+]\s+(?=\S))"
    r"|(?:\|[ \t]*)?(?<!-):?-{3,}:?\s*(?=\||$)|[|`]|\*\*|__|~~"
)
#: Longest URL a snippet keeps whole; a longer one shows its host only.
URL_SNIPPET_MAX = 40
_BAD = object()
T = TypeVar("T")


def _read_settled(read: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    """``read(*args, **kwargs)``, run again from a fresh probe when a write moved
    the transcript under it, at most ``SNAPSHOT_ATTEMPTS`` times in all (the slot
    detail read's bound); the last attempt's ``TranscriptRevisionChanged`` is
    raised. Blocking IO, off the loop."""
    for attempt in range(1, SNAPSHOT_ATTEMPTS):
        try:
            return read(*args, **kwargs)
        except TranscriptRevisionChanged:
            logger.debug("history read moved (attempt %d/%d); retrying", attempt, SNAPSHOT_ATTEMPTS)
    return read(*args, **kwargs)


def row_layout(log: Any, key: str) -> str:
    """An opaque token of the row layout *key*'s indexes address: its chain's
    keys and their rotation generations, so a rotation or rewrite changes it,
    and a rotated chat's archive segments, since a sweep that removes one moves
    every row after it."""
    pairs: list[Any] = [(k, log.rotation_generation(k)) for k in log.chained_keys(key) or [key]]
    if isinstance(log, archived_prefix.CorpusPages):
        pairs.append(log.archive_segments(key))
    return hashlib.sha256(json.dumps(pairs).encode()).hexdigest()[:16]


def _default_artifact_store() -> Any:
    from kiro_crew.artifacts import get_default_store

    return get_default_store()


def _bad(code: str, error: str) -> web.Response:
    return web.json_response({"error": error, "code": code}, status=400)


def _epoch(raw: str) -> float | None | object:
    raw = raw.strip()
    if not raw:
        return None
    try:
        value = float(raw)
    except ValueError:
        return _BAD
    if value != value or value in (float("inf"), float("-inf")) or value < 0:
        return _BAD
    return value


def _int(raw: str | None) -> int | None | object:
    if raw is None or raw.strip() == "":
        return None
    try:
        value = int(raw)
    except ValueError:
        return _BAD
    return _BAD if value < 0 else value


def _row_epoch(ts: object) -> float | None:
    if not isinstance(ts, str) or not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def row_files(msg: dict) -> list[str]:
    """The files attached to *msg*, the way the chat's own renderer reads them."""
    meta = msg.get("meta")
    files = meta.get("files") if isinstance(meta, dict) else None
    if isinstance(files, list):
        listed = [f for f in files if isinstance(f, str) and f]
        if listed:
            return listed
    content = msg.get("content")
    return _ATTACHED_FILE_RE.findall(content) if isinstance(content, str) else []


def row_images(msg: dict, files: list[str]) -> list[str]:
    """Local pictures *msg* shows: attached image files, then inline images."""
    # Absolute local paths only: a URL here would make the panel load a remote
    # picture with no consent, so a "file" that is a link is never a thumbnail.
    # An attached file is a raw path, not a markdown destination: its `#` and
    # `?` name the file, as the chat's own renderer reads them.
    images = [
        str(path)
        for f in files
        if _IMAGE_EXT_RE.search(f)
        and (path := local_path(f)) is not None
        and not is_remote_destination(str(path))
    ]
    content = msg.get("content")
    if isinstance(content, str) and "![" in content:
        try:
            # shortcut: remote (http) images are not counted, since the window has
            # no consent to load them; count them too if a reader asks for it.
            images.extend(
                str(path)
                for ref in iter_local_refs(content)
                # The chat plays a video ref as a video, never as a picture.
                if _ext(ref.dest) not in _VIDEO_EXTS
                and (path := local_destination(ref.dest)) is not None
                and not is_remote_destination(str(path))
                and str(path) not in images
            )
        except Exception:
            logger.debug("history search: image scan failed", exc_info=True)
    return images


def _basename(path: str) -> str:
    """The last segment of *path*, on either separator."""
    return path.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]


def _ext(path: str) -> str:
    """*path*'s extension, lower case, with its dot (``""`` when none)."""
    return posixpath.splitext(_basename(path))[1].lower()


def file_record(msg: dict) -> dict | None:
    """The record a ``file_send`` row carries (``file_api/outbox.py``): JSON with
    at least a ``filename``. None for any other row or a malformed record."""
    content = msg.get("content")
    if msg.get("role") != "file" or not isinstance(content, str):
        return None
    try:
        record = json.loads(content)
    except ValueError:
        return None
    if not isinstance(record, dict):
        return None
    name = record.get("filename")
    return record if isinstance(name, str) and name.strip() else None


def row_videos(msg: dict, files: list[str]) -> list[str]:
    """The videos *msg* shows: attached video files, then local inline refs to one."""
    videos = [f for f in files if _ext(f) in _VIDEO_EXTS]
    content = msg.get("content")
    if msg.get("role") in _ROLES and isinstance(content, str) and "![" in content:
        try:
            # Compared by the path each reference names, not its text: `<a#b.mp4>`
            # and a bare `a#b.mp4` are equal strings that name different files.
            named = set(videos)
            for ref in iter_local_refs(content):
                path = strip_url_syntax(ref.dest)
                if _ext(ref.dest) in _VIDEO_EXTS and path not in named:
                    named.add(path)
                    videos.append(ref.dest)
        except Exception:
            logger.debug("history search: video scan failed", exc_info=True)
    return videos


def row_linked_files(prose: str) -> list[str]:
    """Local files *prose* links to, the way the chat draws a link as a file
    (``isFileLinkDest``): an absolute or ``~/`` path whose name has an extension,
    not a gateway ``/api/`` route. A link to a picture is left out: the chat
    shows it as a link, not a picture, and it is no thumbnail.

    shortcut: a link written inside a code span or fence counts too; skip those
    if such rows show up in the Files tab.
    """
    if "](" not in prose:
        return []
    linked: list[str] = []
    for match in _LOCAL_LINK_RE.finditer(prose):
        dest = match.group(1) or match.group(2)
        if dest.startswith("/api/") or not _ext(dest) or _IMAGE_EXT_RE.search(dest):
            continue
        if dest not in linked:
            linked.append(dest)
    return linked


def _skip_sub_blocks(head: bytes, at: int) -> int:
    """The offset after the GIF data sub-blocks at *at*, or -1 when *head* ends first."""
    while at < len(head):
        size = head[at]
        at += 1 + size
        if size == 0:
            return at
    return -1


def _gif_moves(head: bytes) -> bool:
    """Whether the GIF start *head* holds a second frame."""
    if head[:6] not in (b"GIF87a", b"GIF89a") or len(head) < 13:
        return False
    at = 13
    if head[10] & 0x80:
        at += 3 * (2 << (head[10] & 7))
    frames = 0
    while 0 <= at < len(head):
        block = head[at]
        if block == 0x21:  # extension: a label byte, then sub-blocks
            # A looping animation says so before its first frame, so a first frame
            # longer than the read still counts.
            if head[at + 1 : at + 2] == b"\xff" and head[at + 3 : at + 14] in _LOOP_APPS:
                return True
            at = _skip_sub_blocks(head, at + 2)
        elif block == 0x2C:  # image descriptor: one frame
            frames += 1
            if frames > 1:
                return True
            if at + 10 > len(head):
                return False
            packed = head[at + 9]
            at += 10
            if packed & 0x80:
                at += 3 * (2 << (packed & 7))
            at = _skip_sub_blocks(head, at + 1)  # past the LZW code size byte
        else:  # the trailer, or bytes that are no GIF block
            return False
    return False


def _picture_moves(head: bytes) -> bool:
    """Whether the start *head* of a WebP or GIF file is a moving picture."""
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        # An animated WebP opens with a VP8X chunk whose flags carry 0x02.
        return head[12:16] == b"VP8X" and len(head) > 20 and bool(head[20] & 0x02)
    return _gif_moves(head)


@functools.lru_cache(maxsize=1024)
def _moves_at(path: str, mtime_ns: int, size: int) -> bool:
    """``_picture_moves`` of *path*'s first bytes, once per version of the file.

    shortcut: a GIF with no loop extension whose first frame passes
    ``ANIMATION_READ_BYTES`` reads as still; read further if such clips are missed.
    shortcut: the search cache keeps the answer from when it stored the row, so a
    picture replaced later keeps its old tab until the cache is rebuilt; store the
    file's size and time with the row if that shows up.
    """
    # The read goes through the sensitive-path gate, so a picture that links to a
    # credential file is never read; a refused or failed read is a still picture.
    try:
        head = safe_read_prefix(path, ANIMATION_READ_BYTES, refuse=_not_a_regular_file)
    except ValueError:
        return False
    return head is not None and _picture_moves(head)


def _not_a_regular_file(opened: str) -> bool:
    """Whether the opened picture at *opened* is no regular file.

    Only a regular file is read: a FIFO or device at a picture's path never blocks the scan.
    """
    try:
        return not stat.S_ISREG(os.stat(opened).st_mode)
    except (OSError, ValueError):
        return True


def is_moving_picture(path: str) -> bool:
    """Whether the local picture at *path* is an animated WebP or GIF.

    Reads at most ``ANIMATION_READ_BYTES`` of a regular file, cached by path,
    modification time and size; any error reads as a still picture.
    """
    if _ext(path) not in _ANIMATABLE_EXTS:
        return False
    try:
        st = os.stat(path)
    except (OSError, ValueError):
        return False
    if not stat.S_ISREG(st.st_mode):
        return False
    return _moves_at(path, st.st_mtime_ns, st.st_size)


def _ref_alts(content: str) -> list[str]:
    """The alt texts of *content*'s local pictures and videos."""
    if "![" not in content:
        return []
    try:
        return [ref.alt for ref in iter_local_refs(content) if ref.alt]
    except Exception:
        logger.debug("history search: alt scan failed", exc_info=True)
        return []


def _media_names(alts: list[str], *paths: list[str]) -> list[str]:
    """What a person may type to find a row's media: alt texts and file names.

    Names only, never whole paths, so a query for a folder (``sessions``) does
    not match every picture under it.
    """
    names: list[str] = []
    for name in [*alts, *(_basename(p) for group in paths for p in group)]:
        name = name.strip()
        if name and name not in names:
            names.append(name)
    return names


def readable_text(content: str) -> str:
    """*content* without its attachment markers and local image markup.

    The window shows pictures and files as badges, so their paths would only
    repeat them, and a query should match what the person wrote, not a path.
    """
    text = _ATTACHED_FILE_RE.sub("", content)
    if "![" not in text:
        return text
    try:
        refs = iter_local_refs(text)
    except Exception:
        logger.debug("history search: image scan failed", exc_info=True)
        return text
    return rewrite_spans(text, [(ref.start, ref.end, "") for ref in refs])


def row_links(text: str) -> list[str]:
    """The web links *text* carries, in order; a fullwidth mark ends one."""
    return [text[start:end] for start, end in url_runs(_URL_RE, text)]


def artifact_links(text: str) -> list[tuple[str, str]]:
    """The first ``MAX_ARTIFACT_LINKS`` saved-artifact links in *text*, as ``(label, slug)``.

    Every one is classified, so a later link still counts; ``MAX_NAMES`` caps
    only the names a hit lists.

    Plain ``str.find`` scans, each from where the last one stopped, so the walk is
    linear in *text*. The slug is whatever sits before the ``)``, unchecked: the
    store's ``kind_of`` decides whether it names an artifact.
    """
    links: list[tuple[str, str]] = []
    start = 0
    while len(links) < MAX_ARTIFACT_LINKS:
        at = text.find(_ARTIFACT_LINK, start)
        if at < 0:
            break
        slug_at = at + len(_ARTIFACT_LINK)
        end = text.find(")", slug_at, slug_at + _ARTIFACT_SLUG_SCAN)
        opener = text.rfind("[", start, at)
        start = slug_at
        if end < 0 or opener < 0:
            continue
        label = text[opener + 1 : at]
        if "]" in label or "\n" in label:
            continue
        links.append((label.strip(), text[slug_at:end]))
        start = end + 1
    return links


def _short_url(url: str) -> str:
    if len(url) <= URL_SNIPPET_MAX:
        return url
    host = url.split("://", 1)[1].split("/", 1)[0]
    return host + "/…"


def snippet_text(text: str) -> str:
    """*text* as a person reads it: link labels instead of markdown links, long
    URLs cut to their host, and table and emphasis markup dropped."""
    text = _MD_LINK_RE.sub(lambda m: m.group(1) or m.group(2), text)
    links = [(start, end, _short_url(text[start:end])) for start, end in url_runs(_URL_RE, text)]
    text = rewrite_spans(text, links)
    return _MD_NOISE_RE.sub(" ", text)


def _plain_snippet(text: str) -> str:
    flat = " ".join(text.split())
    if len(flat) <= PLAIN_SNIPPET_MAX:
        return flat
    cut = _grapheme_boundary(flat, PLAIN_SNIPPET_MAX) or PLAIN_SNIPPET_MAX
    return flat[:cut] + "…"


def _without_widgets(content: str, widgets: list) -> str:
    """*content* with every widget span cut out, the prose around them kept."""
    for widget in reversed(widgets):
        start, end = widget.span
        content = content[:start] + "\n" + content[end:]
    return content


class _Row:
    """What one transcript row carries, read once: the text a query matches, the
    excerpt source, and each attachment kind. ``kinds`` names every ``kind``
    filter the row passes ("" always); ``art`` is every saved-artifact link in
    the prose as ``(label, slug)``."""

    __slots__ = (
        "role",
        "match",
        "prose",
        "art",
        "shown",
        "files",
        "images",
        "links",
        "videos",
        "pdfs",
        "html",
        "html_labels",
        "widgets",
        "kinds",
    )

    def __init__(self, role: str, files: list[str], prose: str, record: dict | None) -> None:
        self.role = role
        self.files = files
        self.prose = prose
        self.widgets: list[str] = []
        self.match = prose
        self.art: list[tuple[str, str]] = []
        self.shown = ""
        self.images: list[str] = []
        self.links: list[str] = []
        self.videos: list[str] = []
        content_type = str(record.get("content_type") or "") if record else ""
        self.pdfs = [f for f in files if _ext(f) == ".pdf"]
        self.html = [f for f in files if _ext(f) in _HTML_EXTS]
        # A sent file's own type, when its name has no telling extension.
        if record and not self.pdfs and content_type == "application/pdf":
            self.pdfs = list(files)
        if record and not self.html and content_type == "text/html":
            self.html = list(files)
        # Labels of linked saved html artifacts: names as the chat shows them, not paths.
        self.html_labels: list[str] = []
        self.kinds: set[str] = set()


def _read_row(
    msg: dict, *, artifact_kind: Callable[[str], str | None] | None = None
) -> _Row | None:
    """*msg* as a search reads it, or None when it is not a message the chat
    draws: only speech (``is_speech_row``, the backend twin of what a chat draws
    as a message) and ``file_send`` cards, which both chats draw.

    *artifact_kind* names the kind of a linked artifact the caller may see (None
    otherwise); with it, a link to a saved html artifact counts as HTML."""
    role, content = msg.get("role"), msg.get("content")
    if role == "file":
        record = file_record(msg)
        if record is None:
            return None
        path = record.get("path")
        name = record["filename"].strip()
        attached = path if isinstance(path, str) and path.strip() else name
        row = _Row("file", [attached], "", record)
        # A sent file's card names it: the name is its text and its excerpt,
        # matched as the redacted form the result shows.
        row.shown = shown_text(name)
        row.match = row.shown
        row.images = row_images({"role": "file"}, row.files)
        row.videos = row_videos(msg, row.files)
    else:
        if role not in _ROLES or not isinstance(content, str):
            return None
        if not is_speech_row(role, content, msg.get("meta"), variants=msg.get("variants")):
            return None
        if role == "assistant":
            # The chat draws the note as a chip, not as text, links or pictures.
            content = strip_steering_acks(content)
            msg = {**msg, "content": content}
        widgets = parse_widgets(content) if role == "assistant" and "<mcwidget" in content else []
        # A widget's HTML body is not what the message says: its title is.
        prose = readable_text(_without_widgets(content, widgets) if widgets else content)
        # An answered decision card draws the picked answer's name; its text holds the
        # card's title and the words the answer sent.
        picked = chosen_label(msg.get("meta")) if role == "user" else ""
        if picked and picked not in prose:
            prose += "\n" + picked
        attached = row_files(msg)
        # A linked local file is a file the chat offers too, so it counts as one,
        # and as a video, PDF or HTML file by its extension.
        linked = [p for p in row_linked_files(prose) if p not in attached]
        row = _Row(role, attached + linked, prose, None)
        row.widgets = [w.title for w in widgets]
        # An HTML widget's body is drawn in its frame, never as the reply's media;
        # a markdown one is drawn as markdown, its pictures and videos included.
        framed = [w for w in widgets if not is_markdown_widget_body(w.content)]
        media = {**msg, "content": _without_widgets(content, framed)} if framed else msg
        row.images = row_images(media, attached)
        row.links = row_links(prose)
        row.videos = row_videos(media, row.files)
        if _ARTIFACT_LINK in prose:
            row.art = artifact_links(prose)
        if artifact_kind is not None:
            # A saved html artifact is an HTML file the chat links instead of attaching.
            row.html_labels.extend(
                label or slug for label, slug in row.art if artifact_kind(slug) == "html"
            )
        # The query matches the redacted text the result shows. Redacted FIRST:
        # shortening a URL drops the scheme a credential pattern keys on.
        shown_prose = shown_text(prose)
        # The prose drops each picture, video and attachment marker whole, so their
        # alt texts and file names are matched on lines of their own. The excerpt
        # (``shown``) stays the prose: a name-only hit shows its name as a badge.
        names = _media_names(
            _ref_alts(str(media.get("content") or "")), row.files, row.images, row.videos
        )
        row.match = "\n".join(
            [shown_prose, *(shown_text(t) for t in row.widgets), *(shown_text(n) for n in names)]
        )
        row.shown = (
            snippet_text(shown_prose) if prose.strip() else shown_text(", ".join(row.widgets))
        )
    # A moving picture plays in the chat, so a person looks for it under Videos;
    # it stays a picture too. Only the row's own first few pictures are read.
    animatable = [p for p in row.images if _ext(p) in _ANIMATABLE_EXTS and p not in row.videos]
    moving = [p for p in animatable[:MAX_NAMES] if is_moving_picture(p)]
    row.videos.extend(moving)
    row.kinds = {
        k
        for k, has in (
            ("", True),
            ("files", row.files),
            ("images", row.images),
            ("links", row.links),
            ("videos", row.videos),
            ("pdfs", row.pdfs),
            ("html", row.html or row.html_labels),
            ("widgets", row.widgets),
        )
        if has
    }
    return row


def _row_matches(row: _Row, query: Any) -> bool:
    """Whether *row* survives the text query, or, with none, has anything to show."""
    if query is not None:
        # The query matches what the message says, redacted, URLs whole.
        return history_search.needles_match_text(
            query.needles, history_search.fold_text(row.match), query.adjacency_floor
        )
    return bool(row.match.strip()) or len(row.kinds) > 1


def _label(text: str) -> str:
    """*text* redacted, then cut to ``MAX_LABEL_CHARS``, as a hit lists it."""
    shown = shown_text(text)
    if len(shown) <= MAX_LABEL_CHARS:
        return shown
    cut = _grapheme_boundary(shown, MAX_LABEL_CHARS - 1) or MAX_LABEL_CHARS - 1
    return shown[:cut] + "\u2026"


def _names(paths: list[str]) -> list[str]:
    return [_label(_basename(p)) for p in paths[:MAX_NAMES]]


def with_snippet(hit: dict[str, Any], shown: str, query: Any) -> dict[str, Any]:
    """*hit* with the excerpt of its redacted excerpt source *shown*, and the ``marks``
    (spans of the excerpt the query matched, as the message search names them) when it has any."""
    if query is not None:
        found, _count = message_hits(
            [{"role": "user", "content": shown}], query, _ROLES, max_hits=1
        )
        if found:
            hit["snippet"] = found[0]["snippet"]
            if "marks" in found[0]:
                hit["marks"] = found[0]["marks"]
            return hit
    hit["snippet"] = _plain_snippet(shown)
    return hit


def _hit_of(msg: dict, index: int, row: _Row, query: Any) -> dict:
    """The hit *row* makes at *index*: the excerpt, counts and preview names."""
    hit = with_snippet(static_hit(msg, index, row), row.shown, query)
    return with_html_labels(hit, len(row.html), row.html_labels)


def static_hit(msg: dict, index: int, row: _Row) -> dict:
    """The part of *row*'s hit that no query or caller changes: no excerpt, and
    no linked html artifact (``with_html_labels`` adds those per caller)."""
    hit: dict[str, Any] = {"index": index, "role": row.role}
    if isinstance(msg.get("ts"), str):
        hit["ts"] = msg["ts"]
    meta = msg.get("meta")
    if isinstance(meta, dict) and isinstance(meta.get("mid"), str):
        hit["mid"] = meta["mid"]
    # Who sent a user row, as the transcript names it (`MessageByline`): the
    # server-stamped author, and an app send's actor and app label.
    sender = (
        {k: meta[k] for k in _SENDER_META if k in meta}
        if isinstance(meta, dict) and row.role == "user"
        else {}
    )
    if sender:
        hit["meta"] = _redact_meta_for_role("user", sender)
    other_files = [f for f in row.files if not _IMAGE_EXT_RE.search(f)]
    if other_files:
        hit["file_count"] = len(other_files)
    if row.links:
        hit["link_count"] = len(row.links)
    if row.images:
        hit["image_count"] = len(row.images)
        # A path redact would change carries a secret; a redacted path names
        # another file, so that picture gets no thumbnail (it is still counted).
        thumbs = [p for p in row.images if len(p) <= MAX_THUMB_PATH_CHARS and redact(p) == p][
            :MAX_THUMBS
        ]
        if thumbs:
            hit["images"] = thumbs
    for field, paths in (("video", row.videos), ("pdf", row.pdfs), ("html", row.html)):
        if paths:
            hit[f"{field}_count"] = len(paths)
            hit[f"{field}_names"] = _names(paths)
    if row.widgets:
        hit["widget_count"] = len(row.widgets)
        hit["widget_titles"] = [_label(t) for t in row.widgets[:MAX_NAMES]]
    return hit


def with_html_labels(hit: dict, html_files: int, labels: list[str]) -> dict:
    """*hit* with the linked html artifacts *labels* counted and named after its
    *html_files* attached html files."""
    if labels:
        # A label is shown whole: cutting it at a "/" like a path would drop part of it.
        hit["html_count"] = html_files + len(labels)
        names = hit.get("html_names", []) + [_label(t) for t in labels]
        hit["html_names"] = names[:MAX_NAMES]
    return hit


def withhold_hits(log: Any, key: str, artifact_kind: Any, query: Any, body: Any) -> Any:
    """*body*, with each hit withheld whose row the rules an edition adds change: the message
    or a string the hit shows or names, each taken whole. No text of the row read here is
    shown. One that cannot be read at the hits' revision and layout is withheld too, and one
    that its row does not make as it is: a cached hit can be older than the row."""
    revision, layout = body.pop("revision", None), body.get("row_layout")
    unread = (OSError, ValueError, LookupError, TranscriptRevisionChanged, UnreadableRecord)
    hits = body["hits"] if rules_added() else []
    clean: set[int] = set()
    for at, hit in enumerate(hits if revision is not None else ()):
        with contextlib.suppress(*unread):
            page = log.read_messages_chained_page(
                key, limit=1, before=hit["index"] + 1, expected_revision=revision
            )
            (message,) = page.messages
            row = _read_row(message, artifact_kind=artifact_kind)
            if row is None or not _row_matches(row, query):
                continue
            if _hit_of(message, hit["index"], row, query) != hit:
                continue
            paths = [*row.files, *row.images, *row.videos]
            names = [*map(_basename, paths), *row.widgets, *row.html_labels]
            flat = " ".join(row.shown.split())  # as the excerpt is cut from it
            texts = [message["content"], row.shown, flat, *paths, *names]
            if all(installed_text(text) == shown_text(text) for text in texts):
                clean.add(at)
    in_place = False
    if clean:
        with contextlib.suppress(*unread):  # once: it opens every archived segment
            in_place = row_layout(log, key) == layout
    for at, hit in enumerate(hits):
        if not in_place or at not in clean:
            named = ("images", "marks", "meta", "_names", "_titles")
            kept = {field: hit[field] for field in hit if not field.endswith(named)}
            hits[at] = {**kept, "snippet": WITHHELD}
    return body


def _hit(
    msg: dict,
    index: int,
    query: Any,
    kind: str,
    *,
    artifact_kind: Callable[[str], str | None] | None = None,
) -> dict | None:
    """The hit *msg* makes at *index*, or None when a filter drops it."""
    row = _read_row(msg, artifact_kind=artifact_kind)
    if row is None or kind not in row.kinds or not _row_matches(row, query):
        return None
    return _hit_of(msg, index, row, query)


def artifact_kinds(get_store: Callable[[], Any], app: str) -> Callable[[str], str | None]:
    """One request's linked-artifact kind lookup: each slug read once (``kind_of``).

    For an app caller an artifact counts only when its token may read it through
    the artifact routes (``GET /api/artifacts/<slug>``, the same app-scope rule
    the auth middleware applies there); the dashboard user (no *app*) sees all.
    The store is opened at the first lookup. Blocking IO (the store, meta.json,
    the app's grant): call it off the loop.
    """
    from kiro_crew.dashboard.token_auth_app_scope import app_token_path_allowed

    cache: dict[str, str | None] = {}
    stores: list[Any] = []

    def kind(slug: str) -> str | None:
        if slug in cache:
            return cache[slug]
        found = None
        try:
            if not stores:
                stores.append(get_store())
            found = stores[0].kind_of(slug)
        except Exception:
            logger.debug("history search: artifact lookup failed", exc_info=True)
        if found is not None and app and not app_token_path_allowed(app, f"/api/artifacts/{slug}"):
            found = None
        cache[slug] = found
        return found

    return kind


def search_history(
    log: Any,
    key: str,
    *,
    query: Any,
    kind: str,
    since: float | None,
    until: float | None,
    before: int | None,
    limit: int,
    floor: str = "",
    artifact_kind: Callable[[str], str | None] | None = None,
    pinned: Pinned | None = None,
    budget: int | None = None,
    pin_revision: bool = True,
) -> dict[str, Any]:
    """Walk *key*'s rows newest first from *before*; blocking file IO, off the loop.

    Stops at *limit* hits, after *budget* rows (``SCAN_BUDGET_ROWS`` when None),
    at the transcript's first row, or at a page whose every dated row is older
    than *since* (rows are written in time order). ``next_before`` is the index
    the next reply resumes below, or None when nothing older is left to search.
    A *limit* of 0 lists no hit and only counts. With *pin_revision* off the
    pages are not pinned to the probe's revision, so a write landing during a
    long walk does not void it.

    The ``file_send`` cards are searched too, by file name. ``counts`` says, for every ``kind``, how many of the
    rows this reply scanned match the query and dates with that kind, the active
    one included: the rows a later reply scans add to it.

    *artifact_kind* (``artifact_kinds``) lets a linked saved html artifact count
    as HTML; *pinned* (``pinned_of``) names the rows this chat has pinned.
    """
    hits: list[dict] = []
    counts = dict.fromkeys(KINDS, 0)
    probe = log.read_messages_chained_page(key, limit=0)
    total = probe.total
    revision = probe.revision if pin_revision else None
    layout = row_layout(log, key)
    budget = SCAN_BUDGET_ROWS if budget is None else budget
    cursor = total if before is None else min(before, total)
    scanned = 0
    later_users: set[tuple[str, str | None]] = set()
    if cursor < total:
        # A resumed reply starts below rows an earlier reply already read: read
        # the page above it again, so a steer there whose successor sits above
        # the resume point stays hidden, as it was on the first reply.
        # shortcut: one page (SCAN_PAGE_ROWS) above; a successor further up is
        # not seen, which only shows a hidden steer once.
        above = log.read_messages_chained_page(
            key,
            limit=min(SCAN_PAGE_ROWS, total - cursor),
            before=min(total, cursor + SCAN_PAGE_ROWS),
            expected_revision=revision,
        )
        for msg in above.messages:
            later = _successor_key(msg) if isinstance(msg, dict) else None
            if later is not None:
                later_users.add(later)
    while cursor > 0 and scanned < budget:
        page = log.read_messages_chained_page(
            key, limit=min(SCAN_PAGE_ROWS, cursor), before=cursor, expected_revision=revision
        )
        rows = page.messages
        start = page.next_before
        floor_reached = False
        if floor:
            rows, start, floor_reached = clip_to_floor(rows, start, floor)
        all_older = bool(rows)
        for offset in range(len(rows) - 1, -1, -1):
            index = start + offset
            msg = rows[offset]
            scanned += 1
            at = _row_epoch(msg.get("ts")) if isinstance(msg, dict) else None
            if at is None or since is None or at >= since:
                all_older = False
            if not isinstance(msg, dict):
                continue
            if msg.get("role") == "user" and isinstance(msg.get("content"), str):
                meta = msg.get("meta")
                meta = meta if isinstance(meta, dict) else {}
                content = msg["content"]
                successor = meta.get("supersededBy")
                # Twin of groupDisplayItems.supersededSuccessorIdx: only a later
                # non-steer user row with the same text replaces this steer.
                # The id-less fallback covers the chat's queue-pop rows.
                if (
                    meta.get("steer") is True
                    and meta.get("steerState") == "superseded"
                    and isinstance(successor, str)
                    and successor
                    and ((content, successor) in later_users or (content, None) in later_users)
                ):
                    continue
                later = _successor_key(msg)
                if later is not None:
                    later_users.add(later)
            if at is not None and (
                (until is not None and at >= until) or (since is not None and at < since)
            ):
                continue
            row = _read_row(msg, artifact_kind=artifact_kind)
            if row is None or not _row_matches(row, query):
                continue
            if pinned is not None and pinned.holds(msg):
                row.kinds.add("pinned")
            for k in row.kinds:
                counts[k] += 1
            if limit <= 0 or kind not in row.kinds:
                continue
            hits.append(_hit_of(msg, index, row, query))
            if len(hits) >= limit:
                return {
                    "hits": hits,
                    "next_before": index or None,
                    "total": total,
                    "counts": counts,
                    "row_layout": layout,
                    "revision": revision,
                }
        cursor = start
        if floor_reached or (since is not None and all_older) or not rows:
            cursor = 0
    return {
        "hits": hits,
        "next_before": cursor or None,
        "total": total,
        "counts": counts,
        "row_layout": layout,
        "revision": revision,
    }


class Pinned:
    """The rows one chat has pinned, as the pins store names them (``chat_pins``).

    A pin names its row by ``mid``; a pin saved before rows had ids names it by
    its ``message_ts`` alone, so such a pin matches the row with that time.
    """

    __slots__ = ("mids", "times")

    def __init__(self, pins: list[dict]) -> None:
        self.mids = {p["mid"] for p in pins if isinstance(p.get("mid"), str) and p["mid"]}
        self.times = {
            p["message_ts"]
            for p in pins
            if not p.get("mid") and isinstance(p.get("message_ts"), str) and p["message_ts"]
        }

    def holds(self, msg: dict) -> bool:
        meta = msg.get("meta")
        return self.holds_ids(meta.get("mid") if isinstance(meta, dict) else None, msg.get("ts"))

    def holds_ids(self, mid: object, ts: object) -> bool:
        """Whether a row with this ``meta.mid`` and ``ts`` is pinned."""
        if isinstance(mid, str) and mid in self.mids:
            return True
        return bool(self.times) and isinstance(ts, str) and ts in self.times


def _successor_key(msg: dict) -> tuple[str, str | None] | None:
    """The ``(text, mid)`` a non-steer user row offers a superseded steer above it, or None."""
    content = msg.get("content")
    if msg.get("role") != "user" or not isinstance(content, str):
        return None
    meta = msg.get("meta")
    meta = meta if isinstance(meta, dict) else {}
    mid = meta.get("mid")
    if meta.get("steer") or not (isinstance(mid, str) or not mid):
        return None
    return (content, mid or None)


def read_around(
    log: Any,
    key: str,
    *,
    start: int,
    end: int,
    floor: str = "",
    speech_only: bool = False,
    mid: str | None = None,
) -> dict[str, Any] | None:
    """Rows ``[start, end)`` of *key*, clipped to the transcript; blocking IO.

    *speech_only* keeps only the messages a bot chat draws (``is_speech_row``)
    and its ``file_send`` cards.
    ``has_earlier`` is False at the first row or at the display floor.
    With *mid*, re-centre on that message in one pinned revision. Check the
    requested range first, then scan at most ``SCAN_BUDGET_ROWS`` recent rows.
    Return None if the message is not found or is behind the display floor.
    """
    probe = log.read_messages_chained_page(key, limit=0)
    total = probe.total
    layout = row_layout(log, key)
    width = end - start
    end = min(end, total)
    start = min(start, end)
    page = log.read_messages_chained_page(
        key, limit=end - start, before=end, expected_revision=probe.revision
    )
    if mid is not None:
        cursor, scanned = total, 0
        while True:
            index = None
            for offset, row in enumerate(page.messages):
                meta = row.get("meta") if isinstance(row, dict) else None
                if isinstance(meta, dict) and meta.get("mid") == mid:
                    index = page.next_before + offset
                    break
            if index is not None:
                start = max(0, index - width // 2)
                end = min(total, index + (width + 1) // 2)
                page = log.read_messages_chained_page(
                    key, limit=end - start, before=end, expected_revision=probe.revision
                )
                break
            if cursor <= 0 or scanned >= SCAN_BUDGET_ROWS:
                # shortcut: a moved hit outside the scan budget needs a fresh
                # search; add a resumable id lookup if that becomes common.
                return None
            limit = min(SCAN_PAGE_ROWS, cursor, SCAN_BUDGET_ROWS - scanned)
            page = log.read_messages_chained_page(
                key, limit=limit, before=cursor, expected_revision=probe.revision
            )
            scanned += limit
            cursor = page.next_before
    rows, first = page.messages, page.next_before
    reached = False
    if floor:
        rows, first, reached = clip_to_floor(rows, first, floor)
        if not reached and first > 0:
            # A page that starts exactly at the floor holds no hidden row, yet
            # nothing older is served: the check `clip_page_off_loop` makes.
            reached = first <= _hidden_row_count(log, key, floor)
    last = first + len(rows)
    if speech_only:
        rows = [
            m
            for m in rows
            if isinstance(m, dict)
            and (
                is_speech_row(
                    m.get("role"), m.get("content"), m.get("meta"), variants=m.get("variants")
                )
                or file_record(m) is not None
            )
        ]
    if mid is not None and not any(
        isinstance(m.get("meta"), dict) and m["meta"].get("mid") == mid for m in rows
    ):
        return None
    return {
        "rows": rows,
        "start": first,
        "end": last,
        "total": total,
        "has_earlier": first > 0 and not reached,
        "row_layout": layout,
    }


def _slot_or_refusal(
    request: web.Request, operation: str
) -> tuple[Any, DashboardState] | web.Response:
    state: DashboardState = request.app["state"]
    name = request.match_info["slot"]
    slot = state._slots.get(name)
    if not slot:
        return slot_not_found()
    denied = deny_app_slot_access(request.get("app", ""), slot, name, operation)
    if denied is not None:
        return denied
    if not state.conversation_log:
        return web.json_response(
            {"error": "history is not available", "code": "history_unavailable"}, status=503
        )
    return slot, state


async def _floor(state: DashboardState, key: str) -> str:
    log = state.conversation_log
    if log is None or not key.startswith("cron:"):
        return ""
    return await asyncio.to_thread(read_display_floor, log, key)


def _filters(
    request: web.Request,
) -> tuple[Any, float | None, float | None, bool] | web.Response:
    """The ``q`` / ``since`` / ``until`` both search routes read: the parsed
    query (None under ``SEARCH_MIN_CHARS``), the two times, and whether the
    query parses to no searchable term (nothing can match)."""
    q = sanitize_string(request.query.get("q", "")).strip()[:256]
    since = _epoch(request.query.get("since", ""))
    until = _epoch(request.query.get("until", ""))
    if since is _BAD or until is _BAD:
        return _bad("invalid_time", "since and until must be times in seconds")
    query = message_query(q) if len(q) >= SEARCH_MIN_CHARS else None
    return (
        query,
        since if isinstance(since, float) else None,
        until if isinstance(until, float) else None,
        query is not None and not query.needles,
    )


def _caller_scope(
    request: web.Request, state: DashboardState
) -> tuple[Callable[[str], str | None], Pinned]:
    """What the caller may see: of a linked artifact (the caller the auth
    middleware named: an app sees only the artifacts its token may read) and
    of the pins (the pins list's own rule, ``slot_pins``: an app sees only its
    pins)."""
    app = request.get("app", "") or ""
    return (
        artifact_kinds(_default_artifact_store, app),
        Pinned(slot_pins(state, request.match_info["slot"], app)),
    )


async def api_chat_slot_history_search(request: web.Request) -> web.Response:
    """GET /api/chat/slots/{slot}/history/search — matching older messages, newest first.

    Query params, all optional, at least one of ``q`` / ``kind`` / ``since`` /
    ``until`` required (none answers an empty list):
      - ``q``: text, the session search's syntax (at least ``SEARCH_MIN_CHARS``)
      - ``kind``: ``files`` (an attached or sent file), ``images`` (an image),
        ``links`` (a web link), ``videos``, ``pdfs``, ``html`` (a video, PDF or
        HTML file; HTML also a linked saved html artifact the caller may read),
        ``widgets`` (a reply with a widget) or ``pinned`` (a message this chat
        pinned, of the pins the caller may see)
      - ``since`` / ``until``: epoch seconds; ``until`` is exclusive
      - ``before``: resume below this row index (a previous reply's ``next_before``)
      - ``limit``: hits per reply (default ``DEFAULT_HITS``, at most ``MAX_HITS``)

    Returns ``{hits: [{index, role, ts?, mid?, snippet, marks?, file_count?, link_count?,
    image_count?, images?, video_count?, video_names?, pdf_count?, pdf_names?,
    html_count?, html_names?, widget_count?, widget_titles?}], next_before, total,
    counts, row_layout}``; ``row_layout`` (:func:`row_layout`) names the rows the
    indexes address. Excerpts, names and titles are redacted.
    """
    found = _slot_or_refusal(request, "chat.slot_history_search")
    if isinstance(found, web.Response):
        return found
    slot, state = found
    filters = _filters(request)
    if isinstance(filters, web.Response):
        return filters
    query, since, until, empty = filters
    kind = request.query.get("kind", "").strip()
    if kind not in KINDS:
        return _bad("invalid_kind", "kind must be one of " + ", ".join(k for k in KINDS if k))
    before = _int(request.query.get("before"))
    limit = _int(request.query.get("limit"))
    if before is _BAD or limit is _BAD:
        return _bad("invalid_query_params", "before and limit must be whole numbers")
    hits_wanted = max(1, min(limit if isinstance(limit, int) else DEFAULT_HITS, MAX_HITS))
    if empty or (query is None and not kind and since is None and until is None):
        return web.json_response({"hits": [], "next_before": None, "total": 0})
    key = slot_history_key(slot)
    floor = await _floor(state, key)
    artifact_kind, pinned = _caller_scope(request, state)
    search: dict[str, Any] = {
        "query": query,
        "kind": kind,
        "since": since,
        "until": until,
        "before": before if isinstance(before, int) else None,
        "limit": hits_wanted,
        "artifact_kind": artifact_kind,
        "pinned": pinned,
    }
    from kiro_crew.dashboard import chat_history_cached

    log = archived_prefix.page_reader(state.conversation_log)
    decided = functools.partial(withhold_hits, log, key, artifact_kind, query)
    # shortcut: a cron tab's display floor is read by the paged scan only; cache
    # it too if cron tabs grow long enough for their search to be slow.
    if not floor:
        cached = await chat_history_cached.cached_search(log, key, **search)
        if cached is not None:
            return web.json_response(await asyncio.to_thread(decided, cached))
    try:
        with chat_history_cached.scanning():
            body = await asyncio.to_thread(
                lambda: _read_settled(search_history, log, key, floor=floor, **search)
            )
            await asyncio.to_thread(decided, body)
    except (OSError, TranscriptRevisionChanged):
        logger.warning("history search failed for %s", key, exc_info=True)
        return web.json_response(
            {"error": "could not read this chat's history", "code": "history_unreadable"},
            status=503,
        )
    if _build_after_scan(log, key, floor):
        # The chat's cache is still being built: these counts cover only the
        # rows this reply read.
        body["indexing"] = True
    return web.json_response(body)


def _build_after_scan(log: Any, key: str, floor: str) -> bool:
    """Start the chat's cache build once the paged scan has answered, so the two
    never share the reply's time; whether a build runs."""
    from kiro_crew.dashboard import chat_history_cached

    return not floor and chat_history_cached.start_build(log, key)


async def api_chat_slot_history_counts(request: web.Request) -> web.Response:
    """GET /api/chat/slots/{slot}/history/counts — every tab's count, whole chat.

    Takes ``q``, ``since`` and ``until`` as ``history/search`` reads them, and no
    ``kind``: one reply counts, for every ``kind`` (``""`` for all), the chat's
    messages that match the query and dates with that kind, over its whole
    history (at most ``COUNT_BUDGET_ROWS`` rows, newest first). So the panel's
    counts do not depend on the tab open or on how far its list has paged.

    Returns ``{counts, total, complete}``; ``complete`` is False when the walk
    stopped at the row budget before the chat's first row.
    """
    found = _slot_or_refusal(request, "chat.slot_history_counts")
    if isinstance(found, web.Response):
        return found
    slot, state = found
    filters = _filters(request)
    if isinstance(filters, web.Response):
        return filters
    query, since, until, empty = filters
    if empty:
        return web.json_response({"counts": dict.fromkeys(KINDS, 0), "total": 0, "complete": True})
    key = slot_history_key(slot)
    floor = await _floor(state, key)
    artifact_kind, pinned = _caller_scope(request, state)
    from kiro_crew.dashboard import chat_history_cached

    log = archived_prefix.page_reader(state.conversation_log)
    if not floor:
        cached = await chat_history_cached.cached_search(
            log,
            key,
            query=query,
            kind="",
            since=since,
            until=until,
            before=None,
            limit=0,
            artifact_kind=artifact_kind,
            pinned=pinned,
        )
        if cached is not None:
            return web.json_response(
                {"counts": cached["counts"], "total": cached["total"], "complete": True}
            )
    try:
        with chat_history_cached.scanning():
            body = await asyncio.to_thread(
                _read_settled,
                search_history,
                log,
                key,
                query=query,
                kind="",
                since=since,
                until=until,
                before=None,
                limit=0,
                floor=floor,
                budget=COUNT_BUDGET_ROWS,
                # Rows are appended, so an index read stays the row it was while
                # the chat writes; a pinned walk this long would rarely finish in
                # a busy chat. shortcut: a retention sweep during the walk can skew
                # one reply's counts; the next read is right again.
                pin_revision=False,
                artifact_kind=artifact_kind,
                pinned=pinned,
            )
    except (OSError, TranscriptRevisionChanged):
        logger.warning("history counts failed for %s", key, exc_info=True)
        return web.json_response(
            {"error": "could not read this chat's history", "code": "history_unreadable"},
            status=503,
        )
    reply: dict[str, Any] = {"indexing": True} if _build_after_scan(log, key, floor) else {}
    return web.json_response(
        {
            **reply,
            "counts": body["counts"],
            "total": body["total"],
            "complete": body["next_before"] is None,
        }
    )


async def api_chat_slot_history_around(request: web.Request) -> web.Response:
    """GET /api/chat/slots/{slot}/history/around?start=&end= — rows ``[start, end)``.

    Read only, for the search panel's preview. At most ``MAX_AROUND_ROWS`` rows;
    a wider range is cut from its start. Returns ``{messages, start, end, total,
    has_earlier, row_layout}``, the messages prepared and redacted as the slot detail read
    sends them; in a bot chat only the messages its chat draws. Optional ``mid``
    re-centres the range on that message, or answers ``404 message_not_found``
    if it is absent from the bounded lookup or behind the display floor.
    """
    found = _slot_or_refusal(request, "chat.slot_history_around")
    if isinstance(found, web.Response):
        return found
    slot, state = found
    start = _int(request.query.get("start"))
    end = _int(request.query.get("end"))
    if not isinstance(start, int) or not isinstance(end, int) or end < start:
        return _bad("invalid_range", "start and end must be whole numbers, start <= end")
    mid = request.query.get("mid")
    if mid is not None and (not mid.strip() or len(mid) > 256 or sanitize_string(mid) != mid):
        return _bad("invalid_mid", "mid must be a nonempty message id of at most 256 characters")
    start = max(start, end - MAX_AROUND_ROWS)
    key = slot_history_key(slot)
    floor = await _floor(state, key)
    log = archived_prefix.page_reader(state.conversation_log)
    try:
        read = await asyncio.to_thread(
            _read_settled,
            read_around,
            log,
            key,
            start=start,
            end=end,
            floor=floor,
            speech_only=is_member_thread(slot),
            mid=mid,
        )
    except (OSError, TranscriptRevisionChanged):
        logger.warning("history preview read failed for %s", key, exc_info=True)
        return web.json_response(
            {"error": "could not read this chat's history", "code": "history_unreadable"},
            status=503,
        )
    if read is None:
        return web.json_response(
            {"error": "message not found; search again", "code": "message_not_found"}, status=404
        )
    messages = _prepare_messages(read["rows"], False, live_child="", workspace=slot.workspace)
    return web.json_response(
        {
            "messages": messages,
            "start": read["start"],
            "end": read["end"],
            "total": read["total"],
            "has_earlier": read["has_earlier"],
            "row_layout": read["row_layout"],
        }
    )


__all__ = [
    "KINDS",
    "Pinned",
    "MAX_AROUND_ROWS",
    "SCAN_BUDGET_ROWS",
    "COUNT_BUDGET_ROWS",
    "api_chat_slot_history_around",
    "api_chat_slot_history_counts",
    "api_chat_slot_history_search",
    "read_around",
    "row_layout",
    "file_record",
    "row_files",
    "row_images",
    "row_videos",
    "search_history",
]
